"""Move a project folder, or remap chats after a manual rename."""

from __future__ import annotations

import argparse

from cursor_mv.backup import refuse_if_unfinished
from cursor_mv.display import ProgressBar, confirm_write, log, planned_steps, print_stopped_help, print_summary
from cursor_mv.ops import apply_cursor_updates, create_move_backup, finish_project_move
from cursor_mv.paths import (
    count_composers,
    cursor_is_running,
    discover_paths,
    encode_project_dir,
    plan_workspace_ids,
    resolve_abs,
    validate_args,
)


def run_rename(options: argparse.Namespace) -> int:
    from_path = resolve_abs(options.from_path)
    to_path = resolve_abs(options.to_path)

    dry_run = bool(options.dry_run)
    repair = bool(options.repair)
    skip_backup = bool(options.skip_backup)
    paths = discover_paths()
    origin, dest = validate_args(from_path, to_path, repair)

    if cursor_is_running():
        raise RuntimeError("Cursor is still running. Quit Cursor completely, then run this command again.")
    if skip_backup and not dry_run:
        raise RuntimeError("Strict migration requires a backup; --skip-backup is not allowed")
    if not dry_run:
        refuse_if_unfinished(paths)

    old_ws, planned_new_ws, _salt = plan_workspace_ids(
        paths,
        from_path,
        to_path,
        origin_exists=origin.is_dir(),
        dest_exists=dest.is_dir(),
        cross_volume=False,
    )
    if old_ws and planned_new_ws and old_ws != planned_new_ws:
        workspace_dest = paths.workspace_root / planned_new_ws
        if workspace_dest.exists():
            raise RuntimeError(f"Destination workspace storage already exists: {workspace_dest}")
    project_stage = dest.parent / f".{dest.name}.cursor-mv-partial"
    if project_stage.exists() and not dry_run:
        raise RuntimeError(f"Move staging path already exists: {project_stage}")
    before_count = count_composers(paths.global_db, old_ws)
    log("plan", f"{from_path} -> {to_path}")
    log("discover", f"origin workspace {old_ws or 'none'}; planned destination {planned_new_ws or 'unknown'}")
    log("discover", f"{before_count} conversation(s) on origin workspace")

    dest_project = paths.projects_dir / encode_project_dir(to_path)
    if (paths.projects_dir / encode_project_dir(from_path)).exists() and dest_project.exists():
        raise RuntimeError(f"Cursor project directory already exists: {dest_project}")

    print_summary(from_path, to_path, repair, before_count, dry_run=dry_run, skip_backup=skip_backup)

    if dry_run:
        log("dry-run", "No files will be written")
        return 0

    if not confirm_write(bool(options.yes)):
        return 1

    progress = ProgressBar(planned_steps(repair, skip_backup))
    try:
        backup_dir = create_move_backup(
            paths,
            from_path,
            to_path,
            old_ws,
            planned_new_ws,
            repair,
            skip_backup,
            before_count,
            progress,
        )
        if not repair:
            log("repo", f"Moving {from_path} -> {to_path}")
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
