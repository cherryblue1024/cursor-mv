"""Log lines, progress bar, and confirmation text."""

from __future__ import annotations

import sys
import time

STEP_BACKUP = "Backing up"
STEP_MOVE = "Moving project folder"
STEP_PROJECT = "Renaming Cursor project data"
STEP_WORKSPACE = "Copying workspace storage"
STEP_CHATS = "Rewriting chats"
STEP_CHECK = "Checking result"
STEP_LOG = {
    STEP_BACKUP: "backup",
    STEP_MOVE: "repo",
    STEP_PROJECT: "cursor-projects",
    STEP_WORKSPACE: "workspace-storage",
    STEP_CHATS: "global-storage",
    STEP_CHECK: "verify",
}

AI_WARNING_LINES = (
    "This program is AI-generated. It moves folders and rewrites Cursor's local data.",
    "Review the code before use. You run it at your own risk.",
)


def log(step: str, message: str) -> None:
    print(f"[cursor-mv] {step}: {message}", flush=True)


def print_ai_warning() -> None:
    for line in AI_WARNING_LINES:
        log("warning", line)


def print_stopped_help() -> None:
    log("next", "Run cursor-mv --continue to finish,")
    log("next", "or cursor-mv --restore to put the folder and Cursor chats back.")


class ProgressBar:
    def __init__(self, steps: list[str]) -> None:
        self.steps = steps or [STEP_CHECK]
        self.index = 0
        self.label = self.steps[0]
        self.detail = ""
        self.step_total = 1
        self.done = 0
        self.tty = sys.stdout.isatty()
        self._last = 0.0
        self._drawn = False

    def start(self, name: str, total: int = 1) -> None:
        if name in self.steps:
            self.index = self.steps.index(name)
        self.label = name
        self.step_total = max(total, 1)
        self.done = 0
        self.detail = ""
        if self.tty:
            self._draw(force=True)
        else:
            log(STEP_LOG.get(name, "step"), name)

    def update(self, done: int, detail: str = "") -> None:
        self.done = done
        self.detail = detail
        if self.tty:
            self._draw(force=False)

    def close(self) -> None:
        if self.tty and self._drawn:
            print(flush=True)
            self._drawn = False

    def _percent(self) -> int:
        fraction = min(self.done / self.step_total, 1.0)
        raw = ((self.index + fraction) / len(self.steps)) * 100
        return min(int(raw), 100)

    def _draw(self, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._last < 0.1:
            return
        self._last = now
        pct = self._percent()
        filled = min(pct // 10, 10)
        bar = "#" * filled + "-" * (10 - filled)
        extra = f" {self.detail}" if self.detail else ""
        line = f"[cursor-mv] [{bar}] {pct:3d}%  {self.label}{extra}"
        print("\r" + line + "    ", end="", flush=True)
        self._drawn = True


def planned_steps(repair: bool, skip_backup: bool, stage: str | None = None) -> list[str]:
    steps: list[str] = []
    if not skip_backup:
        steps.append(STEP_BACKUP)
    if not repair:
        steps.append(STEP_MOVE)
    steps.extend([STEP_PROJECT, STEP_WORKSPACE, STEP_CHATS, STEP_CHECK])
    if stage is None or stage == "backup":
        start = STEP_MOVE if not skip_backup and not repair else (STEP_MOVE if not repair else STEP_PROJECT)
        if stage == "backup":
            if start in steps:
                return steps[steps.index(start) :]
            return steps
        return steps
    if stage in {"copying", "deleting_source"}:
        start = STEP_MOVE if STEP_MOVE in steps else STEP_PROJECT
        return steps[steps.index(start) :]
    if stage == "cursor_update":
        return steps[steps.index(STEP_PROJECT) :]
    return steps


def print_summary(
    from_path: str,
    to_path: str,
    repair: bool,
    conversations: int,
    dry_run: bool,
    skip_backup: bool,
) -> None:
    print(flush=True)
    print("About to move the folder and reattach Cursor chats.", flush=True)
    print(f"  from: {from_path}", flush=True)
    print(f"  to:   {to_path}", flush=True)
    print(f"  mode: {'repair' if repair else 'rename'}", flush=True)
    print(f"  conversations: {conversations}", flush=True)
    if not dry_run:
        print(flush=True)
        print("Do not interrupt this command after you continue.", flush=True)
        print("If it stops midway, run cursor-mv --continue to finish,", flush=True)
        print("or cursor-mv --restore to put the folder and Cursor chats back.", flush=True)
        if skip_backup:
            print(flush=True)
            print("This run will not copy Cursor data first.", flush=True)
            print("After chats are rewritten, --restore cannot put the database back,", flush=True)
            print("and --continue cannot safely resume a half-rewritten database.", flush=True)
    print(flush=True)


def confirm_write(yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise RuntimeError("Refusing to write without confirmation. Re-run with --yes, or in a terminal.")
    answer = input("Proceed? [y/N] ").strip().lower()
    if answer in {"y", "yes"}:
        return True
    log("cancel", "No files were written")
    return False
