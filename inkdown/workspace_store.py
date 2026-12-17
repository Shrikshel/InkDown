"""Workspace scanning, bind-mount temp imports, and SHA-256 checksum helpers."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

IGNORED_DIR_NAMES = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"}
MAX_DIR_FILES = 100


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return hex SHA-256 digest for a file on disk."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_rel_path(raw_rel: str, fallback_name: str) -> Path:
    """Sanitize a browser-provided relative path to prevent directory traversal."""
    raw = (raw_rel or fallback_name or "document.md").replace("\\", "/").strip("/")
    parts = [p for p in raw.split("/") if p and p not in {".", ".."}]
    if not parts:
        parts = ["document.md"]
    if not parts[-1].lower().endswith((".md", ".markdown")):
        parts[-1] = parts[-1] + ".md"
    return Path(*parts)


def collect_directory_markdowns(
    directory: Path,
    *,
    recursive: bool = False,
    limit: int = MAX_DIR_FILES,
) -> list[tuple[Path, Path]]:
    """Collect Markdown files inside directory while skipping hidden/env folders."""
    resolved_root = directory.expanduser().resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {resolved_root}")

    collected: list[tuple[Path, Path]] = []
    if not recursive:
        for entry in sorted(resolved_root.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() in {".md", ".markdown"} and not entry.name.startswith("."):
                collected.append((entry, Path(entry.name)))
                if len(collected) >= limit:
                    break
        return collected

    for root, dirs, files in os.walk(resolved_root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in IGNORED_DIR_NAMES
        )
        root_path = Path(root)
        for fname in sorted(files, key=str.lower):
            if fname.lower().endswith((".md", ".markdown")) and not fname.startswith("."):
                full = root_path / fname
                collected.append((full, full.relative_to(resolved_root)))
                if len(collected) >= limit:
                    return collected
    return collected


def doc_record(
    path: Path,
    rel_path: Path,
    *,
    checksum: str | None = None,
    import_status: str | None = None,
) -> dict[str, Any]:
    """Build a Web UI document dictionary for a file on disk."""
    text = path.read_text(encoding="utf-8-sig")
    digest = checksum or sha256_file(path)
    record: dict[str, Any] = {
        "name": path.name,
        "rel_path": str(rel_path),
        "content": text,
        "original_content": text,
        "base_url": str(path.parent),
        "source_path": str(path),
        "checksum": digest,
        "short_checksum": digest[:10],
        "included": True,
    }
    if import_status is not None:
        record["import_status"] = import_status
    return record


def import_opened_documents_with_stats(
    files: list[dict[str, Any]],
    temp_root: Path,
    *,
    batch_name: str = "",
) -> tuple[list[dict[str, Any]], Path, dict[str, int]]:
    """Persist browser-opened files or folders into temp_root using SHA-256 deduplication."""
    if not files:
        raise ValueError("files must be a non-empty list")

    clean_batch = re.sub(r"[^A-Za-z0-9._-]+", "-", batch_name.strip()).strip("-")
    if not clean_batch:
        clean_batch = f"opened-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    batch_dir = (temp_root / clean_batch).resolve()
    if not batch_dir.is_relative_to(temp_root.resolve()):
        raise ValueError("Invalid batch directory name")
    batch_dir.mkdir(parents=True, exist_ok=True)

    imported: list[dict[str, Any]] = []
    counts = {"added": 0, "updated": 0, "unchanged": 0}
    for item in files:
        if not isinstance(item, dict):
            raise ValueError("Each file entry must be an object")
        name = str(item.get("name") or "document.md")
        rel_input = str(item.get("rel_path") or name)
        content = str(item.get("content") or "")
        encoded = content.encode("utf-8")
        incoming_hash = sha256_bytes(encoded)

        safe_rel = safe_rel_path(rel_input, name)
        if batch_name.strip() and len(safe_rel.parts) > 1 and safe_rel.parts[0] in {clean_batch, batch_name.strip()}:
            safe_rel = Path(*safe_rel.parts[1:])
        dest = (batch_dir / safe_rel).resolve()
        if not dest.is_relative_to(batch_dir):
            raise ValueError(f"Unsafe file path: {rel_input!r}")
        dest.parent.mkdir(parents=True, exist_ok=True)

        if dest.is_file() and sha256_file(dest) == incoming_hash:
            status = "unchanged"
            counts["unchanged"] += 1
        elif dest.is_file():
            dest.write_bytes(encoded)
            status = "updated"
            counts["updated"] += 1
        else:
            dest.write_bytes(encoded)
            status = "added"
            counts["added"] += 1

        imported.append(doc_record(dest, safe_rel, checksum=incoming_hash, import_status=status))
    return imported, batch_dir, counts


def import_opened_documents(
    files: list[dict[str, Any]],
    temp_root: Path,
    *,
    batch_name: str = "",
) -> tuple[list[dict[str, Any]], Path]:
    """Persist browser-opened files or folders into temp_root and return (docs, batch_dir)."""
    docs, batch_dir, _ = import_opened_documents_with_stats(files, temp_root, batch_name=batch_name)
    return docs, batch_dir


def _folder_entry(
    folder_path: Path,
    *,
    label: str,
    kind: str,
    deletable: bool,
) -> dict[str, Any] | None:
    try:
        matches = collect_directory_markdowns(folder_path, recursive=True)
    except FileNotFoundError:
        return None
    if not matches and kind == "upload":
        return None

    files_data: list[dict[str, Any]] = []
    latest_mtime = folder_path.stat().st_mtime if folder_path.exists() else 0.0
    for full, rel in matches:
        stat = full.stat()
        latest_mtime = max(latest_mtime, stat.st_mtime)
        digest = sha256_file(full)
        files_data.append(
            {
                "name": full.name,
                "rel_path": str(rel),
                "source_path": str(full),
                "size_bytes": stat.st_size,
                "checksum": digest,
                "short_checksum": digest[:10],
                "mtime": stat.st_mtime,
                "updated_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            }
        )

    return {
        "id": f"{kind}:{folder_path.resolve()}",
        "label": label,
        "kind": kind,
        "path": str(folder_path.resolve()),
        "file_count": len(files_data),
        "mtime": latest_mtime,
        "updated_at": datetime.fromtimestamp(latest_mtime).strftime("%Y-%m-%d %H:%M") if latest_mtime else "",
        "deletable": deletable,
        "files": files_data,
    }


def find_latest_temp_folder(temp_root: Path | None) -> Path | None:
    """Return the most recently updated uploaded subfolder containing Markdown files."""
    if temp_root is None or not temp_root.is_dir():
        return None
    best_path: Path | None = None
    best_mtime = -1.0
    for entry in temp_root.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        info = _folder_entry(entry, label=entry.name, kind="upload", deletable=True)
        if info and info["file_count"] > 0 and info["mtime"] > best_mtime:
            best_mtime = float(info["mtime"])
            best_path = entry.resolve()
    return best_path


def list_library_folders(workspace_dir: Path, temp_root: Path | None) -> dict[str, Any]:
    """List uploaded temp folders (and active workspace folder) along with SHA-256 checksums."""
    upload_entries: list[dict[str, Any]] = []
    if temp_root is not None and temp_root.is_dir():
        for entry in temp_root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            item = _folder_entry(entry, label=entry.name, kind="upload", deletable=True)
            if item:
                upload_entries.append(item)
        upload_entries.sort(key=lambda item: float(item["mtime"]), reverse=True)

    folders: list[dict[str, Any]] = list(upload_entries)
    ws_entry = _folder_entry(
        workspace_dir,
        label=f"Active Workspace ({workspace_dir.name or workspace_dir})",
        kind="workspace",
        deletable=False,
    )
    if ws_entry and ws_entry["file_count"] > 0:
        folders.append(ws_entry)

    hash_counts: dict[str, int] = {}
    total_files = 0
    uploaded_files = sum(int(folder["file_count"]) for folder in upload_entries)
    for folder in folders:
        for f in folder["files"]:
            total_files += 1
            h = f["checksum"]
            hash_counts[h] = hash_counts.get(h, 0) + 1

    for folder in folders:
        for f in folder["files"]:
            f["duplicate"] = hash_counts.get(f["checksum"], 0) > 1

    return {
        "folders": folders,
        "total_files": total_files,
        "uploaded_files": uploaded_files,
    }


def delete_library_target(raw_path: Any, temp_root: Path) -> dict[str, Any]:
    """Delete an uploaded folder or file strictly inside temp_root."""
    if not raw_path:
        raise ValueError("path is required")
    resolved_root = temp_root.resolve()
    target = Path(str(raw_path)).expanduser().resolve()
    if target == resolved_root or not target.is_relative_to(resolved_root):
        raise PermissionError(f"Deletion is restricted to uploaded temp files: {target}")
    if not target.exists():
        raise FileNotFoundError(f"Uploaded path not found: {target}")
    if target.is_dir():
        shutil.rmtree(target)
        return {"deleted": str(target), "kind": "dir"}
    target.unlink()
    return {"deleted": str(target), "kind": "file"}
