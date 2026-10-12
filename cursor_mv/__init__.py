"""Move a project folder and keep Cursor chats attached to the new path."""

from cursor_mv.cli import main
from cursor_mv.files import format_size, staging_path
from cursor_mv.paths import (
    birthtime_ms,
    compute_workspace_id,
    count_composers,
    cursor_is_running,
    encode_project_dir,
    to_file_uri,
    workspace_id_for,
)
from cursor_mv.rewrite import build_context, patch_global_storage, replace_paths

__all__ = [
    "birthtime_ms",
    "build_context",
    "compute_workspace_id",
    "count_composers",
    "cursor_is_running",
    "encode_project_dir",
    "format_size",
    "main",
    "patch_global_storage",
    "replace_paths",
    "staging_path",
    "to_file_uri",
    "workspace_id_for",
]
