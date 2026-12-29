# T-Online Mail Archive
 
A small Python script that downloads a complete `@t-online.de` or `@magenta.de` mailbox and saves every email as its own `.eml` file, named by sender, subject and date.
 
It is useful if you are leaving Telekom and want to keep your emails before the mailbox is deleted.
 
## Features
 
- Archives all mail folders on the server, including sent, spam, trash and your own folders
- Keeps your folder structure
- Keeps attachments, which are stored inside each `.eml` file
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
 
The script asks for your email address and password, then saves everything to a `Mail-Archive` folder next to the script.
 
### Options
 
| Flag | Description | Default |
| --- | --- | --- |
| `--email` | Your email address | Asks when run |
| `--password` | Your password for email programs | Asks when run |
| `--output` | Folder to store the archive in, as an absolute or relative path | `Mail-Archive` next to the script |
| `-h`, `--help` | Show the help text | |
 
Relative paths start from the folder your terminal is in, not from the script's location.
 
### Examples
 
Choose where to store the archive:
 
```
python tonline_mail_archive.py --output "../mail-archive/"
```
 
Provide everything in one call:
 
```
python tonline_mail_archive.py --email you@t-online.de --password "your-password" --output "D:\Backup\Mail-Archive"
```
 
> [!WARNING]
> A password passed with `--password` usually stays in your terminal history. Leave the flag out to be asked for it instead.
 
## File names
 
```
Mail-Archive/
├── already_saved.txt
└── INBOX/
    ├── shop@example.com-Your_invoice_for_March-20240315_143207.eml
    └── Travel/
        └── hotel@example.com-Booking_confirmation-20240402_091500.eml
```
 
The format is `SENDER-SUBJECT-DATE_TIME.eml`:
 
- Spaces and characters that are not allowed in file names become `_`
- Dashes in the subject become `_`, because `-` separates the fields
- Sender addresses keep their dashes, so split names from the right: `name.rsplit("-", 2)`
- Long subjects are shortened in the file name only
- Emails that would get the same name are numbered: `_2`, `_3` and so on
- Times are in your computer's time zone
 
`already_saved.txt` records which emails have been downloaded. Keep it if you want to run the script again.
 
## Settings in the script
 
These can be changed at the top of `tonline_mail_archive.py`:
 
| Setting | Purpose |
| --- | --- |
| `EMAIL`, `PASSWORD` | Saved login details; flags override them |
| `ARCHIVE` | Default archive folder |
| `MAX_SUBJECT` | Maximum subject length in file names |
| `SKIP_FOLDERS` | Folders to leave out, such as `{"Spam", "INBOX/Newsletter"}` |
 
Folder names in `SKIP_FOLDERS` must match what the script prints while running. Subfolders need their own entry.
 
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
 
- Contacts and calendars are not included.
- Emails stored only on your computer are not included.
- Each run archives one mailbox. Use a different `--output` folder for each address.
 
## Disclaimer
 
This is an unofficial project and is not affiliated with Deutsche Telekom or t-online.de. Check that your archive is complete before you delete your mailbox or let it expire.
 
