"""Argument parsing and command dispatch."""

from __future__ import annotations

import argparse

from cursor_mv.commands.backups import run_list_backups
from cursor_mv.commands.move import run_rename
from cursor_mv.commands.restore import run_restore
from cursor_mv.commands.resume import run_continue
from cursor_mv.display import log, print_ai_warning, print_stopped_help


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Move a project folder and keep Cursor chats on the new path.",
    )
    parser.add_argument("--from", dest="from_path", help="Current project folder (relative or absolute)")
    parser.add_argument("--to", dest="to_path", help="Destination folder, including the new name (relative or absolute)")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without writing")
    parser.add_argument("--repair", action="store_true", help="Folder already renamed; only remap Cursor chats")
    parser.add_argument("--skip-backup", action="store_true", help="Deprecated; strict migration requires a backup")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    parser.add_argument("--continue", dest="do_continue", action="store_true", help="Finish the latest unfinished move")
    parser.add_argument("--restore", dest="do_restore", action="store_true", help="Put the latest unfinished move back")
    parser.add_argument("--backups", dest="list_backups", action="store_true", help="List backup records and sizes")
    parser.add_argument("--backup", dest="backup_path", help="Backup directory for --continue or --restore")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    exclusive = sum(bool(flag) for flag in (options.do_continue, options.do_restore, options.list_backups))
    if exclusive > 1:
        parser.error("use only one of --continue, --restore, or --backups")
    print_ai_warning()
    try:
        if options.list_backups:
            return run_list_backups()
        if options.do_continue:
            return run_continue(options)
        if options.do_restore:
            return run_restore(options)
        if not options.from_path or not options.to_path:
            parser.error("--from and --to are required")
        return run_rename(options)
    except KeyboardInterrupt:
        log("error", "Interrupted")
        print_stopped_help()
        return 1
    except Exception as error:
        log("error", str(error))
        return 1
