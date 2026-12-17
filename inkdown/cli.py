#!/usr/bin/env python3
"""Convert GitHub-flavored Markdown to a styled, print-aware PDF (or HTML)."""
from __future__ import annotations

import argparse
import html
import os
import random
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import CSS, HTML
from weasyprint.text.fonts import FontConfiguration

from . import __version__
from .frontmatter import FRONTMATTER_OPTION_KEYS, parse_frontmatter, render_meta_banner
from .markdown_ext import (
    DocumentStats,
    TocEntry,
    apply_title_override,
    extract_title,
    inject_after_opening_h1,
    render_markdown,
    render_toc,
)
from .themes import PALETTES, Palette, list_palettes

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

PACKAGE_DIR = Path(__file__).resolve().parent
STYLESHEET_PATH = PACKAGE_DIR / "styles" / "document.css"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "inkdown" / "config.toml"

_WEASYPRINT_LOCK = threading.RLock()
_SHARED_FONT_CONFIG: FontConfiguration | None = None
_SHARED_CSS_CACHE: dict[str, CSS] = {}


class RenderCancelledError(Exception):
    """Raised when an in-flight render is superseded by a newer request."""


def _get_weasyprint_context() -> tuple[FontConfiguration, dict[str, CSS]]:
    global _SHARED_FONT_CONFIG
    with _WEASYPRINT_LOCK:
        if _SHARED_FONT_CONFIG is None:
            _SHARED_FONT_CONFIG = FontConfiguration()
        return _SHARED_FONT_CONFIG, _SHARED_CSS_CACHE


def _compile_css_cached(css_text: str) -> tuple[CSS, FontConfiguration]:
    with _WEASYPRINT_LOCK:
        fc, cache = _get_weasyprint_context()
        compiled = cache.get(css_text)
        if compiled is None:
            if len(cache) >= 24:
                cache.clear()
            compiled = CSS(string=css_text, font_config=fc)
            cache[css_text] = compiled
        return compiled, fc

DEFAULT_SANS_STACK = "Ubuntu, 'DejaVu Sans', sans-serif"
DEFAULT_MONO_STACK = "'Ubuntu Mono', 'DejaVu Sans Mono', monospace"
HEADER_RIGHT_CHOICES = ("none", "section", "date", "read-on", "revision")

LAYOUT_METRICS = {
    "compact": {
        "margin_top_mm": 12,
        "margin_right_mm": 19,
        "margin_bottom_mm": 14,
        "margin_left_mm": 19,
        "body_size": "9.4pt",
        "leading": "1.34",
        "para_gap": ".48em",
        "code_size": "7.7pt",
        "code_pad": "7px 10px",
        "cell_pad": "4px 6px",
        "note_lines_estimate": 42,
    },
    "comfortable": {
        "margin_top_mm": 20,
        "margin_right_mm": 25,
        "margin_bottom_mm": 22,
        "margin_left_mm": 25,
        "body_size": "10.5pt",
        "leading": "1.58",
        "para_gap": ".95em",
        "code_size": "8.5pt",
        "code_pad": "11px 13px",
        "cell_pad": "7px 9px",
        "note_lines_estimate": 38,
    },
}

CONFIG_ALLOWED_KEYS = FRONTMATTER_OPTION_KEYS | {
    "theme_file",
    "font",
    "mono_font",
    "quiet",
    "stats",
}


@dataclass(frozen=True)
class ConversionJob:
    """Single Markdown input conversion target."""

    source_path: Path | None
    output_path: Path | None
    base_url: str
    fallback_title: str


@dataclass(frozen=True)
class ConversionResult:
    """Outcome summary for one rendered document."""

    output_path: Path | None
    pages: int | None
    theme_name: str
    stats: DocumentStats


@lru_cache(maxsize=1)
def _load_base_stylesheet() -> str:
    return STYLESHEET_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _get_template():
    env = Environment(
        loader=FileSystemLoader(PACKAGE_DIR / "templates"),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("document.html")


def _validate_css_value(value: str, label: str) -> str:
    if any(ch in value for ch in ";{}\n\r"):
        raise ValueError(f"Invalid {label} specification: {value!r}")
    return value


def _escape_css_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def _font_stack(custom_font: str | None, fallback_stack: str, label: str) -> str:
    if not custom_font:
        return fallback_stack
    cleaned = _validate_css_value(custom_font.strip(), label)
    escaped = _escape_css_string(cleaned)
    return f'"{escaped}", {fallback_stack}'


def _build_punch_mark_uri(color: str, top_mm: float, bottom_mm: float, *, side: str = "left") -> str:
    """Build a vector SVG tick centered at the physical sheet's vertical midpoint."""
    y = round(12.0 + ((bottom_mm - top_mm) / 2.0) * (96.0 / 25.4), 2)
    if side == "right":
        path = f"M24 {y} L6 {y} M24 {y - 3:.2f} L19 {y} L24 {y + 3:.2f}"
    else:
        path = f"M0 {y} L18 {y} M0 {y - 3:.2f} L5 {y} L0 {y + 3:.2f}"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1"/>'
        "</svg>"
    )
    return f'url("data:image/svg+xml,{urllib.parse.quote(svg)}")'


def parse_margins(raw: str | list[Any] | tuple[Any, ...]) -> tuple[float, float, float, float]:
    """Parse 1-4 CSS-style margin values in mm into (top, right, bottom, left)."""
    if isinstance(raw, (list, tuple)):
        parts = [str(item).strip() for item in raw if str(item).strip()]
    else:
        text = str(raw).strip()
        if not text:
            raise ValueError("Margins specification must not be empty")
        parts = [p for p in text.replace(",", " ").split() if p]

    if not (1 <= len(parts) <= 4):
        raise ValueError(f"Expected 1 to 4 margin values, got {len(parts)}: {raw!r}")

    nums: list[float] = []
    for part in parts:
        cleaned = part.lower()
        if cleaned.endswith("mm"):
            cleaned = cleaned[:-2].strip()
        try:
            val = float(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid margin value (expected mm): {part!r}") from exc
        if val < 0 or val > 150:
            raise ValueError(f"Margin value out of range (0-150mm): {val}")
        nums.append(val)

    if len(nums) == 1:
        v = nums[0]
        return (v, v, v, v)
    if len(nums) == 2:
        v, h = nums
        return (v, h, v, h)
    if len(nums) == 3:
        t, h, b = nums
        return (t, h, b, h)
    return (nums[0], nums[1], nums[2], nums[3])


_PAPER_DIMENSIONS_MM: dict[str, tuple[float, float]] = {
    "a3": (297.0, 420.0),
    "a4": (210.0, 297.0),
    "a5": (148.0, 210.0),
    "a6": (105.0, 148.0),
    "b4": (250.0, 353.0),
    "b5": (176.0, 250.0),
    "letter": (215.9, 279.4),
    "legal": (215.9, 355.6),
    "tabloid": (279.4, 431.8),
}


def _resolve_page_size(paper: str, landscape: bool) -> str:
    cleaned = _validate_css_value(paper.strip(), "paper size")
    lowered = cleaned.lower()
    if landscape and "landscape" not in lowered and "portrait" not in lowered:
        return f"{cleaned} landscape"
    return cleaned


def _resolve_screen_page_dimensions(paper: str, landscape: bool) -> tuple[float, float]:
    """Return physical (width_mm, height_mm) for framing screen HTML previews."""
    tokens = paper.strip().lower().split()
    dims = None
    for tok in tokens:
        if tok in _PAPER_DIMENSIONS_MM:
            dims = _PAPER_DIMENSIONS_MM[tok]
            break
    if dims is None:
        nums: list[float] = []
        for tok in tokens:
            for unit, scale in (("mm", 1.0), ("cm", 10.0), ("in", 25.4)):
                if tok.endswith(unit):
                    try:
                        nums.append(float(tok[: -len(unit)]) * scale)
                    except ValueError:
                        pass
                    break
        if len(nums) >= 2:
            dims = (nums[0], nums[1])
        else:
            dims = _PAPER_DIMENSIONS_MM["a4"]

    w, h = dims
    is_landscape = (landscape and "portrait" not in tokens) or ("landscape" in tokens)
    return (max(w, h), min(w, h)) if is_landscape else (w, h)


def _resolve_header_right_css(header_right: str, doc_date: str | None = None) -> tuple[str, str]:
    """Return (CSS content expression, CSS declarations) for the top-right running header slot."""
    mode = (header_right or "none").strip().lower()
    if mode not in HEADER_RIGHT_CHOICES:
        raise ValueError(f"Invalid header_right mode: {header_right!r}")
    if mode == "none":
        return "", ""
    if mode == "section":
        return "string(section)", "color: var(--muted); font: 600 8pt var(--font-sans);"
    if mode == "date":
        date_text = (doc_date or "").strip() or datetime.now().astimezone().strftime("%d %b %Y")
        return f'"{_escape_css_string(date_text)}"', "color: var(--muted); font: 600 7.8pt var(--font-sans); letter-spacing: .02em;"
    if mode == "read-on":
        return '"READ ON: ____ / ____ / ____"', "color: var(--muted); font: 600 7.5pt var(--font-mono); letter-spacing: .03em;"
    return '"REV: [ ] 1  [ ] 2  [ ] 3"', "color: var(--muted); font: 600 7.5pt var(--font-mono); letter-spacing: .03em;"


def build_css(
    palette: Palette,
    layout: str,
    paper: str,
    page_numbers: bool,
    header: bool,
    title: str,
    no_tint: bool = False,
    chapter_label: bool = False,
    section_label: bool = False,
    custom_theme_css: str | None = None,
    *,
    chapter_header: bool = True,
    header_right: str = "none",
    doc_date: str | None = None,
    duplex: bool = False,
    punch_mark: bool = False,
    landscape: bool = False,
    columns: int = 1,
    margins: str | list[Any] | tuple[Any, ...] | None = None,
    font: str | None = None,
    mono_font: str | None = None,
) -> str:
    """Assemble CSS tokens, @page rules, and the base print stylesheet."""
    metrics = LAYOUT_METRICS[layout]
    page_size = _resolve_page_size(paper, landscape)
    screen_w_mm, screen_h_mm = _resolve_screen_page_dimensions(paper, landscape)
    escaped_title = _escape_css_string(title)
    font_sans = _font_stack(font, DEFAULT_SANS_STACK, "font")
    font_mono = _font_stack(mono_font, DEFAULT_MONO_STACK, "monospace font")

    if margins is not None and str(margins).strip():
        top_mm, right_mm, bottom_mm, left_mm = parse_margins(margins)
    else:
        top_mm = float(metrics["margin_top_mm"])
        bottom_mm = float(metrics["margin_bottom_mm"])
        if columns > 1:
            # Utilize maximum printable width in multi-column mode while preserving a minimal printer-safe edge.
            right_mm = 6.0
            left_mm = 6.0
        else:
            right_mm = float(metrics["margin_right_mm"])
            left_mm = float(metrics["margin_left_mm"])
    base_margin = f"{top_mm:g}mm {right_mm:g}mm {bottom_mm:g}mm {left_mm:g}mm"

    chapter_header_css = (
        "@top-left { content: string(chapter); color: var(--accent); font: 700 8pt var(--font-sans); }"
        if chapter_header
        else "@top-left { content: none; }"
    )
    right_content, right_style = _resolve_header_right_css(header_right, doc_date)
    top_right_css = (
        f"@top-right {{ content: {right_content}; {right_style} }}"
        if right_content
        else "@top-right { content: none; }"
    )
    footer_content = (
        'content: "PAGE " counter(page, decimal-leading-zero) " / " counter(pages, decimal-leading-zero); '
        "color: var(--accent); font: 700 8pt var(--font-sans); letter-spacing: .07em; vertical-align: middle;"
    )
    footer_rule = f"@bottom-right {{ {footer_content} }}" if page_numbers else ""
    label_box_width_mm = 160.0
    left_shift_mm = (label_box_width_mm - left_mm) / 2.0
    right_shift_mm = (label_box_width_mm - right_mm) / 2.0

    chapter_margin_rule = (
        "@left-middle { content: string(chapter); color: var(--muted); font: 700 9pt var(--font-sans); "
        f"letter-spacing: .09em; text-transform: uppercase; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; "
        f"text-align: center; vertical-align: middle; width: {label_box_width_mm:g}mm; "
        f"transform: translateX({left_shift_mm:g}mm) rotate(-90deg); transform-origin: center center; }}"
        if chapter_label
        else ""
    )
    section_margin_rule = (
        "@right-middle { content: string(section); color: var(--accent); font: 700 8.5pt var(--font-sans); "
        f"letter-spacing: .06em; text-transform: uppercase; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; "
        f"text-align: center; vertical-align: middle; width: {label_box_width_mm:g}mm; "
        f"transform: translateX(-{right_shift_mm:g}mm) rotate(90deg); transform-origin: center center; }}"
        if section_label
        else ""
    )

    duplex_rules = ""
    punch_page_rule = ""
    if punch_mark:
        left_tick_uri = _build_punch_mark_uri(palette.muted, top_mm, bottom_mm, side="left")
        right_tick_uri = _build_punch_mark_uri(palette.muted, top_mm, bottom_mm, side="right")
        gutter_offset = 6 if duplex else 0
        punch_page_rule = (
            f"background-image: {left_tick_uri}; background-repeat: no-repeat; "
            f"background-position: left -{left_mm + gutter_offset:g}mm center;"
        )

    if duplex:
        gutter_mm = 6
        left_footer = f"@bottom-left {{ {footer_content} }} @bottom-right {{ content: none; }}" if page_numbers else ""
        right_footer = f"@bottom-right {{ {footer_content} }} @bottom-left {{ content: none; }}" if page_numbers else ""
        duplex_left_shift = (label_box_width_mm - (left_mm + gutter_mm)) / 2.0
        duplex_right_shift = (label_box_width_mm - (right_mm + gutter_mm)) / 2.0
        duplex_right_chapter = (
            f"@left-middle {{ transform: translateX({duplex_left_shift:g}mm) rotate(-90deg); }}"
            if chapter_label
            else ""
        )
        duplex_left_section = (
            f"@right-middle {{ transform: translateX(-{duplex_right_shift:g}mm) rotate(90deg); }}"
            if section_label
            else ""
        )
        duplex_left_punch = (
            f"background-image: {right_tick_uri}; background-repeat: no-repeat; "
            f"background-position: right -{right_mm + gutter_mm:g}mm center;"
            if punch_mark
            else ""
        )
        duplex_right_punch = (
            f"background-image: {left_tick_uri}; background-repeat: no-repeat; "
            f"background-position: left -{left_mm + gutter_mm:g}mm center;"
            if punch_mark
            else ""
        )
        duplex_right_inner = (
            f"@top-left {{ content: {right_content}; {right_style} }}"
            if right_content
            else "@top-left { content: none; }"
        )
        duplex_left_inner = (
            f"@top-right {{ content: {right_content}; {right_style} }}"
            if right_content
            else "@top-right { content: none; }"
        )
        duplex_right_top = (
            f"{duplex_right_inner} "
            "@top-right { content: string(chapter); color: var(--accent); font: 700 8pt var(--font-sans); }"
            if chapter_header
            else f"{duplex_right_inner} @top-right {{ content: none; }}"
        )
        duplex_left_top = (
            f"{duplex_left_inner} "
            "@top-left { content: string(chapter); color: var(--accent); font: 700 8pt var(--font-sans); }"
            if chapter_header
            else f"{duplex_left_inner} @top-left {{ content: none; }}"
        )
        duplex_rules = f"""
@page :right {{
  margin: {top_mm:g}mm {right_mm:g}mm {bottom_mm:g}mm {left_mm + gutter_mm:g}mm;
  {duplex_right_punch}
  {duplex_right_chapter}
  {duplex_right_top}
  {right_footer}
}}
@page :left {{
  margin: {top_mm:g}mm {right_mm + gutter_mm:g}mm {bottom_mm:g}mm {left_mm:g}mm;
  {duplex_left_punch}
  {duplex_left_section}
  {duplex_left_top}
  {left_footer}
}}
"""

    tokens_css = f"""
:root {{
  --paper: {palette.paper};
  --ink: {palette.ink};
  --muted: {palette.muted};
  --accent: {palette.accent};
  --accent-soft: {palette.accent_soft};
  --border: {palette.border};
  --surface: {palette.surface};
  --code-bg: {palette.code_bg};
  --code-fg: {palette.code_fg};
  --code-accent: {palette.code_accent};
  --quote-bg: {palette.quote_bg};
  --table-head: {palette.table_head};
  --font-sans: {font_sans};
  --font-mono: {font_mono};
  --body-size: {metrics["body_size"]};
  --leading: {metrics["leading"]};
  --para-gap: {metrics["para_gap"]};
  --code-size: {metrics["code_size"]};
  --code-pad: {metrics["code_pad"]};
  --cell-pad: {metrics["cell_pad"]};
  --columns: {max(1, columns)};
  --screen-page-width: {screen_w_mm:g}mm;
  --screen-page-min-height: {screen_h_mm:g}mm;
  --screen-page-padding: {top_mm:g}mm {right_mm:g}mm {bottom_mm:g}mm {left_mm:g}mm;
}}
{custom_theme_css or ""}
@page {{
  size: {page_size};
  margin: {base_margin};
  {punch_page_rule}
  {chapter_header_css}
  {top_right_css}
  {chapter_margin_rule}
  {section_margin_rule}
  {footer_rule}
}}
{duplex_rules}
"""
    return tokens_css + "\n" + _load_base_stylesheet()


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load optional TOML configuration defaults if present."""
    if tomllib is None:
        return {}
    path = config_path or Path(os.environ.get("INKDOWN_CONFIG") or DEFAULT_CONFIG_PATH)
    path = path.expanduser()
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in CONFIG_ALLOWED_KEYS}


def _positive_int_range(low: int, high: int, label: str):
    def validator(raw: str) -> int:
        value = int(raw)
        if not (low <= value <= high):
            raise argparse.ArgumentTypeError(f"{label} must be between {low} and {high}")
        return value

    return validator


def _cli_prog_name() -> str:
    invoked = Path(sys.argv[0]).name.lower() if sys.argv else ""
    return invoked if invoked in {"id", "inkdown"} else "inkdown"


def build_parser(defaults: dict[str, Any] | None = None, *, suppress_defaults: bool = False) -> argparse.ArgumentParser:
    """Build the CLI argument parser. When suppress_defaults=True, tracks only explicit CLI flags."""
    kwargs: dict[str, Any] = {
        "prog": _cli_prog_name(),
        "description": "InkDown: create a beautifully styled PDF from GitHub-flavored Markdown.",
        "formatter_class": argparse.ArgumentDefaultsHelpFormatter,
    }
    if suppress_defaults:
        kwargs["argument_default"] = argparse.SUPPRESS

    parser = argparse.ArgumentParser(**kwargs)

    def add_opt(*names, **opt_kwargs):
        if suppress_defaults:
            opt_kwargs.pop("default", None)
        parser.add_argument(*names, **opt_kwargs)

    add_opt("inputs", nargs="*", help="Markdown file(s), directory, or '-' for stdin")
    add_opt("-o", "--output", type=str, help="Output file, directory (batch), or '-' for stdout")
    add_opt("-r", "--recursive", action="store_true", help="Recursively convert Markdown files inside directories")
    add_opt("--merge", action="store_true", help="Merge multiple inputs into a single combined document")
    add_opt("--title", type=str, help="Override document title (used in cover, header, and metadata)")
    add_opt("--html", action="store_true", help="Export standalone styled HTML instead of PDF")
    add_opt("-w", "--watch", action="store_true", help="Watch input file(s) and rebuild automatically on change")
    add_opt("--dry-run", action="store_true", help="Render and verify pagination without writing output files")
    add_opt("--stats", action="store_true", help="Print document word count, reading time, and structure stats")
    add_opt("--theme", choices=list_palettes(), help="Palette; randomly selected when omitted")
    add_opt("--theme-file", type=Path, help="Custom CSS file overriding :root palette variables")
    add_opt("--layout", choices=("compact", "comfortable"), default="compact", help="Page density and spacing")
    add_opt("--paper", default="A4", help="Paper size, such as A4, Letter, Legal, or A5")
    add_opt("--margins", type=str, help="Custom page margins in mm (1-4 values, e.g. '10', '10,6', or '12,8,14,8')")
    add_opt("--landscape", action="store_true", help="Use landscape page orientation")
    add_opt("--columns", type=_positive_int_range(1, 4, "columns"), default=1, help="Multi-column body layout (1-4)")
    add_opt("--duplex", action="store_true", help="Add inner binding margin and mirrored headers/footers for duplex printing")
    add_opt("--punch-mark", action="store_true", help="Print a half-page alignment mark on the binding edge for hole punching")
    add_opt("--toc", action="store_true", help="Generate a Table of Contents with page numbers")
    add_opt("--toc-depth", type=_positive_int_range(1, 6, "toc-depth"), default=3, help="Maximum heading depth in TOC (1-6)")
    add_opt("--font", type=str, help="Primary sans-serif font family for body and headings")
    add_opt("--mono-font", type=str, help="Monospace font family for code blocks and inline code")
    add_opt("--no-h1-page-break", action="store_true", help="Do not start H1 headings on new pages")
    add_opt("--no-page-numbers", action="store_true", help="Omit page numbers")
    add_opt("--no-chapter-header", action="store_true", help="Omit the chapter running header on pages 2+")
    add_opt("--header-right", choices=HEADER_RIGHT_CHOICES, default="none", help="Optional top-right running header on pages 2+")
    add_opt("--header", action="store_true", help=argparse.SUPPRESS)
    add_opt("--no-tint", dest="no_tint", action="store_true", default=True, help="Keep white page and element backgrounds (default)")
    add_opt("--tint", dest="no_tint", action="store_false", help="Enable tinted page and element backgrounds from the theme")
    add_opt("--light-code", dest="light_code", action="store_true", default=True, help="Use white-background code blocks (default)")
    add_opt("--dark-code", dest="light_code", action="store_false", help="Use dark-background code blocks from the selected theme")
    add_opt("--line-numbers", action="store_true", help="Show line numbers in fenced code blocks")
    add_opt("--chapter-label", action="store_true", help="Show the vertical H1 label in the left margin")
    add_opt("--section-label", action="store_true", help="Show the vertical H2 label in the right margin")
    add_opt("--no-notes", action="store_true", help="Do not append note lines to fill remaining page space")
    add_opt("--notes-style", choices=("ruled", "dots", "grid", "blank"), default="ruled", help="Style of trailing note-filler pages/lines")
    add_opt("--no-stamp", action="store_true", help="Omit the printed timestamp, page count, and theme note")
    add_opt("--guess-lang", action="store_true", help="Guess syntax highlighting language for unlabeled code blocks")
    add_opt("--no-config", action="store_true", help="Ignore user config file")
    add_opt("--ui", action="store_true", help="Launch the interactive real-time Web UI in your browser")
    add_opt("--host", default="127.0.0.1", help="Host address to bind when running with --ui")
    add_opt("--port", type=int, default=8484, help="Port to listen on when running with --ui (0 picks a free port)")
    add_opt("--no-open", action="store_true", help="Do not automatically open the browser when launching --ui")
    add_opt("--allow-disk-access", action="store_true", help="Allow UI directory/save/git APIs when bound to non-loopback hosts (e.g. Docker)")
    add_opt("-q", "--quiet", action="store_true", help="Suppress non-error output")
    add_opt("--list-themes", action="store_true", help="List available palettes and exit")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    if defaults and not suppress_defaults:
        parser.set_defaults(**defaults)
    return parser


def _normalize_output_path(path: Path, ext: str) -> Path:
    resolved = path.expanduser().resolve()
    if resolved.suffix.lower() != ext:
        resolved = resolved.with_suffix(ext)
    return resolved


def _collect_input_paths(inputs: list[str], recursive: bool) -> list[tuple[Path, Path]]:
    collected: list[tuple[Path, Path]] = []
    for raw in inputs:
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            pattern = "**/*.md" if recursive else "*.md"
            matches = sorted(p for p in path.glob(pattern) if p.is_file())
            if not matches:
                raise FileNotFoundError(f"No Markdown files found in directory: {path}")
            for match in matches:
                collected.append((match, match.relative_to(path)))
        elif path.is_file():
            collected.append((path, Path(path.name)))
        else:
            raise FileNotFoundError(f"Input path does not exist: {path}")
    return collected


def resolve_jobs(
    inputs: list[str],
    output: str | None,
    recursive: bool,
    *,
    html_mode: bool = False,
    merge: bool = False,
) -> list[ConversionJob]:
    """Resolve CLI input arguments and output target into concrete conversion jobs."""
    if not inputs:
        raise ValueError("at least one input file, directory, or '-' is required (or use --list-themes)")

    ext = ".html" if html_mode else ".pdf"

    if inputs == ["-"]:
        if merge:
            raise ValueError("--merge cannot be used with stdin '-'")
        if output is None:
            raise ValueError("-o/--output is required when reading from stdin (use '-o -' for stdout)")
        output_path = None if output == "-" else _normalize_output_path(Path(output), ext)
        return [
            ConversionJob(
                source_path=None,
                output_path=output_path,
                base_url=str(Path.cwd()),
                fallback_title="Markdown Document",
            )
        ]

    if "-" in inputs:
        raise ValueError("stdin '-' cannot be combined with file or directory inputs")

    collected = _collect_input_paths(inputs, recursive)

    if merge:
        first_src = collected[0][0]
        if output is None:
            first_arg = Path(inputs[0]).expanduser().resolve()
            merged_out = (first_arg / f"{first_arg.name}{ext}") if first_arg.is_dir() else first_src.parent / f"merged{ext}"
        elif output == "-":
            merged_out = None
        else:
            out_candidate = Path(output).expanduser()
            if out_candidate.exists() and out_candidate.is_dir() or output.endswith(("/", "\\")):
                merged_out = out_candidate.resolve() / f"merged{ext}"
            else:
                merged_out = _normalize_output_path(out_candidate, ext)
        return [
            ConversionJob(
                source_path=src,
                output_path=merged_out,
                base_url=str(src.parent),
                fallback_title=src.stem.replace("_", " ").replace("-", " "),
            )
            for src, _ in collected
        ]

    if len(collected) == 1:
        source_path, _ = collected[0]
        if output is None:
            out_path: Path | None = source_path.with_suffix(ext)
        elif output == "-":
            out_path = None
        else:
            out_candidate = Path(output).expanduser()
            if out_candidate.exists() and out_candidate.is_dir() or output.endswith(("/", "\\")):
                out_path = out_candidate.resolve() / f"{source_path.stem}{ext}"
            else:
                out_path = _normalize_output_path(out_candidate, ext)
        return [
            ConversionJob(
                source_path=source_path,
                output_path=out_path,
                base_url=str(source_path.parent),
                fallback_title=source_path.stem.replace("_", " ").replace("-", " "),
            )
        ]

    if output == "-":
        raise ValueError("'-o -' (stdout) can only be used with a single input or --merge")

    out_dir: Path | None = None
    if output is not None:
        out_candidate = Path(output).expanduser()
        if out_candidate.suffix.lower() == ext and not out_candidate.is_dir():
            raise ValueError(f"-o/--output must be a directory when converting multiple inputs (or pass --merge)")
        out_dir = out_candidate.resolve()

    jobs: list[ConversionJob] = []
    for source_path, rel_path in collected:
        target = (out_dir / rel_path).with_suffix(ext) if out_dir else source_path.with_suffix(ext)
        jobs.append(
            ConversionJob(
                source_path=source_path,
                output_path=target,
                base_url=str(source_path.parent),
                fallback_title=source_path.stem.replace("_", " ").replace("-", " "),
            )
        )
    return jobs


def _apply_frontmatter_options(
    args: argparse.Namespace,
    metadata: dict[str, Any],
    explicit_cli: set[str],
) -> argparse.Namespace:
    """Apply frontmatter options unless explicitly overridden on the CLI."""
    effective = argparse.Namespace(**vars(args))
    if not metadata:
        return effective

    for key in FRONTMATTER_OPTION_KEYS:
        if key not in metadata or key in explicit_cli:
            continue
        val = metadata[key]
        if key == "theme":
            normalized = str(val).strip().lower().replace(" ", "-")
            if normalized not in PALETTES:
                raise ValueError(f"Unknown theme in frontmatter: {val!r}")
            setattr(effective, key, normalized)
        elif key == "layout":
            layout_val = str(val).strip().lower()
            if layout_val not in LAYOUT_METRICS:
                raise ValueError(f"Invalid layout in frontmatter: {val!r}")
            setattr(effective, key, layout_val)
        elif key == "toc_depth":
            depth = int(val)
            if not (1 <= depth <= 6):
                raise ValueError(f"Frontmatter toc_depth must be 1-6, got {val!r}")
            setattr(effective, key, depth)
        elif key == "columns":
            cols = int(val)
            if not (1 <= cols <= 4):
                raise ValueError(f"Frontmatter columns must be 1-4, got {val!r}")
            setattr(effective, key, cols)
        elif key == "notes_style":
            style_val = str(val).strip().lower()
            if style_val not in {"ruled", "dots", "grid", "blank"}:
                raise ValueError(f"Invalid notes_style in frontmatter: {val!r}")
            setattr(effective, key, style_val)
        elif key == "header_right":
            hr_val = str(val).strip().lower()
            if hr_val not in HEADER_RIGHT_CHOICES:
                raise ValueError(f"Invalid header_right in frontmatter: {val!r}")
            setattr(effective, key, hr_val)
        elif key == "margins":
            if isinstance(val, (list, tuple)):
                parse_margins(val)
                setattr(effective, key, ",".join(str(x) for x in val))
            elif str(val).strip():
                parse_margins(str(val))
                setattr(effective, key, str(val).strip())
        elif key in {"paper", "title"}:
            if str(val).strip():
                setattr(effective, key, str(val).strip())
        elif isinstance(val, bool):
            setattr(effective, key, val)
    return effective


def _content_with_notes(content: str, line_count: int, notes_style: str = "ruled") -> str:
    if line_count <= 0:
        return content
    return (
        content
        + f'<div class="notes-area notes-{notes_style}" aria-label="Notes">'
        + '<div class="note-line"></div>' * line_count
        + "</div>"
    )


def _estimate_note_lines_from_doc(doc, extra_full_page: bool) -> int:
    """Estimate how many 6.4mm note lines fit in the unused bottom space (plus an even page if odd)."""
    try:
        page_box = doc.pages[-1]._page_box
        content_bottom = page_box.content_box_y() + page_box.height
        used_bottom = page_box.content_box_y()
        for child in page_box.children:
            if type(child).__name__ != "MarginBox":
                used_bottom = max(used_bottom, child.position_y + child.height)
        remaining_px = max(0.0, content_bottom - used_bottom)
        line_px = 6.4 * 96.0 / 25.4
        total_px = remaining_px + (page_box.height if extra_full_page else 0.0)
        return max(0, int((total_px - 6.0) // line_px))
    except Exception:
        return 42 if extra_full_page else 12


def _find_note_line_count(
    render_doc,
    content: str,
    target_pages: int,
    initial_guess: int,
    notes_style: str,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[int, Any]:
    """Find the maximum note lines fitting within target_pages and return (count, rendered_doc)."""
    def _probe(lines: int):
        if cancel_check and cancel_check():
            raise RenderCancelledError("Render superseded by newer request")
        return render_doc(_content_with_notes(content, lines, notes_style), target_pages)

    guess = max(1, initial_guess)
    guess_doc = _probe(guess)

    if len(guess_doc.pages) <= target_pages:
        low = guess
        best_doc = guess_doc
        rem = _estimate_note_lines_from_doc(guess_doc, False)
        if rem <= 0:
            return low, best_doc

        candidate = low + rem
        cand_doc = _probe(candidate)
        if len(cand_doc.pages) <= target_pages:
            low = candidate
            best_doc = cand_doc
            rem2 = _estimate_note_lines_from_doc(cand_doc, False)
            if rem2 <= 0:
                return low, best_doc
            high = low + max(2, rem2 + 2)
            while True:
                probe_doc = _probe(high)
                if len(probe_doc.pages) > target_pages:
                    break
                low = high
                best_doc = probe_doc
                high += max(4, high - low + 4)
        else:
            high = candidate
    else:
        if guess > 2:
            near = max(1, guess - 2)
            near_doc = _probe(near)
            if len(near_doc.pages) <= target_pages:
                low = near
                best_doc = near_doc
                high = guess
            else:
                one_doc = _probe(1)
                if len(one_doc.pages) > target_pages:
                    return 0, None
                low = 1
                best_doc = one_doc
                high = near
        else:
            one_doc = _probe(1)
            if len(one_doc.pages) > target_pages:
                return 0, None
            low = 1
            best_doc = one_doc
            high = guess

    while low + 1 < high:
        middle = (low + high) // 2
        mid_doc = _probe(middle)
        if len(mid_doc.pages) <= target_pages:
            low = middle
            best_doc = mid_doc
        else:
            high = middle
    return low, best_doc


def _emit_output(payload: bytes, output_path: Path | None, *, dry_run: bool) -> None:
    if dry_run:
        return
    if output_path is None:
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(payload)


def _render_document_payload(
    *,
    content: str,
    title: str,
    base_url: str,
    args: argparse.Namespace,
    custom_theme_css: str | None,
    stats: DocumentStats,
    doc_date: str | None = None,
    fast_draft: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[bytes, int | None, str, DocumentStats]:
    """Render prepared body markup into PDF or HTML bytes and return (payload, pages, theme_name, stats)."""
    theme_name = args.theme or random.choice(list(PALETTES))
    palette = PALETTES[theme_name]
    template = _get_template()
    css = build_css(
        palette,
        args.layout,
        args.paper,
        not args.no_page_numbers,
        args.header,
        title,
        no_tint=args.no_tint,
        chapter_label=args.chapter_label,
        section_label=args.section_label,
        custom_theme_css=custom_theme_css,
        chapter_header=not getattr(args, "no_chapter_header", False),
        header_right=getattr(args, "header_right", "none"),
        doc_date=doc_date,
        duplex=args.duplex,
        punch_mark=args.punch_mark,
        landscape=args.landscape,
        columns=args.columns,
        margins=args.margins,
        font=args.font,
        mono_font=args.mono_font,
    )

    def make_document(trailing_markup: str, assumed_total: int = 1, *, inline_css: bool = True) -> str:
        return template.render(
            title=title,
            layout=args.layout,
            h1_page_break=not args.no_h1_page_break,
            no_tint=args.no_tint,
            light_code=args.light_code,
            duplex=args.duplex,
            columns=args.columns,
            styles=css if inline_css else "",
            content=content,
            trailing=trailing_markup.replace("__INKDOWN_TOTAL_PAGES__", str(assumed_total)),
        )

    include_stamp = not args.no_stamp
    include_notes = not args.no_notes and not fast_draft

    stamp_html = ""
    if include_stamp:
        printed_at = datetime.now().astimezone().strftime("%d %B %Y, %I:%M %p %Z")
        stamp_html = (
            '<p class="print-note">This document was printed on '
            f"{printed_at} "
            f'with __INKDOWN_TOTAL_PAGES__ pages. Theme: {html.escape(palette.name)}.</p>'
        )

    if args.html:
        html_doc = make_document(stamp_html, 1, inline_css=True)
        return html_doc.encode("utf-8"), None, palette.name, stats

    compiled_css, font_config = _compile_css_cached(css)

    def render_doc(trailing_markup: str, assumed_total: int = 1):
        if cancel_check and cancel_check():
            raise RenderCancelledError("Render superseded by newer request")
        rendered_html = make_document(trailing_markup, assumed_total, inline_css=False)
        return HTML(string=rendered_html, base_url=base_url).render(
            stylesheets=[compiled_css],
            font_config=font_config,
        )

    if not include_notes and not include_stamp:
        final_doc = render_doc("")
    else:
        base_doc = render_doc(stamp_html)
        base_pages = len(base_doc.pages)

        notes_lines = 0
        matched_doc = None
        expected_pages = base_pages
        if include_notes:
            extra_page = base_pages % 2 == 1
            target_pages = base_pages + 1 if extra_page else base_pages
            est = _estimate_note_lines_from_doc(base_doc, extra_page)
            notes_lines, matched_doc = _find_note_line_count(
                render_doc,
                stamp_html,
                target_pages,
                est,
                args.notes_style,
                cancel_check=cancel_check,
            )
            if notes_lines > 0:
                expected_pages = target_pages

        if notes_lines == 0 and (not include_stamp or base_pages == 1):
            final_doc = base_doc
        elif matched_doc is not None and len(matched_doc.pages) == expected_pages:
            final_doc = matched_doc
        else:
            final_trailing = _content_with_notes(stamp_html, notes_lines, args.notes_style)
            total_pages = expected_pages
            final_doc = None
            for _ in range(5):
                candidate = render_doc(final_trailing, total_pages)
                actual_pages = len(candidate.pages)
                final_doc = candidate
                if actual_pages == total_pages:
                    break
                total_pages = actual_pages

    if cancel_check and cancel_check():
        raise RenderCancelledError("Render superseded by newer request")
    total_pages = len(final_doc.pages)
    pdf_bytes = final_doc.write_pdf()
    return pdf_bytes, total_pages, palette.name, stats


def render_source_to_bytes(
    source: str,
    *,
    base_url: str,
    fallback_title: str,
    args: argparse.Namespace,
    custom_theme_css: str | None = None,
    explicit_cli: set[str] | None = None,
    fast_draft: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[bytes, int | None, str, DocumentStats]:
    """Render a single Markdown document into PDF or HTML bytes in memory."""
    metadata, body = parse_frontmatter(source)
    eff = _apply_frontmatter_options(args, metadata, explicit_cli or set())

    override_title = getattr(eff, "title", None)
    title = override_title or extract_title(body, fallback_title)
    rendered_html, toc_entries, stats = render_markdown(
        body,
        guess_lang=eff.guess_lang,
        line_numbers=eff.line_numbers,
    )
    if override_title:
        rendered_html, toc_entries = apply_title_override(rendered_html, override_title, toc_entries)

    meta_html = render_meta_banner(metadata)
    toc_html = render_toc(toc_entries, max_depth=eff.toc_depth) if eff.toc else ""
    content = inject_after_opening_h1(rendered_html, meta_html + toc_html)
    doc_date = str(metadata.get("date") or "").strip() or None

    return _render_document_payload(
        content=content,
        title=title,
        base_url=base_url,
        args=eff,
        custom_theme_css=custom_theme_css,
        stats=stats,
        doc_date=doc_date,
        fast_draft=fast_draft,
        cancel_check=cancel_check,
    )


def render_merged_sources_to_bytes(
    sources: list[tuple[str, str, str]],
    *,
    default_title: str,
    args: argparse.Namespace,
    custom_theme_css: str | None = None,
    explicit_cli: set[str] | None = None,
    fast_draft: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[bytes, int | None, str, DocumentStats]:
    """Merge multiple (fallback_title, raw_markdown, base_url) tuples into PDF or HTML bytes."""
    used_slugs: set[str] = set()
    all_toc: list[TocEntry] = []
    sections: list[str] = []
    total_words = 0
    total_headings = 0
    total_code_blocks = 0
    total_tables = 0
    first_meta: dict[str, Any] = {}
    first_title: str | None = None

    chapter_cls = " chapter-break" if not args.no_h1_page_break else ""

    for idx, (fallback_title, raw, base_url) in enumerate(sources):
        meta, body = parse_frontmatter(raw)
        if idx == 0:
            first_meta = meta
            first_title = str(meta.get("title") or "").strip() or extract_title(body, fallback_title)

        section_html, toc_entries, doc_stats = render_markdown(
            body,
            guess_lang=args.guess_lang,
            line_numbers=args.line_numbers,
            used_slugs=used_slugs,
            rewrite_image_base=Path(base_url),
            doc_id=f"m{idx}",
        )
        section_meta = render_meta_banner(meta)
        section_html = inject_after_opening_h1(section_html, section_meta)
        sections.append(f'<section class="merged-section{chapter_cls}">\n{section_html}</section>\n')

        all_toc.extend(toc_entries)
        total_words += doc_stats.words
        total_headings += doc_stats.headings
        total_code_blocks += doc_stats.code_blocks
        total_tables += doc_stats.tables

    eff = _apply_frontmatter_options(args, first_meta, explicit_cli or set())
    override_title = getattr(eff, "title", None)
    title = override_title or (first_title if len(sources) == 1 else default_title)

    prefix_parts: list[str] = []
    if override_title:
        prefix_parts.append(f'<div class="merged-cover"><h1>{html.escape(title)}</h1></div>\n')
    if eff.toc:
        prefix_parts.append(render_toc(all_toc, max_depth=eff.toc_depth, page_break_after=not eff.no_h1_page_break))

    combined_content = "".join(prefix_parts) + "".join(sections)
    combined_stats = DocumentStats(
        words=total_words,
        reading_minutes=max(1, (total_words + 199) // 200) if total_words else 0,
        headings=total_headings,
        code_blocks=total_code_blocks,
        tables=total_tables,
    )
    doc_date = str(first_meta.get("date") or "").strip() or None

    return _render_document_payload(
        content=combined_content,
        title=title,
        base_url=sources[0][2],
        args=eff,
        custom_theme_css=custom_theme_css,
        stats=combined_stats,
        doc_date=doc_date,
        fast_draft=fast_draft,
        cancel_check=cancel_check,
    )


def convert_source(
    source: str,
    *,
    base_url: str,
    fallback_title: str,
    output_path: Path | None,
    args: argparse.Namespace,
    custom_theme_css: str | None = None,
    explicit_cli: set[str] | None = None,
) -> ConversionResult:
    """Parse frontmatter, render Markdown, and output PDF or HTML for a single document."""
    payload, total_pages, theme_name, doc_stats = render_source_to_bytes(
        source,
        base_url=base_url,
        fallback_title=fallback_title,
        args=args,
        custom_theme_css=custom_theme_css,
        explicit_cli=explicit_cli,
    )
    _emit_output(payload, output_path, dry_run=args.dry_run)
    return ConversionResult(output_path=output_path, pages=total_pages, theme_name=theme_name, stats=doc_stats)


def convert_merged(
    jobs: list[ConversionJob],
    *,
    args: argparse.Namespace,
    custom_theme_css: str | None = None,
    explicit_cli: set[str] | None = None,
) -> ConversionResult:
    """Merge multiple Markdown inputs into a single document with unified TOC and pagination."""
    sources: list[tuple[str, str, str]] = []
    for job in jobs:
        assert job.source_path is not None
        sources.append((job.fallback_title, job.source_path.read_text(encoding="utf-8-sig"), str(job.source_path.parent)))

    default_title = (
        jobs[0].output_path.stem.replace("_", " ").replace("-", " ") if jobs[0].output_path else "Merged Document"
    )
    payload, total_pages, theme_name, doc_stats = render_merged_sources_to_bytes(
        sources,
        default_title=default_title,
        args=args,
        custom_theme_css=custom_theme_css,
        explicit_cli=explicit_cli,
    )
    _emit_output(payload, jobs[0].output_path, dry_run=args.dry_run)
    return ConversionResult(output_path=jobs[0].output_path, pages=total_pages, theme_name=theme_name, stats=doc_stats)


def _load_custom_theme_css(theme_file: Path | None) -> str | None:
    if theme_file is None:
        return None
    theme_path = theme_file.expanduser().resolve()
    if not theme_path.is_file():
        raise FileNotFoundError(f"Theme CSS file does not exist: {theme_path}")
    return theme_path.read_text(encoding="utf-8")


def convert(args: argparse.Namespace, explicit_cli: set[str] | None = None) -> list[ConversionResult]:
    """Run conversion for all resolved jobs."""
    custom_theme_css = _load_custom_theme_css(args.theme_file)
    jobs = resolve_jobs(
        args.inputs,
        args.output,
        args.recursive,
        html_mode=args.html,
        merge=args.merge,
    )

    if args.merge:
        return [convert_merged(jobs, args=args, custom_theme_css=custom_theme_css, explicit_cli=explicit_cli)]

    results: list[ConversionResult] = []
    for job in jobs:
        if job.source_path is None:
            source = sys.stdin.read()
        else:
            source = job.source_path.read_text(encoding="utf-8-sig")
        results.append(
            convert_source(
                source,
                base_url=job.base_url,
                fallback_title=job.fallback_title,
                output_path=job.output_path,
                args=args,
                custom_theme_css=custom_theme_css,
                explicit_cli=explicit_cli,
            )
        )
    return results


def _print_results(results: list[ConversionResult], *, quiet: bool, show_stats: bool, dry_run: bool) -> None:
    if quiet and not show_stats:
        return
    for res in results:
        if res.output_path is not None and not quiet:
            action = "Verified (dry-run)" if dry_run else "Created"
            page_info = f"{res.pages} pages, " if res.pages is not None else ""
            print(f"{action} {res.output_path} ({page_info}theme: {res.theme_name})")
        if show_stats:
            target = sys.stderr if res.output_path is None else sys.stdout
            s = res.stats
            pages_part = f", {res.pages} pages" if res.pages is not None else ""
            print(
                f"Stats: {s.words} words (~{s.reading_minutes} min read), "
                f"{s.headings} headings, {s.code_blocks} code blocks, {s.tables} tables{pages_part}",
                file=target,
            )


def _snapshot_mtimes(paths: list[Path]) -> dict[Path, int]:
    snap: dict[Path, int] = {}
    for p in paths:
        try:
            snap[p] = p.stat().st_mtime_ns
        except OSError:
            snap[p] = -1
    return snap


def _watch_loop(args: argparse.Namespace, explicit_cli: set[str], poll_interval: float = 0.5) -> int:
    if "-" in args.inputs or args.output == "-":
        raise ValueError("--watch cannot be used with stdin '-' or stdout '-o -'")
    if args.dry_run:
        raise ValueError("--watch cannot be combined with --dry-run")

    jobs = resolve_jobs(args.inputs, args.output, args.recursive, html_mode=args.html, merge=args.merge)
    watched_paths = [job.source_path for job in jobs if job.source_path is not None]
    if args.theme_file is not None:
        watched_paths.append(args.theme_file.expanduser().resolve())

    results = convert(args, explicit_cli)
    _print_results(results, quiet=args.quiet, show_stats=args.stats, dry_run=False)
    if not args.quiet:
        print(f"Watching {len(watched_paths)} file(s) for changes... (Ctrl+C to stop)")

    last_snap = _snapshot_mtimes(watched_paths)
    try:
        while True:
            time.sleep(poll_interval)
            current_snap = _snapshot_mtimes(watched_paths)
            if current_snap != last_snap:
                last_snap = current_snap
                try:
                    results = convert(args, explicit_cli)
                    _print_results(results, quiet=args.quiet, show_stats=args.stats, dry_run=False)
                except Exception as exc:
                    print(f"inkdown: rebuild failed: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        if not args.quiet:
            print("\nStopped watching.")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    config_defaults = {} if "--no-config" in raw_argv else load_config()
    parser = build_parser(config_defaults)
    args = parser.parse_args(raw_argv)

    if args.list_themes:
        print("Available themes:\n  " + "\n  ".join(list_palettes()))
        return 0

    explicit_cli = set(vars(build_parser(suppress_defaults=True).parse_args(raw_argv)).keys())

    if args.ui:
        from .web import serve_ui

        return serve_ui(args, explicit_cli)

    if not args.inputs:
        parser.error("at least one input is required unless --list-themes or --ui is used")

    try:
        if args.watch:
            return _watch_loop(args, explicit_cli)
        results = convert(args, explicit_cli)
    except Exception as exc:
        print(f"inkdown: conversion failed: {exc}", file=sys.stderr)
        return 1

    _print_results(results, quiet=args.quiet, show_stats=args.stats, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
