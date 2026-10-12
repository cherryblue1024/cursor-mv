"""Project paths, Cursor data directories, and workspace ids."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse


def resolve_abs(path: str) -> str:
    """Return a stable absolute path, even when the last segment is already gone."""
    current = Path(path).expanduser()
    missing: list[str] = []
    while not current.exists() and current != current.parent:
        missing.append(current.name)
        current = current.parent
    resolved = current.resolve() if current.exists() else current
    for name in reversed(missing):
        resolved = resolved / name
    return str(resolved)


def encode_project_dir(abs_path: str) -> str:
    return abs_path.lstrip("/").replace("/", "-")


def to_file_uri(abs_path: str) -> str:
    return Path(abs_path).as_uri()


def to_tilde_path(abs_path: str, home: str) -> str | None:
    home = home.rstrip("/")
    if abs_path == home:
        return "~"
    if abs_path.startswith(home + "/"):
        return "~" + abs_path[len(home) :]
    return None


def birthtime_ms(abs_path: str) -> int:
    return round(os.stat(abs_path).st_birthtime * 1000)


def workspace_id_for(abs_path: str, birth_ms: int) -> str:
    digest = hashlib.md5()
    digest.update(abs_path.encode("utf-8"))
    digest.update(str(birth_ms).encode("utf-8"))
    return digest.hexdigest()


def compute_workspace_id(abs_path: str) -> str:
    return workspace_id_for(abs_path, birthtime_ms(abs_path))


@dataclass
class CursorPaths:
    home: Path
    user_dir: Path
    projects_dir: Path
    backup_root: Path

    @property
    def workspace_root(self) -> Path:
        return self.user_dir / "workspaceStorage"

    @property
    def global_db(self) -> Path:
        return self.user_dir / "globalStorage" / "state.vscdb"

    @property
    def storage_json(self) -> Path:
        return self.user_dir / "globalStorage" / "storage.json"


def discover_paths() -> CursorPaths:
    home = Path(os.environ.get("CURSOR_MV_HOME", str(Path.home()))).expanduser()
    user_dir = Path(
        os.environ.get(
            "CURSOR_MV_USER_DIR",
            str(home / "Library" / "Application Support" / "Cursor" / "User"),
        )
    ).expanduser()
    projects_dir = Path(
        os.environ.get("CURSOR_MV_PROJECTS_DIR", str(home / ".cursor" / "projects"))
    ).expanduser()
    backup_root = Path(
        os.environ.get(
            "CURSOR_MV_BACKUP_DIR",
            str(home / "Library" / "Application Support" / "cursor-mv" / "backups"),
        )
    ).expanduser()
    return CursorPaths(home=home, user_dir=user_dir, projects_dir=projects_dir, backup_root=backup_root)


def using_isolated_data() -> bool:
    return any(
        os.environ.get(name)
        for name in (
            "CURSOR_MV_HOME",
            "CURSOR_MV_USER_DIR",
            "CURSOR_MV_PROJECTS_DIR",
            "CURSOR_MV_SKIP_PROCESS_CHECK",
        )
    )


def cursor_is_running() -> bool:
    if os.environ.get("CURSOR_MV_SKIP_PROCESS_CHECK") or using_isolated_data():
        return False
    try:
        result = subprocess.run(
            ["pgrep", "-x", "Cursor"],
            check=False,
            capture_output=True,
        )
    except FileNotFoundError:
        return False
    if result.returncode != 0:
        return False
    return True


def decode_folder_uri(raw: str) -> str:
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        return unquote(parsed.path)
    return raw


def folder_uri_matches(raw: str | None, abs_path: str) -> bool:
    if not raw:
        return False
    decoded = decode_folder_uri(raw)
    wanted = resolve_abs(abs_path)
    return decoded == abs_path or resolve_abs(decoded) == wanted or raw in {abs_path, to_file_uri(abs_path), to_file_uri(wanted)}


def find_workspace_ids(paths: CursorPaths, abs_path: str) -> list[str]:
    root = paths.workspace_root
    if not root.is_dir():
        return []
    matches: list[str] = []
    for child in sorted(root.iterdir()):
        workspace_json = child / "workspace.json"
        if not workspace_json.is_file():
            continue
        try:
            data = json.loads(workspace_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if folder_uri_matches(data.get("folder"), abs_path):
            matches.append(child.name)
    return matches


def pick_origin_workspace_id(paths: CursorPaths, from_path: str) -> str | None:
    matches = find_workspace_ids(paths, from_path)
    return matches[0] if matches else None


def pick_destination_workspace_id(
    paths: CursorPaths,
    to_path: str,
    computed_id: str | None,
) -> str:
    existing = find_workspace_ids(paths, to_path)
    if existing:
        return existing[0]
    if computed_id and (paths.workspace_root / computed_id).is_dir():
        return computed_id
    if computed_id:
        return computed_id
    raise RuntimeError(f"Could not determine workspace id for {to_path}")


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def count_composers(db_path: Path, workspace_id: str | None) -> int:
    if workspace_id is None or not db_path.is_file():
        return 0
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if table_exists(db, "composerHeaders"):
            row = db.execute(
                "SELECT COUNT(*) FROM composerHeaders WHERE workspaceId = ?",
                (workspace_id,),
            ).fetchone()
            return int(row[0]) if row else 0
        if table_exists(db, "ItemTable"):
            row = db.execute(
                "SELECT value FROM ItemTable WHERE key = 'composer.composerHeaders'"
            ).fetchone()
            if not row or not row[0]:
                return 0
            data = json.loads(row[0])
            composers = data.get("allComposers") or []
            return sum(
                1
                for item in composers
                if isinstance(item, dict)
                and (item.get("workspaceIdentifier") or {}).get("id") == workspace_id
            )
        return 0
    except sqlite3.DatabaseError as error:
        raise RuntimeError(f"SQLite integrity check failed for {db_path}: {error}") from error
    finally:
        db.close()


def checkpoint_sqlite(db_path: Path) -> None:
    if not db_path.is_file():
        return
    db = sqlite3.connect(str(db_path))
    try:
        db.execute("PRAGMA wal_checkpoint(FULL)")
        db.commit()
    finally:
        db.close()


def validate_args(from_path: str, to_path: str, repair: bool) -> tuple[Path, Path]:
    if from_path == to_path:
        raise RuntimeError("Origin and destination must be different paths")
    origin = Path(from_path)
    dest = Path(to_path)
    if repair:
        if not dest.is_dir():
            raise RuntimeError(f"Destination does not exist: {to_path}")
        return origin, dest
    if not origin.is_dir():
        raise RuntimeError(f"Origin path does not exist: {from_path}")
    if dest.exists():
        raise RuntimeError(f"Destination already exists: {to_path}")
    return origin, dest


def plan_workspace_ids(
    paths: CursorPaths,
    from_path: str,
    to_path: str,
    origin_exists: bool,
    dest_exists: bool,
    cross_volume: bool,
) -> tuple[str | None, str | None, int | None]:
    old_ws = pick_origin_workspace_id(paths, from_path)
    salt = birthtime_ms(from_path) if origin_exists and not cross_volume else None
    computed = None
    if dest_exists:
        computed = compute_workspace_id(to_path)
    elif salt is not None:
        computed = workspace_id_for(to_path, salt)
    new_ws = None
    if dest_exists or computed:
        try:
            new_ws = pick_destination_workspace_id(paths, to_path, computed)
        except RuntimeError:
            new_ws = computed
    return old_ws, new_ws, salt
