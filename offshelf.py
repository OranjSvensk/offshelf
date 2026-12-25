# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""offshelf: two tested, encrypted copies of your folders.

Backs up folders to two drives, then proves both can be restored. A program
called restic does the encrypting. This file only runs restic in a safe order
and checks the results.

It only ever READS your folders. Nothing in here deletes or changes them.

    python offshelf.py setup   DRIVE_A DRIVE_B --sheet recovery-sheet.txt
    python offshelf.py backup  DRIVE_A DRIVE_B FOLDER [FOLDER ...]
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
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

VAULT_FOLDER = "offshelf-vault"  # the folder we create on each drive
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


def name_in_vault(path):
    """restic stores C:\\Photos\\a.jpg under the name /C/Photos/a.jpg."""
    return "/" + Path(path).as_posix().replace(":", "", 1).lstrip("/")


def fingerprint(stream):
    """A SHA-256 fingerprint. Two files match only if every byte is the same."""
    sha = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        sha.update(chunk)
    return sha.hexdigest()


# ---------- the five commands ----------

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


def setup(drive_a, drive_b, daily_password, recovery_key):
    """Create an empty vault on each drive. Both passwords open both vaults."""
    a, b = vault_path(drive_a), vault_path(drive_b)
    if a == b:
        raise VaultError("Drive A and drive B are the same place. A copy needs a second drive.")
    for drive, vault in ((drive_a, a), (drive_b, b)):
        if not Path(drive).is_dir():
            raise VaultError(f"I can't find {drive}. Is the drive plugged in?")
        if vault.exists():
            raise VaultError(f"{vault} already exists, so I left it alone.")
    # shortcut: this can't spot two partitions on one disk, so the README warns about it.
    if os.stat(drive_a).st_dev == os.stat(drive_b).st_dev:
        print("NOTE: both folders are on the same drive. That's fine for practice, "
              "but a real second copy needs a second drive.")

    run_restic(a, daily_password, "init")
    # Cutting files into pieces the same way on both drives saves space on B.
    run_restic(b, daily_password, "init", "--from-repo", a, "--copy-chunker-params",
               from_password=daily_password)

    # restic reads a second password from a file, so make one and remove it at once.
    with tempfile.TemporaryDirectory() as folder:
        key_file = Path(folder) / "key"
        key_file.write_text(recovery_key, encoding="utf-8")
        for vault in (a, b):
            run_restic(vault, daily_password, "key", "add", "--new-password-file", key_file)


def check(drive, password):
    """Read back every byte. restic's quick check can miss a damaged file."""
    run_restic(need_vault(drive), password, "check", "--read-data")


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
    a, b = need_vault(drive_a), need_vault(drive_b)
    folders = [Path(folder).resolve() for folder in folders]
    for folder in folders:
        if not folder.is_dir():
            raise VaultError(f"I can't find the folder {folder}.")
        if overlaps(folder, a) or overlaps(folder, b):
            raise VaultError(f"{folder} and a vault are inside each other. Pick another folder.")
    files = files_in(folders)
    if not files:
        raise VaultError("Those folders have no files in them, so there is nothing to back up.")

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


def backups_on(drive, password):
    """Return the backups on a drive, oldest first."""
    result = run_restic(need_vault(drive), password, "snapshots", "--json", quiet=True)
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
    if sheet.exists():
        raise VaultError(f"{sheet} already exists. Pick another name for the sheet.")
    for drive in (args.drive_a, args.drive_b):
        if overlaps(sheet, drive):
            raise VaultError("Don't keep the recovery sheet on a drive that it opens.")
        if vault_path(drive).exists():
            raise VaultError(f"{vault_path(drive)} already exists, so I left it alone.")
    password = ask_new_password()
    recovery_key = new_recovery_key()
    write_sheet(sheet, recovery_key)
    print(f"\nYour recovery sheet is at {sheet}. Print it or copy it by hand now.")
    if input("Type the LAST group of five from the sheet: ").strip().upper() != recovery_key[-5:]:
        raise VaultError(f"That doesn't match. No vault was created. Delete {sheet} and start again.")
    setup(args.drive_a, args.drive_b, password, recovery_key)
    print("\nBoth vaults are ready. Once the sheet is on paper, delete the file.")


def main():
    parser = argparse.ArgumentParser(description="Two tested, encrypted copies of your folders.")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("setup", help="create an empty vault on two drives")
    p.add_argument("drive_a")
    p.add_argument("drive_b")
    p.add_argument("--sheet", required=True, help="where to save the recovery sheet to print")

    p = commands.add_parser("backup", help="back up folders to both drives and test them")
    p.add_argument("drive_a")
    p.add_argument("drive_b")
    p.add_argument("folders", nargs="+")

    p = commands.add_parser("check", help="read back every byte on one drive")
    p.add_argument("drive")

    p = commands.add_parser("list", help="show the backups on one drive")
    p.add_argument("drive")

    p = commands.add_parser("restore", help="bring a backup back into an empty folder")
    p.add_argument("drive")
    p.add_argument("target")
    p.add_argument("--backup", help="the ID from list (the newest backup if left out)")

    args = parser.parse_args()
    if not shutil.which("restic"):
        raise VaultError("restic isn't installed. See 'Before you start' in the README.")
    if args.command == "setup":
        return run_setup(args)

    password = getpass.getpass("Daily password or recovery key: ")
    if args.command == "backup":
        backup(args.drive_a, args.drive_b, args.folders, password)
    elif args.command == "check":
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
