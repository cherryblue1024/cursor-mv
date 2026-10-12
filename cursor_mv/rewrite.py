"""Rewrite paths and workspace ids inside Cursor JSON and SQLite values."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from cursor_mv.display import STEP_CHATS, ProgressBar
from cursor_mv.files import write_text_atomic
from cursor_mv.paths import CursorPaths, table_exists, to_file_uri, to_tilde_path

PATH_CONTINUE = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def replace_exact_path(text: str, old: str, new: str) -> str:
    if not old or old == new or not isinstance(text, str):
        return text
    pieces: list[str] = []
    index = 0
    while True:
        found = text.find(old, index)
        if found == -1:
            pieces.append(text[index:])
            break
        pieces.append(text[index:found])
        after_index = found + len(old)
        after = text[after_index] if after_index < len(text) else ""
        if after == "" or after not in PATH_CONTINUE:
            pieces.append(new)
        else:
            pieces.append(old)
        index = after_index
    return "".join(pieces)


@dataclass(frozen=True)
class RenameContext:
    from_path: str
    to_path: str
    from_uri: str
    to_uri: str
    from_tilde: str | None
    to_tilde: str | None
    old_ws: str | None
    new_ws: str | None
    old_name: str
    new_name: str


def build_context(
    from_path: str,
    to_path: str,
    old_ws: str | None,
    new_ws: str | None,
    home: str,
) -> RenameContext:
    return RenameContext(
        from_path=from_path,
        to_path=to_path,
        from_uri=to_file_uri(from_path),
        to_uri=to_file_uri(to_path),
        from_tilde=to_tilde_path(from_path, home),
        to_tilde=to_tilde_path(to_path, home),
        old_ws=old_ws,
        new_ws=new_ws,
        old_name=Path(from_path).name,
        new_name=Path(to_path).name,
    )


def replace_paths(text: str, ctx: RenameContext) -> str:
    next_text = replace_exact_path(text, ctx.from_path, ctx.to_path)
    next_text = replace_exact_path(next_text, ctx.from_uri, ctx.to_uri)
    if ctx.from_tilde and ctx.to_tilde and ctx.from_tilde != ctx.from_path:
        next_text = replace_exact_path(next_text, ctx.from_tilde, ctx.to_tilde)
    if ctx.old_ws and ctx.new_ws and ctx.old_ws != ctx.new_ws:
        next_text = next_text.replace(ctx.old_ws, ctx.new_ws)
    return next_text


def make_workspace_identifier(ctx: RenameContext) -> dict[str, Any]:
    return {
        "id": ctx.new_ws,
        "uri": {
            "$mid": 1,
            "fsPath": ctx.to_path,
            "external": ctx.to_uri,
            "path": ctx.to_path,
            "scheme": "file",
        },
    }


def looks_like_project_title(obj: dict[str, Any]) -> bool:
    return (
        obj.get("type") == "workspace"
        or isinstance(obj.get("displayPath"), str)
        or isinstance(obj.get("folderUri"), str)
        or isinstance(obj.get("workspace"), dict)
        or isinstance(obj.get("workspaceIdentifier"), dict)
    )


def patch_workspace_object(obj: Any, ctx: RenameContext) -> bool:
    if isinstance(obj, list):
        changed = False
        for item in obj:
            if patch_workspace_object(item, ctx):
                changed = True
        return changed
    if not isinstance(obj, dict):
        return False

    changed = False
    for field in ("workspaceIdentifier", "workspace"):
        ws = obj.get(field)
        if isinstance(ws, dict) and ctx.old_ws and ws.get("id") == ctx.old_ws:
            ws["id"] = ctx.new_ws
            changed = True
            uri = ws.get("uri")
            if isinstance(uri, dict):
                for uri_field in ("fsPath", "path"):
                    if uri.get(uri_field) == ctx.from_path:
                        uri[uri_field] = ctx.to_path
                        changed = True
                if uri.get("external") == ctx.from_uri:
                    uri["external"] = ctx.to_uri
                    changed = True

    root = obj.get("rootUri")
    if isinstance(root, dict) and root.get("fsPath") == ctx.from_path:
        for uri_field in ("fsPath", "path"):
            if root.get(uri_field) == ctx.from_path:
                root[uri_field] = ctx.to_path
        if root.get("external") == ctx.from_uri:
            root["external"] = ctx.to_uri
        changed = True

    if obj.get("gitRoot") == ctx.from_path:
        obj["gitRoot"] = ctx.to_path
        changed = True

    for value in obj.values():
        if patch_workspace_object(value, ctx):
            changed = True
    return changed


def as_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def patch_json_value(value: Any, ctx: RenameContext) -> Any:
    text = as_text(value)
    if text is None:
        return value
    next_text = replace_paths(text, ctx)
    try:
        data = json.loads(next_text)
    except json.JSONDecodeError:
        return next_text if isinstance(value, str) or isinstance(value, bytes) else value
    if patch_workspace_object(data, ctx):
        next_text = replace_paths(json.dumps(data, ensure_ascii=False, separators=(",", ":")), ctx)
    if isinstance(value, bytes):
        return next_text.encode("utf-8")
    return next_text


def patch_conversation_metadata(obj: Any, ctx: RenameContext) -> bool:
    """Rewrite workspace references without changing conversation text/history."""
    if isinstance(obj, list):
        changed = False
        for item in obj:
            changed = patch_conversation_metadata(item, ctx) or changed
        return changed
    if not isinstance(obj, dict):
        return False
    changed = False
    for key, value in list(obj.items()):
        if key in ("workspaceIdentifier", "workspace") and isinstance(value, dict):
            changed = patch_workspace_object(obj, ctx) or changed
        elif key in ("workspaceId", "workspaceID") and value == ctx.old_ws and ctx.new_ws:
            obj[key] = ctx.new_ws
            changed = True
        elif key in ("root", "rootPath", "gitRoot", "folderUri", "fsPath", "external") and isinstance(value, str):
            next_value = replace_paths(value, ctx)
            if next_value != value:
                obj[key] = next_value
                changed = True
        else:
            changed = patch_conversation_metadata(value, ctx) or changed
    return changed


def patch_conversation_value(value: Any, ctx: RenameContext) -> Any:
    text = as_text(value)
    if text is None:
        return value
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return value
    if not patch_conversation_metadata(data, ctx):
        return value
    next_text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return next_text.encode("utf-8") if isinstance(value, bytes) else next_text


def patch_composer_headers(
    db: sqlite3.Connection,
    ctx: RenameContext,
    tick: Callable[[], None] | None = None,
) -> int:
    if not table_exists(db, "composerHeaders") or not ctx.old_ws or not ctx.new_ws:
        return 0
    rows = db.execute(
        """
        SELECT composerId, workspaceId, value
        FROM composerHeaders
        WHERE workspaceId = ?
           OR instr(COALESCE(value, ''), ?) > 0
           OR instr(COALESCE(value, ''), ?) > 0
        """,
        (ctx.old_ws, ctx.from_path, ctx.old_ws),
    ).fetchall()
    updated = 0
    for composer_id, workspace_id, value in rows:
        next_ws = ctx.new_ws if workspace_id == ctx.old_ws else replace_paths(workspace_id or "", ctx)
        next_value = patch_conversation_value(value, ctx)
        if next_ws != workspace_id or next_value != value:
            db.execute(
                "UPDATE composerHeaders SET workspaceId = ?, value = ? WHERE composerId = ?",
                (next_ws, next_value, composer_id),
            )
            updated += 1
        if tick:
            tick()
    return updated


def patch_item_table(
    db: sqlite3.Connection,
    ctx: RenameContext,
    tick: Callable[[], None] | None = None,
) -> int:
    if not table_exists(db, "ItemTable"):
        return 0
    clauses = ["instr(key, ?)>0", "instr(CAST(value AS TEXT), ?)>0", "instr(CAST(value AS TEXT), ?)>0"]
    params: list[str] = [ctx.from_path, ctx.from_uri, ctx.from_tilde or "\0"]
    if ctx.old_ws:
        clauses.extend(("instr(key, ?)>0", "instr(CAST(value AS TEXT), ?)>0"))
        params.extend((ctx.old_ws, ctx.old_ws))
    rows = db.execute(
        "SELECT key, value FROM ItemTable WHERE " + " OR ".join(clauses),
        params,
    ).fetchall()
    updated = 0
    for key, value in rows:
        text_value = as_text(value) or ""
        if (
            ctx.from_path not in key
            and (not ctx.old_ws or ctx.old_ws not in key)
            and ctx.from_path not in text_value
            and ctx.from_uri not in text_value
            and (not ctx.old_ws or ctx.old_ws not in text_value)
            and (not ctx.from_tilde or ctx.from_tilde not in text_value)
        ):
            if tick:
                tick()
            continue
        next_key = replace_paths(key, ctx)
        next_value = patch_json_value(value, ctx)
        if next_key == key and next_value == value:
            if tick:
                tick()
            continue
        if next_key != key:
            collision = db.execute("SELECT value FROM ItemTable WHERE key = ?", (next_key,)).fetchone()
            if collision is not None and collision[0] != next_value:
                raise RuntimeError(f"Cursor metadata key collision while moving workspace: {next_key}")
            db.execute("DELETE FROM ItemTable WHERE key = ?", (key,))
        db.execute(
            "INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)",
            (next_key, next_value),
        )
        updated += 1
        if tick:
            tick()
    return updated


def patch_composer_data(
    db: sqlite3.Connection,
    ctx: RenameContext,
    tick: Callable[[], None] | None = None,
) -> int:
    if not table_exists(db, "cursorDiskKV"):
        return 0
    value_clauses = ["instr(CAST(value AS TEXT), ?)>0", "instr(CAST(value AS TEXT), ?)>0"]
    value_params: list[str] = [ctx.from_path, ctx.from_uri]
    if ctx.from_tilde:
        value_clauses.append("instr(CAST(value AS TEXT), ?)>0")
        value_params.append(ctx.from_tilde)
    if ctx.old_ws:
        value_clauses.append("instr(CAST(value AS TEXT), ?)>0")
        value_params.append(ctx.old_ws)
    query = (
        "SELECT key, value FROM cursorDiskKV WHERE "
        "((key LIKE 'composerData:%' OR key LIKE 'bubbleId:%') AND ("
        + " OR ".join(value_clauses)
        + "))"
    )
    params = list(value_params)
    if ctx.old_ws:
        query += " OR instr(key, ?)>0"
        params.append(ctx.old_ws)
    rows = db.execute(query, params).fetchall()
    updated = 0
    for key, value in rows:
        next_key = replace_paths(key, ctx)
        if key.startswith("composerData:") or key.startswith("bubbleId:"):
            next_value = patch_conversation_value(value, ctx)
        else:
            next_value = value
        if next_key == key and next_value == value:
            if tick:
                tick()
            continue
        if next_key != key:
            collision = db.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (next_key,)).fetchone()
            if collision is not None and collision[0] != next_value:
                raise RuntimeError(f"Cursor conversation key collision while moving workspace: {next_key}")
            db.execute("DELETE FROM cursorDiskKV WHERE key = ?", (key,))
        db.execute(
            "INSERT OR REPLACE INTO cursorDiskKV (key, value) VALUES (?, ?)",
            (next_key, next_value),
        )
        updated += 1
        if tick:
            tick()
    return updated


def patch_storage_json(storage_json: Path, ctx: RenameContext) -> bool:
    if not storage_json.is_file():
        return False
    original = storage_json.read_text(encoding="utf-8")
    next_text = replace_paths(original, ctx)
    if next_text == original:
        return False
    try:
        json.loads(next_text)
    except json.JSONDecodeError:
        raise RuntimeError("storage.json became invalid after path rewrite")
    write_text_atomic(storage_json, next_text)
    return True


def patch_global_storage(
    paths: CursorPaths,
    ctx: RenameContext,
    progress: ProgressBar | None = None,
    conversation_snapshot: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    db = sqlite3.connect(str(paths.global_db))
    try:
        header_rows = 0
        item_rows = 0
        blob_rows = 0
        if table_exists(db, "composerHeaders"):
            header_rows = len(
                db.execute(
                    """
                    SELECT composerId FROM composerHeaders
                    WHERE workspaceId = ?
                       OR instr(COALESCE(value, ''), ?) > 0
                       OR instr(COALESCE(value, ''), ?) > 0
                    """,
                    (ctx.old_ws, ctx.from_path, ctx.old_ws),
                ).fetchall()
            )
        if table_exists(db, "ItemTable"):
            item_rows = len(db.execute("SELECT key FROM ItemTable").fetchall())
        if table_exists(db, "cursorDiskKV"):
            blob_rows = len(db.execute("SELECT key FROM cursorDiskKV").fetchall())
        total = max(header_rows + item_rows + blob_rows, 1)
        if progress is not None:
            progress.start(STEP_CHATS, total)
        done = [0]

        def tick() -> None:
            done[0] += 1
            if progress is not None:
                progress.update(done[0], f"({done[0]}/{progress.step_total} rows)")

        db.execute("BEGIN IMMEDIATE")
        try:
            headers = patch_composer_headers(db, ctx, tick)
            items = patch_item_table(db, ctx, tick)
            blobs = patch_composer_data(db, ctx, tick)
            if conversation_snapshot is not None:
                verify_conversation_snapshot(db, conversation_snapshot, ctx)
            db.commit()
        except Exception:
            db.rollback()
            raise
    finally:
        db.close()
    return {"composer_headers": headers, "item_table": items, "composer_blobs": blobs}


def verify_conversation_snapshot(
    db: sqlite3.Connection,
    snapshot: list[dict[str, Any]],
    ctx: RenameContext,
) -> None:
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
    expected_rows = []
    for item in snapshot:
        expected = dict(item)
        if expected.get("workspaceId") == ctx.old_ws:
            expected["workspaceId"] = ctx.new_ws
        else:
            expected["workspaceId"] = replace_paths(expected.get("workspaceId") or "", ctx)
        expected["value"] = patch_conversation_value(expected.get("value"), ctx)
        expected_rows.append(tuple(expected.get(column) for column in columns))
    actual_rows = []
    for item in snapshot:
        row = db.execute(
            "SELECT " + ", ".join(columns) + " FROM composerHeaders WHERE composerId = ?",
            (item["composerId"],),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"Conversation disappeared during migration: {item['composerId']}")
        actual_rows.append(tuple(row))
    if actual_rows != expected_rows:
        raise RuntimeError("Conversation metadata or Archived state changed during migration")
