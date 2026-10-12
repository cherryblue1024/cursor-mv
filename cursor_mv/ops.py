"""Shared move, Cursor-data update, and restore steps."""

from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path
from typing import Any

from cursor_mv.backup import (
    backup_if_exists,
    create_backup_dir,
    read_manifest,
    restore_file,
    update_manifest,
    write_manifest,
)
from cursor_mv.display import (
    STEP_BACKUP,
    STEP_CHATS,
    STEP_CHECK,
    STEP_MOVE,
    STEP_PROJECT,
    STEP_WORKSPACE,
    ProgressBar,
    log,
)
from cursor_mv.files import count_files, copy_tree_progress, remove_path, staging_path, write_text_atomic
from cursor_mv.paths import (
    CursorPaths,
    checkpoint_sqlite,
    compute_workspace_id,
    count_composers,
    encode_project_dir,
    plan_workspace_ids,
    to_file_uri,
)
from cursor_mv.rewrite import build_context, patch_global_storage, patch_storage_json


def move_project_directory(
    from_path: Path,
    to_path: Path,
    progress: ProgressBar | None = None,
    backup_dir: Path | None = None,
) -> bool:
    to_path.parent.mkdir(parents=True, exist_ok=True)
    if backup_dir is not None:
        update_manifest(backup_dir, stage="copying")
    if progress is not None:
        progress.start(STEP_MOVE, 1)
    try:
        from_path.rename(to_path)
        if progress is not None:
            progress.update(1)
        return False
    except OSError as error:
        if getattr(error, "errno", None) != errno.EXDEV:
            raise
    staging = staging_path(to_path)
    if staging.exists():
        shutil.rmtree(staging)
    total = max(count_files(from_path), 1)
    if progress is not None:
        progress.start(STEP_MOVE, total)
    copy_tree_progress(from_path, staging, progress)
    os.replace(str(staging), str(to_path))
    if backup_dir is not None:
        update_manifest(backup_dir, stage="deleting_source", cross_volume=True)
    shutil.rmtree(from_path)
    return True


def rename_cursor_project_dir(
    paths: CursorPaths,
    from_path: str,
    to_path: str,
    dry_run: bool,
) -> dict[str, Any]:
    old_dir = paths.projects_dir / encode_project_dir(from_path)
    new_dir = paths.projects_dir / encode_project_dir(to_path)
    if not old_dir.exists():
        return {"moved": False, "reason": "missing", "old_dir": str(old_dir), "new_dir": str(new_dir)}
    if new_dir.exists():
        raise RuntimeError(f"Cursor project directory already exists: {new_dir}")
    if not dry_run:
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        old_dir.rename(new_dir)
    return {"moved": True, "old_dir": str(old_dir), "new_dir": str(new_dir)}


def write_workspace_json(workspace_dir: Path, abs_path: str) -> None:
    workspace_dir.mkdir(parents=True, exist_ok=True)
    payload = {"folder": to_file_uri(abs_path)}
    write_text_atomic(workspace_dir / "workspace.json", json.dumps(payload) + "\n")


def copy_workspace_storage(
    paths: CursorPaths,
    old_ws: str | None,
    new_ws: str,
    to_path: str,
    dry_run: bool,
    progress: ProgressBar | None = None,
) -> dict[str, Any]:
    if not old_ws:
        if progress is not None:
            progress.start(STEP_WORKSPACE, 1)
            progress.update(1)
        return {"copied": False, "reason": "no-origin-workspace", "created": False}
    source = paths.workspace_root / old_ws
    dest = paths.workspace_root / new_ws
    if not source.is_dir():
        if progress is not None:
            progress.start(STEP_WORKSPACE, 1)
            progress.update(1)
        return {"copied": False, "reason": "origin-missing", "created": False}
    if old_ws == new_ws:
        if progress is not None:
            progress.start(STEP_WORKSPACE, 1)
        if not dry_run:
            write_workspace_json(dest, to_path)
        if progress is not None:
            progress.update(1)
        return {"copied": False, "reason": "same-id", "source_id": old_ws, "new_id": new_ws, "created": False}
    if dry_run:
        return {"copied": True, "source_id": old_ws, "new_id": new_ws, "dry_run": True, "created": False}
    created = not dest.exists()
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = max(count_files(source), 1)
    if progress is not None:
        progress.start(STEP_WORKSPACE, total)
    if dest.exists():
        counter = [0]
        for item in source.iterdir():
            target = dest / item.name
            if target.exists():
                remove_path(target)
            if item.is_dir():
                copy_tree_progress(item, target, progress, counter)
            else:
                shutil.copy2(item, target)
                counter[0] += 1
                if progress is not None:
                    progress.update(counter[0], f"({counter[0]}/{progress.step_total} files)")
    else:
        copy_tree_progress(source, dest, progress)
    write_workspace_json(dest, to_path)
    return {"copied": True, "source_id": old_ws, "new_id": new_ws, "created": created}


def create_move_backup(
    paths: CursorPaths,
    from_path: str,
    to_path: str,
    old_ws: str | None,
    planned_new_ws: str | None,
    repair: bool,
    skip_backup: bool,
    conversations: int,
    progress: ProgressBar,
) -> Path:
    if paths.global_db.is_file() and not skip_backup:
        checkpoint_sqlite(paths.global_db)
    backup_dir = create_backup_dir(paths)
    write_manifest(
        backup_dir,
        {
            "from_path": from_path,
            "to_path": to_path,
            "old_workspace_id": old_ws,
            "planned_new_workspace_id": planned_new_ws,
            "mode": "repair" if repair else "rename",
            "artifacts": [],
            "stage": "backup",
            "skip_backup": skip_backup,
            "cross_volume": False,
            "conversations": conversations,
        },
    )
    sources: list[tuple[Path, str]] = []
    if not skip_backup:
        if paths.global_db.is_file():
            sources.append((paths.global_db, "globalStorage-state.vscdb"))
        if paths.storage_json.is_file():
            sources.append((paths.storage_json, "storage.json"))
        if old_ws and (paths.workspace_root / old_ws).exists():
            sources.append((paths.workspace_root / old_ws, f"workspaceStorage-{old_ws}"))
        encoded = encode_project_dir(from_path)
        if (paths.projects_dir / encoded).exists():
            sources.append((paths.projects_dir / encoded, encoded))
    total = sum(max(count_files(src), 1) for src, _name in sources) if sources else 1
    progress.start(STEP_BACKUP, total)
    artifacts: list[str] = []
    counter = [0]
    for src, name in sources:
        if backup_if_exists(src, backup_dir, name, progress, counter):
            artifacts.append(name)
    if not sources:
        progress.update(1)
    update_manifest(backup_dir, artifacts=artifacts)
    log("backup", f"Created backup at {backup_dir}")
    return backup_dir


def apply_cursor_updates(
    paths: CursorPaths,
    from_path: str,
    to_path: str,
    repair: bool,
    before_count: int,
    backup_dir: Path,
    progress: ProgressBar,
) -> None:
    dest_exists = Path(to_path).is_dir()
    manifest = read_manifest(backup_dir) or {}
    cross_volume = bool(manifest.get("cross_volume"))
    old_ws, new_ws, _salt = plan_workspace_ids(
        paths,
        from_path,
        to_path,
        origin_exists=Path(from_path).is_dir() if repair else False,
        dest_exists=dest_exists,
        cross_volume=cross_volume,
    )
    if dest_exists and new_ws is None:
        new_ws = compute_workspace_id(to_path)
    update_manifest(
        backup_dir,
        stage="cursor_update",
        old_workspace_id=old_ws,
        new_workspace_id=new_ws,
    )

    progress.start(STEP_PROJECT, 1)
    project_meta = rename_cursor_project_dir(paths, from_path, to_path, dry_run=False)
    progress.update(1)
    if project_meta.get("moved"):
        log("cursor-projects", f"Renamed {Path(project_meta['old_dir']).name} -> {Path(project_meta['new_dir']).name}")
    else:
        log("cursor-projects", f"Skipped ({project_meta.get('reason')})")

    ws_result = (
        copy_workspace_storage(paths, old_ws, new_ws, to_path, dry_run=False, progress=progress)
        if new_ws
        else {"copied": False, "reason": "no-destination-workspace", "created": False}
    )
    if not new_ws:
        progress.start(STEP_WORKSPACE, 1)
        progress.update(1)
    update_manifest(backup_dir, created_new_workspace=bool(ws_result.get("created")))
    if ws_result.get("copied"):
        log("workspace-storage", f"{ws_result.get('source_id')} -> {ws_result.get('new_id')}")
    else:
        log("workspace-storage", f"Skipped ({ws_result.get('reason')})")

    ctx = build_context(from_path, to_path, old_ws, new_ws, str(paths.home))
    if paths.global_db.is_file() and old_ws and new_ws:
        counts = patch_global_storage(paths, ctx, progress)
        log(
            "global-storage",
            "Updated "
            f"{counts['composer_headers']} composer header(s), "
            f"{counts['item_table']} item row(s), "
            f"{counts['composer_blobs']} conversation blob(s)",
        )
    else:
        progress.start(STEP_CHATS, 1)
        progress.update(1)
    if paths.storage_json.is_file():
        if patch_storage_json(paths.storage_json, ctx):
            log("storage-json", "Updated recent-folder paths")

    progress.start(STEP_CHECK, 1)
    after_count = count_composers(paths.global_db, new_ws)
    progress.update(1)
    log("verify", f"{after_count} conversation(s) on destination workspace {new_ws}")
    if before_count and after_count < before_count:
        raise RuntimeError(f"Conversation count dropped from {before_count} to {after_count} on {new_ws}")
    update_manifest(backup_dir, stage="done")


def restore_cursor_artifacts(paths: CursorPaths, backup_dir: Path, manifest: dict[str, Any]) -> None:
    if (backup_dir / "globalStorage-state.vscdb").exists():
        restore_file(backup_dir, "globalStorage-state.vscdb", paths.global_db)
    if (backup_dir / "storage.json").exists():
        restore_file(backup_dir, "storage.json", paths.storage_json)

    from_path = str(manifest.get("from_path") or "")
    to_path = str(manifest.get("to_path") or "")
    old_ws = manifest.get("old_workspace_id")
    new_ws = manifest.get("new_workspace_id") or manifest.get("planned_new_workspace_id")

    if old_ws:
        name = f"workspaceStorage-{old_ws}"
        if (backup_dir / name).exists():
            restore_file(backup_dir, name, paths.workspace_root / old_ws)
    if manifest.get("created_new_workspace") and new_ws and new_ws != old_ws:
        extra = paths.workspace_root / str(new_ws)
        if extra.is_dir():
            shutil.rmtree(extra)

    if from_path and to_path:
        old_dir = paths.projects_dir / encode_project_dir(from_path)
        new_dir = paths.projects_dir / encode_project_dir(to_path)
        if new_dir.exists() and not old_dir.exists():
            new_dir.rename(old_dir)
        encoded = encode_project_dir(from_path)
        if (backup_dir / encoded).exists():
            restore_file(backup_dir, encoded, old_dir)
            if new_dir.exists() and new_dir != old_dir:
                shutil.rmtree(new_dir)


def restore_project_folder(from_path: str, to_path: str, manifest: dict[str, Any]) -> None:
    origin = Path(from_path)
    dest = Path(to_path)
    staging = staging_path(dest)
    if staging.exists():
        shutil.rmtree(staging)
    stage = manifest.get("stage")
    cross_volume = bool(manifest.get("cross_volume"))

    def put_dest_at_origin() -> None:
        origin.parent.mkdir(parents=True, exist_ok=True)
        if origin.exists():
            shutil.rmtree(origin)
        if cross_volume:
            shutil.copytree(dest, origin, symlinks=True)
            shutil.rmtree(dest)
        else:
            dest.rename(origin)

    if dest.exists() and origin.exists():
        if stage in {"deleting_source", "cursor_update", "done"}:
            put_dest_at_origin()
        else:
            shutil.rmtree(dest)
    elif dest.exists():
        put_dest_at_origin()


def finish_project_move(
    from_path: str,
    to_path: str,
    backup_dir: Path,
    progress: ProgressBar,
) -> None:
    origin = Path(from_path)
    dest = Path(to_path)
    staging = staging_path(dest)
    if staging.exists():
        shutil.rmtree(staging)

    if dest.is_dir() and origin.is_dir():
        update_manifest(backup_dir, stage="deleting_source", cross_volume=True)
        progress.start(STEP_MOVE, 1)
        shutil.rmtree(origin)
        progress.update(1)
        return
    if dest.is_dir() and not origin.exists():
        progress.start(STEP_MOVE, 1)
        progress.update(1)
        return
    if not origin.is_dir():
        raise RuntimeError(f"Origin path does not exist: {from_path}")
    if dest.exists():
        raise RuntimeError(f"Destination already exists: {to_path}")
    cross_volume = move_project_directory(origin, dest, progress, backup_dir)
    if cross_volume:
        log("repo", "Copied across volumes; folder birthtime may have changed")
    else:
        update_manifest(backup_dir, cross_volume=False)
