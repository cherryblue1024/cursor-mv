"""Shared move, Cursor-data update, and restore steps."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from cursor_mv.backup import (
    backup_if_exists,
    create_backup_dir,
    read_manifest,
    restore_file,
    update_manifest,
    verify_sqlite_databases,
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
from cursor_mv.files import (
    count_files,
    copy_tree_progress,
    staging_path,
    write_text_atomic,
)
from cursor_mv.paths import (
    CursorPaths,
    compute_workspace_id,
    count_composers,
    encode_project_dir,
    plan_workspace_ids,
    to_file_uri,
)
from cursor_mv.rewrite import (
    build_context,
    patch_global_storage,
    patch_storage_json,
)


def move_project_directory(
    from_path: Path,
    to_path: Path,
    progress: ProgressBar | None = None,
    backup_dir: Path | None = None,
) -> bool:
    if to_path.exists():
        raise RuntimeError(f"Destination already exists: {to_path}")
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
        raise RuntimeError(f"Move staging path already exists: {staging}")
    total = max(count_files(from_path), 1)
    if progress is not None:
        progress.start(STEP_MOVE, total)
    try:
        copy_tree_progress(from_path, staging, progress)
        os.replace(str(staging), str(to_path))
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    if backup_dir is not None:
        update_manifest(backup_dir, stage="project_copied", cross_volume=True)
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
    path = workspace_dir / "workspace.json"
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Invalid Cursor workspace metadata: {path}") from error
        if not isinstance(payload, dict):
            raise RuntimeError(f"Invalid Cursor workspace metadata: {path}")
    else:
        payload = {}
    payload["folder"] = to_file_uri(abs_path)
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False) + "\n")


def copy_workspace_storage(
    paths: CursorPaths,
    old_ws: str | None,
    new_ws: str,
    to_path: str,
    dry_run: bool,
    progress: ProgressBar | None = None,
    snapshot_source: Path | None = None,
) -> dict[str, Any]:
    if not old_ws:
        if progress is not None:
            progress.start(STEP_WORKSPACE, 1)
            progress.update(1)
        return {"copied": False, "reason": "no-origin-workspace", "created": False}
    source = snapshot_source or (paths.workspace_root / old_ws)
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
            shutil.copystat(source, dest, follow_symlinks=False)
        if progress is not None:
            progress.update(1)
        return {"copied": False, "reason": "same-id", "source_id": old_ws, "new_id": new_ws, "created": False}
    if dry_run:
        return {"copied": True, "source_id": old_ws, "new_id": new_ws, "dry_run": True, "created": False}
    if dest.exists():
        raise RuntimeError(f"Destination workspace storage already exists: {dest}")
    staging = dest.with_name(dest.name + ".cursor-mv-partial")
    if staging.exists():
        raise RuntimeError(f"Workspace staging path already exists: {staging}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = max(count_files(source), 1)
    if progress is not None:
        progress.start(STEP_WORKSPACE, total)
    try:
        shutil.copytree(source, staging, symlinks=True, copy_function=shutil.copy2)
        verify_sqlite_databases(staging)
        write_workspace_json(staging, to_path)
        shutil.copystat(source, staging, follow_symlinks=False)
        os.replace(staging, dest)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return {"copied": True, "source_id": old_ws, "new_id": new_ws, "created": True}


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
    if skip_backup:
        raise RuntimeError("Strict migration requires a backup; --skip-backup is not allowed")
    backup_dir = create_backup_dir(paths)
    write_manifest(
        backup_dir,
        {
            "from_path": from_path,
            "to_path": to_path,
            "backup_dir": str(backup_dir),
            "old_workspace_id": old_ws,
            "planned_new_workspace_id": planned_new_ws,
            "mode": "repair" if repair else "rename",
            "artifacts": [],
            "stage": "backup",
            "skip_backup": skip_backup,
            "cross_volume": False,
            "conversations": conversations,
            "conversation_state": capture_conversation_state(paths.global_db, old_ws, from_path),
            "verification": {},
        },
    )
    sources: list[tuple[Path, str, bool]] = []
    if paths.global_db.is_file():
        sources.append((paths.global_db, "globalStorage-state.vscdb", True))
    if paths.storage_json.is_file():
        sources.append((paths.storage_json, "storage.json", False))
    if old_ws and (paths.workspace_root / old_ws).exists():
        sources.append((paths.workspace_root / old_ws, f"workspaceStorage-{old_ws}", True))
    encoded = encode_project_dir(from_path)
    if (paths.projects_dir / encoded).exists():
        sources.append((paths.projects_dir / encoded, encoded, False))
    total = sum(max(count_files(src), 1) for src, _name, _snapshot in sources) if sources else 1
    progress.start(STEP_BACKUP, total)
    artifacts: list[str] = []
    counter = [0]
    try:
        for src, name, snapshot_databases in sources:
            if backup_if_exists(src, backup_dir, name, progress, counter, snapshot_databases):
                artifacts.append(name)
    except Exception as error:
        update_manifest(backup_dir, stage="failed_preflight", error=str(error))
        raise
    if not sources:
        progress.update(1)
    update_manifest(backup_dir, artifacts=artifacts)
    log("backup", f"Created backup at {backup_dir}")
    return backup_dir


def capture_conversation_state(
    db_path: Path,
    workspace_id: str | None,
    project_path: str | None = None,
) -> list[dict[str, Any]]:
    if not workspace_id or not db_path.is_file():
        return []
    db = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='composerHeaders'").fetchone():
            count = count_composers(db_path, workspace_id)
            if count:
                raise RuntimeError("Cannot verify conversation state: composerHeaders table is unavailable")
            return []
        columns = (
            "composerId",
            "workspaceId",
            "createdAt",
            "lastUpdatedAt",
            "isArchived",
            "isSubagent",
            "recency",
            "checkpointAt",
            "value",
            "subagentTypeName",
        )
        try:
            query = "SELECT " + ", ".join(columns) + " FROM composerHeaders WHERE workspaceId = ?"
            params: list[str] = [workspace_id]
            if project_path:
                query += " OR instr(COALESCE(value, ''), ?) > 0"
                params.append(project_path)
            query += " ORDER BY composerId"
            rows = db.execute(query, params).fetchall()
        except sqlite3.DatabaseError as error:
            raise RuntimeError(f"SQLite integrity check failed for {db_path}: {error}") from error
        return [dict(zip(columns, row)) for row in rows]
    except sqlite3.DatabaseError as error:
        raise RuntimeError(f"SQLite integrity check failed for {db_path}: {error}") from error
    finally:
        db.close()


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

    if new_ws:
        update_manifest(
            backup_dir,
            created_new_workspace=bool(new_ws != old_ws and not (paths.workspace_root / new_ws).exists()),
        )
        ws_result = copy_workspace_storage(
            paths,
            old_ws,
            new_ws,
            to_path,
            dry_run=False,
            progress=progress,
            snapshot_source=(backup_dir / f"workspaceStorage-{old_ws}") if old_ws else None,
        )
    else:
        ws_result = {"copied": False, "reason": "no-destination-workspace", "created": False}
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
        conversation_snapshot = manifest.get("conversation_state")
        if conversation_snapshot is None:
            conversation_snapshot = capture_conversation_state(paths.global_db, old_ws, from_path)
        counts = patch_global_storage(paths, ctx, progress, conversation_snapshot)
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
    if paths.storage_json.is_file() and patch_storage_json(paths.storage_json, ctx):
        log("storage-json", "Updated recent-folder paths")

    progress.start(STEP_CHECK, 1)
    if paths.global_db.is_file():
        db = sqlite3.connect(paths.global_db.as_uri() + "?mode=ro", uri=True)
        try:
            result = db.execute("PRAGMA quick_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError(f"Global Cursor database integrity check failed: {result}")
        finally:
            db.close()
    after_count = count_composers(paths.global_db, new_ws)
    log("verify", f"{after_count} conversation(s) on destination workspace {new_ws}")
    progress.update(1)
    if cross_volume and not repair and Path(from_path).exists():
        update_manifest(backup_dir, stage="deleting_source", verification={"complete": True})
        shutil.rmtree(from_path)
    update_manifest(backup_dir, stage="done", verification={"complete": True})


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
        staging = extra.with_name(extra.name + ".cursor-mv-partial")
        if staging.exists():
            shutil.rmtree(staging)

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
        if stage == "deleting_source":
            shutil.copytree(dest, origin, symlinks=True, dirs_exist_ok=True)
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
        progress.start(STEP_MOVE, 1)
        manifest = read_manifest(backup_dir) or {}
        if manifest.get("stage") == "deleting_source":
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
