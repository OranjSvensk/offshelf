# Security

## Report a problem privately

If you find a way that offshelf could expose or lose someone's files, please don't open a public issue. Use [Report a vulnerability](https://github.com/OranjSvensk/offshelf/security/advisories/new) in this repo's Security tab. The report stays private while I work on a fix.

Tell me:

- what goes wrong, and the steps that cause it
- your version (`python offshelf.py --version` and `restic version`)
- whether you were on Windows or Linux

Never send a password, a recovery key or real files. Use a practice folder instead.

This is a one-person project, so I can't promise how fast I'll reply. I fix problems in the newest version only.

## Problems in restic

[restic](https://restic.net) does the encrypting. If the problem is in restic itself, please report it to the [restic project](https://github.com/restic/restic/security).

## What offshelf can't protect you from

- Someone who has your recovery sheet or your daily password can read your backups.
- A virus on your PC can read your files and reach any drive that is plugged in. Unplug both drives after each backup.
- The saved setup in `.offshelf.json` isn't encrypted. It names your drives and folders, but never holds a password or the recovery key.
