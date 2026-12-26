# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""offshelf: two tested, encrypted copies of your folders.

Backs up folders to two drives, then proves both can be restored. A program
called restic does the encrypting. This file only runs restic in a safe order
and checks the results.

It only ever READS your folders. Nothing in here deletes or changes them.

    python offshelf.py setup   DRIVE_A DRIVE_B --sheet recovery-sheet.txt
    python offshelf.py backup  DRIVE_A DRIVE_B FOLDER [FOLDER ...]
    python offshelf.py backup                      (same drives and folders as last time)
    python offshelf.py replace GOOD_DRIVE NEW_DRIVE
    python offshelf.py check   DRIVE
    python offshelf.py list    DRIVE
    python offshelf.py restore DRIVE EMPTY_FOLDER [--backup ID]
"""

import argparse
import getpass
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

VERSION = "0.1.0"
MIN_RESTIC = (0, 17, 1)  # older ones can't tell us "in use" from "wrong password"
VAULT_FOLDER = "offshelf-vault"  # the folder we create on each drive
UNFINISHED = "offshelf-vault-unfinished"  # its name until setup has finished
SETTINGS = Path.home() / ".offshelf.json"  # remembers drives and folders, never passwords
SPARE_ROOM = 100 * 1024 * 1024    # bytes to leave free on a drive for restic's own lists
SAMPLE_FILES = 5                  # how many random files to restore and compare
MIN_PASSWORD = 12                 # shortest daily password we accept
# Letters and numbers that are hard to mix up on paper (no I, L, O, 0 or 1).
KEY_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class VaultError(Exception):
    """A problem we can explain to the person in plain English."""


# ---------- small helpers ----------

def vault_path(drive):
    """Where the vault lives on a drive, for example E:\\offshelf-vault."""
    return Path(drive).resolve() / VAULT_FOLDER


def need_restic():
    """Stop early if restic is missing or too old to work with offshelf."""
    if not shutil.which("restic"):
        raise VaultError("restic isn't installed. See 'Before you start' in the README.")
    # It answers with a line such as "restic 0.19.1 compiled with go1.26.4 on windows/amd64".
    answer = subprocess.run(["restic", "version"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, text=True, encoding="utf-8").stdout
    found = re.match(r"restic (\d+)\.(\d+)\.(\d+)", answer)
    # Compare as numbers, because as text "0.9.0" would look newer than "0.17.1".
    if not found or tuple(map(int, found.groups())) < MIN_RESTIC:
        needed = ".".join(map(str, MIN_RESTIC))
        raise VaultError(
            f"offshelf needs restic {needed} or newer. Yours says: {answer.strip() or 'nothing'}\n"
            "On Windows, update it with:  winget upgrade --exact --id restic.restic"
        )


def run_restic(vault, password, *args, from_password=None, ok_codes=(0,), quiet=False):
    """Run one restic command and stop with an error if it fails."""
    # Passwords go through environment variables, so they never show up in the
    # command line, where other programs could read them.
    env = dict(os.environ, RESTIC_PASSWORD=password)
    if from_password is not None:
        env["RESTIC_FROM_PASSWORD"] = from_password
    result = subprocess.run(
        ["restic", "-r", str(vault), *map(str, args)],
        env=env,
        stdin=subprocess.DEVNULL,  # never let restic stop to ask a question
        stdout=subprocess.PIPE if quiet else None,
        text=True,
        encoding="utf-8",
    )
    if result.returncode == 11:  # restic's code for "someone else is using this vault"
        raise VaultError(
            f"{vault} is in use. If another backup or check is running, let it finish. "
            "If not, an earlier run was cut short: wait 30 minutes, then try again."
        )
    if result.returncode == 12:
        raise VaultError(f"That password doesn't open {vault}.")
    if result.returncode not in ok_codes:
        raise VaultError(
            f"restic could not finish '{args[0]}' on {vault}. Its own message is above."
        )
    return result


def overlaps(one, two):
    """True if one folder is the other, or sits inside it."""
    one, two = Path(one).resolve(), Path(two).resolve()
    return one == two or one in two.parents or two in one.parents


def need_vault(drive):
    """Return the vault on a drive, or explain that there isn't one."""
    vault = vault_path(drive)
    if not (vault / "config").is_file():
        raise VaultError(f"There is no vault on {drive}. Is it the right drive? Run setup first.")
    return vault


def open_vault(drive, password):
    """Return the vault on a drive, ready to use even if the last run was cut short.

    restic puts a lock (an "in use" marker) in the vault while it works. If it is
    killed, the lock stays behind and blocks the next run. "unlock" removes a lock
    only when the restic that made it is gone, so a working one is never disturbed.
    """
    vault = need_vault(drive)
    run_restic(vault, password, "unlock", quiet=True)
    return vault


def vault_id(drive, password):
    """The vault's own ID. It stays the same when Windows changes the drive letter."""
    config = run_restic(open_vault(drive, password), password, "cat", "config", quiet=True)
    return json.loads(config.stdout)["id"]


def check_pair(drive_a, drive_b):
    """Make sure there are two drives, and that both are plugged in."""
    if vault_path(drive_a) == vault_path(drive_b):
        raise VaultError("Both drives are the same place. A copy needs a second drive.")
    for drive in (drive_a, drive_b):
        if not Path(drive).is_dir():
            raise VaultError(f"I can't find {drive}. Is the drive plugged in?")
    # shortcut: this can't spot two partitions on one disk, so the README warns about it.
    if same_disk(drive_a, drive_b):
        print("NOTE: both folders are on the same drive. That's fine for practice, "
              "but a real second copy needs a second drive.")


def same_disk(drive_a, drive_b):
    return os.stat(drive_a).st_dev == os.stat(drive_b).st_dev


def need_no_vault(drive):
    """Setup never touches a vault that is already there."""
    if vault_path(drive).exists():
        raise VaultError(f"{vault_path(drive)} already exists, so I left it alone. "
                         "To pair this drive with a new one, use replace.")


def files_in(folders):
    """List every ordinary file inside the folders."""
    found = []
    for folder in folders:
        for place, _, names in os.walk(folder):
            for name in names:
                path = Path(place) / name
                if path.is_file() and not path.is_symlink():
                    found.append(path)
    return found


def size_of(files):
    """How many bytes the files hold altogether."""
    return sum(path.stat().st_size for path in files)


def name_in_vault(path):
    """restic stores C:\\Photos\\a.jpg under the name /C/Photos/a.jpg."""
    return "/" + Path(path).as_posix().replace(":", "", 1).lstrip("/")


def fingerprint(stream):
    """A SHA-256 fingerprint. Two files match only if every byte is the same."""
    sha = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        sha.update(chunk)
    return sha.hexdigest()


# ---------- is there enough room? ----------

def need_room(drive, size):
    """Stop if a drive can't take this many more bytes."""
    free = shutil.disk_usage(drive).free
    if size + SPARE_ROOM > free:
        gb = 1024 ** 3  # the same "GB" that Windows shows
        raise VaultError(
            f"{drive} is too small. It needs about {(size + SPARE_ROOM) / gb:.1f} GB free "
            f"and has {free / gb:.1f} GB. No files were copied."
        )


def need_room_for_backup(drive_a, drive_b, folders, files, password):
    """Stop before a backup starts if it won't fit on both drives."""
    # Drive B also needs whatever A already has and B doesn't.
    missing = max(0, size_of(files_in([vault_path(drive_a)])) - size_of(files_in([vault_path(drive_b)])))

    def both_fit(new):
        need_room(drive_b, new + missing)
        # In a practice run, both copies land on one disk.
        need_room(drive_a, new + (new + missing if same_disk(drive_a, drive_b) else 0))

    try:
        both_fit(size_of(files))  # quick: pretend every file is new
    except VaultError:
        # Most files may be in the vault already. A dry run reads the folders and
        # adds up only what is new, without saving anything. It's slower, so we
        # only do it when the quick answer was "too small".
        print("\nSpace looks tight, so I'm measuring what is really new first.")
        result = run_restic(vault_path(drive_a), password, "backup", "--dry-run", "--json",
                            "--compression", "max", *folders, ok_codes=(0, 3), quiet=True)
        both_fit(json.loads(result.stdout.splitlines()[-1])["data_added_packed"])


# ---------- the saved setup ----------

def read_settings():
    """The drives and folders from last time, or None if nothing is saved."""
    if not SETTINGS.exists():
        return None
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return {key: saved[key] for key in ("drives", "vaults", "folders")}
    except (ValueError, KeyError, TypeError):
        raise VaultError(f"I can't read {SETTINGS}. Delete it, then type both drives and "
                         "your folders once more.") from None


def save_settings(drives, vaults, folders):
    settings = {"drives": [str(Path(drive).resolve()) for drive in drives],
                "vaults": vaults, "folders": [str(folder) for folder in folders]}
    SETTINGS.write_text(json.dumps(settings, indent=2), encoding="utf-8")


# ---------- the six commands ----------

def new_recovery_key():
    """Make a long random key such as ABCDE-FGHJK-... (about 148 bits)."""
    groups = ["".join(secrets.choice(KEY_LETTERS) for _ in range(5)) for _ in range(6)]
    return "-".join(groups)


def write_sheet(sheet, recovery_key):
    """Save the page to print. "x" mode refuses to replace an existing file."""
    with open(sheet, "x", encoding="utf-8") as page:
        page.write(
            "OFFSHELF RECOVERY SHEET\n\n"
            f"Recovery key:  {recovery_key}\n\n"
            "This key opens BOTH drives. Anyone who has it can read your files.\n"
            "Print this page, keep it away from the drives, then delete the file.\n"
            "If you lose this key AND your daily password, nobody can help you.\n\n"
            "To open a drive without offshelf:\n"
            "1. Install restic (https://restic.net).\n"
            f"2. Run:  restic -r E:\\{VAULT_FOLDER} restore latest --target C:\\Restored\n"
            "   Use your drive's own letter in place of E.\n"
            "3. Type the recovery key, dashes included, when it asks for a password.\n"
        )


def make_vaults(vaults, daily_password, recovery_key, like=None):
    """Create empty vaults that both passwords open.

    They get their real name only at the very end. So if this is cut short, the
    half-made folders are easy to spot, and running it again starts them afresh.
    """
    half_made = [vault.with_name(UNFINISHED) for vault in vaults]
    for folder in half_made:
        if folder.exists():
            shutil.rmtree(folder)  # only ever our own, and it never held a backup

    for folder in half_made:
        if like:
            # Cutting files into pieces the same way on both drives saves space.
            run_restic(folder, daily_password, "init", "--from-repo", like,
                       "--copy-chunker-params", from_password=daily_password)
        else:
            run_restic(folder, daily_password, "init")
        like = like or folder

    # restic reads a second password from a file, so make one and remove it at once.
    with tempfile.TemporaryDirectory() as temp:
        key_file = Path(temp) / "key"
        key_file.write_text(recovery_key, encoding="utf-8")
        for folder in half_made:
            run_restic(folder, daily_password, "key", "add", "--new-password-file", key_file)

    for folder, vault in zip(half_made, vaults):
        folder.rename(vault)


def setup(drive_a, drive_b, daily_password, recovery_key):
    """Create an empty vault on each drive. Both passwords open both vaults."""
    check_pair(drive_a, drive_b)
    for drive in (drive_a, drive_b):
        need_no_vault(drive)
    make_vaults([vault_path(drive_a), vault_path(drive_b)], daily_password, recovery_key)


def check(drive, password):
    """Read back every byte. restic's quick check can miss a damaged file."""
    run_restic(open_vault(drive, password), password, "check", "--read-data")


def compare_samples(drive, password, files):
    """Restore a few random files and compare them with the originals."""
    vault = need_vault(drive)
    for path in random.sample(files, min(SAMPLE_FILES, len(files))):
        env = dict(os.environ, RESTIC_PASSWORD=password)
        # "dump" sends the restored file straight to us, so no copy is left on disk.
        with subprocess.Popen(
            ["restic", "-r", str(vault), "dump", "latest", name_in_vault(path)],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        ) as restic:
            restored = fingerprint(restic.stdout)
        failed = restic.returncode != 0
        with open(path, "rb") as original:
            if failed or restored != fingerprint(original):
                raise VaultError(
                    f"{path} on {drive} does not match the original. If you edited it "
                    "just now, run the backup again. If not, don't trust this drive."
                )
    print(f"Restored {min(SAMPLE_FILES, len(files))} random files from {drive}. They all match.")


def backup(drive_a, drive_b, folders, password):
    """Back up to A, test A, copy A to B, then test B."""
    check_pair(drive_a, drive_b)
    a, b = open_vault(drive_a, password), open_vault(drive_b, password)
    folders = [Path(folder).resolve() for folder in folders]
    for folder in folders:
        if not folder.is_dir():
            raise VaultError(f"I can't find the folder {folder}.")
        if overlaps(folder, a) or overlaps(folder, b):
            raise VaultError(f"{folder} and a vault are inside each other. Pick another folder.")
    files = files_in(folders)
    if not files:
        raise VaultError("Those folders have no files in them, so there is nothing to back up.")
    need_room_for_backup(drive_a, drive_b, folders, files, password)
    save_settings([drive_a, drive_b], [vault_id(drive_a, password), vault_id(drive_b, password)],
                  folders)

    print(f"\n[1/4] Encrypting {len(files)} files onto {drive_a}")
    # Code 3 means restic saved most files but could not read some of them.
    result = run_restic(a, password, "backup", "--compression", "max", *folders, ok_codes=(0, 3))

    print(f"\n[2/4] Testing {drive_a}")
    check(drive_a, password)  # before copying, so damage never spreads to drive B
    if result.returncode == 0:
        compare_samples(drive_a, password, files)

    print(f"\n[3/4] Copying to {drive_b}")
    run_restic(b, password, "copy", "--from-repo", a, "--compression", "max",
               from_password=password)

    print(f"\n[4/4] Testing {drive_b}")
    check(drive_b, password)
    if result.returncode == 3:
        raise VaultError(
            "The backup is INCOMPLETE. restic could not read some files, named above. "
            "Close any program that is using them, then run the backup again."
        )
    compare_samples(drive_b, password, files)
    print("\nDone. Both drives hold a tested copy. Your own files were not changed.")


def replace(good_drive, new_drive, daily_password, recovery_key):
    """Pair the drive you still have with a new one, and copy every backup to it."""
    check_pair(good_drive, new_drive)
    # Try both on the good drive first, so a typing mistake can't end up on the new one.
    for password in (daily_password, recovery_key):
        good = open_vault(good_drive, password)
    new = vault_path(new_drive)
    if new.exists():  # an earlier replace was cut short, so carry on from there
        for password in (daily_password, recovery_key):
            open_vault(new_drive, password)
    need_room(new_drive, size_of(files_in([good])) - size_of(files_in([new])))

    print(f"\n[1/3] Testing {good_drive}")
    check(good_drive, daily_password)  # before copying, so damage never spreads

    print(f"\n[2/3] Copying every backup to {new_drive}")
    if not new.exists():
        make_vaults([new], daily_password, recovery_key, like=good)
    run_restic(new, daily_password, "copy", "--from-repo", good, "--compression", "max",
               from_password=daily_password)

    print(f"\n[3/3] Testing {new_drive}")
    check(new_drive, daily_password)

    # If the good drive is in the saved setup, put the new drive beside it.
    saved = read_settings()
    good_id = vault_id(good_drive, daily_password)
    if saved and good_id in saved["vaults"]:
        save_settings([good_drive, new_drive], [good_id, vault_id(new_drive, daily_password)],
                      saved["folders"])
    print(f"\nDone. {new_drive} now holds every backup from {good_drive}, and both passwords open it.")


def backups_on(drive, password):
    """Return the backups on a drive, oldest first."""
    result = run_restic(open_vault(drive, password), password, "snapshots", "--json", quiet=True)
    return sorted(json.loads(result.stdout) or [], key=lambda item: item["time"])


def describe(item):
    return f"{item['short_id']}  {item['time'][:16].replace('T', ' ')}  {', '.join(item['paths'])}"


def restore(drive, target, password, backup_id=None):
    """Bring one backup back into an empty folder, and verify every file."""
    vault, target = need_vault(drive), Path(target).resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise VaultError(f"{target} is not an empty folder. Pick a new one, so nothing is replaced.")
    if overlaps(target, vault):
        raise VaultError("Restore to a folder outside the vault.")
    backups = backups_on(drive, password)
    if not backups:
        raise VaultError(f"The vault on {drive} is empty.")
    chosen = backups[-1]
    if backup_id:
        matches = [item for item in backups if item["id"].startswith(backup_id)]
        if len(matches) != 1:
            raise VaultError(f"I found {len(matches)} backups called {backup_id}. Run list to see them.")
        chosen = matches[0]
    run_restic(vault, password, "restore", chosen["id"], "--target", target, "--verify")
    print(f"\nRestored to {target}:\n  {describe(chosen)}")
    if len(backups) > 1:
        print(f"This drive holds {len(backups)} backups. Run list to see the others.")


# ---------- questions we ask the person ----------

def ask_new_password():
    password = getpass.getpass(f"Choose a daily password ({MIN_PASSWORD} characters or more): ")
    if len(password) < MIN_PASSWORD:
        raise VaultError(f"That is shorter than {MIN_PASSWORD} characters. Nothing was created.")
    if password != getpass.getpass("Type it again: "):
        raise VaultError("Those two don't match. Nothing was created.")
    return password


def run_setup(args):
    sheet = Path(args.sheet).resolve()
    for drive in (args.drive_a, args.drive_b):
        if overlaps(sheet, drive):
            raise VaultError("Don't keep the recovery sheet on a drive that it opens.")
        need_no_vault(drive)
    if sheet.exists():
        raise VaultError(f"{sheet} already exists. Pick another name for the sheet. If it came from "
                         "a setup of these drives that was cut short, its key opens nothing.")
    password = ask_new_password()
    recovery_key = new_recovery_key()
    write_sheet(sheet, recovery_key)
    print(f"\nYour recovery sheet is at {sheet}. Print it or copy it by hand now.")
    if input("Type the LAST group of five from the sheet: ").strip().upper() != recovery_key[-5:]:
        raise VaultError(f"That doesn't match. No vault was created. Delete {sheet} and start again.")
    setup(args.drive_a, args.drive_b, password, recovery_key)
    print("\nBoth vaults are ready. Once the sheet is on paper, delete the file.")


def run_backup(args):
    drives, folders, saved = [args.drive_a, args.drive_b], args.folders, None
    if not folders:
        saved = read_settings()
        if not saved:
            raise VaultError("Nothing is saved yet. Type both drives and your folders this first time.")
        folders = saved["folders"]
        if args.drive_a and not args.drive_b:
            raise VaultError("Type both drives, or neither to use the saved ones.")
        if not args.drive_a:
            drives = saved["drives"]
        print("Using your saved setup:", *drives, *folders, sep="\n  ")
    password = getpass.getpass("Daily password or recovery key: ")
    # Windows can give a drive a new letter, so check that these are the same vaults.
    if not args.drive_a and {vault_id(drive, password) for drive in drives} != set(saved["vaults"]):
        raise VaultError(
            "These aren't the two drives you used last time. If their letters changed, run "
            "backup with both new letters. You don't need to type the folders again."
        )
    backup(*drives, folders, password)


def run_replace(args):
    daily_password = getpass.getpass("Daily password: ")
    recovery_key = getpass.getpass("Recovery key from your sheet: ").strip().upper()
    if daily_password == recovery_key:
        raise VaultError("Type your daily password first, then the recovery key.")
    replace(args.good_drive, args.new_drive, daily_password, recovery_key)


def main():
    parser = argparse.ArgumentParser(description="Two tested, encrypted copies of your folders.")
    parser.add_argument("--version", action="version", version=f"offshelf {VERSION}")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("setup", help="create an empty vault on two drives")
    p.add_argument("drive_a")
    p.add_argument("drive_b")
    p.add_argument("--sheet", required=True, help="where to save the recovery sheet to print")

    p = commands.add_parser("backup", help="back up folders to both drives and test them")
    p.add_argument("drive_a", nargs="?", help="leave out drives and folders to use the last ones")
    p.add_argument("drive_b", nargs="?")
    p.add_argument("folders", nargs="*", help="leave out only the folders if a drive letter changed")

    p = commands.add_parser("replace", help="copy every backup to a new drive when one dies")
    p.add_argument("good_drive")
    p.add_argument("new_drive")

    p = commands.add_parser("check", help="read back every byte on one drive")
    p.add_argument("drive")

    p = commands.add_parser("list", help="show the backups on one drive")
    p.add_argument("drive")

    p = commands.add_parser("restore", help="bring a backup back into an empty folder")
    p.add_argument("drive")
    p.add_argument("target")
    p.add_argument("--backup", help="the ID from list (the newest backup if left out)")

    args = parser.parse_args()
    need_restic()
    if args.command == "setup":
        return run_setup(args)
    if args.command == "backup":
        return run_backup(args)
    if args.command == "replace":
        return run_replace(args)

    password = getpass.getpass("Daily password or recovery key: ")
    if args.command == "check":
        check(args.drive, password)
        print(f"Every byte on {args.drive} was read back and is fine.")
    elif args.command == "list":
        for item in backups_on(args.drive, password):
            print(describe(item))
    elif args.command == "restore":
        restore(args.drive, args.target, password, args.backup)


if __name__ == "__main__":
    try:
        main()
    except VaultError as problem:
        sys.exit(f"\nSTOPPED: {problem}")
    except KeyboardInterrupt:
        sys.exit("\nSTOPPED: you pressed Ctrl+C. Your own files were not changed.")
