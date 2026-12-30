import grp
import json
import os
import pwd
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from households import backup as backup_module
from households.backup import (
    ENVELOPE_MAGIC,
    BackupError,
    check_health,
    create_backup,
    load_manifest,
    prune_backups,
    utc_now,
)

BASE_DIR = Path(__file__).resolve().parents[2]


def create_fixture_db(path):
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA user_version = 7")
        connection.execute(
            "CREATE TABLE household (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE task ("
            "id INTEGER PRIMARY KEY, "
            "household_id INTEGER NOT NULL REFERENCES household(id), "
            "name TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE django_migrations ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "app TEXT NOT NULL, name TEXT NOT NULL, applied TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO household (name) VALUES ('Test household')")
        connection.execute(
            "INSERT INTO task (household_id, name) VALUES (1, 'Care task')"
        )
        connection.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('households', '0001_initial', '2026-01-01T00:00:00Z')"
        )
        connection.commit()
    finally:
        connection.close()


class BackupToolTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="homecycle-backup-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.db_path = self.root / "live.sqlite3"
        create_fixture_db(self.db_path)
        self.backup_dir = self.root / "backups"
        self.backup_dir.mkdir(mode=0o700)
        os.chmod(self.backup_dir, 0o700)
        self.key_path = self.root / "backup.key"
        self.key_path.write_text(secrets.token_hex(32) + "\n", encoding="utf-8")
        os.chmod(self.key_path, 0o600)

    def run_backup(self, **options):
        output = StringIO()
        call_command(
            "homecycle_backup",
            database=str(options.pop("database", self.db_path)),
            backup_dir=str(options.pop("backup_dir", self.backup_dir)),
            key_file=str(options.pop("key_file", self.key_path)),
            stdout=output,
            **options,
        )
        return json.loads(output.getvalue())

    def run_restore(
        self,
        backup_file,
        manifest,
        *,
        database,
        key_file=None,
        force=False,
        owner=None,
        group=None,
    ):
        output = StringIO()
        call_command(
            "homecycle_restore",
            backup_file=str(backup_file),
            manifest=str(manifest),
            key_file=str(key_file or self.key_path),
            database=str(database),
            force=force,
            owner=owner,
            group=group,
            stdout=output,
        )
        return json.loads(output.getvalue())

    def run_health(self, *, database=None, backup_dir=None, key_file=None, **options):
        output = StringIO()
        kwargs = {
            "database": str(database or self.db_path),
            "backup_dir": str(backup_dir or self.backup_dir),
            "stdout": output,
        }
        if key_file is not None:
            kwargs["key_file"] = str(key_file)
        kwargs.update(options)
        try:
            call_command("homecycle_health", **kwargs)
        except SystemExit as exc:
            exit_code = exc.code
        else:
            exit_code = 0
        return exit_code, json.loads(output.getvalue())

    def test_backup_restore_roundtrip_and_manifest_security(self):
        original_db = self.db_path.read_bytes()
        summary = self.run_backup()
        self.assertEqual(summary["status"], "ok")
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        self.assertTrue(backup_path.is_file())
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)
        self.assertEqual(self.db_path.read_bytes(), original_db)
        self.assertFalse(list(self.root.glob("live.sqlite3-*")))

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["format"], "homecycle-backup")
        self.assertEqual(manifest["version"], 2)
        self.assertEqual(manifest["backup_file"], backup_path.name)
        self.assertEqual(manifest["sqlite"]["user_version"], 7)
        self.assertEqual(manifest["sqlite"]["migration_count"], 1)
        self.assertEqual(
            manifest["sqlite"]["latest_migration"],
            "households.0001_initial",
        )
        self.assertEqual(len(manifest["sqlite"]["schema_sha256"]), 64)
        self.assertEqual(len(manifest["plaintext_sha256"]), 64)
        self.assertEqual(len(manifest["ciphertext_sha256"]), 64)
        self.assertNotIn("iv_hex", manifest)
        self.assertEqual(len(manifest["salt_hex"]), 16)
        self.assertEqual(len(manifest["hmac_sha256"]), 64)
        self.assertEqual(manifest["envelope"]["magic"], "HOMECYCLE_BACKUP_ENVELOPE_V2")
        self.assertEqual(manifest["envelope"]["version"], 2)
        self.assertEqual(manifest["envelope"]["kdf"], "openssl-pbkdf2")
        self.assertEqual(manifest["envelope"]["pbkdf2_iterations"], 200000)
        self.assertEqual(manifest["envelope"]["digest"], "sha256")
        self.assertTrue(backup_path.read_bytes().startswith(ENVELOPE_MAGIC))
        self.assertEqual(
            len(backup_path.read_bytes()),
            len(ENVELOPE_MAGIC) + 8 + manifest["ciphertext_size"] + 32,
        )
        self.assertNotIn(b"SQLite format 3", backup_path.read_bytes())
        key_text = self.key_path.read_text(encoding="utf-8").strip()
        self.assertNotIn(key_text, manifest_path.read_text(encoding="utf-8"))

        restored_path = self.root / "restored.sqlite3"
        restored = self.run_restore(
            backup_path,
            manifest_path,
            database=restored_path,
        )
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored["integrity"], "ok")
        self.assertEqual(restored["sqlite"]["user_version"], 7)
        self.assertEqual(stat.S_IMODE(restored_path.stat().st_mode), 0o600)
        connection = sqlite3.connect(restored_path)
        try:
            self.assertEqual(
                connection.execute("SELECT name FROM household").fetchall(),
                [("Test household",)],
            )
            self.assertEqual(
                connection.execute("SELECT name FROM task").fetchall(),
                [("Care task",)],
            )
            self.assertEqual(
                connection.execute("PRAGMA user_version").fetchone()[0], 7
            )
        finally:
            connection.close()
        self.assertEqual(self.db_path.read_bytes(), original_db)

    def test_openssl_key_material_and_iv_never_appear_in_argv(self):
        real_run = subprocess.run
        seen_calls = []

        def recording_run(args, **kwargs):
            seen_calls.append((list(args), kwargs.get("input")))
            return real_run(args, **kwargs)

        with patch("households.backup.subprocess.run", side_effect=recording_run):
            self.run_backup()

        key_text = self.key_path.read_text(encoding="utf-8").strip()
        self.assertTrue(seen_calls)
        encrypted = False
        for command, stdin_data in seen_calls:
            self.assertNotIn("-K", command)
            self.assertNotIn("-iv", command)
            for argument in command:
                self.assertNotIn(key_text, str(argument))
                self.assertNotIn("\n", str(argument))
            if "-pbkdf2" in command:
                self.assertIn("-iter", command)
                self.assertEqual(
                    command[command.index("-iter") + 1],
                    "200000",
                )
                self.assertIn("-salt", command)
                self.assertIn("-pass", command)
                self.assertEqual(command[command.index("-pass") + 1], "stdin")
                encrypted = True
        self.assertTrue(encrypted)
        self.assertTrue(any(stdin_data for _, stdin_data in seen_calls))
        self.assertTrue(
            all(
                key_text.encode() in stdin_data
                for _, stdin_data in seen_calls
                if stdin_data
            )
        )

    def test_restore_derives_manifest_when_option_omitted(self):
        summary = self.run_backup()
        target = self.root / "derived-manifest-target.sqlite3"
        output = StringIO()
        call_command(
            "homecycle_restore",
            backup_file=str(summary["backup_file"]),
            key_file=str(self.key_path),
            database=str(target),
            stdout=output,
        )
        restored = json.loads(output.getvalue())
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(
            restored["manifest"],
            str(Path(summary["backup_file"]).with_suffix(".manifest.json")),
        )
        self.assertTrue(target.is_file())

    def test_restore_refuses_overwrite_without_force_and_moves_sidecars(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "target.sqlite3"
        target.write_bytes(b"old-db")
        sidecar_paths = [
            Path(f"{target}-wal"),
            Path(f"{target}-shm"),
            Path(f"{target}-journal"),
        ]
        for path, content in zip(sidecar_paths, (b"wal", b"shm", b"journal")):
            path.write_bytes(content)

        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=target,
            )
        self.assertEqual(target.read_bytes(), b"old-db")
        self.assertTrue(all(path.exists() for path in sidecar_paths))
        self.assertFalse(list(self.root.glob("target.sqlite3.replaced-*")))

        restored = self.run_restore(
            backup_path,
            manifest_path,
            database=target,
            force=True,
        )
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(len(restored["moved_aside"]), 4)
        for moved in restored["moved_aside"]:
            moved_path = Path(moved)
            self.assertTrue(moved_path.exists())
            self.assertEqual(stat.S_IMODE(moved_path.stat().st_mode), 0o600)
        for sidecar in sidecar_paths:
            self.assertFalse(sidecar.exists())
        moved_contents = {
            Path(moved).read_bytes() for moved in restored["moved_aside"]
        }
        self.assertEqual(
            moved_contents,
            {b"old-db", b"wal", b"shm", b"journal"},
        )
        connection = sqlite3.connect(target)
        try:
            self.assertEqual(
                connection.execute("SELECT name FROM household").fetchall(),
                [("Test household",)],
            )
            self.assertEqual(
                connection.execute("PRAGMA integrity_check").fetchall(),
                [("ok",)],
            )
        finally:
            connection.close()

    def test_restore_rolls_back_on_post_swap_failure(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "rollback-target.sqlite3"
        target.write_bytes(b"old-db")
        wal_path = Path(f"{target}-wal")
        wal_path.write_bytes(b"old-wal")
        real_inspect = backup_module.inspect_sqlite_database
        calls = {"count": 0}

        def failing_inspect(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise BackupError("simulated post-swap verification failure")
            return real_inspect(*args, **kwargs)

        with patch(
            "households.backup.inspect_sqlite_database",
            side_effect=failing_inspect,
        ):
            with self.assertRaises(CommandError):
                self.run_restore(
                    backup_path,
                    manifest_path,
                    database=target,
                    force=True,
                )
        self.assertGreaterEqual(calls["count"], 2)
        self.assertEqual(target.read_bytes(), b"old-db")
        self.assertEqual(wal_path.read_bytes(), b"old-wal")
        self.assertFalse(list(self.root.glob("rollback-target.sqlite3.replaced-*")))
        self.assertFalse(list(self.root.glob(".rollback-target.sqlite3.restore-*")))

    def test_restore_rechecks_target_immediately_before_swap(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "racing-target.sqlite3"
        real_decrypt = backup_module._openssl_decrypt

        def racing_decrypt(*args, **kwargs):
            result = real_decrypt(*args, **kwargs)
            target.write_bytes(b"concurrent-target")
            return result

        with patch(
            "households.backup._openssl_decrypt",
            side_effect=racing_decrypt,
        ):
            with self.assertRaises(CommandError):
                self.run_restore(
                    backup_path,
                    manifest_path,
                    database=target,
                    force=False,
                )
        self.assertEqual(target.read_bytes(), b"concurrent-target")

    def test_restore_rejects_wrong_key_tamper_and_manifest_corruption(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "restore-target.sqlite3"

        wrong_key = self.root / "wrong.key"
        wrong_key.write_text(secrets.token_hex(32), encoding="utf-8")
        os.chmod(wrong_key, 0o600)
        with self.assertRaises(CommandError) as context:
            self.run_restore(
                backup_path,
                manifest_path,
                database=target,
                key_file=wrong_key,
            )
        self.assertIn("HMAC", str(context.exception))
        self.assertFalse(target.exists())

        tampered = bytearray(backup_path.read_bytes())
        tampered[-40] ^= 0x01
        backup_path.write_bytes(tampered)
        os.chmod(backup_path, 0o600)
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=target,
            )
        self.assertFalse(target.exists())

        second = self.run_backup()
        second_manifest = Path(second["manifest"])
        changed = json.loads(second_manifest.read_text(encoding="utf-8"))
        changed["plaintext_sha256"] = "0" * 64
        second_manifest.write_text(json.dumps(changed), encoding="utf-8")
        os.chmod(second_manifest, 0o600)
        with self.assertRaises(CommandError):
            self.run_restore(
                Path(second["backup_file"]),
                second_manifest,
                database=target,
            )
        self.assertFalse(target.exists())

        second_manifest.write_text("{not-json", encoding="utf-8")
        os.chmod(second_manifest, 0o600)
        with self.assertRaises(CommandError):
            self.run_restore(
                Path(second["backup_file"]),
                second_manifest,
                database=target,
            )
        self.assertFalse(target.exists())

    def test_backup_permission_and_key_validation(self):
        insecure_key = self.root / "insecure.key"
        insecure_key.write_text(secrets.token_hex(32), encoding="utf-8")
        os.chmod(insecure_key, 0o644)
        with self.assertRaises(CommandError):
            self.run_backup(key_file=insecure_key)
        self.assertFalse(list(self.backup_dir.glob("*.manifest.json")))

        short_key = self.root / "short.key"
        short_key.write_text("too-short", encoding="utf-8")
        os.chmod(short_key, 0o600)
        with self.assertRaises(CommandError):
            self.run_backup(key_file=short_key)

        os.chmod(self.backup_dir, 0o755)
        with self.assertRaises(CommandError):
            self.run_backup()
        os.chmod(self.backup_dir, 0o700)

        not_directory = self.root / "not-a-dir"
        not_directory.write_text("x", encoding="utf-8")
        with self.assertRaises(CommandError):
            self.run_backup(backup_dir=not_directory)

        summary = self.run_backup()
        with self.assertRaises(CommandError):
            self.run_restore(
                Path(summary["backup_file"]),
                Path(summary["manifest"]),
                database=self.root / "restore.sqlite3",
                key_file=insecure_key,
            )
        self.assertFalse((self.root / "restore.sqlite3").exists())

    def test_0400_key_works_and_0644_artifacts_are_rejected(self):
        key_0400 = self.root / "key-0400.key"
        key_0400.write_text(secrets.token_hex(32), encoding="utf-8")
        os.chmod(key_0400, 0o400)
        summary = self.run_backup(key_file=key_0400)
        target = self.root / "key0400-target.sqlite3"
        restored = self.run_restore(
            Path(summary["backup_file"]),
            Path(summary["manifest"]),
            database=target,
            key_file=key_0400,
        )
        self.assertEqual(restored["status"], "restored")

        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        os.chmod(backup_path, 0o644)
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=self.root / "reject-backup-mode.sqlite3",
                key_file=key_0400,
            )
        health_code, health_report = self.run_health(
            min_disk_free_mb=0,
            key_file=key_0400,
        )
        self.assertEqual(health_code, 1)
        self.assertEqual(health_report["status"], "error")
        os.chmod(backup_path, 0o600)

        os.chmod(manifest_path, 0o644)
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=self.root / "reject-manifest-mode.sqlite3",
                key_file=key_0400,
            )
        os.chmod(manifest_path, 0o600)

    def test_retention_prunes_to_recent_count_and_age_ceiling(self):
        base_now = utc_now() - timedelta(hours=1)
        for index in range(16):
            create_backup(
                self.db_path,
                self.backup_dir,
                self.key_path,
                retention_count=14,
                retention_days=28,
                now=base_now + timedelta(minutes=index),
            )
        self.assertEqual(
            len(list(self.backup_dir.glob("*.manifest.json"))),
            14,
        )
        self.assertEqual(len(list(self.backup_dir.glob("*.backup"))), 14)

        age_dir = self.root / "age-retention"
        age_dir.mkdir(mode=0o700)
        os.chmod(age_dir, 0o700)
        old = create_backup(
            self.db_path,
            age_dir,
            self.key_path,
            now=utc_now() - timedelta(days=40),
        )
        fresh = create_backup(
            self.db_path,
            age_dir,
            self.key_path,
            now=utc_now(),
        )
        self.assertEqual(len(list(age_dir.glob("*.manifest.json"))), 1)
        self.assertFalse(Path(old["manifest"]).exists())
        self.assertTrue(Path(fresh["manifest"]).exists())

        pruned = prune_backups(
            age_dir,
            keep_count=14,
            keep_days=28,
            now=utc_now() + timedelta(days=40),
        )
        self.assertEqual(len(pruned["kept"]), 1)
        self.assertEqual(pruned["removed"], [])
        self.assertEqual(len(list(age_dir.glob("*.manifest.json"))), 1)

        small_dir = self.root / "small-retention"
        small_dir.mkdir(mode=0o700)
        os.chmod(small_dir, 0o700)
        for index in range(3):
            create_backup(
                self.db_path,
                small_dir,
                self.key_path,
                retention_count=2,
                retention_days=28,
                now=utc_now() + timedelta(minutes=index),
            )
        self.assertEqual(len(list(small_dir.glob("*.manifest.json"))), 2)

    def test_prune_rejects_symlink_backup_path(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        dummy = self.root / "dummy-backup-target"
        dummy.write_bytes(b"not-used")
        backup_path.unlink()
        backup_path.symlink_to(dummy)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=1, keep_days=28)
        self.assertTrue(backup_path.is_symlink())
        self.assertTrue(dummy.exists())

    def test_prune_fails_closed_on_symlink_malformed_or_insecure_files(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])

        symlink_manifest = self.backup_dir / "symlink.manifest.json"
        symlink_manifest.symlink_to(manifest_path)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        symlink_manifest.unlink()

        malformed_manifest = self.backup_dir / "malformed.manifest.json"
        malformed_manifest.write_text("{not-json", encoding="utf-8")
        os.chmod(malformed_manifest, 0o600)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        malformed_manifest.unlink()

        os.chmod(backup_path, 0o644)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        os.chmod(backup_path, 0o600)

        os.chmod(manifest_path, 0o644)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        os.chmod(manifest_path, 0o600)

    def test_restore_owner_group_defaults_flags_and_validation(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        current_uid = os.geteuid()
        current_gid = os.getegid()
        current_user = pwd.getpwuid(current_uid).pw_name
        current_group = grp.getgrgid(current_gid).gr_name

        default_target = self.root / "default-owner-target.sqlite3"
        default_restored = self.run_restore(
            backup_path,
            manifest_path,
            database=default_target,
        )
        self.assertEqual(default_restored["owner_uid"], current_uid)
        self.assertEqual(default_restored["group_gid"], current_gid)
        default_stat = default_target.lstat()
        self.assertEqual((default_stat.st_uid, default_stat.st_gid), (current_uid, current_gid))
        self.assertEqual(stat.S_IMODE(default_stat.st_mode), 0o600)

        named_target = self.root / "named-owner-target.sqlite3"
        named_restored = self.run_restore(
            backup_path,
            manifest_path,
            database=named_target,
            owner=current_user,
            group=current_group,
        )
        self.assertEqual(named_restored["owner_uid"], current_uid)
        self.assertEqual(named_restored["group_gid"], current_gid)
        named_stat = named_target.lstat()
        self.assertEqual((named_stat.st_uid, named_stat.st_gid), (current_uid, current_gid))

        numeric_target = self.root / "numeric-owner-target.sqlite3"
        numeric_restored = self.run_restore(
            backup_path,
            manifest_path,
            database=numeric_target,
            owner=str(current_uid),
            group=str(current_gid),
        )
        self.assertEqual(numeric_restored["owner_uid"], current_uid)
        self.assertEqual(numeric_restored["group_gid"], current_gid)

        existing_target = self.root / "existing-owner-target.sqlite3"
        existing_target.write_bytes(b"existing-db")
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=existing_target,
                owner="definitely-not-a-real-owner",
                force=True,
            )
        self.assertEqual(existing_target.read_bytes(), b"existing-db")
        replaced = self.run_restore(
            backup_path,
            manifest_path,
            database=existing_target,
            force=True,
        )
        self.assertEqual(replaced["owner_uid"], current_uid)
        self.assertEqual(replaced["group_gid"], current_gid)
        replaced_stat = existing_target.lstat()
        self.assertEqual(
            (replaced_stat.st_uid, replaced_stat.st_gid),
            (current_uid, current_gid),
        )

        missing_target = self.root / "missing-owner-target.sqlite3"
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=missing_target,
                group="definitely-not-a-real-group",
            )
        self.assertFalse(missing_target.exists())

    def test_prune_keeps_backup_file_referenced_by_kept_manifest(self):
        shared_dir = self.root / "shared-retention"
        shared_dir.mkdir(mode=0o700)
        os.chmod(shared_dir, 0o700)
        older = create_backup(
            self.db_path,
            shared_dir,
            self.key_path,
            now=utc_now() - timedelta(hours=2),
        )
        older_manifest_path = Path(older["manifest"])
        older_backup_path = Path(older["backup_file"])
        clone_data = json.loads(older_manifest_path.read_text(encoding="utf-8"))
        clone_data["created_at"] = utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        clone_manifest_path = shared_dir / "clone.manifest.json"
        clone_manifest_path.write_text(json.dumps(clone_data), encoding="utf-8")
        os.chmod(clone_manifest_path, 0o600)

        pruned = prune_backups(
            shared_dir,
            keep_count=1,
            keep_days=28,
            now=utc_now(),
        )
        self.assertEqual(pruned["kept"], [clone_manifest_path.name])
        self.assertEqual(pruned["removed"], [older_manifest_path.name])
        self.assertFalse(older_manifest_path.exists())
        self.assertTrue(clone_manifest_path.exists())
        self.assertTrue(older_backup_path.exists())

    def test_load_manifest_rejects_unsafe_backup_file_and_bool_metadata(self):
        summary = self.run_backup()
        manifest = json.loads(Path(summary["manifest"]).read_text(encoding="utf-8"))
        probe = self.root / "probe.manifest.json"

        def write_probe(payload):
            probe.write_text(json.dumps(payload), encoding="utf-8")
            os.chmod(probe, 0o600)
            return probe

        self.assertEqual(load_manifest(probe_from := write_probe(manifest))["version"], 2)
        self.assertTrue(probe_from.exists())

        bad_names = (
            ".",
            "..",
            "../evil.backup",
            "sub/evil.backup",
            "sub\\evil.backup",
            "evil.txt",
            ".backup",
            " evil.backup",
            "evil.backup\x00",
        )
        for bad_name in bad_names:
            with self.subTest(backup_file=bad_name):
                changed = json.loads(json.dumps(manifest))
                changed["backup_file"] = bad_name
                with self.assertRaises(BackupError):
                    load_manifest(write_probe(changed))

        changed = json.loads(json.dumps(manifest))
        changed["version"] = 1
        with self.assertRaises(BackupError):
            load_manifest(write_probe(changed))

        for field, value in (
            ("user_version", True),
            ("migration_count", True),
        ):
            with self.subTest(bool_field=field):
                changed = json.loads(json.dumps(manifest))
                changed["sqlite"][field] = value
                with self.assertRaises(BackupError):
                    load_manifest(write_probe(changed))

    def test_health_rejects_dangling_manifest_symlink_and_emits_json(self):
        self.run_backup()
        dangling = self.backup_dir / "dangling.manifest.json"
        dangling.symlink_to(self.root / "missing-manifest-target")
        exit_code, report = self.run_health(min_disk_free_mb=0)
        self.assertEqual(exit_code, 1)
        self.assertEqual(report["status"], "error")
        self.assertFalse(report["backup"]["ok"])
        self.assertIn("symlink", report["backup"]["error"].lower())

    def test_health_picks_latest_by_created_at_not_mtime(self):
        older = create_backup(
            self.db_path,
            self.backup_dir,
            self.key_path,
            now=utc_now() - timedelta(hours=2),
        )
        newer = create_backup(
            self.db_path,
            self.backup_dir,
            self.key_path,
            now=utc_now(),
        )
        older_manifest = Path(older["manifest"])
        newer_manifest = Path(newer["manifest"])
        os.utime(newer_manifest, (1_000_000_000, 1_000_000_000))
        os.utime(older_manifest, (2_000_000_000, 2_000_000_000))

        exit_code, report = self.run_health(min_disk_free_mb=0)
        self.assertEqual(exit_code, 0)
        self.assertEqual(report["backup"]["latest_manifest"], newer_manifest.name)
        self.assertEqual(report["backup"]["latest_backup"], Path(newer["backup_file"]).name)

    def test_health_handles_read_only_backup_directory(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        try:
            os.chmod(backup_path, 0o400)
            os.chmod(manifest_path, 0o400)
            os.chmod(self.backup_dir, 0o500)
            exit_code, report = self.run_health(min_disk_free_mb=0)
            self.assertEqual(exit_code, 0)
            self.assertEqual(report["status"], "ok")
            self.assertTrue(report["backup"]["fresh"])
        finally:
            os.chmod(self.backup_dir, 0o700)
            os.chmod(backup_path, 0o600)
            os.chmod(manifest_path, 0o600)

    def test_health_catches_directory_oserror_and_emits_json(self):
        self.run_backup()
        with patch(
            "households.backup.os.scandir",
            side_effect=PermissionError("directory denied"),
        ):
            exit_code, report = self.run_health(min_disk_free_mb=0)
        self.assertEqual(exit_code, 1)
        self.assertEqual(report["status"], "error")
        self.assertFalse(report["backup"]["ok"])
        self.assertIn("directory denied", report["backup"]["error"])

    def test_health_ok_degraded_error_and_read_only(self):
        summary = self.run_backup()
        original_db = self.db_path.read_bytes()
        database_mtime = self.db_path.stat().st_mtime_ns
        exit_code, report = self.run_health(
            key_file=self.key_path,
            min_disk_free_mb=0,
        )
        self.assertEqual(exit_code, 0)
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["database"]["ok"])
        self.assertEqual(report["database"]["quick_check"], "ok")
        self.assertTrue(report["backup"]["fresh"])
        self.assertTrue(report["backup"]["hashes_verified"])
        self.assertTrue(report["backup"]["hmac_verified"])
        self.assertTrue(report["disk"]["ok"])
        self.assertEqual(report["issues"], [])
        self.assertEqual(self.db_path.read_bytes(), original_db)
        self.assertEqual(self.db_path.stat().st_mtime_ns, database_mtime)
        self.assertFalse(list(self.root.glob("live.sqlite3-*")))

        no_key_code, no_key_report = self.run_health(min_disk_free_mb=0)
        self.assertEqual(no_key_code, 0)
        self.assertFalse(no_key_report["backup"]["hmac_verified"])

        stale_dir = self.root / "stale-backups"
        stale_dir.mkdir(mode=0o700)
        os.chmod(stale_dir, 0o700)
        create_backup(
            self.db_path,
            stale_dir,
            self.key_path,
            now=utc_now() - timedelta(hours=30),
        )
        stale_code, stale_report = self.run_health(
            backup_dir=stale_dir,
            min_disk_free_mb=0,
        )
        self.assertEqual(stale_code, 2)
        self.assertEqual(stale_report["status"], "degraded")
        self.assertFalse(stale_report["backup"]["fresh"])
        self.assertTrue(
            any("older than" in issue["message"] for issue in stale_report["issues"])
        )

        empty_dir = self.root / "empty-backups"
        empty_dir.mkdir(mode=0o700)
        os.chmod(empty_dir, 0o700)
        empty_code, empty_report = self.run_health(
            backup_dir=empty_dir,
            min_disk_free_mb=0,
        )
        self.assertEqual(empty_code, 2)
        self.assertEqual(empty_report["status"], "degraded")

        disk_code, disk_report = self.run_health(
            min_disk_free_mb=10**9,
        )
        self.assertEqual(disk_code, 2)
        self.assertEqual(disk_report["status"], "degraded")
        self.assertFalse(disk_report["disk"]["ok"])

        missing_code, missing_report = self.run_health(
            database=self.root / "missing.sqlite3",
            min_disk_free_mb=0,
        )
        self.assertEqual(missing_code, 1)
        self.assertEqual(missing_report["status"], "error")
        self.assertFalse(missing_report["database"]["ok"])

        backup_path = Path(summary["backup_file"])
        tampered = bytearray(backup_path.read_bytes())
        tampered[-40] ^= 0x01
        backup_path.write_bytes(tampered)
        os.chmod(backup_path, 0o600)
        tampered_code, tampered_report = self.run_health(min_disk_free_mb=0)
        self.assertEqual(tampered_code, 1)
        self.assertEqual(tampered_report["status"], "error")
        self.assertFalse(tampered_report["backup"]["ok"])

    def test_health_exit_codes_from_manage_py(self):
        self.run_backup()
        env = {
            **os.environ,
            "DATABASE_PATH": str(self.db_path),
            "HOUSEHOLD_TIMEZONE": "UTC",
            "DJANGO_SETTINGS_MODULE": "homecycle.settings",
        }
        ok_result = subprocess.run(
            [
                sys.executable,
                "manage.py",
                "homecycle_health",
                "--database",
                str(self.db_path),
                "--backup-dir",
                str(self.backup_dir),
                "--min-disk-free-mb",
                "0",
            ],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok_result.returncode, 0, msg=ok_result.stderr)
        self.assertEqual(json.loads(ok_result.stdout)["status"], "ok")

        degraded_result = subprocess.run(
            [
                sys.executable,
                "manage.py",
                "homecycle_health",
                "--database",
                str(self.db_path),
                "--backup-dir",
                str(self.backup_dir),
                "--min-disk-free-mb",
                "1000000000",
            ],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(degraded_result.returncode, 2, msg=degraded_result.stderr)
        self.assertEqual(json.loads(degraded_result.stdout)["status"], "degraded")

        error_result = subprocess.run(
            [
                sys.executable,
                "manage.py",
                "homecycle_health",
                "--database",
                str(self.root / "missing.sqlite3"),
                "--backup-dir",
                str(self.backup_dir),
                "--min-disk-free-mb",
                "0",
            ],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(error_result.returncode, 1, msg=error_result.stderr)
        self.assertEqual(json.loads(error_result.stdout)["status"], "error")

    def test_inspect_foreign_key_violation_rejected(self):
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(
                "INSERT INTO task (household_id, name) VALUES (999, 'Orphan')"
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(CommandError):
            self.run_backup()

    def test_insecure_or_symlink_lock_files_fail_closed(self):
        backup_lock = self.backup_dir / backup_module.BACKUP_LOCK_NAME
        backup_lock.write_text("x", encoding="utf-8")
        os.chmod(backup_lock, 0o644)
        with self.assertRaises(CommandError):
            self.run_backup()
        self.assertFalse(list(self.backup_dir.glob("*.manifest.json")))
        backup_lock.unlink()

        dummy = self.root / "dummy-lock-target"
        dummy.write_text("x", encoding="utf-8")
        backup_lock.symlink_to(dummy)
        with self.assertRaises(CommandError):
            self.run_backup()
        backup_lock.unlink()

        summary = self.run_backup()
        self.assertEqual(stat.S_IMODE(backup_lock.stat().st_mode), 0o600)

        target = self.root / "restore-lock-target.sqlite3"
        restore_lock = self.root / backup_module.RESTORE_LOCK_NAME
        restore_lock.write_text("x", encoding="utf-8")
        os.chmod(restore_lock, 0o644)
        with self.assertRaises(CommandError):
            self.run_restore(
                Path(summary["backup_file"]),
                Path(summary["manifest"]),
                database=target,
            )
        self.assertFalse(target.exists())
        restore_lock.unlink()

        restored = self.run_restore(
            Path(summary["backup_file"]),
            Path(summary["manifest"]),
            database=target,
        )
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(stat.S_IMODE(restore_lock.stat().st_mode), 0o600)

    def test_concurrent_creates_same_now_do_not_clobber(self):
        fixed_now = utc_now()

        def create_once():
            return create_backup(
                self.db_path,
                self.backup_dir,
                self.key_path,
                now=fixed_now,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create_once) for _ in range(2)]
            results = [future.result(timeout=30) for future in futures]

        self.assertEqual(
            len({Path(result["backup_file"]).name for result in results}),
            2,
        )
        self.assertEqual(
            len({Path(result["manifest"]).name for result in results}),
            2,
        )
        for result in results:
            backup_path = Path(result["backup_file"])
            manifest_path = Path(result["manifest"])
            self.assertTrue(backup_path.is_file())
            self.assertTrue(manifest_path.is_file())
            self.assertEqual(stat.S_IMODE(backup_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)
            load_manifest(manifest_path)
        self.assertEqual(
            len(list(self.backup_dir.glob("*.manifest.json"))),
            2,
        )

    def test_concurrent_create_and_prune_serialize(self):
        fixed_now = utc_now()

        def create_once():
            return create_backup(
                self.db_path,
                self.backup_dir,
                self.key_path,
                now=fixed_now,
            )

        def prune_once():
            return prune_backups(
                self.backup_dir,
                keep_count=14,
                keep_days=28,
                now=fixed_now,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            create_future = pool.submit(create_once)
            prune_future = pool.submit(prune_once)
            created = create_future.result(timeout=30)
            prune_future.result(timeout=30)

        self.assertTrue(Path(created["backup_file"]).exists())
        self.assertTrue(Path(created["manifest"]).exists())
        manifests = list(self.backup_dir.glob("*.manifest.json"))
        self.assertEqual(len(manifests), 1)
        for manifest_path in manifests:
            load_manifest(manifest_path)

    def test_concurrent_restores_serialize_without_interleaving(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "concurrent-restore.sqlite3"
        results = []
        errors = []

        def restore_once():
            try:
                results.append(
                    backup_module.restore_backup(
                        backup_path,
                        manifest_path,
                        self.key_path,
                        target,
                        force=False,
                    )
                )
            except BackupError as exc:
                errors.append(str(exc))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(restore_once) for _ in range(2)]
            for future in futures:
                future.result(timeout=30)

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("exist", errors[0].lower())
        self.assertTrue(target.is_file())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        connection = sqlite3.connect(target)
        try:
            self.assertEqual(
                connection.execute("SELECT name FROM household").fetchall(),
                [("Test household",)],
            )
        finally:
            connection.close()
        self.assertTrue(backup_path.exists())
        load_manifest(manifest_path)
        lock_path = self.root / backup_module.RESTORE_LOCK_NAME
        self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)

    def test_prune_removes_orphan_managed_backups_and_keeps_newest(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        orphan_one = self.backup_dir / "homecycle-orphan-one.backup"
        orphan_two = self.backup_dir / "homecycle-orphan-two.backup"
        for path in (orphan_one, orphan_two):
            path.write_bytes(b"orphan")
            os.chmod(path, 0o600)
        pruned = prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        self.assertEqual(
            pruned["orphans_removed"],
            [orphan_one.name, orphan_two.name],
        )
        self.assertFalse(orphan_one.exists())
        self.assertFalse(orphan_two.exists())
        self.assertTrue(backup_path.exists())
        self.assertTrue(manifest_path.exists())

        symlink_orphan = self.backup_dir / "homecycle-symlink.backup"
        symlink_orphan.symlink_to(backup_path)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        symlink_orphan.unlink()

        insecure_orphan = self.backup_dir / "homecycle-insecure.backup"
        insecure_orphan.write_bytes(b"insecure")
        os.chmod(insecure_orphan, 0o644)
        with self.assertRaises(BackupError):
            prune_backups(self.backup_dir, keep_count=14, keep_days=28)
        os.chmod(insecure_orphan, 0o600)
        insecure_orphan.unlink()

        orphan_dir = self.root / "orphan-only"
        orphan_dir.mkdir(mode=0o700)
        os.chmod(orphan_dir, 0o700)
        older = orphan_dir / "homecycle-older.backup"
        newer = orphan_dir / "homecycle-newer.backup"
        older.write_bytes(b"older")
        newer.write_bytes(b"newer")
        os.chmod(older, 0o600)
        os.chmod(newer, 0o600)
        os.utime(older, (1_000_000_000, 1_000_000_000))
        os.utime(newer, (2_000_000_000, 2_000_000_000))
        orphan_pruned = prune_backups(orphan_dir, now=utc_now())
        self.assertEqual(orphan_pruned["orphans_removed"], [older.name])
        self.assertFalse(older.exists())
        self.assertTrue(newer.exists())

    def test_create_post_commit_prune_failure_keeps_committed_backup(self):
        with patch(
            "households.backup._prune_backups_locked",
            side_effect=BackupError("prune failed"),
        ):
            with self.assertRaises(BackupError):
                backup_module.create_backup(
                    self.db_path,
                    self.backup_dir,
                    self.key_path,
                )
        manifests = list(self.backup_dir.glob("*.manifest.json"))
        backups = list(self.backup_dir.glob("*.backup"))
        self.assertEqual(len(manifests), 1)
        self.assertEqual(len(backups), 1)
        load_manifest(manifests[0])

    def test_restore_rejects_out_of_range_owner_group_ids_and_chown_overflow(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "bounds-target.sqlite3"

        for owner, group in (
            ("4294967295", None),
            ("-1", None),
            (None, "4294967295"),
            (None, "-1"),
        ):
            with self.subTest(owner=owner, group=group):
                with self.assertRaises(CommandError):
                    self.run_restore(
                        backup_path,
                        manifest_path,
                        database=target,
                        owner=owner,
                        group=group,
                    )
                self.assertFalse(target.exists())

        with self.assertRaises(BackupError):
            backup_module.restore_backup(
                backup_path,
                manifest_path,
                self.key_path,
                target,
                owner=True,
            )
        self.assertFalse(target.exists())

        different_uid = "0" if os.geteuid() != 0 else "1"
        with patch(
            "households.backup.os.chown",
            side_effect=OverflowError("overflow"),
        ):
            with self.assertRaises(CommandError):
                self.run_restore(
                    backup_path,
                    manifest_path,
                    database=target,
                    owner=different_uid,
                )
        self.assertFalse(target.exists())

    @unittest.skipIf(os.geteuid() == 0, "requires unprivileged test user")
    def test_unprivileged_restore_chown_failure_is_clean_and_preserves_target(self):
        summary = self.run_backup()
        backup_path = Path(summary["backup_file"])
        manifest_path = Path(summary["manifest"])
        target = self.root / "unprivileged-target.sqlite3"
        other_uid = "0"
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=target,
                owner=other_uid,
                group=other_uid,
            )
        self.assertFalse(target.exists())

        target.write_bytes(b"keep-me")
        with self.assertRaises(CommandError):
            self.run_restore(
                backup_path,
                manifest_path,
                database=target,
                owner=other_uid,
                force=True,
            )
        self.assertEqual(target.read_bytes(), b"keep-me")

    @unittest.skipUnless(os.geteuid() == 0, "requires root privileges")
    def test_root_restore_chowns_to_requested_owner_and_group(self):
        try:
            nobody = pwd.getpwnam("nobody")
        except KeyError:
            self.skipTest("nobody user unavailable")
        summary = self.run_backup()
        target = self.root / "root-owned-restore.sqlite3"
        restored = self.run_restore(
            Path(summary["backup_file"]),
            Path(summary["manifest"]),
            database=target,
            owner="nobody",
            group=str(nobody.pw_gid),
        )
        self.assertEqual(restored["owner_uid"], nobody.pw_uid)
        self.assertEqual(restored["group_gid"], nobody.pw_gid)
        info = target.lstat()
        self.assertEqual(info.st_uid, nobody.pw_uid)
        self.assertEqual(info.st_gid, nobody.pw_gid)
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)

    def test_remove_path_warns_on_cleanup_failure(self):
        path = self.root / "cleanup-file"
        path.write_bytes(b"x")
        with patch.object(Path, "unlink", side_effect=OSError("cleanup denied")):
            with self.assertLogs("households.backup", level="WARNING") as captured:
                backup_module._remove_path(path)
        self.assertTrue(path.exists())
        self.assertIn(
            "Could not remove restore temporary path",
            captured.output[0],
        )

    def test_check_health_invalid_thresholds_raise(self):
        with self.assertRaises(BackupError):
            check_health(self.db_path, self.backup_dir, max_backup_age_hours=0)
        with self.assertRaises(BackupError):
            check_health(self.db_path, self.backup_dir, min_disk_free_mb=-1)
