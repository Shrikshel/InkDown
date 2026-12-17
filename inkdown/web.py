"""Local real-time Web UI server for InkDown."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from . import __version__
from .git_utils import build_unified_diff, git_commit_file, git_diff_head, inspect_git_repo
from .cli import (
    HEADER_RIGHT_CHOICES,
    LAYOUT_METRICS,
    RenderCancelledError,
    _collect_input_paths,
    build_parser,
    parse_margins,
    render_merged_sources_to_bytes,
    render_source_to_bytes,
)
from .themes import PALETTES, list_palettes
from .workspace_store import (
    collect_directory_markdowns,
    delete_library_target,
    doc_record as _doc_record,
    find_latest_temp_folder,
    import_opened_documents,
    import_opened_documents_with_stats,
    list_library_folders,
    safe_rel_path as _safe_rel_path,
)

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_HTML_PATH = WEB_DIR / "index.html"
_ALLOWED_NOTES_STYLES = {"ruled", "dots", "grid", "blank"}

SAMPLE_MARKDOWN = """---
subtitle: Real-time Print Studio
author: InkDown
date: 2026-12-14
---
# InkDown Studio

Edit your **in-app working copy** on the left, adjust print controls in the tabbed inspector, and inspect the **exact rendered PDF** on the right. Original files on disk are never altered unless you explicitly confirm saving.

> [!TIP] Safe Copy-on-Load Editing
> Loading any folder keeps working copies in memory. You can review diffs, revert changes, download PDFs, or explicitly confirm saving back to disk.

## Quick Feature Tour

- **16 Coordinated Themes** with optional `--no-tint` and `--light-code` modes
- **Book & Binder Tools**: `--toc`, `--duplex`, `--punch-mark`, and `--notes-style` (`ruled`, `dots`, `grid`, `blank`)
- **Rich Markdown**: callouts, footnotes[^1], definition lists, task lists, and syntax-highlighted code

```python
def greet(target: str) -> str:
    \"\"\"Return a print-ready greeting.\"\"\"
    return f"Hello, {target}!"

print(greet("A5 Booklet"))
```

| Mode | Margins (Compact) | Ideal Use |
| :--- | :--- | :--- |
| A4 Portrait | 12 / 19 / 14 / 19 mm | Full-page study notes |
| A5 2-up | 100% physical `9.4pt` | Compact binder packets |
| Landscape 2-Col | `column-count: 2` | Dense cheat sheets |

[^1]: Footnotes automatically move to the end of the document with clickable back-links.
"""

_ALLOWED_NOTES_STYLES = {"ruled", "dots", "grid", "blank"}


def is_loopback_host(host: str) -> bool:
    """Return True when the HTTP server is bound strictly to localhost/loopback."""
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def disk_access_enabled(host: str, allow_disk: bool = False) -> bool:
    """Allow disk/git workspace APIs on loopback or when explicitly enabled (e.g. Docker bind mount)."""
    env_flag = os.environ.get("INKDOWN_ALLOW_DISK", "").strip().lower() in {"1", "true", "yes"}
    return is_loopback_host(host) or allow_disk or env_flag


def get_default_workspace() -> Path:
    """Return configured INKDOWN_WORKSPACE directory if valid, else current working directory."""
    raw = os.environ.get("INKDOWN_WORKSPACE", "").strip()
    if raw:
        candidate = Path(raw).expanduser().resolve()
        if candidate.is_dir():
            return candidate
    return Path.cwd().resolve()


def get_temp_bind_dir() -> Path | None:
    """Return configured INKDOWN_TEMP_DIR, or a persistent local uploads folder unless explicitly disabled."""
    if "INKDOWN_TEMP_DIR" in os.environ:
        raw = os.environ["INKDOWN_TEMP_DIR"].strip()
        if not raw:
            return None
        target = Path(raw).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    candidates = [
        (Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")) / "inkdown" / "uploads",
        Path(tempfile.gettempdir()) / "inkdown-uploads",
    ]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.mkdir(parents=True, exist_ok=True)
            return resolved
        except OSError:
            continue
    return None


def serialize_themes() -> list[dict[str, str]]:
    """Return theme metadata and swatches for the Web UI."""
    return [
        {
            "id": key,
            "name": PALETTES[key].name,
            "paper": PALETTES[key].paper,
            "ink": PALETTES[key].ink,
            "muted": PALETTES[key].muted,
            "accent": PALETTES[key].accent,
            "accent_soft": PALETTES[key].accent_soft,
            "code_bg": PALETTES[key].code_bg,
            "code_fg": PALETTES[key].code_fg,
            "code_accent": PALETTES[key].code_accent,
        }
        for key in list_palettes()
    ]


def sample_document_record() -> dict[str, Any]:
    """Return the built-in non-disk sample document record."""
    return {
        "name": "welcome.md",
        "rel_path": "welcome.md",
        "content": SAMPLE_MARKDOWN,
        "original_content": SAMPLE_MARKDOWN,
        "base_url": str(Path.cwd()),
        "source_path": None,
        "included": True,
    }


def load_initial_documents(
    args: argparse.Namespace,
    *,
    temp_root: Path | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Load CLI inputs, workspace files, latest uploaded temp folder, or built-in sample."""
    inputs = getattr(args, "inputs", None) or []
    recursive = bool(getattr(args, "recursive", False))

    if inputs and inputs != ["-"]:
        if len(inputs) == 1:
            single = Path(inputs[0]).expanduser().resolve()
            if single.is_dir():
                matches = collect_directory_markdowns(single, recursive=recursive)
                if not matches:
                    raise FileNotFoundError(f"No Markdown files found in directory: {single}")
                return [_doc_record(full, rel) for full, rel in matches], str(single)

        collected = _collect_input_paths(inputs, recursive)
        base_dir = str(collected[0][0].parent) if collected else str(Path.cwd())
        return [_doc_record(full, rel) for full, rel in collected], base_dir

    workspace = get_default_workspace()
    cwd_matches = collect_directory_markdowns(workspace, recursive=False)
    if not cwd_matches:
        cwd_matches = collect_directory_markdowns(workspace, recursive=True)
    if cwd_matches:
        return [_doc_record(full, rel) for full, rel in cwd_matches], str(workspace)

    latest_temp = find_latest_temp_folder(temp_root)
    if latest_temp is not None:
        temp_matches = collect_directory_markdowns(latest_temp, recursive=True)
        if temp_matches:
            return [_doc_record(full, rel) for full, rel in temp_matches], str(latest_temp)

    return [sample_document_record()], str(workspace)


def serialize_default_options(args: argparse.Namespace) -> dict[str, Any]:
    """Serialize active CLI/config options into a JSON-friendly dictionary."""
    custom_css = ""
    theme_file = getattr(args, "theme_file", None)
    if theme_file is not None:
        theme_path = Path(theme_file).expanduser().resolve()
        if theme_path.is_file():
            custom_css = theme_path.read_text(encoding="utf-8")
    raw_margins = getattr(args, "margins", None)
    margins_str = ",".join(str(x) for x in raw_margins) if isinstance(raw_margins, (list, tuple)) else (str(raw_margins or ""))
    return {
        "theme": getattr(args, "theme", None) or "",
        "theme_css": custom_css,
        "layout": getattr(args, "layout", "compact"),
        "paper": getattr(args, "paper", "A4"),
        "margins": margins_str,
        "landscape": bool(getattr(args, "landscape", False)),
        "columns": int(getattr(args, "columns", 1)),
        "duplex": bool(getattr(args, "duplex", False)),
        "punch_mark": bool(getattr(args, "punch_mark", False)),
        "toc": bool(getattr(args, "toc", False)),
        "toc_depth": int(getattr(args, "toc_depth", 3)),
        "title": getattr(args, "title", None) or "",
        "font": getattr(args, "font", None) or "",
        "mono_font": getattr(args, "mono_font", None) or "",
        "no_h1_page_break": bool(getattr(args, "no_h1_page_break", False)),
        "no_page_numbers": bool(getattr(args, "no_page_numbers", False)),
        "no_chapter_header": bool(getattr(args, "no_chapter_header", False)),
        "header_right": getattr(args, "header_right", "none"),
        "no_tint": bool(getattr(args, "no_tint", True)),
        "light_code": bool(getattr(args, "light_code", True)),
        "line_numbers": bool(getattr(args, "line_numbers", False)),
        "chapter_label": bool(getattr(args, "chapter_label", False)),
        "section_label": bool(getattr(args, "section_label", False)),
        "no_notes": bool(getattr(args, "no_notes", False)),
        "notes_style": getattr(args, "notes_style", "ruled"),
        "no_stamp": bool(getattr(args, "no_stamp", False)),
        "guess_lang": bool(getattr(args, "guess_lang", False)),
    }


def _build_render_namespace(raw_options: dict[str, Any], *, html_mode: bool) -> tuple[argparse.Namespace, str | None]:
    ns = build_parser().parse_args([])
    ns.html = html_mode

    raw_theme = str(raw_options.get("theme") or "").strip().lower().replace(" ", "-")
    if raw_theme:
        if raw_theme not in PALETTES:
            raise ValueError(f"Unknown theme: {raw_theme!r}")
        ns.theme = raw_theme
    else:
        ns.theme = None

    layout = str(raw_options.get("layout") or "compact").strip().lower()
    if layout not in LAYOUT_METRICS:
        raise ValueError(f"Invalid layout: {layout!r}")
    ns.layout = layout

    paper = str(raw_options.get("paper") or "A4").strip()
    ns.paper = paper or "A4"

    raw_margins = raw_options.get("margins")
    if isinstance(raw_margins, (list, tuple)):
        parse_margins(raw_margins)
        ns.margins = ",".join(str(x) for x in raw_margins)
    elif str(raw_margins or "").strip():
        parse_margins(str(raw_margins))
        ns.margins = str(raw_margins).strip()
    else:
        ns.margins = None

    columns = int(raw_options.get("columns", 1))
    if not (1 <= columns <= 4):
        raise ValueError(f"columns must be 1-4, got {columns}")
    ns.columns = columns

    toc_depth = int(raw_options.get("toc_depth", 3))
    if not (1 <= toc_depth <= 6):
        raise ValueError(f"toc_depth must be 1-6, got {toc_depth}")
    ns.toc_depth = toc_depth

    notes_style = str(raw_options.get("notes_style") or "ruled").strip().lower()
    if notes_style not in _ALLOWED_NOTES_STYLES:
        raise ValueError(f"Invalid notes_style: {notes_style!r}")
    ns.notes_style = notes_style

    header_right = str(raw_options.get("header_right") or "none").strip().lower()
    if header_right not in HEADER_RIGHT_CHOICES:
        raise ValueError(f"Invalid header_right: {header_right!r}")
    ns.header_right = header_right

    ns.title = str(raw_options.get("title") or "").strip() or None
    ns.font = str(raw_options.get("font") or "").strip() or None
    ns.mono_font = str(raw_options.get("mono_font") or "").strip() or None

    bool_fields = (
        "landscape",
        "duplex",
        "punch_mark",
        "toc",
        "no_h1_page_break",
        "no_page_numbers",
        "no_chapter_header",
        "header",
        "no_tint",
        "light_code",
        "line_numbers",
        "chapter_label",
        "section_label",
        "no_notes",
        "no_stamp",
        "guess_lang",
    )
    for field in bool_fields:
        setattr(ns, field, bool(raw_options.get(field, getattr(ns, field))))

    theme_css = str(raw_options.get("theme_css") or "").strip() or None
    return ns, theme_css


def render_api_payload(
    payload: dict[str, Any],
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """Validate a Web UI render request and return (rendered_bytes, response_headers)."""
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object")

    raw_docs = payload.get("documents")
    if not isinstance(raw_docs, list) or not raw_docs:
        raise ValueError("documents must be a non-empty list")

    docs: list[tuple[str, str, str, bool]] = []
    for item in raw_docs:
        if not isinstance(item, dict):
            raise ValueError("Each document entry must be an object")
        name = str(item.get("name") or "document.md")
        content = str(item.get("content") or "")
        base_url = str(item.get("base_url") or str(Path.cwd()))
        included = bool(item.get("included", True))
        fallback_title = Path(name).stem.replace("_", " ").replace("-", " ") or "Document"
        docs.append((fallback_title, content, base_url, included))

    fmt = str(payload.get("format") or "pdf").strip().lower()
    if fmt not in {"pdf", "html"}:
        raise ValueError(f"Unsupported format: {fmt!r}")

    options = payload.get("options") or {}
    if not isinstance(options, dict):
        raise ValueError("options must be an object")

    explicit_raw = payload.get("explicit_options") or []
    explicit_set = {str(k) for k in explicit_raw}
    merge = bool(payload.get("merge", False))
    fast_draft = bool(payload.get("fast_draft", False))

    ns, custom_theme_css = _build_render_namespace(options, html_mode=(fmt == "html"))

    started = time.perf_counter()
    included_docs = [(t, c, b) for t, c, b, inc in docs if inc]
    if merge and len(included_docs) > 1:
        data, pages, theme_name, stats = render_merged_sources_to_bytes(
            included_docs,
            default_title=ns.title or "Merged Document",
            args=ns,
            custom_theme_css=custom_theme_css,
            explicit_cli=explicit_set,
            fast_draft=fast_draft,
            cancel_check=cancel_check,
        )
    else:
        active_idx = int(payload.get("active_index", 0))
        if not (0 <= active_idx < len(docs)):
            active_idx = 0
        fallback_title, source, base_url, _ = docs[active_idx]
        data, pages, theme_name, stats = render_source_to_bytes(
            source,
            base_url=base_url,
            fallback_title=fallback_title,
            args=ns,
            custom_theme_css=custom_theme_css,
            explicit_cli=explicit_set,
            fast_draft=fast_draft,
            cancel_check=cancel_check,
        )
    elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))

    headers = {
        "Content-Type": "text/html; charset=utf-8" if fmt == "html" else "application/pdf",
        "Cache-Control": "no-store",
        "X-Pages": "" if pages is None else str(pages),
        "X-Words": str(stats.words),
        "X-Reading-Minutes": str(stats.reading_minutes),
        "X-Headings": str(stats.headings),
        "X-Code-Blocks": str(stats.code_blocks),
        "X-Tables": str(stats.tables),
        "X-Theme": theme_name,
        "X-Render-Ms": str(elapsed_ms),
    }
    return data, headers


@dataclass
class _PdfJob:
    payload: dict[str, Any]
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    result: tuple[bytes, dict[str, str]] | None = None
    error: BaseException | None = None


class PdfRenderCoordinator:
    """Latest-wins single-worker PDF renderer preventing GIL thrashing and stale queues."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._pending: _PdfJob | None = None
        self._active: _PdfJob | None = None
        self._closed = False
        self._worker = threading.Thread(target=self._run, daemon=True, name="inkdown-pdf-worker")
        self._worker.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._closed and self._pending is None:
                    return
                job = self._pending
                self._pending = None
                self._active = job

            if job is None:
                continue
            try:
                if job.cancel_event.is_set():
                    raise RenderCancelledError("Render superseded by newer request")
                job.result = render_api_payload(job.payload, cancel_check=job.cancel_event.is_set)
            except BaseException as exc:
                job.error = exc
            finally:
                with self._cond:
                    self._active = None
                job.done_event.set()

    def render(self, payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
        fmt = str(payload.get("format") or "pdf").strip().lower()
        if fmt == "html":
            return render_api_payload(payload)

        job = _PdfJob(payload=payload)
        with self._cond:
            if self._closed:
                raise RenderCancelledError("Render server is shutting down")
            if self._pending is not None:
                self._pending.cancel_event.set()
                self._pending.error = RenderCancelledError("Render superseded by newer request")
                self._pending.done_event.set()
            if self._active is not None:
                self._active.cancel_event.set()
            self._pending = job
            self._cond.notify_all()

        job.done_event.wait()
        if job.error is not None:
            raise job.error
        assert job.result is not None
        return job.result

    def close(self) -> None:
        with self._cond:
            self._closed = True
            if self._pending is not None:
                self._pending.cancel_event.set()
                self._pending.error = RenderCancelledError("Render server is shutting down")
                self._pending.done_event.set()
                self._pending = None
            if self._active is not None:
                self._active.cancel_event.set()
            self._cond.notify_all()


def create_server(
    host: str,
    port: int,
    args: argparse.Namespace,
    explicit_cli: set[str],
) -> ThreadingHTTPServer:
    """Create the local HTTP server serving the Web UI, directory loader, and confirmed save/git APIs."""
    loopback = disk_access_enabled(host, bool(getattr(args, "allow_disk_access", False)))
    temp_root = get_temp_bind_dir() if loopback else None
    themes_cache = serialize_themes()
    defaults_cache = serialize_default_options(args)
    sample_cache = sample_document_record()
    pdf_coordinator = PdfRenderCoordinator()

    path_lock = threading.Lock()
    allowed_source_paths: set[Path] = set()
    _, initial_dir = load_initial_documents(args, temp_root=temp_root)

    def _register_docs(docs: list[dict[str, Any]]) -> None:
        with path_lock:
            for doc in docs:
                sp = doc.get("source_path")
                if sp:
                    allowed_source_paths.add(Path(sp).resolve())

    def _build_init_payload() -> dict[str, Any]:
        docs, current_dir = load_initial_documents(args, temp_root=temp_root)
        _register_docs(docs)
        library = (
            list_library_folders(get_default_workspace(), temp_root)
            if loopback
            else {"folders": [], "total_files": 0}
        )
        for folder in library["folders"]:
            _register_docs(folder["files"])
        return {
            "version": __version__,
            "themes": themes_cache,
            "documents": docs,
            "sample_document": sample_cache,
            "directory": current_dir,
            "temp_dir_active": temp_root is not None,
            "temp_dir": str(temp_root) if temp_root else "",
            "loopback": loopback,
            "library": library,
            "git": inspect_git_repo(Path(current_dir)) if loopback else {"available": False, "is_repo": False},
            "merge": bool(getattr(args, "merge", False)),
            "defaults": defaults_cache,
            "explicit_options": sorted(explicit_cli),
        }

    _build_init_payload()

    def resolve_allowed_source(raw_path: Any) -> Path:
        if not loopback:
            raise PermissionError("Disk write/git operations are restricted to loopback hosts")
        if not raw_path:
            raise ValueError("source_path is required")
        resolved = Path(str(raw_path)).expanduser().resolve()
        with path_lock:
            if resolved not in allowed_source_paths:
                raise PermissionError(f"Path is not part of a loaded workspace: {resolved}")
        if not resolved.is_file():
            raise FileNotFoundError(f"Original file no longer exists on disk: {resolved}")
        return resolved

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *log_args: Any) -> None:
            return

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for key, val in extra_headers.items():
                        self.send_header(key, val)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            body = json.dumps(data).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 20 * 1024 * 1024:
                raise ValueError("Invalid request payload size")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Request body must be a JSON object")
            return parsed

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                html_bytes = INDEX_HTML_PATH.read_bytes()
                self._send(HTTPStatus.OK, html_bytes, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            elif path == "/studio.css":
                css_bytes = (WEB_DIR / "studio.css").read_bytes()
                self._send(HTTPStatus.OK, css_bytes, "text/css; charset=utf-8", {"Cache-Control": "no-store"})
            elif path == "/app.js":
                js_bytes = (WEB_DIR / "app.js").read_bytes()
                self._send(HTTPStatus.OK, js_bytes, "application/javascript; charset=utf-8", {"Cache-Control": "no-store"})
            elif path == "/api/init":
                self._send_json(HTTPStatus.OK, _build_init_payload())
            elif path == "/api/workspace/library":
                if not loopback:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Library access is restricted to loopback hosts"})
                    return
                library = list_library_folders(get_default_workspace(), temp_root)
                for folder in library["folders"]:
                    _register_docs(folder["files"])
                self._send_json(HTTPStatus.OK, library)
            elif path == "/api/git/status":
                if not loopback:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Git status is only available on loopback hosts"})
                    return
                qs = parse_qs(parsed.query)
                dir_arg = (qs.get("dir") or [initial_dir])[0]
                target_dir = Path(dir_arg).expanduser().resolve()
                self._send_json(HTTPStatus.OK, inspect_git_repo(target_dir))
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                payload = self._read_json()

                if path == "/api/render":
                    data, headers = pdf_coordinator.render(payload)
                    content_type = headers.pop("Content-Type")
                    self._send(HTTPStatus.OK, data, content_type, headers)
                    return

                if path == "/api/open-dir":
                    if not loopback:
                        raise PermissionError("Directory browsing is restricted to loopback hosts")
                    raw_dir = str(payload.get("path") or "").strip()
                    target_dir = Path(raw_dir).expanduser().resolve() if raw_dir else get_default_workspace()
                    recursive = bool(payload.get("recursive", False))
                    matches = collect_directory_markdowns(target_dir, recursive=recursive)
                    if not matches:
                        raise FileNotFoundError(f"No Markdown files found in directory: {target_dir}")
                    docs = [_doc_record(full, rel) for full, rel in matches]
                    with path_lock:
                        for doc in docs:
                            allowed_source_paths.add(Path(doc["source_path"]).resolve())
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "directory": str(target_dir),
                            "documents": docs,
                            "git": inspect_git_repo(target_dir),
                        },
                    )
                    return

                if path == "/api/workspace/import":
                    if not loopback or temp_root is None:
                        raise PermissionError("Bind-mount temp import is not enabled on this server")
                    raw_files = payload.get("files")
                    if not isinstance(raw_files, list) or not raw_files:
                        raise ValueError("files must be a non-empty list")
                    batch_name = str(payload.get("batch_name") or "")
                    docs, batch_dir, counts = import_opened_documents_with_stats(
                        raw_files, temp_root, batch_name=batch_name
                    )
                    _register_docs(docs)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "directory": str(batch_dir),
                            "documents": docs,
                            "counts": counts,
                            "git": inspect_git_repo(batch_dir),
                        },
                    )
                    return

                if path == "/api/workspace/load-file":
                    src = resolve_allowed_source(payload.get("source_path"))
                    raw_rel = str(payload.get("rel_path") or src.name)
                    doc = _doc_record(src, Path(raw_rel))
                    self._send_json(HTTPStatus.OK, {"document": doc})
                    return

                if path == "/api/workspace/delete":
                    if not loopback or temp_root is None:
                        raise PermissionError("Temp library deletion is not enabled on this server")
                    result = delete_library_target(payload.get("path"), temp_root)
                    deleted_path = Path(result["deleted"]).resolve()
                    with path_lock:
                        allowed_source_paths.difference_update(
                            {
                                p
                                for p in allowed_source_paths
                                if p == deleted_path or p.is_relative_to(deleted_path)
                            }
                        )
                    library = list_library_folders(get_default_workspace(), temp_root)
                    self._send_json(HTTPStatus.OK, {"deleted": result, "library": library})
                    return

                if path == "/api/diff":
                    src = resolve_allowed_source(payload.get("source_path"))
                    working = str(payload.get("content") or "")
                    original_on_disk = src.read_text(encoding="utf-8-sig")
                    self._send_json(
                        HTTPStatus.OK,
                        {"diff": build_unified_diff(original_on_disk, working, src.name)},
                    )
                    return

                if path == "/api/save":
                    if payload.get("confirm") is not True:
                        raise ValueError("Explicit confirm=true is required to write to the original file")
                    src = resolve_allowed_source(payload.get("source_path"))
                    content = str(payload.get("content") or "")
                    src.write_text(content, encoding="utf-8")
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "saved": True,
                            "path": str(src),
                            "git": inspect_git_repo(src.parent),
                        },
                    )
                    return

                if path == "/api/git/diff":
                    src = resolve_allowed_source(payload.get("source_path"))
                    self._send_json(HTTPStatus.OK, {"diff": git_diff_head(src)})
                    return

                if path == "/api/git/commit":
                    if payload.get("confirm") is not True:
                        raise ValueError("Explicit confirm=true is required before committing")
                    src = resolve_allowed_source(payload.get("source_path"))
                    message = str(payload.get("message") or "")
                    result = git_commit_file(src, message)
                    self._send_json(HTTPStatus.OK, result)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except RenderCancelledError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc), "cancelled": True})
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Request failed: {exc}"})

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        daemon_threads = True

        def server_close(self) -> None:
            pdf_coordinator.close()
            super().server_close()

        def handle_error(self, request, client_address) -> None:
            import sys

            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                return
            super().handle_error(request, client_address)

    return QuietThreadingHTTPServer((host, port), Handler)


def serve_ui(args: argparse.Namespace, explicit_cli: set[str]) -> int:
    """Start the local Web UI server and wait until interrupted."""
    server = create_server(args.host, args.port, args, explicit_cli)
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}"
    if not args.quiet:
        print(f"InkDown UI running at {url} (Ctrl+C to stop)")
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if not args.quiet:
            print("\nShutting down UI server.")
    finally:
        server.server_close()
    return 0
