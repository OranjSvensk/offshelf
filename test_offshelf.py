# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Tests for offshelf.py. They only use temporary folders, never your own files.

Run them with:  python test_offshelf.py
"""

import os
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock

import offshelf

DAILY = "a daily password"
RECOVERY = offshelf.new_recovery_key()


def snapshot_of(folder):
    """Every file's bytes and last-changed time, to prove nothing was touched."""
    return {str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in Path(folder).rglob("*") if p.is_file()}


def setUpModule():
    # Hide the programs' normal messages, so the test results are easy to read.
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)


class VaultTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.a, self.b = self.root / "drive a", self.root / "drive b"
        self.photos = self.root / "my photos"
        for folder in (self.a, self.b, self.photos / "2020 [trip]"):
            folder.mkdir(parents=True)
        (self.photos / "notes.txt").write_text("hello\n" * 5000, encoding="utf-8")
        (self.photos / "2020 [trip]" / "café #1.jpg").write_bytes(os.urandom(3_000_000))
        (self.photos / "empty.txt").touch()
        offshelf.setup(self.a, self.b, DAILY, RECOVERY)

    def restored_photos(self, target):
        """Find the restored folder, wherever the full path put it."""
        return next(p for p in Path(target).rglob("my photos") if p.is_dir())

    def damage(self, drive):
        """Change one byte in the middle of the biggest file on the drive."""
        data = offshelf.vault_path(drive) / "data"
        biggest = max((p for p in data.rglob("*") if p.is_file()), key=lambda p: p.stat().st_size)
        biggest.chmod(0o600)
        with open(biggest, "r+b") as f:
            f.seek(biggest.stat().st_size // 2)
            old = f.read(1)
            f.seek(-1, os.SEEK_CUR)
            f.write(bytes([old[0] ^ 0xFF]))

    def test_second_drive_restores_with_only_the_recovery_key(self):
        before = snapshot_of(self.photos)
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.assertEqual(before, snapshot_of(self.photos), "the backup changed the source files")

        self.a.rename(self.root / "drive a is lost")
        target = self.root / "restored"
        offshelf.restore(self.b, target, RECOVERY)
        restored = snapshot_of(self.restored_photos(target))
        self.assertEqual({k: v[0] for k, v in before.items()}, {k: v[0] for k, v in restored.items()})

    def test_full_check_catches_one_damaged_byte(self):
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        offshelf.check(self.b, DAILY)
        self.damage(self.b)
        with self.assertRaises(offshelf.VaultError):
            offshelf.check(self.b, DAILY)

    def test_damage_on_drive_a_is_not_copied_to_drive_b(self):
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.damage(self.a)
        (self.photos / "new.txt").write_text("new", encoding="utf-8")
        with self.assertRaises(offshelf.VaultError):
            offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.assertEqual(len(offshelf.backups_on(self.b, DAILY)), 1)
        offshelf.check(self.b, DAILY)

    def test_an_older_backup_can_be_restored(self):
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        (self.photos / "notes.txt").write_text("changed", encoding="utf-8")
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        oldest = offshelf.backups_on(self.b, DAILY)[0]
        offshelf.restore(self.b, self.root / "old", DAILY, oldest["short_id"])
        notes = self.restored_photos(self.root / "old") / "notes.txt"
        self.assertTrue(notes.read_text(encoding="utf-8").startswith("hello"))

    def test_wrong_password_and_unsafe_folders_are_refused(self):
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        refused = [
            lambda: offshelf.check(self.a, "wrong password"),
            lambda: offshelf.restore(self.a, self.photos, DAILY),               # not empty
            lambda: offshelf.backup(self.a, self.b, [self.root], DAILY),        # holds the vaults
            lambda: offshelf.backup(self.a, self.b, [self.root / "x"], DAILY),  # doesn't exist
            lambda: offshelf.setup(self.a, self.b, DAILY, RECOVERY),            # already set up
            lambda: offshelf.check(self.root, DAILY),                           # no vault there
        ]
        for number, action in enumerate(refused):
            with self.subTest(number), self.assertRaises(offshelf.VaultError):
                action()

    def test_unreadable_files_make_the_backup_incomplete(self):
        real = offshelf.run_restic

        def some_files_locked(target, password, *args, **options):
            result = real(target, password, *args, **options)
            if args[0] == "backup":
                result.returncode = 3  # what restic reports when a file is locked
            return result

        with mock.patch.object(offshelf, "run_restic", some_files_locked):
            with self.assertRaisesRegex(offshelf.VaultError, "INCOMPLETE"):
                offshelf.backup(self.a, self.b, [self.photos], DAILY)

    def test_windows_names_inside_the_vault(self):
        with mock.patch.object(offshelf, "Path", PureWindowsPath):
            self.assertEqual(offshelf.name_in_vault("C:\\My Photos\\a.jpg"), "/C/My Photos/a.jpg")

    def test_every_command_works_when_typed(self):
        """Runs the same commands as the README's practice run."""
        c, d, sheet = self.root / "c", self.root / "d", self.root / "sheet.txt"
        c.mkdir(), d.mkdir()

        def run(*words, password=DAILY):
            with mock.patch("sys.argv", ["offshelf.py", *map(str, words)]), \
                    mock.patch("getpass.getpass", return_value=password), \
                    mock.patch("builtins.input", side_effect=lambda _: recovery_key()[-5:]):
                offshelf.main()

        def recovery_key():
            return sheet.read_text(encoding="utf-8").split("Recovery key:")[1].split()[0]

        run("setup", c, d, "--sheet", sheet)
        run("backup", c, d, self.photos)
        run("check", d)
        run("list", d)
        run("restore", d, self.root / "typed", password=recovery_key())
        self.assertEqual(snapshot_of(self.photos).keys(),
                         snapshot_of(self.restored_photos(self.root / "typed")).keys())

    def test_setup_makes_nothing_if_the_key_is_not_typed_back(self):
        c, d = self.root / "c", self.root / "d"
        c.mkdir(), d.mkdir()
        args = mock.Mock(drive_a=str(c), drive_b=str(d), sheet=str(self.root / "sheet.txt"))
        with mock.patch("getpass.getpass", return_value=DAILY), \
                mock.patch("builtins.input", return_value="WRONG"), \
                self.assertRaises(offshelf.VaultError):
            offshelf.run_setup(args)
        self.assertEqual([*c.iterdir(), *d.iterdir()], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
