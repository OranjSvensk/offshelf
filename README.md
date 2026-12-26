<!--
Copyright (c) 2026 Ryan Ven
SPDX-License-Identifier: Apache-2.0
-->

# offshelf

Move your online files home: encrypted, tested backups on drives you own, plus a local media library.

**This is an early draft.** The backup part passes its tests on Windows and Linux, using temporary folders. I haven't tested it on real USB drives yet, so don't make it the only home for anything you care about. The media library isn't built yet.

## What it does

offshelf backs up folders to two drives and proves that both can be restored.

1. It encrypts your folders onto drive A. Encrypted means scrambled, so nobody can read it without a password.
2. It reads back every byte on drive A, then restores a few random files and compares them with yours.
3. It copies the backup to drive B and runs the same tests there.

A free program called [restic](https://restic.net) does the encrypting. offshelf runs it in a safe order and checks the results. If offshelf ever disappears, restic alone can still open your drives.

offshelf only reads your folders. It never deletes or changes them, and it never deletes anything online.

If a drive is too small, offshelf stops before the backup starts. If a backup is cut short, run the same command again and it carries on.

## Before you start

You need two things on your PC:

- **Python 3.10 or newer**, from [python.org](https://www.python.org/downloads/).
- **restic 0.17.1 or newer.** In PowerShell, run the line below, then open a new PowerShell window. offshelf tells you if your restic is too old, which can happen with the one some Linux systems install.

```powershell
winget install --exact --id restic.restic
```

Download this repo and open PowerShell in its folder.

## Try it safely first

This uses ordinary folders in place of drives, so nothing of yours is touched.

**1. Run the tests.** They use temporary folders and take about 10 minutes. The last line should say `OK`. Some tests damage a pretend backup on purpose, so error messages along the way are normal.

```powershell
python test_offshelf.py
```

**2. Make a practice folder and two pretend drives.**

```powershell
mkdir C:\offshelf-practice\files, C:\offshelf-practice\A, C:\offshelf-practice\B
"my test file" > C:\offshelf-practice\files\hello.txt
```

**3. Set up both "drives".** You choose a daily password, and offshelf makes a recovery key and saves it on a sheet.

```powershell
python offshelf.py setup C:\offshelf-practice\A C:\offshelf-practice\B --sheet C:\offshelf-practice\recovery-sheet.txt
```

**4. Back up the practice folder.**

```powershell
python offshelf.py backup C:\offshelf-practice\A C:\offshelf-practice\B C:\offshelf-practice\files
```

**5. Restore from B, using only the recovery key from the sheet.**

```powershell
python offshelf.py restore C:\offshelf-practice\B C:\offshelf-practice\restored
```

Look inside `restored`. It rebuilds the full path, so your file is a few folders down.

**6. Practice losing a drive.** Pretend A died: make a new "drive" C and copy everything to it from B. This asks for your daily password, then the recovery key.

```powershell
mkdir C:\offshelf-practice\C
python offshelf.py replace C:\offshelf-practice\B C:\offshelf-practice\C
```

## Use real drives

Use two separate USB drives, not two partitions on one drive. Swap in your own drive letters below. Files already on the drives stay as they are, because offshelf only adds a folder called `offshelf-vault`.

```powershell
python offshelf.py setup E:\ F:\ --sheet C:\Users\Example\recovery-sheet.txt
python offshelf.py backup E:\ F:\ "C:\Users\Example\Pictures" "C:\Users\Example\Documents"
```

After the first backup, offshelf remembers your drives and folders. The next one is just:

```powershell
python offshelf.py backup
```

- **What it saves:** the drives and folders you typed last, in a file called `.offshelf.json` in your user folder. It never saves a password or the recovery key.
- **Changed drive letters:** offshelf checks that these are the same two drives as last time. If Windows gave them new letters, type both drives once, such as `backup G:\ H:\`. You don't need to type the folders again.
- **Recovery sheet:** print it, keep it away from the drives, then delete the file. Don't save it in a folder that syncs online. If you lose both the sheet and your daily password, your backup can't be opened by anyone.
- **After each backup:** unplug both drives, and keep one somewhere else. An unplugged drive can't be reached by a virus.
- **Now and then:** plug one drive in and run `check`. It works best on a freshly plugged-in drive, because Windows can answer from its own memory right after a backup.

```powershell
python offshelf.py check E:\
python offshelf.py list E:\
```

`list` shows every backup on a drive. `restore` uses the newest one unless you add `--backup` and an ID from the list.

## If a drive dies

Plug in the drive that still works and a new one, then run `replace` with the good drive first. Don't run `setup` again.

```powershell
python offshelf.py replace F:\ G:\
```

It tests the good drive, copies every backup to the new one and tests that too. You need both your daily password and the recovery key, so both will open the new drive. If it's cut short, run it again.

## If a backup is cut short

Run the same command again. A power cut or a closed window can leave a lock on the drive, which is restic's "in use" marker. offshelf removes it only when the program that made it is gone. If you still see "in use" and nothing else is running, wait 30 minutes and try again.

## Get your files out of online accounts

offshelf doesn't sign in to anything yet. Download your files first, then back up the folder you saved them in.

**Google (Photos, Gmail, Drive and more)**

1. Open [Google Takeout](https://takeout.google.com) and pick what you want.
2. Choose the 50 GB file size, so you get fewer files.
3. Download every part when Google emails you. The links stop working after about 7 days.

**Proton**

- **Mail:** run the [Proton Mail Export Tool](https://proton.me/support/proton-mail-export-tool).
- **Drive:** download your folders from the website or the app.
- **Calendar:** in the web app's settings, open Import/export and download each calendar.
- **Contacts:** in the web app, select all contacts and export them.
- **Pass:** export from the web app or browser extension, and choose the encrypted file.

**Dropbox**

- Download folders from the website. Each one must be under 250 GB and 10,000 files. For more than that, let the Dropbox app sync everything to your PC.

Keep your online copies until you've restored from both drives yourself.

## Good to know

- **Online-only files:** if a file shows a cloud icon in OneDrive or Dropbox, it isn't really on your PC. Set the folder to stay on the device before you back it up.
- **Size:** documents shrink a lot. Photos, music and video barely shrink, because those files are already compressed.
- **Space:** old backups are never removed, so drives slowly fill up. Only new and changed files take more space.
- **Open files:** if a program is using a file, the backup may skip it. offshelf then says the backup is INCOMPLETE.

## What's next

1. Test with real USB drives.
2. Add the media library, so movies, music and photos can stream to a phone on home Wi-Fi.
3. Copy from Dropbox and OneDrive automatically.
4. Spread big collections across several drives.

See the [changelog](CHANGELOG.md) for what's in each version. To report a security problem, see [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE). Copyright (c) 2026 Ryan Ven. restic is a separate program with its own license.

Releases distributed before this license change retain their original MIT terms. Separately licensed third-party materials retain their own licenses.
