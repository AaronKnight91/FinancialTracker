"""
Helpers for run_monthly.sh: database backup and failure alerts.

    python monthly_tasks.py backup            # safe copy of data/market_data.db, keeps the newest N
    python monthly_tasks.py alert "message"   # send a failure notice to whichever channels are configured

Settings (environment or .env):
    BACKUP_DIR        where backups go (default: ./backups). Point it at another drive or a synced folder.
    BACKUP_KEEP       how many backups to keep (default 12)
    NTFY_URL          e.g. https://ntfy.sh/my-private-topic   (push notification to your phone)
    ALERT_WEBHOOK_URL a Slack/Discord/Teams-style webhook; receives {"text": ..., "content": ...}
    SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, ALERT_EMAIL_TO, ALERT_EMAIL_FROM   (email)
With nothing configured, an alert is just printed, so the run log still records it.
"""
import os
import smtplib
import sqlite3
import sys
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import requests

from config import BASE_DIR, HISTORY_DB_PATH

DEFAULT_KEEP = 12
BACKUP_PREFIX = "market_data_"


def backup_dir(environ=None) -> Path:
    """Folder for database backups: $BACKUP_DIR if set, otherwise ./backups in the project."""
    environ = os.environ if environ is None else environ
    raw = environ.get("BACKUP_DIR", "").strip()
    return Path(raw) if raw else BASE_DIR / "backups"


def backup_keep(environ=None) -> int:
    """How many backups to keep: $BACKUP_KEEP, defaulting to 12 and never less than 1."""
    environ = os.environ if environ is None else environ
    try:
        return max(1, int(environ.get("BACKUP_KEEP", DEFAULT_KEEP)))
    except (TypeError, ValueError):
        return DEFAULT_KEEP


def backup_database(src=None, dest_dir=None, keep=None, now=None) -> Path:
    """Copy the SQLite database using SQLite's own backup API (safe even if
    something is writing to it), verify the copy, then delete all but the
    newest `keep` backups. Returns the new backup's path."""
    src = Path(src or HISTORY_DB_PATH)
    if not src.exists():
        raise FileNotFoundError(f"No database to back up at {src}")
    dest_dir = Path(dest_dir or backup_dir())
    keep = keep or backup_keep()
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    dest = dest_dir / f"{BACKUP_PREFIX}{stamp}.db"

    # SQLite's own backup API copies a consistent snapshot even if another process is writing to the file.
    source = sqlite3.connect(src)
    target = sqlite3.connect(dest)
    try:
        source.backup(target)
        # Never keep a backup that cannot be trusted.
        if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError(f"Backup {dest} failed its integrity check")
    except Exception:
        target.close()
        dest.unlink(missing_ok=True)
        raise
    finally:
        source.close()
        target.close()

    # File names embed the timestamp, so sorting by name sorts by age; everything but the newest `keep` goes.
    old = sorted(dest_dir.glob(f"{BACKUP_PREFIX}*.db"))[:-keep]
    for f in old:
        f.unlink()
    return dest


def send_alert(message: str, subject: str = "lse_analyzer: monthly run problem", environ=None,
               post=None, smtp_factory=None) -> list:
    """Send `message` to every configured channel. Returns the channels that
    succeeded; a channel that errors is reported on stderr and doesn't stop the others."""
    environ = os.environ if environ is None else environ
    post = post or requests.post
    smtp_factory = smtp_factory or smtplib.SMTP
    sent = []

    def attempt(name, fn):
        """Try one alert channel; record it as sent on success, or print the error and carry on."""
        try:
            fn()
            sent.append(name)
        except Exception as exc:
            print(f"Alert via {name} failed: {exc}", file=sys.stderr)

    # Channel 1: ntfy.sh push notification (the message is the request body, the title a header).
    ntfy = environ.get("NTFY_URL", "").strip()
    if ntfy:
        attempt("ntfy", lambda: post(ntfy, data=message.encode("utf-8"),
                                     headers={"Title": subject, "Priority": "high"},
                                     timeout=15).raise_for_status())

    # Channel 2: a chat webhook. Slack reads "text" and Discord reads "content", so both are sent.
    hook = environ.get("ALERT_WEBHOOK_URL", "").strip()
    if hook:
        text = f"{subject}\n{message}"
        attempt("webhook", lambda: post(hook, json={"text": text, "content": text},
                                        timeout=15).raise_for_status())

    # Channel 3: email, used only when both a mail server and a recipient are configured.
    host, to = environ.get("SMTP_HOST", "").strip(), environ.get("ALERT_EMAIL_TO", "").strip()
    if host and to:
        def mail():
            """Send the alert as an email through the configured SMTP server."""
            msg = EmailMessage()
            msg["Subject"], msg["To"] = subject, to
            msg["From"] = environ.get("ALERT_EMAIL_FROM") or environ.get("SMTP_USER") or to
            msg.set_content(message)
            with smtp_factory(host, int(environ.get("SMTP_PORT", 587)), timeout=30) as s:
                s.starttls()
                if environ.get("SMTP_USER"):
                    s.login(environ["SMTP_USER"], environ.get("SMTP_PASSWORD", ""))
                s.send_message(msg)
        attempt("email", mail)

    # With no channel configured (or all failing) the alert still appears in the run log via stderr.
    if not sent:
        print(f"ALERT: {subject}\n{message}", file=sys.stderr)
    return sent


def cli(argv=None) -> int:
    """Command-line entry: "backup" takes a backup, "alert <message>" sends an alert. Returns the exit code."""
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "backup":
        try:
            print(f"Backup written: {backup_database()}")
            return 0
        except Exception as exc:
            print(f"Backup failed: {exc}", file=sys.stderr)
            return 1
    if argv and argv[0] == "alert":
        send_alert(" ".join(argv[1:]) or "(no message)")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(cli())
