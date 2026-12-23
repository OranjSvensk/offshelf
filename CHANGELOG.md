# Changelog

What changed in each version of offshelf, newest first.

## 0.1.0 (not released yet)

The encrypted backup:

- Backs up folders to two encrypted drives and tests both copies.
- Checks a drive byte by byte, lists its backups and restores any of them.
- Starts again cleanly after a setup or backup that was cut short.
- `replace` pairs the drive you still have with a new one when a drive dies.
- Stops before a backup starts if a drive is too small for it.
- Remembers your drives and folders, so the next backup is just `backup`.
- Checks that restic is 0.17.1 or newer before it does anything.
- `--version` shows which version you have.
