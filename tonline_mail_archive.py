"""
Archive a t-online.de / magenta.de mailbox, one file or folder per email.

--format eml (default):
    Mail-Archive/INBOX/sender@example.com-Your_invoice-20240315_143207.eml
--format html, md or txt:
    Mail-Archive/INBOX/sender@example.com-Your_invoice-20240315_143207/
        email.html      the readable email
        invoice.pdf     attachments as normal files
        inline/         images shown inside the email
        original.eml    the untouched original (leave out with --no-eml)

Names are SENDER-SUBJECT-DATE_TIME. Spaces become "_", and any "-" inside the
subject becomes "_" too. A sender address may contain "-" itself, so split from the
right:  sender, subject, date = name.rsplit("-", 2)

- Read-only: never deletes, moves or marks anything as read on the server.
- Safe to stop and re-run: only emails not yet saved are downloaded.
- Needs Python 3.8+ and no extra packages.

Run:  python tonline_mail_archive.py
 or:  python tonline_mail_archive.py --format html --output "../mail-archive"
 or:  python tonline_mail_archive.py --skip Spam "INBOX/Newsletter*"
 or:  python tonline_mail_archive.py --convert "../mail-archive" --format md
All options:  python tonline_mail_archive.py --help

Login details are taken from the command line first, then from EMAIL / PASSWORD
below. Whatever is still missing is asked for when the script starts.
"""
import argparse
import base64
import email
import email.policy
import fnmatch
import getpass
import html
import imaplib
import json
import mimetypes
import os
import re
import shutil
import sys
import time
from datetime import timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote

try:
    import msvcrt  # reading single keys on Windows
except ImportError:
    msvcrt = None
try:
    import select
    import termios  # the same on macOS and Linux
    import tty
except ImportError:
    termios = None

# ---- Your login (optional) ----------------------------------------------------
# Use the "Passwort für E-Mail-Programme", not your normal Telekom login password.
# Keep the r and the quotes. If you fill in PASSWORD, don't share this file.
EMAIL = r""
PASSWORD = r""
# -------------------------------------------------------------------------------

SERVER = "secureimap.t-online.de"
PORT = 993
ARCHIVE = Path(__file__).resolve().parent / "Mail-Archive"  # or use --output
MAX_SUBJECT = 60  # longer subjects are cut in .eml file names (the email keeps the full one)
MAX_SUBJECT_FOLDER = 40  # the same for folder names; shorter because of Windows path limits
MAX_ATTACHMENT = 60  # longer attachment names are cut, the file extension is kept
# Attachments in these folders are not extracted, they stay inside original.eml
SPAM_FOLDERS = {"spam", "junk", "spamverdacht", "junk-e-mail", "junk_e-mail"}
SKIP_FOLDERS = set()  # always leave these out, e.g. {"Spam", "Trash"}; same rules as --skip

FORMATS = ("eml", "html", "md", "txt")
LOG_NAME = "already_saved.txt"


# ---- Names --------------------------------------------------------------------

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
    text = re.sub(r'[\s<>:"/\\|?*\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]+', "_", text)
    text = re.sub(r"_{2,}", "_", text).strip("_.")[:limit]
    # emojis etc. take several bytes, and file systems limit names to 255 bytes
    text = text.encode("utf-8", "replace")[:130].decode("utf-8", "ignore").strip("_.")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", text):
        text = "_" + text
    return text or "unknown"


def is_spam(parts):
    return any(p.lower() in SPAM_FOLDERS for p in parts)


def list_folders(imap):
    """Yield (raw server name, path parts, is spam) for every selectable folder."""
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
        parts = [decode_folder(p) for p in parts]
        yield name, parts, "\\junk" in m.group(1).lower() or is_spam(parts)


class MailPolicy(type(email.policy.compat32)):
    """Returns headers as plain text, also if they were sent unencoded."""

    def header_fetch_parse(self, name, value):
        data = value.encode("utf-8", "surrogateescape")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("cp1252", "replace")


def parse(raw):
    return email.message_from_bytes(raw, policy=MailPolicy())


def decode_subject(text):
    try:
        return str(make_header(decode_header(text)))
    except Exception:  # broken encoding: keep the text as it was sent
        return text


def sent_date(msg):
    try:
        when = parsedate_to_datetime(msg["Date"] or "")
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when.astimezone()
    except Exception:  # missing or broken Date header
        return None


def make_stem(msg, fallback_stamp, max_subject):
    when = sent_date(msg)
    stamp = when.strftime("%Y%m%d_%H%M%S") if when else fallback_stamp
    sender = safe(parseaddr(msg["From"] or "")[1] or "unknown_sender", 64)
    subject = safe(re.sub(r"[-\u2010-\u2015]", "_", decode_subject(msg["Subject"] or "")), max_subject)
    if subject == "unknown":
        subject = "no_subject"
    return f"{sender}-{subject}-{stamp}"


def attachment_name(name, content_type, taken):
    """Safe and unique file name that keeps the original extension."""
    stem, ext = os.path.splitext(name.strip())
    ext = re.sub(r"[^\w.+]", "", ext)[:12].rstrip(".")
    if not name.strip():
        stem, ext = "attachment", mimetypes.guess_extension(content_type) or ".bin"
    stem = safe(stem, MAX_ATTACHMENT)
    result, n = stem + ext, 2
    while result.lower() in taken:
        result, n = f"{stem}_{n}{ext}", n + 1
    taken.add(result.lower())
    return result


# ---- Reading an email -----------------------------------------------------------

URL = re.compile(r"https?://[^\s<>\"]+[^\s<>\".,;:!?')\]]")
INVISIBLE = re.compile("[\u00ad\u034f\u200b-\u200f\u2060\ufeff]")


def decode_text(data, charset):
    charset = (charset or "").lower()
    if charset in ("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii"):
        charset = "utf-8" if "ascii" in charset else "cp1252"  # same as browsers do
    for candidate in (charset, "utf-8"):
        try:
            text = data.decode(candidate)
            break
        except (LookupError, UnicodeDecodeError, ValueError):
            continue
    else:
        text = data.decode("cp1252", "replace")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "")


class Content:
    """Splits an email into its HTML text, plain text and attachments."""

    def __init__(self, msg):
        self.found = []  # (name, content type, content id, data)
        self.has_body = False
        self.html, self.text = self.read(msg)
        ids = {unquote(c) for c in re.findall(r"(?i)cid:([^\"'\s>)]+)", html.unescape(self.html or ""))}
        self.attachments, self.inline = [], {}
        for name, ctype, cid, data in self.found:
            is_image = ctype.startswith("image/") or (mimetypes.guess_type(name)[0] or "").startswith("image/")
            if cid and cid in ids and is_image and cid not in self.inline:
                self.inline[cid] = (name, ctype, data)
            else:
                self.attachments.append((name, ctype, data))

    def read(self, part):
        """Return (html, text) of this part; either can be None."""
        ctype = part.get_content_type()
        if part.is_multipart() and not ctype.startswith("message/"):
            views = [self.read(p) for p in part.get_payload()]
            views = [v for v in views if v != (None, None)]
            if ctype == "multipart/alternative":  # the same content in several versions
                return (next((h for h, _ in reversed(views) if h is not None), None),
                        next((t for _, t in views if t is not None), None))
            if len(views) < 2:
                return views[0] if views else (None, None)
            as_html = None
            if any(h is not None for h, _ in views):
                as_html = "\n".join(h if h is not None else text_to_html(t) for h, t in views)
            as_text = None
            if any(t is not None for _, t in views):
                as_text = "\n\n".join(t if t is not None else to_text(h, {}) for h, t in views)
            return as_html, as_text

        name = decode_subject(part.get_filename() or "")
        cid = (part["Content-ID"] or "").strip().strip("<>")
        if ctype.startswith("message/"):
            data = self.attached_message(part)
            if ctype == "message/rfc822":
                if not name:
                    name = decode_subject(parse(data)["Subject"] or "") or "attached_email"
                if not name.lower().endswith(".eml"):
                    name += ".eml"
            self.found.append((name or ctype.replace("/", "_") + ".txt", ctype, cid, data))
            return None, None

        data = part.get_payload(decode=True) or b""
        is_text = ctype in ("text/plain", "text/html") or ctype.startswith("multipart/")
        attached = part.get_content_disposition() == "attachment" or (name and self.has_body)
        if is_text and not attached:
            self.has_body = True
            text = decode_text(data, part.get_content_charset())
            return (text, None) if ctype == "text/html" else (None, text)
        if ctype == "text/calendar" and not name:
            name = "invite.ics"
        self.found.append((name, ctype, cid, data))
        return None, None

    @staticmethod
    def attached_message(part):
        payload = part.get_payload()
        if not isinstance(payload, list):
            return part.get_payload(decode=True) or b""
        if "base64" in (part["Content-Transfer-Encoding"] or "").lower() and not payload[0].keys():
            try:
                return base64.b64decode(payload[0].get_payload())
            except Exception:
                pass
        return b"\n".join(p.as_bytes(policy=email.policy.compat32) for p in payload)


# ---- Writing HTML -----------------------------------------------------------------

def text_to_html(text):
    out, pos = [], 0
    for m in URL.finditer(text):
        url = html.escape(m.group())
        out += [html.escape(text[pos:m.start()]), f'<a href="{url}">{url}</a>']
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return '<div style="white-space:pre-wrap">' + "".join(out) + "</div>"


class CleanHtml(HTMLParser):
    """Keeps formatting; removes scripts, forms and anything loaded from outside."""

    TAGS = set("""a abbr address article aside b big blockquote br caption center cite code col
        colgroup dd del dfn div dl dt em figcaption figure font footer h1 h2 h3 h4 h5 h6 header hr i
        img ins kbd li main mark nav ol p pre q s samp section small span strike strong sub sup table
        tbody td tfoot th thead time tr tt u ul var wbr""".split())
    ATTRS = set("""align alt bgcolor border cellpadding cellspacing class color colspan dir face
        height hspace id lang name nowrap rowspan rules size span start title type valign vspace
        width""".split())
    VOID = {"br", "hr", "img", "col", "wbr"}
    OPTIONAL_END = {"p", "li", "td", "th", "tr", "tbody", "thead", "tfoot", "dd", "dt", "colgroup"}
    DROP = {"script", "title", "svg", "math", "object", "iframe", "template", "select", "textarea",
            "noembed", "noframes", "audio", "video", "canvas"}

    def __init__(self, images):
        super().__init__(convert_charrefs=True)
        self.images, self.out, self.open = images, [], []
        self.dropping, self.css, self.blocked, self.visible = None, None, 0, False

    def image(self, url):
        """Local address of an image, or None if it may not be loaded."""
        url = url.strip()
        if url.lower().startswith("cid:"):
            return self.images.get(unquote(url[4:]))
        if re.match(r"(?i)data:image/", url):
            return url
        if url:
            self.blocked += 1
        return None

    def clean_css(self, css):
        def swap(m):
            url = self.image(m.group(1).strip().strip("\"'"))
            return f'url("{url}")' if url and '"' not in url else "none"
        css = css.replace("\\", "")  # escapes could hide an address
        css = re.sub(r"(?i)@import[^;]*;?", "", css)
        css = re.sub(r"(?i)(image-set|expression)\s*\(", "blocked(", css)
        return re.sub(r"""(?i)url\(\s*("[^"]*"|'[^']*'|[^)]*)\s*(?:\)|$)""", swap, css)

    def handle_starttag(self, tag, attrs):
        if self.dropping:
            if tag != "body":
                return
            self.dropping = None  # an unclosed <title> must not hide the email
        if tag == "style":
            self.css = []
            return
        if tag in self.DROP:
            self.dropping = tag
            return
        if tag == "body":
            tag, given = "div", dict(attrs)
            color = re.sub(r"[^\w#]", "", given.get("bgcolor") or "")
            if color:  # bgcolor has no effect on a div
                attrs = [(k, v) for k, v in attrs if k != "style"]
                attrs.append(("style", f"background-color:{color};{given.get('style') or ''}"))
        if tag not in self.TAGS:
            return
        keep = []
        for name, value in attrs:
            value = value or ""
            if name == "style":
                value = self.clean_css(value)
            elif name == "href" and tag == "a":
                value = re.sub(r"[\x00-\x20]", "", value)
                if not re.match(r"(?i)(https?:|mailto:|tel:|#)", value):
                    continue
            elif name == "src" and tag == "img":
                value = self.image(value)
            elif name == "background":
                value = self.image(value)
                if value and '"' not in value:
                    name, value = "style", f'background-image:url("{value}")'
                    if any(k == "style" for k, _ in attrs):
                        continue
            elif name not in self.ATTRS:
                continue
            if value is not None:
                keep.append(f' {name}="{html.escape(value)}"')
        if tag == "a":
            keep.append(' target="_blank" rel="noopener noreferrer"')
        if tag == "img":
            self.visible = True
        self.out.append(f"<{tag}{''.join(keep)}>")
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in self.VOID or tag in self.TAGS:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "style":
            self.end_css()
        elif self.dropping:
            if tag == self.dropping:
                self.dropping = None
        else:
            tag = "div" if tag == "body" else tag
            if tag in self.open:  # ignore end tags that would close the page around the email
                del self.open[len(self.open) - 1 - self.open[::-1].index(tag)]
                self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.css is not None:
            self.css.append(data)
        elif not self.dropping:
            self.visible = self.visible or bool(data.strip())
            self.out.append(html.escape(data, quote=False))

    def end_css(self):
        if self.css is not None:
            css = self.clean_css("".join(self.css)).replace("</", "")
            self.out.append(f"<style>{css}</style>")
            self.css = None

    def run(self, source):
        self.feed(source)
        self.close()
        self.end_css()
        self.out += [f"</{t}>" for t in reversed(self.open) if t not in self.OPTIONAL_END]
        return "".join(self.out)


PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file: data:; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
</head>
<body style="margin:0;background:#fff;color:#000;font-family:Arial,sans-serif">
<div style="padding:16px;background:#f3f3f3;border-bottom:1px solid #ccc;font-size:14px;line-height:1.5;overflow-wrap:anywhere">
<div style="font-size:20px;font-weight:bold;margin-bottom:8px">{title}</div>
{rows}
</div>
<div style="padding:16px;contain:layout paint;overflow-x:auto">
{body}
</div>
</body>
</html>
"""


# ---- Writing Markdown and plain text -------------------------------------------------

def md_escape(text):
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", text)


def md_url(url):
    return re.sub(r"[\s()<>]", lambda m: quote(m.group()), url)


class ToText(HTMLParser):
    """Turns HTML into Markdown or plain text."""

    PARAGRAPH = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote", "pre", "dl"}
    LINE = {"div", "tr", "li", "section", "article", "header", "footer", "address", "center", "dt",
            "dd", "body", "figure", "caption", "main", "nav", "aside"}
    DROP = {"script", "style", "title", "template", "svg"}

    def __init__(self, images, markdown):
        super().__init__(convert_charrefs=True)
        self.images, self.md = images, markdown
        self.out, self.marks, self.lists = [], [], []
        self.newlines, self.space, self.quote, self.pre = 0, False, 0, 0
        self.dropping, self.hold = None, False

    def gap(self, n):
        if not self.hold:  # keep list text on the same line as its bullet
            self.newlines = max(self.newlines, n)

    def add(self, text):
        prefix = "> " * self.quote
        if self.newlines or not self.out:
            if self.out:
                self.out.append("\n" + (prefix.rstrip() + "\n") * (self.newlines - 1))
            self.out.append(prefix)
        elif self.space:
            self.out.append(" ")
        self.newlines, self.space, self.hold = 0, False, False
        self.out.append(text)

    def handle_starttag(self, tag, attrs):
        if self.dropping:
            if tag != "body":
                return
            self.dropping = None
        attrs = dict(attrs)
        if tag in self.DROP:
            self.dropping = tag
        elif tag == "br":
            if self.md and self.out and not self.newlines and not self.hold:
                self.out.append("  ")  # Markdown line break
            self.hold = False
            self.newlines = min(self.newlines + 1, 2)
        elif tag == "hr":
            self.gap(2)
            self.add("---" if self.md else "-" * 40)
            self.gap(2)
        elif tag == "img":
            alt = " ".join((attrs.get("alt") or "").split())
            src = (attrs.get("src") or "").strip()
            local = self.images.get(unquote(src[4:])) if src.lower().startswith("cid:") else None
            if local:
                self.add(f"![{md_escape(alt)}]({local})" if self.md else f"[Image: {unquote(local)}]")
            elif alt:
                self.add(md_escape(alt) if self.md else alt)
        elif tag in self.PARAGRAPH:
            self.gap(1 if tag in ("ul", "ol") and self.lists else 2)
            if tag in ("ul", "ol"):
                self.lists.append(0 if tag == "ol" else None)
            elif tag == "blockquote":
                self.quote += 1
            elif tag == "pre":
                self.pre += 1
                if self.md:
                    self.add("```")
                    self.gap(1)
            elif tag[0] == "h" and self.md:
                self.add("#" * int(tag[1]) + " ")
                self.hold = True
        elif tag in self.LINE:
            self.gap(1)
            if tag == "li":
                marker = "- "
                if self.lists and self.lists[-1] is not None:
                    self.lists[-1] += 1
                    marker = f"{self.lists[-1]}. "
                self.add("   " * max(len(self.lists) - 1, 0) + marker)
                self.hold = True
        elif tag in ("td", "th"):
            self.space = True
        elif tag in ("a", "b", "strong", "i", "em"):
            kind = {"b": "**", "strong": "**", "i": "*", "em": "*"}.get(tag, "a")
            self.marks.append((tag, kind, attrs.get("href") or "", len(self.out)))

    def handle_endtag(self, tag):
        if self.dropping:
            if tag == self.dropping:
                self.dropping = None
            return
        if tag in ("a", "b", "strong", "i", "em"):
            for i in range(len(self.marks) - 1, -1, -1):
                if self.marks[i][0] == tag:
                    _, kind, href, start = self.marks.pop(i)
                    if not any(m[1] == kind for m in self.marks):
                        self.wrap(kind, href.strip(), start)
                    break
        elif tag in self.PARAGRAPH:
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
            elif tag == "pre" and self.pre:
                self.pre -= 1
                if self.md:
                    self.gap(1)
                    self.add("```")
            self.hold = False
            self.gap(1 if tag in ("ul", "ol") and self.lists else 2)
            if tag == "blockquote" and self.quote:
                self.quote -= 1
        elif tag in self.LINE:
            if tag == "li":
                self.hold = False
            self.gap(1)
        elif tag in ("td", "th"):
            self.space = True

    def wrap(self, kind, href, start):
        """Apply a link or bold/italic to everything written since `start`."""
        text = "".join(self.out[start:])
        lead = re.match(r"[\s>]*(?:(?:#+|-|\d+\.) )?", text).group()
        label = text[len(lead):].rstrip()
        tail = text[len(lead) + len(label):]
        if not label:
            return
        if kind == "a":
            if not re.match(r"(?i)(https?:|mailto:|tel:)", href):
                return
            if self.md:
                label = f"[{' '.join(label.split())}]({md_url(href)})"
            elif href.split(":", 1)[1].strip("/") not in label:
                label += f" <{href}>"
        elif self.md and "\n" not in label:
            label = kind + label + kind
        self.out[start:] = [lead + label + tail]

    def handle_data(self, data):
        if self.dropping:
            return
        data = INVISIBLE.sub("", data)
        if self.pre:
            for i, line in enumerate(data.split("\n")):
                if i:
                    self.newlines += 1
                if line:
                    self.add(line)
            return
        words = data.split()
        if not words:
            self.space = self.space or bool(data)
            return
        self.space = self.space or data[0].isspace()
        text = " ".join(words)
        if self.hold:
            self.space = False
        self.add(md_escape(text) if self.md else text)
        self.space = data[-1].isspace()

    def run(self, source):
        self.feed(source)
        self.close()
        return "".join(self.out).strip()


def to_text(source, images, markdown=False):
    return ToText(images, markdown).run(source)


def plain_to_md(text):
    """Plain text as Markdown that keeps its line breaks."""
    lines = []
    for line in text.split("\n"):
        line = line.rstrip()
        m = re.match(r"\s*((?:>\s?)*)", line)
        rest, out, pos = line[m.end():], [], 0
        for u in URL.finditer(rest):
            out += [md_escape(rest[pos:u.start()]), f"<{u.group()}>"]
            pos = u.end()
        rest = "".join(out) + md_escape(rest[pos:])
        if re.match(r"(#|[-=+~]{2,}\s*$|- ?-)", rest):
            rest = "\\" + rest
        lines.append((m.group(1) + rest + "  ") if rest else m.group(1).rstrip())
    return "\n".join(lines).strip()


# ---- Saving -------------------------------------------------------------------------

def message_files(raw, msg, fmt, keep_eml, spam):
    """Return {relative path: bytes} for one email folder."""
    content = Content(msg)
    files, images = {}, {}
    taken, taken_inline = {"original.eml", "inline", "email." + fmt}, set()
    for cid, (name, ctype, data) in content.inline.items():
        name = attachment_name(name, ctype, taken_inline)
        files["inline/" + name] = data
        images[cid] = "inline/" + quote(name)
    names = []
    for name, ctype, data in content.attachments:
        name = attachment_name(name, ctype, taken)
        names.append(name)
        if not spam:
            files[name] = data
    if keep_eml or (spam and names):
        files["original.eml"] = raw

    subject = " ".join(decode_subject(msg["Subject"] or "").split()) or "(no subject)"
    when = sent_date(msg)
    rows = [(label, " ".join(decode_subject(msg[label] or "").split())) for label in ("From", "To", "Cc")]
    rows.append(("Date", when.strftime("%Y-%m-%d %H:%M:%S") if when else msg["Date"] or "unknown"))
    rows = [(k, v) for k, v in rows if v]
    spam_note = " (spam folder: not extracted, still inside original.eml)" if spam else ""
    source, text = content.html, content.text
    if text is not None and not text.strip():
        text = None

    if fmt == "html":
        cleaner = CleanHtml(images)
        body = cleaner.run(source) if source is not None else ""
        if not cleaner.visible:
            body = text_to_html(text) if text else "<p><i>(This email has no text.)</i></p>"
        lines = [f"<div><b>{k}:</b> {html.escape(v)}</div>" for k, v in rows]
        if names:
            links = [html.escape(n) if spam else f'<a href="{quote(n)}">{html.escape(n)}</a>' for n in names]
            lines.append(f"<div><b>Attachments:</b> {', '.join(links)}{spam_note}</div>")
        if cleaner.blocked:
            lines.append(f"<div><i>Not loaded from the internet: {cleaner.blocked} image(s)</i></div>")
        page = PAGE.format(title=html.escape(subject), rows="\n".join(lines), body=body)
    elif fmt == "md":
        body = to_text(source, images, markdown=True) if source is not None else ""
        body = body or plain_to_md(text or "") or "*(This email has no text.)*"
        lines = [f"**{k}:** {md_escape(v)}  " for k, v in rows]
        if names:
            links = [md_escape(n) if spam else f"[{md_escape(n)}]({quote(n)})" for n in names]
            lines.append(f"**Attachments:** {', '.join(links)}{spam_note}  ")
        page = f"# {md_escape(subject)}\n\n" + "\n".join(lines) + f"\n\n---\n\n{body}\n"
    else:
        body = (text or "").strip()
        if source is not None:
            converted = to_text(source, images)
            # some senders only write "please use an HTML email program" as plain text
            if not body or (len(body) < 200 and len(converted) > 4 * len(body)):
                body = converted
        lines = [f"Subject: {subject}"] + [f"{k}: {v}" for k, v in rows]
        if names:
            lines.append(f"Attachments: {', '.join(names)}{spam_note}")
        page = "\n".join(lines) + "\n" + "-" * 60 + f"\n\n{body or '(This email has no text.)'}\n"
    files["email." + fmt] = page.encode("utf-8", "replace")
    return files


def move(source, target):
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError:  # Windows: a virus scanner may still be reading the new files
            if attempt == 5:
                raise
            time.sleep(0.5)


def save(folder, raw, fallback_stamp, fmt, keep_eml, spam):
    """Save one email. Returns a warning text, or None if all went well."""
    msg = parse(raw)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "download.tmp"
    if tmp.is_dir():
        shutil.rmtree(tmp)
    warning = None
    if fmt == "eml":
        stem, ending = make_stem(msg, fallback_stamp, MAX_SUBJECT), ".eml"
        tmp.write_bytes(raw)
    else:
        stem, ending = make_stem(msg, fallback_stamp, MAX_SUBJECT_FOLDER), ""
        try:
            files = message_files(raw, msg, fmt, keep_eml, spam)
        except Exception as e:  # never lose an email because it could not be converted
            files = {"original.eml": raw}
            warning = f"could not be converted, saved as original.eml only ({e!r})"
        if tmp.exists():
            tmp.unlink()
        tmp.mkdir()
        for name, data in files.items():
            path = tmp / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
    target, n = folder / (stem + ending), 2
    while target.exists():  # same sender, subject and second
        target, n = folder / f"{stem}_{n}{ending}", n + 1
    move(tmp, target)
    return warning


def read_log(archive):
    path = archive / LOG_NAME
    return set(path.read_text("utf-8").splitlines()) if path.exists() else set()


def open_archive(folder):
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        sys.exit(f"Cannot use the folder {folder}: {e}")
    print("Saving to:", folder)


def finish(total_text, saved, problems, archive):
    print(f"\n{total_text}   newly saved: {saved}   problems: {len(problems)}")
    for p in problems:
        print("  -", p)
    print("Archive folder:", archive)


# ---- Converting an existing archive -----------------------------------------------------

def find_emails(source):
    """Yield (file, mail folder, name with date) for every email in an archive."""
    for root, dirs, files in os.walk(source):
        dirs.sort()
        root = Path(root)
        if root != source and {"original.eml", "email.html", "email.md", "email.txt"} & set(files):
            dirs.clear()  # this is the folder of a single email
            if "original.eml" in files:
                yield root / "original.eml", root.parent, root.name
            continue
        for name in sorted(files):
            if name.lower().endswith(".eml"):
                yield root / name, root, name[:-4]


def convert(source, archive, fmt, keep_eml, only, skip, ask):
    if not source.is_dir():
        sys.exit(f"Folder not found: {source}")
    if archive == source or source in archive.parents:
        sys.exit("Please choose an --output folder outside the archive you are converting.")
    emails, counts = [], {}
    for path, mail_folder, name in find_emails(source):
        label = "/".join(mail_folder.relative_to(source).parts) or "."
        emails.append((label, path, mail_folder, name))
        counts[label] = counts.get(label, 0) + 1
    chosen = choose_folders(list(counts), only, skip, ask, lambda: counts)
    open_archive(archive)
    done, problems, total, saved = read_log(archive), [], 0, 0
    with (archive / LOG_NAME).open("a", encoding="utf-8") as log:
        for label, path, mail_folder, name in emails:
            if label not in chosen:
                continue
            total += 1
            key = json.dumps(["convert", str(source), str(path.relative_to(source)), fmt])
            if key in done:
                continue
            parts = mail_folder.relative_to(source).parts
            stamp = re.search(r"-(\d{8}_\d{6})(?:_\d+)?$", name)
            try:
                warning = save(archive.joinpath(*parts), path.read_bytes(),
                               stamp.group(1) if stamp else "unknown_date", fmt, keep_eml, is_spam(parts))
            except Exception as e:
                problems.append(f"{path.relative_to(source)}: {e}")
                continue
            if warning:
                problems.append(f"{path.relative_to(source)}: {warning}")
            log.write(key + "\n")
            log.flush()
            saved += 1
            if saved % 100 == 0:
                print(f"  {saved} converted")
    finish(f"Emails found: {total}", saved, problems, archive)
    print_left_out(list(counts), chosen)


# ---- Menus with arrow keys ----------------------------------------------------------------

def menus_work():
    """False if keys can't be read one by one; then answers are typed instead."""
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty() and (msvcrt or termios)
                    and os.environ.get("TERM") != "dumb")
    except (AttributeError, ValueError):
        return False


def read_key():
    """Wait for a key; returns 'up', 'down', 'top', 'end', 'enter' or the character."""
    if msvcrt:
        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):  # special keys arrive as two characters
            return {"H": "up", "P": "down", "G": "top", "O": "end"}.get(msvcrt.getwch(), "")
    else:
        fd = sys.stdin.fileno()
        data = os.read(fd, 1)
        if not data:
            raise EOFError
        if data == b"\x1b":
            while select.select([fd], [], [], 0.05)[0]:
                data += os.read(fd, 1)
                if len(data) > 2 and (data[-1:].isalpha() or data[-1:] == b"~"):
                    break
            return {"A": "up", "B": "down", "H": "top", "F": "end"}.get(data[-1:].decode("latin-1"), "")
        key = data.decode("latin-1")
    if key == "\x03":
        raise KeyboardInterrupt
    return "enter" if key in ("\r", "\n") else key.lower()


def check_mark():
    old_console = os.name == "nt" and not (os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM"))
    mark = "\u221a" if old_console else "\u2713"  # the old Windows console has no real check mark
    try:
        mark.encode(sys.stdout.encoding or "ascii")
        return mark
    except (LookupError, UnicodeEncodeError):
        return "x"


def show_menu(title, hint, size, line, on_key, start=0):
    """Draw `size` rows and react to keys until on_key(key, row) returns True."""
    if os.name == "nt":
        os.system("")  # switches on cursor control in the Windows console
    old_settings = None
    if not msvcrt:
        old_settings = termios.tcgetattr(sys.stdin.fileno())
        tty.setcbreak(sys.stdin.fileno())
    row, top, drawn = start, 0, 0
    try:
        sys.stdout.write("\x1b[?25l\x1b[?7l")  # hide the cursor, no line wrapping
        while True:
            visible = max(3, min(size, shutil.get_terminal_size().lines - 6))
            top = max(row - visible + 1, min(top, row, size - visible), 0)
            rows = [f"\x1b[7m> {line(i)} \x1b[0m" if i == row else f"  {line(i)}"
                    for i in range(top, min(top + visible, size))]
            screen = [title, f"  ... {top} more above" if top else ""] + rows
            below = size - top - visible
            screen += [f"  ... {below} more below" if below > 0 else "", hint]
            sys.stdout.write((f"\x1b[{drawn}A" if drawn else "") + "\r\x1b[J" + "\n".join(screen) + "\n")
            sys.stdout.flush()
            drawn = len(screen)
            key = read_key()
            if key == "up":
                row = (row - 1) % size
            elif key == "down":
                row = (row + 1) % size
            elif key == "top":
                row = 0
            elif key == "end":
                row = size - 1
            elif on_key(key, row):
                sys.stdout.write(f"\x1b[{drawn}A\r\x1b[J")  # the result is printed instead
                return row
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?7h")
        sys.stdout.flush()
        if old_settings is not None:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_settings)


def folder_menu(labels, counts):
    marked, mark = set(labels), check_mark()

    def line(i):
        if i == len(labels):
            emails = sum(counts.get(x, 0) for x in marked)
            return f"Continue ({len(marked)} of {len(labels)} folders, {emails} emails)" if marked \
                else "Continue (please mark at least one folder)"
        count = f"  ({counts[labels[i]]} emails)" if labels[i] in counts else ""
        return f"[{mark if labels[i] in marked else ' '}] {labels[i]}{count}"

    def on_key(key, row):
        if key == "a":
            if len(marked) == len(labels):
                marked.clear()
            else:
                marked.update(labels)
        elif key in ("enter", " ") and row < len(labels):
            marked.symmetric_difference_update({labels[row]})
        elif key == "enter":
            return bool(marked)
        return False

    print()
    show_menu("Which folders should be saved?",
              "Up/Down = move   Enter = mark/unmark   A = all/none   then choose Continue",
              len(labels) + 1, line, on_key)
    chosen = [x for x in labels if x in marked]
    print(f"Folders to save: {'all' if len(chosen) == len(labels) else ', '.join(chosen)}")
    return chosen


# ---- Choosing folders -------------------------------------------------------------------

def matches(label, pattern):
    """Compare folder names; ignores case and treats spaces and "_" as equal."""
    label, pattern = (re.sub(r"\s", "_", x.strip().strip("/")).lower() for x in (label, pattern))
    return label == pattern or fnmatch.fnmatchcase(label, pattern)


def print_folders(labels, counts):
    for i, label in enumerate(labels, 1):
        count = counts.get(label)
        print(f"  {i:3}  {label}" + (f"  ({count} emails)" if count is not None else ""))


def parse_numbers(text, highest):
    """'1,3-5' -> {1, 3, 4, 5}; None if it can't be understood."""
    chosen = set()
    for item in re.sub(r"\s*-\s*", "-", text).replace(",", " ").split():
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", item)
        if not m:
            return None
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        if not 1 <= first <= last <= highest:
            return None
        chosen.update(range(first, last + 1))
    return chosen or None


def ask_folders(labels, counts):
    if menus_work():
        return folder_menu(labels, counts)
    print("\nWhich folders should be saved?")
    print_folders(labels, counts)
    print("Enter = all,  1,3-5 = only these,  not 2,4 = all except these")
    while True:
        answer = input("Folders: ").strip().lower()
        if answer in ("", "all"):
            return list(labels)
        exclude = answer.startswith("not ")
        numbers = parse_numbers(answer[4:] if exclude else answer, len(labels))
        if numbers is not None:
            chosen = [x for i, x in enumerate(labels, 1) if (i in numbers) != exclude]
            if chosen:
                return chosen
        print(f"Please use numbers from 1 to {len(labels)}, and keep at least one folder.")


def choose_folders(labels, only, skip, ask, count):
    """Return the folders to save. `count` returns {folder: number of emails}."""
    for pattern in only + skip:  # a typo must not silently change what is saved
        if not any(matches(x, pattern) for x in labels):
            print(f"\nThere is no folder called \"{pattern}\". Available folders:")
            print_folders(labels, {})
            sys.exit(1)
    chosen = [x for x in labels if not any(matches(x, p) for p in SKIP_FOLDERS)]
    if only:
        chosen = [x for x in chosen if any(matches(x, p) for p in only)]
    chosen = [x for x in chosen if not any(matches(x, p) for p in skip)]
    if ask and not only and not skip and len(chosen) > 1:
        chosen = ask_folders(chosen, count())
    if labels and not chosen:
        sys.exit("No folders left to save. Please check --only, --skip and SKIP_FOLDERS.")
    print()
    return chosen


def print_left_out(labels, chosen):
    left_out = [x for x in labels if x not in chosen]
    if left_out:
        print("Folders NOT saved:", ", ".join(left_out))


# ---- Start ------------------------------------------------------------------------------

def ask_format(default, choices):
    title = "How should the emails be saved?"
    info = {"eml": "one .eml file per email, attachments inside",
            "html": "one folder per email, looks like the original, opens in a browser",
            "md": "one folder per email, Markdown text",
            "txt": "one folder per email, plain text"}
    print()
    if menus_work():
        row = show_menu(title, "Up/Down = move   Enter = choose", len(choices),
                        lambda i: f"{choices[i]:5}{info[choices[i]]}", lambda key, row: key == "enter",
                        choices.index(default))
        print(f"Format: {choices[row]}")
        return choices[row]
    print(title)
    for c in choices:
        print(f"  {c:5}{info[c]}")
    while True:
        answer = input(f"Format (Enter for {default}): ").strip().lower().lstrip(".") or default
        if answer in choices:
            return answer
        print("Please type one of:", ", ".join(choices))


def ask_keep_eml():
    answer = input("Also keep the original .eml in each folder? (Y/n): ").strip().lower()
    return not answer.startswith("n")


def full_path(text):
    return Path(text.strip().rstrip('"')).expanduser().resolve()


def main():
    if hasattr(sys.stdout, "reconfigure"):  # names with emojis must not stop the script
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Archive a t-online.de mailbox")
    parser.add_argument("--email", default=EMAIL, help="your email address")
    parser.add_argument("--password", help="your password for email programs")
    parser.add_argument("--output", metavar="FOLDER",
                        help=f"folder to store the archive in (default: {str(ARCHIVE).replace('%', '%%')}; "
                             "with --convert: next to the converted folder)")
    parser.add_argument("--format", choices=FORMATS,
                        help="eml: one file per email (default); html, md, txt: one folder per "
                             "email with its attachments as separate files")
    parser.add_argument("--no-eml", action="store_true",
                        help="with html, md or txt: do not keep the original .eml in each folder")
    parser.add_argument("--only", metavar="FOLDER", nargs="+", action="extend", default=[],
                        help="save only these mail folders; * matches anything")
    parser.add_argument("--skip", metavar="FOLDER", nargs="+", action="extend", default=[],
                        help="leave out these mail folders; * matches anything")
    parser.add_argument("--convert", metavar="FOLDER", nargs="?", const=str(ARCHIVE),
                        help="convert emails already archived in FOLDER instead of downloading")
    args = parser.parse_args()
    if args.no_eml and args.format == "eml":
        parser.error("--no-eml only works with --format html, md or txt")

    fmt, keep_eml = args.format, not args.no_eml
    if args.convert is not None:
        if fmt == "eml":
            parser.error("--convert needs --format html, md or txt")
        ask = fmt is None
        if ask:
            fmt = ask_format("html", FORMATS[1:])
            keep_eml = keep_eml and ask_keep_eml()
        source = full_path(args.convert)
        target = full_path(args.output) if args.output else source.with_name(f"{source.name}-{fmt}")
        convert(source, target, fmt, keep_eml, args.only, args.skip, ask)
        return

    archive = full_path(args.output or str(ARCHIVE))
    open_archive(archive)
    address, password = args.email.strip(), args.password or PASSWORD
    interactive = not (address and password)
    address = address or input("Email address: ").strip()
    password = password or getpass.getpass("Password for email programs (stays invisible): ")
    if fmt is None:
        fmt = ask_format("eml", FORMATS) if interactive else "eml"
        if interactive and fmt != "eml" and keep_eml:
            keep_eml = ask_keep_eml()
    if args.no_eml and fmt == "eml":
        sys.exit("--no-eml only works with --format html, md or txt")
    download(archive, address, password, fmt, keep_eml, args.only, args.skip, interactive)


def quoted(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def count_emails(imap, folders):
    counts = {}
    for raw_name, parts, _ in folders:
        try:
            status, data = imap.status(quoted(raw_name), "(MESSAGES)")
            counts["/".join(parts)] = int(re.search(rb"MESSAGES (\d+)", data[-1]).group(1))
        except (imaplib.IMAP4.error, AttributeError, TypeError) as e:
            if isinstance(e, imaplib.IMAP4.abort):
                sys.exit(f"Connection lost ({e}). Please run the script again.")
    return counts


def download(archive, address, password, fmt, keep_eml, only, skip, ask):
    done = read_log(archive)
    imap = imaplib.IMAP4_SSL(SERVER, PORT, timeout=120)
    try:
        imap.login(address, password)
    except imaplib.IMAP4.error as e:
        sys.exit(f"Login failed: {e}\nUse the 'Passwort für E-Mail-Programme', "
                 "not your normal Telekom login password.")

    folders = list(list_folders(imap))
    labels = ["/".join(parts) for _, parts, _ in folders]
    chosen = choose_folders(labels, only, skip, ask, lambda: count_emails(imap, folders))

    on_server = saved = 0
    problems = []
    with (archive / LOG_NAME).open("a", encoding="utf-8") as log:
        for raw_name, parts, spam in folders:
            label = "/".join(parts)
            if label not in chosen:
                continue
            status, _ = imap.select(quoted(raw_name), readonly=True)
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
                # .eml entries have no format, so logs of older versions stay valid
                key = json.dumps([address.lower(), raw_name, validity, uid] + ([] if fmt == "eml" else [fmt]))
                if key in done:
                    continue
                try:
                    status, data = imap.uid("FETCH", uid, "(INTERNALDATE BODY.PEEK[])")
                    hit = next((d for d in data if isinstance(d, tuple)), None)
                    if status != "OK" or hit is None:
                        raise RuntimeError("server returned no content")
                    # INTERNALDATE may arrive before or after the message body
                    meta = hit[0] + b" " + b" ".join(d for d in data if isinstance(d, bytes))
                    arrived = imaplib.Internaldate2tuple(meta)
                    stamp = time.strftime("%Y%m%d_%H%M%S", arrived) if arrived else "unknown_date"
                    warning = save(target, hit[1], stamp, fmt, keep_eml, spam)
                except (imaplib.IMAP4.abort, ConnectionError, TimeoutError) as e:
                    sys.exit(f"\nConnection lost ({e}). Run the script again; it continues here.")
                except Exception as e:
                    problems.append(f"{label}, email {uid}: {e}")
                    continue
                if warning:
                    problems.append(f"{label}, email {uid}: {warning}")
                log.write(key + "\n")
                log.flush()
                done.add(key)
                saved += 1
                if i % 50 == 0:
                    print(f"  {i}/{len(uids)}")
    imap.logout()
    finish(f"On server: {on_server}", saved, problems, archive)
    print_left_out(labels, chosen)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped. Emails saved so far are kept; run the script again to continue.")