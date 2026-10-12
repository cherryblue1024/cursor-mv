"""Backup directories, manifests, and listing."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cursor_mv.display import ProgressBar
from cursor_mv.files import copy_path, copy_tree_progress, write_text_atomic
from cursor_mv.paths import CursorPaths, resolve_abs

BACKUP_PREFIX = "cursor-mv-backup-"
INCOMPLETE_STAGES = {"backup", "copying", "deleting_source", "cursor_update"}


def backup_if_exists(
    src: Path,
    backup_dir: Path,
    name: str,
    progress: ProgressBar | None = None,
    counter: list[int] | None = None,
) -> bool:
    if not src.exists():
        return False
    dest = backup_dir / name
    if progress is not None:
        copy_tree_progress(src, dest, progress, counter)
    else:
        copy_path(src, dest)
    return True


def create_backup_dir(paths: CursorPaths) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup_dir = paths.backup_root / f"{BACKUP_PREFIX}{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    return backup_dir


def write_manifest(backup_dir: Path, payload: dict[str, Any]) -> None:
    write_text_atomic(
        backup_dir / "manifest.json",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )


def read_manifest(backup_dir: Path) -> dict[str, Any] | None:
    path = backup_dir / "manifest.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def update_manifest(backup_dir: Path, **fields: Any) -> dict[str, Any]:
    payload = read_manifest(backup_dir) or {}
    payload.update(fields)
    write_manifest(backup_dir, payload)
    return payload


def sqlite_sidecars(db_path: Path) -> list[Path]:
    return [db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-shm")]


def restore_file(backup_dir: Path, name: str, dest: Path) -> None:
    src = backup_dir / name
    if not src.exists():
        return
    if dest.exists():
        if dest.is_dir():
            shutil.rmtree(dest)
        else:
            dest.unlink()
    copy_path(src, dest)
    if dest.name.endswith(".vscdb"):
        for sidecar in sqlite_sidecars(dest):
            if sidecar.exists():
                sidecar.unlink()


def list_backup_dirs(paths: CursorPaths) -> list[Path]:
    if not paths.backup_root.is_dir():
        return []
    dirs = [child for child in paths.backup_root.iterdir() if child.is_dir() and child.name.startswith(BACKUP_PREFIX)]
    return sorted(dirs, key=lambda item: item.name, reverse=True)


def unfinished_backups(paths: CursorPaths) -> list[tuple[Path, dict[str, Any]]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    for backup_dir in list_backup_dirs(paths):
        manifest = read_manifest(backup_dir)
        if manifest and manifest.get("stage") in INCOMPLETE_STAGES:
            found.append((backup_dir, manifest))
    return found


def refuse_if_unfinished(paths: CursorPaths) -> None:
    if unfinished_backups(paths):
        raise RuntimeError(
            "An unfinished move is still recorded. "
            "Run cursor-mv --continue to finish, "
            "or cursor-mv --restore to put the folder and Cursor chats back."
        )


def pick_backup(paths: CursorPaths, specified: str | None, action: str) -> tuple[Path, dict[str, Any]]:
    if specified:
        backup_dir = Path(resolve_abs(specified))
        if not backup_dir.is_dir():
            raise RuntimeError(f"Backup directory does not exist: {backup_dir}")
        manifest = read_manifest(backup_dir)
        if manifest is None:
            raise RuntimeError(f"No manifest.json in {backup_dir}")
        return backup_dir, manifest
    unfinished = unfinished_backups(paths)
    if len(unfinished) > 1:
        listed = ", ".join(str(item[0]) for item in unfinished)
        raise RuntimeError(f"More than one unfinished move is recorded. Re-run with --backup pointing at one of: {listed}")
    if len(unfinished) == 1:
        return unfinished[0]
    latest = list_backup_dirs(paths)
    if not latest:
        raise RuntimeError("No backup records found")
    manifest = read_manifest(latest[0]) or {}
    stage = manifest.get("stage")
    if stage == "done":
        raise RuntimeError("The latest move already finished")
    if stage == "restored":
        if action == "restore":
            return latest[0], manifest
        raise RuntimeError("The latest move was already restored")
    raise RuntimeError("No unfinished move is recorded")


def has_cursor_backup(backup_dir: Path, manifest: dict[str, Any]) -> bool:
    if manifest.get("skip_backup"):
        return False
    return (backup_dir / "globalStorage-state.vscdb").exists() or bool(manifest.get("artifacts"))
