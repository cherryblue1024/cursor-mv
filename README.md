# cursor-mv

This program is AI-generated. It moves folders and rewrites Cursor's local data. Review the code before you run it. There is no warranty that it is correct.

Move a project folder and keep Cursor chats attached to the new path.

After a plain `mv` in Finder or the terminal, Cursor still looks up the workspace and chats by the old path, so those conversations disappear from the sidebar. This command rewrites Cursor's local data while moving the folder, so the chats follow the new path.

Requires Python 3.10+. It targets Cursor's data directories on macOS.

## Install

From this repo:

```bash
pipx install .
```

Or with pip, for a normal or editable install:

```bash
pip install .
pip install -e .
```

From source without installing:

```bash
python3 -m cursor_mv --from old-name --to new-name
```

## Usage

Quit Cursor completely (including the menu-bar process), then run:

```bash
cursor-mv --from old-name --to new-name
```

`--from` and `--to` accept a relative path or `~`. Both are resolved against the current working directory. The command prints the absolute paths and a short summary, then waits for `y` before writing. The destination must not already exist.

```text
[cursor-mv] warning: This program is AI-generated. It moves folders and rewrites Cursor's local data.
[cursor-mv] warning: Review the code before use. You run it at your own risk.
[cursor-mv] plan: /Users/you/code/old-name -> /Users/you/code/new-name
[cursor-mv] discover: 3 conversation(s) on origin workspace

About to move the folder and reattach Cursor chats.
  from: /Users/you/code/old-name
  to:   /Users/you/code/new-name
  mode: rename
  conversations: 3

Do not interrupt this command after you continue.
If it stops midway, run cursor-mv --continue to finish,
or cursor-mv --restore to put the folder and Cursor chats back.

Proceed? [y/N]
```

`--yes` skips that prompt. If stdin is not a terminal and `--yes` is not passed, the command exits without writing.

After you continue, a terminal shows a progress bar:

```text
[cursor-mv] [######----]  48%  Moving project folder (120/250 files)
```

If stdout is not a terminal, each stage is one log line instead.

Print the resolved paths and the plan without writing anything:

```bash
cursor-mv --from old-name --to new-name --dry-run
```

If the folder was already renamed by hand, only remap Cursor's chats:

```bash
cursor-mv --repair --from old-name --to new-name
```

`--repair` requires the destination folder to already exist. It does not move the project itself.

## If the command stops

The move command stops if you press Ctrl+C, if a write fails, or if the process is killed. It leaves a record of the last finished stage. Then use one of these:

```bash
cursor-mv --continue
```

Finish the unfinished move. The folder and chats end up on the new path.

```bash
cursor-mv --restore
```

Put the folder and Cursor chats back on the old path.

Neither command needs `--from` or `--to`. If more than one unfinished move is recorded, pass `--backup` with that backup directory.

`--repair` is not either of those. It only remaps chats after you already moved the folder yourself.

## What it changes

By default it writes a backup first, then:

1. Moves the project folder from `--from` to `--to`. Across volumes it copies into a staging folder. The original stays in place until Cursor's records have been updated, then it is removed. The folder birthtime may change.
2. Renames the path-encoded project directory under `~/.cursor/projects/` (this holds agent transcripts).
3. Copies the matching workspace under `~/Library/Application Support/Cursor/User/workspaceStorage/` to the new workspace id and rewrites `workspace.json`.
4. Rewrites the global database `globalStorage/state.vscdb`: composer headers, ItemTable rows, and conversation blobs that store the path or workspace id. Conversation IDs and each conversation's Archived state are checked before the database transaction commits.
5. Rewrites recent-folder paths in `globalStorage/storage.json`.

Path replacement matches the full path. Renaming `/tmp/code/A` to `/tmp/code/BBB` does not touch `/tmp/code/A-other`.

Backups are written to:

```text
~/Library/Application Support/cursor-mv/backups/
```

List every backup, its stage, and the size of each file or folder:

```bash
cursor-mv --backups
```

The project folder and Cursor data are copied normally. SQLite files are backed up with SQLite's online backup API so committed WAL data is included. The workspace database copies receive a SQLite integrity check. Other files use standard file copying; the tool does not hash every file or duplicate the whole project as a backup.

`--skip-backup` remains accepted for command-line compatibility, but a real move rejects it. A backup is needed to restore Cursor's records if an update stops midway. The process check uses the standard `pgrep` command; the script does not use macOS-specific system APIs.

## Tests

Tests use a fake Cursor data root in a temporary directory. They do not touch the real Cursor config on this machine:

```bash
python3 -m unittest test_cursor_mv.py
```
