#!/usr/bin/env python3
"""Tests for cursor_mv. Uses a fake Cursor data root only."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import cursor_mv as cr
from cursor_mv.backup import sqlite_snapshot


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def header_value(composer_id: str, workspace_id: str, folder: str, name: str) -> str:
    return json.dumps(
        {
            "type": "head",
            "composerId": composer_id,
            "name": name,
            "isDraft": False,
            "workspaceIdentifier": {
                "id": workspace_id,
                "uri": {
                    "$mid": 1,
                    "fsPath": folder,
                    "external": cr.to_file_uri(folder),
                    "path": folder,
                    "scheme": "file",
                },
            },
        },
        ensure_ascii=False,
    )


class CursorMvTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.home = self.root / "home"
        self.projects_root = self.root / "code"
        self.user_dir = self.home / "Library" / "Application Support" / "Cursor" / "User"
        self.projects_dir = self.home / ".cursor" / "projects"
        self.backup_dir = self.home / "Library" / "Application Support" / "cursor-mv" / "backups"
        (self.user_dir / "globalStorage").mkdir(parents=True)
        (self.user_dir / "workspaceStorage").mkdir(parents=True)
        self.projects_dir.mkdir(parents=True)
        self.projects_root.mkdir(parents=True)
        self.env = {
            "CURSOR_MV_HOME": str(self.home),
            "CURSOR_MV_USER_DIR": str(self.user_dir),
            "CURSOR_MV_PROJECTS_DIR": str(self.projects_dir),
            "CURSOR_MV_BACKUP_DIR": str(self.backup_dir),
            "CURSOR_MV_SKIP_PROCESS_CHECK": "1",
        }
        self.env_patch = mock.patch.dict(os.environ, self.env, clear=False)
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmpdir.cleanup()

    def seed_project(self, name: str = "A") -> tuple[Path, str, str]:
        folder = (self.projects_root / name).resolve()
        folder.mkdir()
        (folder / "main.py").write_text("print('ok')\n", encoding="utf-8")
        workspace_id = cr.compute_workspace_id(str(folder))
        ws_dir = self.user_dir / "workspaceStorage" / workspace_id
        ws_dir.mkdir()
        write_json(ws_dir / "workspace.json", {"folder": cr.to_file_uri(str(folder))})
        workspace_db = sqlite3.connect(str(ws_dir / "state.vscdb"))
        workspace_db.execute("CREATE TABLE workspace_state (key TEXT PRIMARY KEY, value TEXT)")
        workspace_db.execute("INSERT INTO workspace_state VALUES ('editor', 'preserve')")
        workspace_db.commit()
        workspace_db.close()
        project_meta = self.projects_dir / cr.encode_project_dir(str(folder))
        (project_meta / "agent-transcripts").mkdir(parents=True)
        (project_meta / "agent-transcripts" / "chat.jsonl").write_text("{}\n", encoding="utf-8")

        composer_id = "11111111-1111-1111-1111-111111111111"
        db_path = self.user_dir / "globalStorage" / "state.vscdb"
        db = sqlite3.connect(str(db_path))
        db.executescript(
            """
            CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE composerHeaders (
                composerId TEXT PRIMARY KEY,
                workspaceId TEXT,
                createdAt INTEGER,
                lastUpdatedAt INTEGER,
                isArchived INTEGER,
                isSubagent INTEGER,
                recency INTEGER,
                checkpointAt INTEGER,
                value TEXT,
                subagentTypeName TEXT
            );
            """
        )
        db.execute(
            "INSERT INTO composerHeaders (composerId, workspaceId, value) VALUES (?, ?, ?)",
            (composer_id, workspace_id, header_value(composer_id, workspace_id, str(folder), "keep going")),
        )
        db.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            (
                "glass.localAgentProjects.v1",
                json.dumps(
                    [
                        {
                            "id": "proj-1",
                            "name": name,
                            "workspace": {
                                "id": workspace_id,
                                "uri": {
                                    "fsPath": str(folder),
                                    "external": cr.to_file_uri(str(folder)),
                                    "path": str(folder),
                                    "scheme": "file",
                                },
                            },
                        },
                        {
                            "id": "proj-2",
                            "name": "Custom Title",
                            "workspace": {
                                "id": "other-id",
                                "uri": {
                                    "fsPath": str(self.projects_root / f"{name}-other"),
                                    "external": cr.to_file_uri(str(self.projects_root / f"{name}-other")),
                                    "path": str(self.projects_root / f"{name}-other"),
                                    "scheme": "file",
                                },
                            },
                        },
                    ]
                ),
            ),
        )
        db.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            (
                "history.recentlyOpenedPathsList",
                json.dumps({"entries": [{"folderUri": cr.to_file_uri(str(folder))}] }),
            ),
        )
        db.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            (
                f"cursor/glass.tabs.v2/{workspace_id}/state.json",
                json.dumps({"workspaceId": workspace_id, "path": str(folder)}),
            ),
        )
        db.execute(
            "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
            (
                f"composerData:{composer_id}",
                json.dumps({"composerId": composer_id, "root": str(folder), "text": "hello"}),
            ),
        )
        db.execute(
            "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
            ("agentKv:blob:keep-me", json.dumps({"root": str(folder)})),
        )
        db.commit()
        db.close()

        write_json(
            self.user_dir / "globalStorage" / "storage.json",
            {
                "backupWorkspaces": {"folders": [{"folderUri": cr.to_file_uri(str(folder))}]},
                "windowsState": {"lastActiveWindow": {"folder": cr.to_file_uri(str(folder))}},
            },
        )
        return folder, workspace_id, composer_id

    def test_encode_project_dir(self) -> None:
        self.assertEqual(cr.encode_project_dir("/Users/cherry/2026/ai"), "Users-cherry-2026-ai")

    def test_workspace_id_matches_rounded_birthtime_formula(self) -> None:
        folder = self.projects_root / "hash-me"
        folder.mkdir()
        expected = cr.workspace_id_for(str(folder), cr.birthtime_ms(str(folder)))
        self.assertEqual(cr.compute_workspace_id(str(folder)), expected)
        self.assertEqual(len(expected), 32)

    def test_prefix_safe_path_replace(self) -> None:
        text = "/tmp/code/A and /tmp/code/A-other and file:///tmp/code/A"
        ctx = cr.build_context("/tmp/code/A", "/tmp/code/BBB", "oldid", "newid", "/tmp")
        rewritten = cr.replace_paths(text, ctx)
        self.assertIn("/tmp/code/BBB", rewritten)
        self.assertIn("/tmp/code/A-other", rewritten)
        self.assertNotIn("/tmp/code/BBB-other", rewritten)

    def test_rename_keeps_conversation_on_new_folder(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        code = cr.main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 0)
        self.assertFalse(folder.exists())
        self.assertTrue((dest / "main.py").is_file())
        self.assertTrue((self.projects_dir / cr.encode_project_dir(str(dest)) / "agent-transcripts" / "chat.jsonl").is_file())
        self.assertFalse((self.projects_dir / cr.encode_project_dir(str(folder))).exists())

        new_ws = cr.compute_workspace_id(str(dest))
        ws_json = json.loads((self.user_dir / "workspaceStorage" / new_ws / "workspace.json").read_text())
        self.assertEqual(ws_json["folder"], cr.to_file_uri(str(dest)))
        self.assertTrue((self.user_dir / "workspaceStorage" / old_ws).is_dir())

        db = sqlite3.connect(str(self.user_dir / "globalStorage" / "state.vscdb"))
        row = db.execute(
            "SELECT workspaceId, value FROM composerHeaders WHERE composerId = ?",
            (composer_id,),
        ).fetchone()
        self.assertEqual(row[0], new_ws)
        header = json.loads(row[1])
        self.assertEqual(header["workspaceIdentifier"]["id"], new_ws)
        self.assertEqual(header["workspaceIdentifier"]["uri"]["fsPath"], str(dest))
        self.assertEqual(header["name"], "keep going")

        projects = json.loads(
            db.execute("SELECT value FROM ItemTable WHERE key = 'glass.localAgentProjects.v1'").fetchone()[0]
        )
        self.assertEqual(projects[0]["name"], "A")
        self.assertEqual(projects[0]["workspace"]["id"], new_ws)
        self.assertEqual(projects[0]["workspace"]["uri"]["fsPath"], str(dest))
        self.assertEqual(projects[1]["name"], "Custom Title")
        self.assertEqual(projects[1]["workspace"]["uri"]["fsPath"], str(self.projects_root / "A-other"))

        tab_key = f"cursor/glass.tabs.v2/{new_ws}/state.json"
        self.assertIsNotNone(db.execute("SELECT value FROM ItemTable WHERE key = ?", (tab_key,)).fetchone())
        old_tab = f"cursor/glass.tabs.v2/{old_ws}/state.json"
        self.assertIsNone(db.execute("SELECT value FROM ItemTable WHERE key = ?", (old_tab,)).fetchone())

        blob = json.loads(
            db.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (f"composerData:{composer_id}",)).fetchone()[0]
        )
        self.assertEqual(blob["root"], str(dest))
        leftover = json.loads(db.execute("SELECT value FROM cursorDiskKV WHERE key = 'agentKv:blob:keep-me'").fetchone()[0])
        self.assertEqual(leftover["root"], str(folder))
        db.close()

        storage = json.loads((self.user_dir / "globalStorage" / "storage.json").read_text())
        self.assertEqual(storage["backupWorkspaces"]["folders"][0]["folderUri"], cr.to_file_uri(str(dest)))
        self.assertEqual(cr.count_composers(self.user_dir / "globalStorage" / "state.vscdb", new_ws), 1)

    def test_archive_and_conversation_state_are_preserved_per_chat(self) -> None:
        folder, old_ws, main_id = self.seed_project("A")
        archived_id = "22222222-2222-2222-2222-222222222222"
        subagent_id = "33333333-3333-3333-3333-333333333333"
        db_path = self.user_dir / "globalStorage" / "state.vscdb"
        db = sqlite3.connect(str(db_path))
        db.execute(
            "UPDATE composerHeaders SET createdAt=10,lastUpdatedAt=20,isArchived=0,isSubagent=0,recency=30,checkpointAt=40 WHERE composerId=?",
            (main_id,),
        )
        db.execute(
            "INSERT INTO composerHeaders (composerId,workspaceId,createdAt,lastUpdatedAt,isArchived,isSubagent,recency,checkpointAt,value,subagentTypeName) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (archived_id, old_ws, 11, 21, 1, 0, 31, 41, header_value(archived_id, old_ws, str(folder), "Archived title"), None),
        )
        db.execute(
            "INSERT INTO composerHeaders (composerId,workspaceId,createdAt,lastUpdatedAt,isArchived,isSubagent,recency,checkpointAt,value,subagentTypeName) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (subagent_id, old_ws, 12, 22, 0, 1, 32, 42, header_value(subagent_id, old_ws, str(folder), "Subagent title"), "reviewer"),
        )
        db.execute(
            "INSERT INTO cursorDiskKV (key,value) VALUES (?,?)",
            (f"composerData:{archived_id}", json.dumps({"root": str(folder), "text": f"historical path {folder}"})),
        )
        db.commit()
        columns = "composerId,createdAt,lastUpdatedAt,isArchived,isSubagent,recency,checkpointAt,subagentTypeName"
        before = db.execute(f"SELECT {columns} FROM composerHeaders ORDER BY composerId").fetchall()
        db.close()

        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(cr.main(["--from", str(folder), "--to", str(dest), "--yes"]), 0)
        new_ws = cr.compute_workspace_id(str(dest))
        db = sqlite3.connect(str(db_path))
        after = db.execute(f"SELECT {columns} FROM composerHeaders ORDER BY composerId").fetchall()
        self.assertEqual(after, before)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM composerHeaders WHERE workspaceId=?", (new_ws,)).fetchone()[0],
            3,
        )
        data = json.loads(db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (f"composerData:{archived_id}",)).fetchone()[0])
        self.assertEqual(data["root"], str(dest))
        self.assertEqual(data["text"], f"historical path {folder}")
        db.close()

    def test_corrupt_global_database_stops_before_moving_project(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        (self.user_dir / "globalStorage" / "state.vscdb").write_bytes(b"not a sqlite database")
        dest = (self.projects_root / "BBB").resolve()
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("integrity check failed", out)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())

    def test_existing_destination_workspace_storage_stops_before_move(self) -> None:
        folder, old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        workspace_id = cr.workspace_id_for(str(dest), cr.birthtime_ms(str(folder)))
        workspace_dest = self.user_dir / "workspaceStorage" / workspace_id
        workspace_dest.mkdir()
        write_json(workspace_dest / "workspace.json", {"folder": cr.to_file_uri(str(dest))})
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("Destination workspace storage already exists", out)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())
        self.assertEqual(self.composer_workspace("11111111-1111-1111-1111-111111111111"), old_ws)

    def test_sqlite_snapshot_includes_committed_wal_data(self) -> None:
        db_path = self.user_dir / "globalStorage" / "state.vscdb"
        writer = sqlite3.connect(str(db_path))
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE wal_probe (value TEXT)")
        writer.execute("INSERT INTO wal_probe VALUES ('committed-in-wal')")
        writer.commit()
        self.assertTrue(Path(str(db_path) + "-wal").exists())
        snapshot = self.root / "snapshot.vscdb"
        sqlite_snapshot(db_path, snapshot)
        snapshot_db = sqlite3.connect(str(snapshot))
        result = snapshot_db.execute("SELECT value FROM wal_probe").fetchone()
        snapshot_db.close()
        self.assertEqual(result[0], "committed-in-wal")
        writer.close()

    def test_destination_exists_is_rejected(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        dest.mkdir()
        code = cr.main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 1)
        self.assertTrue(folder.exists())

    def test_dry_run_does_not_write(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        before_db = (self.user_dir / "globalStorage" / "state.vscdb").read_bytes()
        code = cr.main(["--from", str(folder), "--to", str(dest), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())
        self.assertEqual((self.user_dir / "globalStorage" / "state.vscdb").read_bytes(), before_db)
        db = sqlite3.connect(str(self.user_dir / "globalStorage" / "state.vscdb"))
        workspace_id = db.execute(
            "SELECT workspaceId FROM composerHeaders WHERE composerId = ?",
            (composer_id,),
        ).fetchone()[0]
        db.close()
        self.assertEqual(workspace_id, old_ws)

    def test_repair_after_manual_rename(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        folder.rename(dest)
        code = cr.main(["--repair", "--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 0)
        new_ws = cr.compute_workspace_id(str(dest))
        db = sqlite3.connect(str(self.user_dir / "globalStorage" / "state.vscdb"))
        workspace_id = db.execute(
            "SELECT workspaceId FROM composerHeaders WHERE composerId = ?",
            (composer_id,),
        ).fetchone()[0]
        db.close()
        self.assertEqual(workspace_id, new_ws)
        self.assertNotEqual(workspace_id, old_ws)

    def test_relative_from_resolves_to_absolute_folder(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        cwd = Path.cwd()
        try:
            os.chdir(self.projects_root)
            code = cr.main(["--from", "A", "--to", "BBB", "--yes"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertFalse(folder.exists())
        self.assertTrue((dest / "main.py").is_file())

    def test_declining_confirmation_leaves_folder_in_place(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        with (
            mock.patch.object(sys.stdin, "isatty", return_value=True),
            mock.patch("builtins.input", return_value="n"),
        ):
            code = cr.main(["--from", str(folder), "--to", str(dest)])
        self.assertEqual(code, 1)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())

    def test_cursor_running_is_skipped_in_isolated_data(self) -> None:
        self.assertFalse(cr.cursor_is_running())

    def run_main(self, args: list[str]) -> tuple[int, str]:
        buf = StringIO()
        with redirect_stdout(buf):
            code = cr.main(args)
        return code, buf.getvalue()

    def latest_backup(self) -> Path:
        dirs = sorted(self.backup_dir.glob("cursor-mv-backup-*"), key=lambda item: item.name)
        self.assertTrue(dirs)
        return dirs[-1]

    def write_manifest(self, backup_dir: Path, payload: dict) -> None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / "manifest.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def composer_workspace(self, composer_id: str) -> str:
        db = sqlite3.connect(str(self.user_dir / "globalStorage" / "state.vscdb"))
        row = db.execute(
            "SELECT workspaceId FROM composerHeaders WHERE composerId = ?",
            (composer_id,),
        ).fetchone()
        db.close()
        assert row is not None
        return row[0]

    def test_ai_warning_printed_except_on_help(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        _code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--dry-run"])
        self.assertIn("This program is AI-generated", out)
        self.assertIn("You run it at your own risk", out)
        buf = StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit):
            cr.main(["--help"])
        self.assertNotIn("AI-generated", buf.getvalue())

    def test_summary_warns_unless_dry_run(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        _code, dry = self.run_main(["--from", str(folder), "--to", str(dest), "--dry-run"])
        self.assertNotIn("Do not interrupt", dry)
        self.assertNotIn("cursor-mv --continue", dry)
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 0)
        self.assertIn("Do not interrupt this command after you continue.", out)
        self.assertIn("cursor-mv --continue", out)
        self.assertIn("cursor-mv --restore", out)

    def test_skip_backup_is_rejected_before_mutation(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes", "--skip-backup"])
        self.assertEqual(code, 1)
        self.assertIn("Strict migration requires a backup", out)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())

    def test_non_tty_success_logs_stages_without_progress_bar(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertFalse(sys.stdout.isatty())
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 0)
        self.assertNotIn("\r", out)
        self.assertIn("Backing up", out)
        self.assertIn("Moving project folder", out)
        self.assertIn("Rewriting chats", out)

    def test_default_backup_copies_cursor_data(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(cr.main(["--from", str(folder), "--to", str(dest), "--yes"]), 0)
        backup = self.latest_backup()
        manifest = json.loads((backup / "manifest.json").read_text())
        self.assertEqual(manifest["stage"], "done")
        self.assertTrue((backup / "globalStorage-state.vscdb").is_file())
        self.assertTrue((backup / "storage.json").is_file())
        self.assertFalse((backup / "project-directory").exists())
        self.assertTrue((backup / f"workspaceStorage-{manifest['old_workspace_id']}").is_dir())
        self.assertEqual(manifest["verification"]["complete"], True)

    def test_unfinished_move_rejects_a_new_from_to(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        with mock.patch("cursor_mv.ops.patch_global_storage", side_effect=KeyboardInterrupt):
            code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("cursor-mv --continue", out)
        other = (self.projects_root / "CCC").resolve()
        code, out = self.run_main(["--from", str(dest), "--to", str(other), "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("unfinished move", out)
        self.assertTrue(dest.exists())
        self.assertFalse(other.exists())

    def _interrupt_cross_volume_copy(self, folder: Path, dest: Path) -> int:
        original_rename = Path.rename
        original_copytree = shutil.copytree

        def rename(self: Path, target: Path) -> Path:
            if Path(self) == folder:
                raise OSError(errno.EXDEV, "Cross-device link")
            return original_rename(self, target)

        def copytree(src: str | os.PathLike[str], dest_path: str | os.PathLike[str], *args: object, **kwargs: object):
            dest_as_path = Path(dest_path)
            if dest_as_path.name.endswith(".cursor-mv-partial"):
                dest_as_path.mkdir(parents=True, exist_ok=True)
                (dest_as_path / "partial.txt").write_text("partial", encoding="utf-8")
                raise KeyboardInterrupt
            return original_copytree(src, dest_path, *args, **kwargs)

        with mock.patch.object(Path, "rename", rename), mock.patch("shutil.copytree", copytree):
            return cr.main(["--from", str(folder), "--to", str(dest), "--yes"])

    def test_copying_interrupt_then_continue_finishes(self) -> None:
        folder, _old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(self._interrupt_cross_volume_copy(folder, dest), 1)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())
        self.assertFalse(cr.staging_path(dest).exists())
        self.assertEqual(cr.main(["--continue"]), 0)
        self.assertFalse(folder.exists())
        self.assertTrue((dest / "main.py").is_file())
        self.assertFalse(cr.staging_path(dest).exists())
        self.assertEqual(self.composer_workspace(composer_id), cr.compute_workspace_id(str(dest)))

    def test_copying_interrupt_then_restore_keeps_origin(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(self._interrupt_cross_volume_copy(folder, dest), 1)
        self.assertEqual(cr.main(["--restore"]), 0)
        self.assertTrue((folder / "main.py").is_file())
        self.assertFalse(dest.exists())
        self.assertFalse(cr.staging_path(dest).exists())
        self.assertEqual(self.composer_workspace(composer_id), old_ws)

    def _interrupt_deleting_source(self, folder: Path, dest: Path) -> int:
        original_rename = Path.rename
        original_rmtree = shutil.rmtree

        def rename(self: Path, target: Path) -> Path:
            if Path(self) == folder:
                raise OSError(errno.EXDEV, "Cross-device link")
            return original_rename(self, target)

        def rmtree(path: str | os.PathLike[str], *args: object, **kwargs: object) -> None:
            if Path(path) == folder:
                leftover = Path(path) / "gone.txt"
                leftover.write_text("x", encoding="utf-8")
                (Path(path) / "main.py").unlink()
                raise KeyboardInterrupt
            return original_rmtree(path, *args, **kwargs)

        with mock.patch.object(Path, "rename", rename), mock.patch("shutil.rmtree", rmtree):
            return cr.main(["--from", str(folder), "--to", str(dest), "--yes"])

    def test_deleting_source_interrupt_then_continue(self) -> None:
        folder, _old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(self._interrupt_deleting_source(folder, dest), 1)
        self.assertTrue(dest.is_dir())
        self.assertTrue((dest / "main.py").is_file())
        self.assertTrue(folder.exists())
        self.assertFalse((folder / "main.py").exists())
        self.assertEqual(cr.main(["--continue"]), 0)
        self.assertFalse(folder.exists())
        self.assertTrue((dest / "main.py").is_file())
        self.assertEqual(self.composer_workspace(composer_id), cr.compute_workspace_id(str(dest)))

    def test_deleting_source_interrupt_then_restore(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        self.assertEqual(self._interrupt_deleting_source(folder, dest), 1)
        self.assertEqual(cr.main(["--restore"]), 0)
        self.assertTrue((folder / "main.py").is_file())
        self.assertFalse(dest.exists())
        self.assertEqual(self.composer_workspace(composer_id), old_ws)

    def test_cursor_update_interrupt_then_continue(self) -> None:
        folder, _old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        with mock.patch("cursor_mv.ops.patch_global_storage", side_effect=KeyboardInterrupt):
            self.assertEqual(cr.main(["--from", str(folder), "--to", str(dest), "--yes"]), 1)
        self.assertTrue(dest.exists())
        self.assertFalse(folder.exists())
        self.assertEqual(cr.main(["--continue"]), 0)
        self.assertTrue((dest / "main.py").is_file())
        self.assertEqual(self.composer_workspace(composer_id), cr.compute_workspace_id(str(dest)))

    def test_cursor_update_interrupt_then_restore(self) -> None:
        folder, old_ws, composer_id = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        with mock.patch("cursor_mv.ops.patch_global_storage", side_effect=KeyboardInterrupt):
            self.assertEqual(cr.main(["--from", str(folder), "--to", str(dest), "--yes"]), 1)
        self.assertEqual(cr.main(["--restore"]), 0)
        self.assertTrue((folder / "main.py").is_file())
        self.assertFalse(dest.exists())
        self.assertEqual(self.composer_workspace(composer_id), old_ws)

    def test_skip_backup_cannot_start_or_leave_an_unfinished_move(self) -> None:
        folder, _old_ws, _cid = self.seed_project("A")
        dest = (self.projects_root / "BBB").resolve()
        code, out = self.run_main(["--from", str(folder), "--to", str(dest), "--yes", "--skip-backup"])
        self.assertEqual(code, 1)
        self.assertIn("Strict migration requires a backup", out)
        self.assertTrue(folder.exists())
        self.assertFalse(dest.exists())
        code, out = self.run_main(["--continue"])
        self.assertEqual(code, 1)
        self.assertIn("No backup records", out)
        code, out = self.run_main(["--restore"])
        self.assertEqual(code, 1)
        self.assertIn("No backup records", out)

    def test_backups_lists_records_and_sizes(self) -> None:
        older = self.backup_dir / "cursor-mv-backup-20261011-010000"
        newer = self.backup_dir / "cursor-mv-backup-20261012-020000"
        self.write_manifest(
            older,
            {"from_path": "/old/a", "to_path": "/old/b", "stage": "done", "mode": "rename"},
        )
        (older / "storage.json").write_text("x" * 40, encoding="utf-8")
        self.write_manifest(
            newer,
            {"from_path": "/new/a", "to_path": "/new/b", "stage": "copying", "mode": "rename"},
        )
        db = newer / "globalStorage-state.vscdb"
        db.write_bytes(b"d" * 2048)
        nested = newer / "workspaceStorage-abc"
        nested.mkdir()
        (nested / "state.vscdb").write_bytes(b"w" * 512)
        code, out = self.run_main(["--backups"])
        self.assertEqual(code, 0)
        self.assertLess(out.index("cursor-mv-backup-20261012-020000"), out.index("cursor-mv-backup-20261011-010000"))
        self.assertIn("copying", out)
        self.assertIn("done", out)
        self.assertIn(str(newer), out)
        self.assertIn("/new/a", out)
        self.assertIn("globalStorage-state.vscdb", out)
        self.assertIn("workspaceStorage-abc", out)
        self.assertIn(cr.format_size(2048), out)
        self.assertIn(cr.format_size(512), out)

    def test_backups_empty_directory(self) -> None:
        code, out = self.run_main(["--backups"])
        self.assertEqual(code, 0)
        self.assertIn("No backup records", out)


if __name__ == "__main__":
    unittest.main()
