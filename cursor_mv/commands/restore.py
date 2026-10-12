"""Put the latest unfinished move back on the original path."""

from __future__ import annotations

import argparse
from pathlib import Path

from cursor_mv.backup import has_cursor_backup, pick_backup, update_manifest
from cursor_mv.display import log
from cursor_mv.ops import restore_cursor_artifacts, restore_project_folder
from cursor_mv.paths import cursor_is_running, discover_paths


def run_restore(options: argparse.Namespace) -> int:
    paths = discover_paths()
    if cursor_is_running():
        raise RuntimeError("Cursor is still running. Quit Cursor completely, then run this command again.")
    backup_dir, manifest = pick_backup(paths, options.backup_path, "restore")
    stage = manifest.get("stage")
    from_path = str(manifest.get("from_path") or "")
    to_path = str(manifest.get("to_path") or "")
    repair = manifest.get("mode") == "repair"
    origin = Path(from_path)
    dest = Path(to_path)

    if stage == "restored" and origin.is_dir() and not dest.exists():
        log("restore", f"Already restored to {from_path}")
        return 0
    if stage == "cursor_update" and not has_cursor_backup(backup_dir, manifest):
        raise RuntimeError(
            "This run used --skip-backup and chats were already being rewritten. "
            "There is no database copy that can put the chats back."
        )
    if stage == "done" and not options.backup_path:
        raise RuntimeError("The latest move already finished")

    log("restore", f"Restoring {from_path} from {backup_dir}")
    if not repair:
        restore_project_folder(from_path, to_path, manifest)
    if has_cursor_backup(backup_dir, manifest):
        restore_cursor_artifacts(paths, backup_dir, manifest)
    update_manifest(backup_dir, stage="restored")
    log("done", f"Folder and Cursor chats are back at {from_path}")
    log("done", f"Backup kept at {backup_dir}")
    return 0
