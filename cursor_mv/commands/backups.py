"""List backup records and sizes."""

from __future__ import annotations

from cursor_mv.backup import list_backup_dirs, read_manifest
from cursor_mv.display import log
from cursor_mv.files import format_size, path_size
from cursor_mv.paths import discover_paths


def run_list_backups() -> int:
    paths = discover_paths()
    backups = list_backup_dirs(paths)
    if not backups:
        log("backups", "No backup records")
        return 0
    for backup_dir in backups:
        manifest = read_manifest(backup_dir) or {}
        items = sorted(backup_dir.iterdir(), key=lambda item: item.name)
        item_sizes = [(item.name, path_size(item)) for item in items]
        total = sum(size for _name, size in item_sizes)
        stage = manifest.get("stage") or "unknown"
        print(f"{backup_dir.name}  {format_size(total)}  {stage}", flush=True)
        print(f"  path: {backup_dir}", flush=True)
        if manifest.get("from_path"):
            print(f"  from: {manifest['from_path']}", flush=True)
        if manifest.get("to_path"):
            print(f"  to:   {manifest['to_path']}", flush=True)
        if manifest.get("mode"):
            print(f"  mode: {manifest['mode']}", flush=True)
        width = max((len(name) for name, _size in item_sizes), default=12)
        for name, size in item_sizes:
            print(f"  {name:<{width}}  {format_size(size)}", flush=True)
        print(flush=True)
    return 0
