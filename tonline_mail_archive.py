"""
Archive a t-online.de / magenta.de mailbox as individual .eml files.

Result:  Mail-Archive/<mail folder>/sender@example.com-Your_invoice_for_March-20240315_143207.eml

File names are SENDER-SUBJECT-DATE_TIME. Spaces become "_", and any "-" inside the
subject becomes "_" too. A sender address may contain "-" itself, so split from the
right:  sender, subject, date = name.rsplit("-", 2)

- Read-only: never deletes, moves or marks anything as read on the server.
- Safe to stop and re-run: only emails not yet saved are downloaded.
- Needs Python 3.8+ and no extra packages.

Run:  python tonline_mail_archive.py
 or:  python tonline_mail_archive.py --email you@t-online.de --password "secret"
 or:  python tonline_mail_archive.py --output "D:\\Backup\\Mail-Archive"

Login details are taken from the command line first, then from EMAIL / PASSWORD
below. Whatever is still missing is asked for when the script starts.
"""
import argparse
import base64
import email
import email.policy
import getpass
import imaplib
import json
import os
import re
import sys
import time
from datetime import timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

# ---- Your login (optional) ----------------------------------------------------
# Use the "Passwort für E-Mail-Programme", not your normal Telekom login password.
# Keep the r and the quotes. If you fill in PASSWORD, don't share this file.
EMAIL = r""
PASSWORD = r""
# -------------------------------------------------------------------------------

SERVER = "secureimap.t-online.de"
PORT = 993
ARCHIVE = Path(__file__).resolve().parent / "Mail-Archive"  # or use --output
MAX_SUBJECT = 60  # longer subjects are cut in the file name (the email keeps the full one)
SKIP_FOLDERS = set()  # e.g. {"Spam", "Trash"}: names as printed when running


def decode_folder(name):
    """IMAP folder names use 'modified UTF-7' for umlauts etc."""
    def repl(m):
        if not m.group(1):
            return "&"
        b64 = m.group(1).replace(",", "/")
        return base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-16-be")
    return re.sub(r"&([^-]*)-", repl, name)


def safe(text, limit=80):
    """Make text usable as a Windows/macOS/Linux file name."""
    text = re.sub(r'[\s<>:"/\\|?*\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\ufeff]+', "_", text)
    text = re.sub(r"_{2,}", "_", text).strip("_.")[:limit]
    # emojis etc. take several bytes, and file systems limit names to 255 bytes
    text = text.encode("utf-8", "replace")[:130].decode("utf-8", "ignore").strip("_.")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", text):
        text = "_" + text
    return text or "unknown"


def list_folders(imap):
    """Yield (raw server name, path parts) for every selectable folder."""
    status, rows = imap.list()
    if status != "OK":
        raise RuntimeError("Could not list folders")
    for row in rows:
        if not row:
            continue
        literal = None
        if isinstance(row, tuple):
            row, literal = row
        m = re.match(r'\((.*?)\) (NIL|"(?:\\.|[^"])*") ?(.*)$', row.decode("ascii", "replace"))
        if not m or "\\noselect" in m.group(1).lower():
            continue
        name = literal.decode("ascii", "replace") if literal else m.group(3)
        if not literal and name.startswith('"'):
            name = re.sub(r"\\(.)", r"\1", name[1:-1])
        sep = None if m.group(2) == "NIL" else re.sub(r"\\(.)", r"\1", m.group(2)[1:-1])
        parts = name.split(sep) if sep else [name]
        yield name, [decode_folder(p) for p in parts]


def header(msg, name):
    """Header value as plain text, also if it was sent unencoded."""
    raw = next((v for k, v in msg.raw_items() if k.lower() == name.lower()), "")
    data = raw.encode("utf-8", "surrogateescape")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def decode_subject(text):
    try:
        return str(make_header(decode_header(text)))
    except Exception:  # broken encoding: keep the text as it was sent
        return text


def file_stem(raw, meta):
    msg = email.message_from_bytes(raw, policy=email.policy.compat32)
    try:
        when = parsedate_to_datetime(header(msg, "Date"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        stamp = when.astimezone().strftime("%Y%m%d_%H%M%S")
    except Exception:  # missing or broken Date header: use the arrival time
        arrived = imaplib.Internaldate2tuple(meta)
        stamp = time.strftime("%Y%m%d_%H%M%S", arrived) if arrived else "unknown_date"
    sender = safe(parseaddr(header(msg, "From"))[1] or "unknown_sender", 64)
    subject = safe(re.sub(r"[-\u2010-\u2015]", "_", decode_subject(header(msg, "Subject"))), MAX_SUBJECT)
    if subject == "unknown":
        subject = "no_subject"
    return f"{sender}-{subject}-{stamp}"


def save(folder, stem, raw):
    folder.mkdir(parents=True, exist_ok=True)
    target, n = folder / f"{stem}.eml", 2
    while target.exists():  # same sender, subject and second
        target, n = folder / f"{stem}_{n}.eml", n + 1
    tmp = folder / "download.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, target)


def main():
    parser = argparse.ArgumentParser(description="Archive a t-online.de mailbox as .eml files")
    parser.add_argument("--email", default=EMAIL, help="your email address")
    parser.add_argument("--password", default=PASSWORD, help="your password for email programs")
    parser.add_argument("--output", default=str(ARCHIVE), metavar="FOLDER",
                        help="folder to store the archive in (default: %(default)s)")
    args = parser.parse_args()
    archive = Path(args.output.strip().rstrip('"')).expanduser().resolve()
    try:
        archive.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        sys.exit(f"Cannot use the folder {archive}: {e}")
    print("Saving to:", archive)
    address = (args.email or input("Email address: ")).strip()
    password = args.password or getpass.getpass("Password for email programs (stays invisible): ")
    log_path = archive / "already_saved.txt"
    done = set(log_path.read_text("utf-8").splitlines()) if log_path.exists() else set()

    imap = imaplib.IMAP4_SSL(SERVER, PORT, timeout=120)
    try:
        imap.login(address, password)
    except imaplib.IMAP4.error as e:
        sys.exit(f"Login failed: {e}\nUse the 'Passwort für E-Mail-Programme', "
                 "not your normal Telekom login password.")

    on_server = saved = 0
    problems = []
    with log_path.open("a", encoding="utf-8") as log:
        for raw_name, parts in list_folders(imap):
            label = "/".join(parts)
            if label in SKIP_FOLDERS:
                print(f"{label}: skipped")
                continue
            quoted = '"' + raw_name.replace("\\", "\\\\").replace('"', '\\"') + '"'
            status, _ = imap.select(quoted, readonly=True)
            if status != "OK":
                problems.append(f"{label}: folder could not be opened")
                continue
            validity = (imap.response("UIDVALIDITY")[1] or [b"0"])[0]
            validity = validity.decode() if validity else "0"
            status, data = imap.uid("SEARCH", "ALL")
            if status != "OK":
                problems.append(f"{label}: emails could not be listed")
                continue
            uids = (data[0] or b"").decode().split()
            on_server += len(uids)
            target = archive.joinpath(*(safe(p) for p in parts))
            print(f"{label}: {len(uids)} emails")
            for i, uid in enumerate(uids, 1):
                key = json.dumps([address.lower(), raw_name, validity, uid])
                if key in done:
                    continue
                try:
                    status, data = imap.uid("FETCH", uid, "(INTERNALDATE BODY.PEEK[])")
                    hit = next((d for d in data if isinstance(d, tuple)), None)
                    if status != "OK" or hit is None:
                        raise RuntimeError("server returned no content")
                    # INTERNALDATE may arrive before or after the message body
                    meta = hit[0] + b" " + b" ".join(d for d in data if isinstance(d, bytes))
                    save(target, file_stem(hit[1], meta), hit[1])
                except (imaplib.IMAP4.abort, ConnectionError, TimeoutError) as e:
                    sys.exit(f"\nConnection lost ({e}). Run the script again; it continues here.")
                except Exception as e:
                    problems.append(f"{label}, email {uid}: {e}")
                    continue
                log.write(key + "\n")
                log.flush()
                done.add(key)
                saved += 1
                if i % 50 == 0:
                    print(f"  {i}/{len(uids)}")
    imap.logout()

    print(f"\nOn server: {on_server}   newly saved: {saved}   problems: {len(problems)}")
    for p in problems:
        print("  -", p)
    print("Archive folder:", archive)


if __name__ == "__main__":
    main()
