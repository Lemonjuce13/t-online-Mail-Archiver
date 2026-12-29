# T-Online Mail Archive
 
A small Python script that downloads a complete `@t-online.de` or `@magenta.de` mailbox and saves every email to your computer, named by sender, subject and date. Emails can be stored as single `.eml` files, or as one folder per email with a readable HTML, Markdown or text version and the attachments as normal files.
 
It is useful if you are leaving Telekom and want to keep your emails before the mailbox is deleted.
 
## Features
 
- Archives all mail folders on the server by default, including sent, spam, trash and your own folders
- Keeps your folder structure
- Choose which mail folders to save, or leave some out
- Four formats: `eml`, `html`, `md` and `txt`
- Keeps attachments, either inside the `.eml` file or as separate files
- Converts an existing `.eml` archive to another format without going online
- Read-only: never deletes, moves or marks emails as read
- Can be stopped and run again; only emails that are still missing are downloaded
- No extra packages needed
 
## Requirements
 
- Python 3.8 or newer
- A **Passwort für E-Mail-Programme**, which is separate from your normal Telekom login password
 
To set the password, log in to the Telekom E-Mail Center and go to:
 
> Zahnrad (Einstellungen) > Alle Einstellungen anzeigen > Passwörter > Passwort für E-Mail-Programme
 
## Usage
 
```
python tonline_mail_archive.py
```
 
The script asks for your email address, password, format and mail folders, then saves everything to a `Mail-Archive` folder next to the script.
 
### Options
 
| Flag | Description | Default |
| --- | --- | --- |
| `--email` | Your email address | Asks when run |
| `--password` | Your password for email programs | Asks when run |
| `--output` | Folder to store the archive in, as an absolute or relative path | `Mail-Archive` next to the script |
| `--format` | `eml`, `html`, `md` or `txt`, see [Formats](#formats) | Asks when run; `eml` if the login is already provided |
| `--no-eml` | With `html`, `md` or `txt`: don't keep the original `.eml` in each folder | Original is kept |
| `--only FOLDER ...` | Save only these mail folders, see [Choosing folders](#choosing-folders) | All folders |
| `--skip FOLDER ...` | Leave out these mail folders | None |
| `--convert [FOLDER]` | Convert an existing archive instead of downloading, see [Converting](#converting-an-existing-archive) | `Mail-Archive` next to the script |
| `-h`, `--help` | Show the help text | |
 
Relative paths start from the folder your terminal is in, not from the script's location.
 
### Examples
 
Choose where to store the archive:
 
```
python tonline_mail_archive.py --output "../mail-archive/"
```
 
Save one folder per email, with attachments as separate files:
 
```
python tonline_mail_archive.py --format html
```
 
Provide everything in one call:
 
```
python tonline_mail_archive.py --email you@t-online.de --password "your-password" --output "D:\Backup\Mail-Archive"
```
 
> [!WARNING]
> A password passed with `--password` usually stays in your terminal history. Leave the flag out to be asked for it instead.
 
## Choosing folders
 
In interactive mode, the script lists your folders after logging in. All of them are marked at first:
 
```
Which folders should be saved?
 
  [✓] INBOX  (1250 emails)
> [ ] INBOX/Newsletter  (830 emails)
  [ ] Spam  (41 emails)
  Continue (1 of 3 folders, 1250 emails)
 
Up/Down = move   Enter = mark/unmark   A = all/none   then choose Continue
```
 
| Key | Action |
| --- | --- |
| Up / Down | Move |
| Enter or Space | Mark or unmark the folder |
| A | Mark all or none |
| Enter on "Continue" | Start |
 
Some terminals, such as Git Bash on Windows, don't support this menu. The script then shows a numbered list, and you type `1,3-5` for only these folders, or `not 2,4` for all except these.
 
The same with flags:
 
```
python tonline_mail_archive.py --skip Spam "INBOX/Newsletter"
python tonline_mail_archive.py --only INBOX "INBOX/Invoices*"
```
 
- Capitalization doesn't matter, and `_` can be used instead of a space.
- Subfolders are separate: `--skip Work` keeps `Work/Projects`. Use `*` to match several folders: `"Work*"` matches every folder starting with `Work`, including its subfolders.
- Put names with spaces or `*` in quotes.
- If a name doesn't exist, the script stops and lists the available folders.
- With both flags, `--skip` is applied to the folders chosen by `--only`.
- Folders that were left out are listed at the end. You can run the script again later to add them.
 
> [!CAUTION]
> Emails in folders you leave out are lost once the mailbox is deleted.
 
## Formats
 
| Format | Result | Best for |
| --- | --- | --- |
| `eml` | One file per email, attachments inside | Complete backup, opening in an email program |
| `html` | One folder per email | Reading emails as they originally looked, in any browser |
| `md` | One folder per email | Notes, searching, further processing |
| `txt` | One folder per email | Plain, simple text |
 
With `html`, `md` and `txt`, each email gets its own folder:
 
```
shop@example.com-Your_invoice_for_March-20240315_143207/
├── email.html        the readable email (or email.md / email.txt)
├── invoice.pdf       attachments as normal files
├── inline/           images shown inside the email
│   └── logo.png
└── original.eml      the untouched original
```
 
- **The original is kept by default.** The other formats don't contain everything, such as the technical headers. Use `--no-eml` to save space.
- **Images from the internet are not loaded**, because they can tell the sender that you opened the email. Newsletters may therefore show gaps. Images sent with the email are kept.
- **Scripts and forms are removed** from HTML emails.
- **Attachments in the spam folder are not extracted.** They stay inside `original.eml`, which is kept for those emails even with `--no-eml`.
- If an email can't be converted, it is saved as `original.eml` only and listed under problems.
 
## Converting an existing archive
 
You can download everything as `.eml` once and create other formats later, even after the mailbox is gone:
 
```
python tonline_mail_archive.py --convert "../mail-archive" --format html
```
 
The result goes to a new folder next to the original, here `../mail-archive-html`. Use `--output` to choose another one. The original archive is not changed.
 
An `html`, `md` or `txt` archive can be converted too, as long as it still contains the `original.eml` files. `--only`, `--skip` and `SKIP_FOLDERS` work here too.
 
## File names
 
With the default `eml` format:
 
```
Mail-Archive/
├── already_saved.txt
└── INBOX/
    ├── shop@example.com-Your_invoice_for_March-20240315_143207.eml
    └── Travel/
        └── hotel@example.com-Booking_confirmation-20240402_091500.eml
```
 
Files and folders are named `SENDER-SUBJECT-DATE_TIME`:
 
- Spaces and characters that are not allowed in file names become `_`
- Dashes in the subject become `_`, because `-` separates the fields
- Sender addresses keep their dashes, so split names from the right: `name.rsplit("-", 2)`
- Long subjects and attachment names are shortened, in the names only
- Emails that would get the same name are numbered: `_2`, `_3` and so on
- Times are in your computer's time zone
 
`already_saved.txt` records which emails have been downloaded. Keep it if you want to run the script again.
 
## Settings in the script
 
These can be changed at the top of `tonline_mail_archive.py`:
 
| Setting | Purpose |
| --- | --- |
| `EMAIL`, `PASSWORD` | Saved login details; flags override them |
| `ARCHIVE` | Default archive folder |
| `MAX_SUBJECT`, `MAX_SUBJECT_FOLDER` | Maximum subject length in `.eml` file names and in folder names |
| `MAX_ATTACHMENT` | Maximum length of attachment names |
| `SPAM_FOLDERS` | Folders whose attachments are not extracted |
| `SKIP_FOLDERS` | Folders to always leave out, such as `{"Spam", "INBOX/Newsletter"}` |
 
`SKIP_FOLDERS` follows the same rules as `--skip`, but names that don't exist are ignored.
 
> [!CAUTION]
> Never commit the script with your password filled in, and never commit your mail archive.
 
## Opening the emails
 
`.eml` files open in Thunderbird, Outlook classic, Apple Mail and most other email programs. They are text files, so a text editor works too, although attachments appear there as encoded text.
 
## Troubleshooting
 
**Login failed**
- Use the Passwort für E-Mail-Programme, not your Telekom login password.
- Check in the E-Mail Center settings that IMAP access is switched on.
 
**No connection**
- Telekom blocks email programs outside Germany, Austria and Switzerland. Turn off any foreign VPN.
 
**Connection lost during the download**
- Run the same command again. It continues where it stopped.
 
**File errors on Windows**
- Use a shorter archive path, such as `C:\Mail`. Windows can have trouble with paths over about 260 characters.
 
## Limitations
 
- Attachments packed by Outlook as `winmail.dat` are saved as that file, not unpacked.
- HTML emails with complex layouts can look untidy as `md` or `txt`.
- Contacts and calendars are not included.
- Emails stored only on your computer are not included.
- Each run archives one mailbox. Use a different `--output` folder for each address.
 
## Disclaimer
 
This is an unofficial project and is not affiliated with Deutsche Telekom or t-online.de. Check that your archive is complete before you delete your mailbox or let it expire.