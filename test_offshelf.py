# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Tests for offshelf.py. They only use temporary folders, never your own files.

Run them with:  python test_offshelf.py
"""

import os
import subprocess
import tempfile
import time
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


class ReleaseTest(unittest.TestCase):
    def test_the_changelog_covers_this_version(self):
        changelog = Path(__file__).with_name("CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## {offshelf.VERSION}", changelog)

    def restic_says(self, answer):
        """Pretend that the installed restic gives this answer to "restic version"."""
        return mock.patch.object(offshelf.subprocess, "run", return_value=mock.Mock(stdout=answer))

    def test_a_restic_that_is_too_old_is_refused_before_the_password(self):
        for answer in ("restic 0.9.6 compiled with go1.13", "restic 0.17.0 compiled with go1.22", ""):
            with self.subTest(answer), self.restic_says(answer), \
                    mock.patch("sys.argv", ["offshelf.py", "list", "E:"]), \
                    mock.patch("getpass.getpass", side_effect=AssertionError("asked too soon")), \
                    self.assertRaisesRegex(offshelf.VaultError, "0.17.1 or newer"):
                offshelf.main()
        for answer in ("restic 0.17.1 compiled with go1.23", "restic 1.0.0 compiled with go1.30"):
            with self.subTest(answer), self.restic_says(answer):
                offshelf.need_restic()  # no error means it was accepted


class VaultTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        # Keep the saved setup in the temporary folder too, not in your home folder.
        settings = mock.patch.object(offshelf, "SETTINGS", self.root / "settings.json")
        settings.start()
        self.addCleanup(settings.stop)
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

    def contents(self, folder):
        """Every file's bytes, without the last-changed times."""
        return {name: data for name, (data, _) in snapshot_of(folder).items()}

    def restic_at_work(self, drive):
        """Start a real restic that waits for more data, so it keeps its lock."""
        vault = offshelf.vault_path(drive)
        process = subprocess.Popen(
            ["restic", "-r", str(vault), "backup", "--stdin"],
            env=dict(os.environ, RESTIC_PASSWORD=DAILY),
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        )
        give_up = time.monotonic() + 60
        while not self.locks(drive):
            self.assertLess(time.monotonic(), give_up, "restic never made its lock")
            time.sleep(0.05)
        return process

    def locks(self, drive):
        return list((offshelf.vault_path(drive) / "locks").iterdir())

    def test_a_killed_run_does_not_block_the_next_one(self):
        for drive in (self.a, self.b):
            with self.restic_at_work(drive) as process:
                process.kill()
            del process  # Windows remembers a dead program until we let go of it
            self.assertEqual(len(self.locks(drive)), 1, "nothing was left behind to clean up")
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.assertEqual(len(offshelf.backups_on(self.b, DAILY)), 1)

    def test_a_vault_in_use_is_left_alone(self):
        with self.restic_at_work(self.a) as process:
            in_use = self.locks(self.a)
            with self.assertRaisesRegex(offshelf.VaultError, "in use"):
                offshelf.check(self.a, DAILY)
            self.assertEqual(self.locks(self.a), in_use)
            process.communicate(b"the last of the data")
        self.assertEqual(process.returncode, 0)

    def stop_at(self, step):
        """Act as if someone pressed Ctrl+C when restic reaches this step."""
        real = offshelf.run_restic

        def cut_short(vault, password, *args, **options):
            if args[0] == step:
                raise KeyboardInterrupt
            return real(vault, password, *args, **options)

        return mock.patch.object(offshelf, "run_restic", cut_short)

    def test_setup_can_run_again_after_being_cut_short(self):
        c, d = self.root / "c", self.root / "d"
        c.mkdir(), d.mkdir()
        with self.stop_at("key"), self.assertRaises(KeyboardInterrupt):
            offshelf.setup(c, d, DAILY, "a key from the first try")
        with self.assertRaisesRegex(offshelf.VaultError, "no vault"):
            offshelf.check(c, DAILY)

        offshelf.setup(c, d, DAILY, RECOVERY)
        for drive in (c, d):
            self.assertEqual([p.name for p in drive.iterdir()], [offshelf.VAULT_FOLDER])
            self.assertEqual(offshelf.backups_on(drive, RECOVERY), [])

    def test_a_new_drive_takes_the_place_of_a_dead_one(self):
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        (self.photos / "new.txt").write_text("new", encoding="utf-8")
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.a.rename(self.root / "drive a is dead")
        c = self.root / "c"
        c.mkdir()

        with self.assertRaisesRegex(offshelf.VaultError, "password"):
            offshelf.replace(self.b, c, DAILY, "a mistyped recovery key")
        self.assertEqual(list(c.iterdir()), [], "a mistyped key must not reach the new drive")

        with self.free_space(0, 0), self.assertRaisesRegex(offshelf.VaultError, "too small"):
            offshelf.replace(self.b, c, DAILY, RECOVERY)

        with self.stop_at("copy"), self.assertRaises(KeyboardInterrupt):
            offshelf.replace(self.b, c, DAILY, RECOVERY)
        offshelf.replace(self.b, c, DAILY, RECOVERY)  # carries on

        self.assertEqual(len(offshelf.backups_on(c, DAILY)), 2)
        offshelf.restore(c, self.root / "restored", RECOVERY)
        self.assertEqual(self.contents(self.photos),
                         self.contents(self.restored_photos(self.root / "restored")))

        # The saved setup now names the new pair, and that pair works together.
        self.assertEqual(offshelf.read_settings()["drives"], [str(self.b), str(c)])
        offshelf.backup(self.b, c, [self.photos], DAILY)
        self.assertEqual(len(offshelf.backups_on(self.b, DAILY)), 3)
        self.assertEqual(len(offshelf.backups_on(c, DAILY)), 3)

    def free_space(self, on_a, on_b):
        """Pretend the drives are two disks with this many bytes free."""
        def disk_usage(drive):
            return mock.Mock(free=on_a if Path(drive) == self.a else on_b)
        return mock.patch.multiple(offshelf, same_disk=lambda *_: False,
                                   shutil=mock.Mock(disk_usage=disk_usage))

    def test_a_drive_that_is_too_small_stops_the_backup_early(self):
        plenty, spare = 10 ** 12, offshelf.SPARE_ROOM
        for space in ((plenty, spare), (spare, plenty)):
            with self.subTest(space), self.free_space(*space):
                with self.assertRaisesRegex(offshelf.VaultError, "too small"):
                    offshelf.backup(self.a, self.b, [self.photos], DAILY)
                self.assertEqual(offshelf.backups_on(self.a, DAILY), [])

        # The folder is 3 MB. With 1 MB to spare it only fits because it's already saved.
        offshelf.backup(self.a, self.b, [self.photos], DAILY)
        with self.free_space(spare + 10 ** 6, spare + 10 ** 6):
            offshelf.backup(self.a, self.b, [self.photos], DAILY)
            (self.photos / "new.jpg").write_bytes(os.urandom(2_000_000))
            with self.assertRaisesRegex(offshelf.VaultError, "too small"):
                offshelf.backup(self.a, self.b, [self.photos], DAILY)
        self.assertEqual(len(offshelf.backups_on(self.a, DAILY)), 2)

    def type_command(self, *words, password=DAILY):
        with mock.patch("sys.argv", ["offshelf.py", *map(str, words)]), \
                mock.patch("getpass.getpass", return_value=password):
            offshelf.main()

    def test_the_drives_and_folders_are_remembered(self):
        with self.assertRaisesRegex(offshelf.VaultError, "Nothing is saved"):
            self.type_command("backup")
        self.type_command("backup", self.a, self.b, self.photos)
        self.type_command("backup")
        self.assertEqual(len(offshelf.backups_on(self.b, DAILY)), 2)
        saved = offshelf.SETTINGS.read_text(encoding="utf-8")
        self.assertNotIn(DAILY, saved)
        self.assertNotIn(RECOVERY, saved)

        # The same letter now belongs to another vault that has the same password.
        moved = self.root / "drive a has a new letter"
        self.a.rename(moved)
        other = self.root / "other"
        other.mkdir(), self.a.mkdir()
        offshelf.setup(self.a, other, DAILY, RECOVERY)
        with self.assertRaisesRegex(offshelf.VaultError, "aren't the two drives"):
            self.type_command("backup")
        self.assertEqual(offshelf.backups_on(self.a, DAILY), [])

        self.type_command("backup", moved, self.b)  # no need to type the folders
        self.assertEqual(len(offshelf.backups_on(self.b, DAILY)), 3)
        self.assertEqual(offshelf.read_settings()["drives"], [str(moved), str(self.b)])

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
