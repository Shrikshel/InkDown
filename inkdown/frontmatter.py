"""Lightweight YAML-subset frontmatter parser and metadata banner builder."""
from __future__ import annotations

import html
import re
from typing import Any

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.DOTALL)

FRONTMATTER_OPTION_KEYS = {
    "title",
    "subtitle",
    "author",
    "date",
    "theme",
    "layout",
    "paper",
    "margins",
    "toc",
    "toc_depth",
    "duplex",
    "punch_mark",
    "landscape",
    "columns",
    "light_code",
    "line_numbers",
    "no_notes",
    "notes_style",
    "no_stamp",
    "no_tint",
    "header",
    "no_chapter_header",
    "header_right",
    "chapter_label",
    "section_label",
    "no_h1_page_break",
    "no_page_numbers",
    "guess_lang",
}


def _strip_inline_comment(raw: str) -> str:
    in_quote: str | None = None
    for idx, ch in enumerate(raw):
        if ch in ("'", '"') and (idx == 0 or raw[idx - 1] != "\\"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].rstrip()
    return raw.strip()


def _parse_scalar(raw: str) -> Any:
    value = _strip_inline_comment(raw)
    if not value:
        return ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        return inner
    lowered = value.lower()
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if value.startswith("[") and value.endswith("]"):
        items = [item.strip() for item in value[1:-1].split(",") if item.strip()]
        return [_parse_scalar(item) for item in items]
    return value


def parse_frontmatter(source: str) -> tuple[dict[str, Any], str]:
    """Parse leading YAML-subset frontmatter if present and return (metadata, body)."""
    match = _FRONTMATTER_RE.match(source)
    if not match:
        return {}, source

    raw_block = match.group(1)
    body = source[match.end() :]
    metadata: dict[str, Any] = {}
    current_list_key: str | None = None

    for raw_line in raw_block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            item = _parse_scalar(stripped[2:])
            existing = metadata.get(current_list_key)
            if isinstance(existing, list):
                existing.append(item)
            else:
                metadata[current_list_key] = [item]
            continue

        current_list_key = None
        if ":" not in raw_line:
            continue
        key_part, val_part = raw_line.split(":", 1)
        key = key_part.strip().lower().replace("-", "_")
        if not key:
            continue
        val_stripped = val_part.strip()
        if not val_stripped:
            metadata[key] = []
            current_list_key = key
        else:
            metadata[key] = _parse_scalar(val_stripped)

    return metadata, body


def render_meta_banner(metadata: dict[str, Any]) -> str:
    """Render optional subtitle, author, and date metadata from frontmatter."""
    if not metadata:
        return ""
    parts: list[str] = []
    subtitle = str(metadata.get("subtitle") or "").strip()
    if subtitle:
        parts.append(f'<p class="doc-subtitle">{html.escape(subtitle)}</p>')

    byline_items: list[str] = []
    author = metadata.get("author")
    if isinstance(author, list):
        author_text = ", ".join(str(a).strip() for a in author if str(a).strip())
    else:
        author_text = str(author or "").strip()
    if author_text:
        byline_items.append(f'<span class="doc-author">{html.escape(author_text)}</span>')

    date_val = str(metadata.get("date") or "").strip()
    if date_val:
        byline_items.append(f'<span class="doc-date">{html.escape(date_val)}</span>')

    if byline_items:
        parts.append(f'<div class="doc-byline">{" · ".join(byline_items)}</div>')

    if not parts:
        return ""
    return f'<header class="doc-meta">{"".join(parts)}</header>\n'
