"""Copy, size, staging, and atomic writes."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from cursor_mv.display import ProgressBar

STAGING_SUFFIX = ".cursor-mv-partial"


def count_files(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        return 1
    total = 0
    for _root, _dirs, files in os.walk(path, followlinks=False):
        total += len(files)
    return total


def path_size(path: Path) -> int:
    try:
        info = path.lstat()
    except OSError:
        return 0
    if stat.S_ISLNK(info.st_mode) or stat.S_ISREG(info.st_mode):
        return info.st_size
    if not path.is_dir():
        return info.st_size
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            child = Path(root) / name
            try:
                total += child.lstat().st_size
            except OSError:
                continue
    return total


def format_size(num: int) -> str:
    if num < 1024:
        return f"{num} B"
    value = float(num)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} GB"


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.cursor-mv-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def copy_tree_progress(
    src: Path,
    dest: Path,
    progress: ProgressBar | None = None,
    counter: list[int] | None = None,
) -> None:
    tally = counter if counter is not None else [0]

    def copy_fn(source: str, target: str) -> str:
        shutil.copy2(source, target)
        tally[0] += 1
        if progress is not None:
            progress.update(tally[0], f"({tally[0]}/{progress.step_total} files)")
        return target

    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dest, symlinks=True, copy_function=copy_fn)
    else:
        shutil.copy2(src, dest)
        tally[0] += 1
        if progress is not None:
            progress.update(tally[0], f"({tally[0]}/{progress.step_total} files)")


def copy_path(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=False)
    else:
        shutil.copy2(src, dest)


def staging_path(to_path: Path) -> Path:
    return to_path.parent / f".{to_path.name}{STAGING_SUFFIX}"


def remove_path(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
