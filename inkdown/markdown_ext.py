"""Extended Markdown rendering, callouts, TOC generation, and document stats."""
from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.admon import admon_plugin
from mdit_py_plugins.deflist import deflist_plugin
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.subscript import sub_plugin
from mdit_py_plugins.superscript import superscript_plugin
from mdit_py_plugins.tasklists import tasklists_plugin
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name, guess_lexer
from pygments.util import ClassNotFound

SHORT_CODE_MAX_LINES = 18

_CALLOUT_FIRST_LINE_RE = re.compile(
    r"^\[!(NOTE|INFO|TIP|HINT|IMPORTANT|WARNING|WARN|CAUTION|DANGER)\](?:[ \t]+([^\n]*))?(?:\r?\n(.*))?$",
    re.IGNORECASE | re.DOTALL,
)

_CALLOUT_KIND_MAP = {
    "note": ("note", "Note"),
    "info": ("note", "Info"),
    "tip": ("tip", "Tip"),
    "hint": ("tip", "Hint"),
    "important": ("important", "Important"),
    "warning": ("warning", "Warning"),
    "warn": ("warning", "Warning"),
    "caution": ("caution", "Caution"),
    "danger": ("caution", "Danger"),
}

_OPENING_H1_RE = re.compile(r"\A(\s*<h1\b[^>]*>.*?</h1>\s*)", re.DOTALL)


@dataclass(frozen=True)
class TocEntry:
    """Single heading entry collected for the Table of Contents."""

    level: int
    slug: str
    title: str


@dataclass(frozen=True)
class DocumentStats:
    """Summary metrics computed from parsed Markdown tokens."""

    words: int
    reading_minutes: int
    headings: int
    code_blocks: int
    tables: int


def _slugify(text: str, used_slugs: set[str]) -> str:
    base = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    base = re.sub(r"[\s_]+", "-", base) or "section"
    candidate = base
    suffix = 1
    while candidate in used_slugs:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_slugs.add(candidate)
    return candidate


def _inline_plain_text(token: Token) -> str:
    if token.children:
        parts = [
            child.content
            for child in token.children
            if child.type in ("text", "code_inline")
        ]
        if parts:
            return "".join(parts).strip()
    return token.content.strip()


def _find_matching_close(tokens: list[Token], open_idx: int, open_type: str, close_type: str) -> int:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        if tokens[idx].type == open_type:
            depth += 1
        elif tokens[idx].type == close_type:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _transform_github_callouts(state) -> None:
    """Convert GitHub-style `> [!NOTE]` blockquotes into admonition tokens."""
    tokens = state.tokens
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok.type != "blockquote_open":
            idx += 1
            continue
        close_idx = _find_matching_close(tokens, idx, "blockquote_open", "blockquote_close")
        if close_idx == -1 or idx + 2 >= close_idx:
            idx += 1
            continue
        if tokens[idx + 1].type != "paragraph_open" or tokens[idx + 2].type != "inline":
            idx += 1
            continue

        inline_tok = tokens[idx + 2]
        match = _CALLOUT_FIRST_LINE_RE.match(inline_tok.content)
        if not match:
            idx += 1
            continue

        raw_type = match.group(1).lower()
        custom_title = (match.group(2) or "").strip()
        remainder = match.group(3) or ""
        kind, default_title = _CALLOUT_KIND_MAP[raw_type]
        title = custom_title or default_title

        open_callout = Token("callout_open", "div", 1)
        open_callout.level = tok.level
        open_callout.meta = {"kind": kind, "title": title}
        close_callout = Token("callout_close", "div", -1)
        close_callout.level = tokens[close_idx].level

        tokens[idx] = open_callout
        tokens[close_idx] = close_callout

        if remainder.strip():
            inline_tok.content = remainder
        elif idx + 3 < close_idx and tokens[idx + 3].type == "paragraph_close":
            del tokens[idx + 1 : idx + 4]

        idx += 1


def _collect_headings_and_anchors(state) -> None:
    """Assign unique slug IDs to headings and record TOC entries."""
    tokens = state.tokens
    used_slugs = state.env.setdefault("used_slugs", set())
    toc_entries = state.env.setdefault("toc_entries", [])

    for idx, tok in enumerate(tokens):
        if tok.type == "heading_open" and tok.tag.startswith("h"):
            level = int(tok.tag[1:])
            if idx + 1 < len(tokens) and tokens[idx + 1].type == "inline":
                heading_text = _inline_plain_text(tokens[idx + 1])
            else:
                heading_text = ""
            existing_id = tok.attrGet("id")
            if existing_id:
                slug = existing_id
                used_slugs.add(slug)
            else:
                slug = _slugify(heading_text, used_slugs)
                tok.attrSet("id", slug)
            if heading_text:
                toc_entries.append(TocEntry(level=level, slug=slug, title=heading_text))


def _rewrite_relative_images(state) -> None:
    """Resolve relative image paths to file URIs when merging files across directories."""
    base_dir = state.env.get("rewrite_image_base")
    if base_dir is None:
        return
    base_path = Path(base_dir)
    for tok in state.tokens:
        if tok.type != "inline" or not tok.children:
            continue
        for child in tok.children:
            if child.type != "image":
                continue
            src = child.attrGet("src")
            if not src:
                continue
            parsed = urlparse(src)
            if parsed.scheme or src.startswith("/"):
                continue
            resolved = (base_path / src).resolve()
            child.attrSet("src", resolved.as_uri())


def _resolve_lexer(code: str, language: str | None, guess_lang: bool):
    if language:
        try:
            return get_lexer_by_name(language)
        except (ClassNotFound, TypeError):
            return TextLexer()
    if guess_lang:
        try:
            return guess_lexer(code)
        except (ClassNotFound, TypeError):
            return TextLexer()
    return TextLexer()


def _wrap_line_numbers(highlighted_html: str) -> str:
    lines = highlighted_html.split("\n")
    wrapped = [f'<span class="code-line">{line if line else "&#8203;"}</span>' for line in lines]
    return "".join(wrapped)


def create_markdown_parser(
    *,
    guess_lang: bool = False,
    line_numbers: bool = False,
    short_code_max_lines: int = SHORT_CODE_MAX_LINES,
) -> MarkdownIt:
    """Build the configured MarkdownIt parser with GFM, admonitions, footnotes, and syntax highlighting."""
    md = MarkdownIt("commonmark", {"html": True, "linkify": True, "typographer": True})
    md.enable(["table", "strikethrough"])
    md.use(tasklists_plugin, enabled=True, label=True)
    md.use(footnote_plugin, move_to_end=True)
    md.use(deflist_plugin)
    md.use(admon_plugin)
    md.use(sub_plugin)
    md.use(superscript_plugin)

    md.core.ruler.after("block", "github_callouts", _transform_github_callouts)
    md.core.ruler.after("inline", "heading_anchors", _collect_headings_and_anchors)
    md.core.ruler.after("heading_anchors", "rewrite_images", _rewrite_relative_images)

    formatter = HtmlFormatter(nowrap=True)

    def render_callout_open(tokens, idx, options, env):
        meta = tokens[idx].meta
        kind = html.escape(meta["kind"])
        title = html.escape(meta["title"])
        return f'<div class="admonition {kind}">\n<p class="admonition-title">{title}</p>\n'

    def render_callout_close(tokens, idx, options, env):
        return "</div>\n"

    def render_fence(tokens, idx, options, env):
        token = tokens[idx]
        info = token.info.strip().split(None, 1)
        language = info[0] if info else None
        lexer = _resolve_lexer(token.content, language, guess_lang)
        code = highlight(token.content, lexer, formatter).rstrip("\n")
        line_count = len(token.content.splitlines())
        classes = ["code-frame"]
        if line_count <= short_code_max_lines:
            classes.append("code-frame-short")
        if line_numbers:
            classes.append("has-line-numbers")
            code = _wrap_line_numbers(code)
        label = html.escape(language or "text")
        return (
            f'<div class="{" ".join(classes)}">'
            f'<div class="code-label">{label}</div>'
            f'<pre class="highlight"><code>{code}</code></pre>'
            f"</div>\n"
        )

    md.renderer.rules["callout_open"] = render_callout_open
    md.renderer.rules["callout_close"] = render_callout_close
    md.renderer.rules["fence"] = render_fence
    return md


def _compute_stats(tokens: list[Token]) -> DocumentStats:
    words = 0
    headings = 0
    code_blocks = 0
    tables = 0
    for tok in tokens:
        if tok.type == "heading_open":
            headings += 1
        elif tok.type in ("fence", "code_block"):
            code_blocks += 1
            words += len(tok.content.split())
        elif tok.type == "table_open":
            tables += 1
        elif tok.type == "inline":
            words += len(_inline_plain_text(tok).split())
    reading_minutes = max(1, math.ceil(words / 200)) if words else 0
    return DocumentStats(
        words=words,
        reading_minutes=reading_minutes,
        headings=headings,
        code_blocks=code_blocks,
        tables=tables,
    )


def extract_title(source: str, fallback: str) -> str:
    """Extract the first H1 heading text from Markdown, falling back to the given title."""
    md = MarkdownIt("commonmark")
    tokens = md.parse(source)
    for idx, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h1":
            if idx + 1 < len(tokens) and tokens[idx + 1].type == "inline":
                text = _inline_plain_text(tokens[idx + 1])
                if text:
                    return text
            break
    return fallback


def render_markdown(
    source: str,
    *,
    guess_lang: bool = False,
    line_numbers: bool = False,
    used_slugs: set[str] | None = None,
    rewrite_image_base: Path | None = None,
    doc_id: str | None = None,
) -> tuple[str, list[TocEntry], DocumentStats]:
    """Render Markdown source and return (html, toc_entries, document_stats)."""
    md = create_markdown_parser(guess_lang=guess_lang, line_numbers=line_numbers)
    env: dict = {
        "used_slugs": used_slugs if used_slugs is not None else set(),
        "toc_entries": [],
    }
    if rewrite_image_base is not None:
        env["rewrite_image_base"] = rewrite_image_base
    if doc_id is not None:
        env["docId"] = doc_id
    tokens = md.parse(source, env)
    rendered_html = md.renderer.render(tokens, md.options, env)
    stats = _compute_stats(tokens)
    return rendered_html, env["toc_entries"], stats


def render_toc(
    entries: list[TocEntry],
    *,
    max_depth: int = 3,
    page_break_after: bool = False,
) -> str:
    """Render a styled Table of Contents HTML block from collected heading entries."""
    filtered = [entry for entry in entries if 1 <= entry.level <= max_depth]
    if not filtered:
        return ""
    items = "".join(
        f'<li class="toc-item toc-level-{entry.level}">'
        f'<a href="#{html.escape(entry.slug)}"><span>{html.escape(entry.title)}</span></a>'
        f"</li>"
        for entry in filtered
    )
    break_cls = " toc-page-break" if page_break_after else ""
    return (
        f'<nav class="toc{break_cls}" aria-label="Table of Contents">'
        f'<div class="toc-title">Table of Contents</div>'
        f'<ol class="toc-list">{items}</ol>'
        f"</nav>\n"
    )


def apply_title_override(
    body_html: str,
    override_title: str | None,
    toc_entries: list[TocEntry] | None = None,
) -> tuple[str, list[TocEntry]]:
    """Replace an opening H1 heading text (or prepend an H1 banner) when an override title is set."""
    entries = list(toc_entries or [])
    cleaned = (override_title or "").strip()
    if not cleaned:
        return body_html, entries

    escaped = html.escape(cleaned)
    match = _OPENING_H1_RE.match(body_html)
    if match:
        open_match = re.match(r"\A(\s*<h1\b[^>]*>).*?</h1>(\s*)", match.group(1), re.DOTALL)
        if open_match:
            replaced = f"{open_match.group(1)}{escaped}</h1>{open_match.group(2)}"
            new_html = replaced + body_html[match.end() :]
            if entries and entries[0].level == 1:
                entries[0] = TocEntry(level=1, slug=entries[0].slug, title=cleaned)
            return new_html, entries

    slug = _slugify(cleaned, {e.slug for e in entries})
    new_html = f'<h1 id="{html.escape(slug)}">{escaped}</h1>\n' + body_html
    entries.insert(0, TocEntry(level=1, slug=slug, title=cleaned))
    return new_html, entries


def inject_after_opening_h1(body_html: str, snippet: str) -> str:
    """Insert snippet right after an opening H1 banner if present, else prepend at top."""
    if not snippet:
        return body_html
    match = _OPENING_H1_RE.match(body_html)
    if match:
        end = match.end()
        return body_html[:end] + snippet + body_html[end:]
    return snippet + body_html
