"""Finish the latest unfinished move."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from cursor_mv.backup import has_cursor_backup, pick_backup, update_manifest
from cursor_mv.display import ProgressBar, log, planned_steps, print_stopped_help
from cursor_mv.ops import apply_cursor_updates, finish_project_move, restore_cursor_artifacts
from cursor_mv.paths import cursor_is_running, discover_paths


def run_continue(options: argparse.Namespace) -> int:
    paths = discover_paths()
    if cursor_is_running():
        raise RuntimeError("Cursor is still running. Quit Cursor completely, then run this command again.")
    backup_dir, manifest = pick_backup(paths, options.backup_path, "continue")
    stage = manifest.get("stage")
    if stage == "done":
        log("continue", f"The move already finished. Backup kept at {backup_dir}")
        return 0
    if stage == "restored":
        raise RuntimeError("The latest move was already restored")
    if stage == "deleting_source" and (manifest.get("verification") or {}).get("complete"):
        from_path = str(manifest["from_path"])
        to_path = str(manifest["to_path"])
        if manifest.get("mode") != "repair" and Path(from_path).exists():
            shutil.rmtree(from_path)
        update_manifest(backup_dir, stage="done")
        log("done", f"Open {to_path} in Cursor; chats should still be there")
        log("done", f"Backup kept at {backup_dir}")
        return 0
    if stage == "cursor_update" and not has_cursor_backup(backup_dir, manifest):
        raise RuntimeError(
            "This run used --skip-backup and chats were already being rewritten. "
            "There is no copy that can put the database back to a clean state."
        )

    from_path = str(manifest["from_path"])
    to_path = str(manifest["to_path"])
    repair = manifest.get("mode") == "repair"
    skip_backup = bool(manifest.get("skip_backup"))
    before_count = int(manifest.get("conversations") or 0)
    progress = ProgressBar(planned_steps(repair, skip_backup, stage=str(stage)))
    try:
        if stage == "cursor_update" and has_cursor_backup(backup_dir, manifest):
            log("continue", "Restoring Cursor data from backup before rewriting")
            restore_cursor_artifacts(paths, backup_dir, manifest)
        if not repair and stage in {"backup", "copying", "project_copied", "deleting_source"}:
            finish_project_move(from_path, to_path, backup_dir, progress)
        apply_cursor_updates(paths, from_path, to_path, repair, before_count, backup_dir, progress)
    except KeyboardInterrupt:
        progress.close()
        log("error", "Interrupted")
        print_stopped_help()
        return 1
    except Exception:
        progress.close()
        print_stopped_help()
        raise
    progress.close()
    log("done", f"Open {to_path} in Cursor; chats should still be there")
    log("done", f"Backup kept at {backup_dir}")
    return 0
