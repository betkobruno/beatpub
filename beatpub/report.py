"""`beatpub report`: the last days' uploads with their numbers, the queue, the artist pairs — printed or mailed."""
from __future__ import annotations

import html
import os
import re
import smtplib
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable

from . import log
from .config import LOCAL_NAME, Config
from .schedule import QueueEntry, as_local, parse_when

PASSWORD_NAME = "report_password.txt"      # the Gmail app password; gitignored, never printed
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 587
APP_PASSWORD_URL = "https://myaccount.google.com/apppasswords"
TASK_NAME = "BeatPub weekly report"
TASK_DAY, TASK_TIME = "MON", "09:00"


class ReportError(Exception):
    """The report could not be sent or scheduled; the message is safe to show (it never contains the password)."""


@dataclass(frozen=True)
class Report:
    days: int
    generated: datetime
    uploads: list[dict[str, Any]]          # one per upload of the last `days` days: videos first, best first
    totals: list[dict[str, Any]]           # Videos, Shorts, All
    queue: list[dict[str, str]]            # what goes public from today on, by date
    queue_until: date | None               # the last date in the queue
    pairs: list[dict[str, Any]]            # log.pair_rows over everything uploaded so far
    has_numbers: bool = True               # False: YouTube was not asked (dry run) or did not answer
    notes: tuple[str, ...] = field(default=())

    @property
    def title(self) -> str:
        return f"BeatPub report — last {self.days} day{'s' if self.days != 1 else ''}"

    @property
    def subject(self) -> str:
        return f"{self.title} ({self.generated:%d %b %Y})"

    @property
    def queue_line(self) -> str:
        if not self.queue_until:
            return "The queue is empty: nothing is scheduled from today on."
        count = len(self.queue)
        return f"{count} video{'s' if count != 1 else ''} in the queue, through {self.queue_until:%a %d %b %Y}."


# ----------------------------------------------------------------------------- building
def publish_text(row: dict[str, str], tz: tzinfo | None = None) -> str:
    """When an upload goes / went public: its schedule, else its upload time if public, else that it is not."""
    when = parse_when(row.get("publishAt"), tz)
    if when:
        return f"{when:%a %d %b %Y, %H:%M}"
    uploaded = parse_when(row.get("uploadedAt"), tz)
    day = f"{uploaded:%a %d %b %Y}" if uploaded else "?"
    if row.get("privacy") == "public":
        return f"{uploaded:%a %d %b %Y, %H:%M}" if uploaded else "public"
    return f"{row.get('privacy') or 'private'} (uploaded {day})"


def totals(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def one(what: str, chosen: list[dict[str, Any]]) -> dict[str, Any]:
        return {"what": what, "count": len(chosen),
                **{key: sum(line[key] or 0 for line in chosen) for key in ("views", "likes", "comments")}}

    videos = [line for line in lines if line["kind"] != "short"]
    shorts = [line for line in lines if line["kind"] == "short"]
    return [one("Videos", videos), one("Shorts", shorts), one("All", lines)]


def build(rows: list[dict[str, str]], stats: dict[str, dict[str, int]], entries: list[QueueEntry],
          artists: Callable[[str], str], days: int, now: datetime | None = None, tz: tzinfo | None = None, *,
          has_numbers: bool = True, notes: tuple[str, ...] = ()) -> Report:
    """
    `rows`: every row of published.csv; `stats`: YouTube's numbers by video id;
    `entries`: schedule.queue(); `artists(slug)`: a beat's title artists.
    """
    now = as_local(now or datetime.now().astimezone(), tz)
    by_id = {row["videoId"]: row for row in rows}
    everything = log.stats_rows(log.recent_rows(rows, 0), stats, log.now_iso())
    recent = {row["videoId"] for row in log.recent_rows(rows, days, now)}
    uploads = [{**line, "published": publish_text(by_id[line["videoId"]], tz)}
               for line in everything if line["videoId"] in recent]
    coming = sorted((e for e in entries if e.when and e.when.date() >= now.date()), key=lambda e: (e.when, e.slug))
    queue = [{"date": f"{e.when:%a %d %b %Y}", "time": f"{e.when:%H:%M}", "slug": e.slug, "status": e.status,
              "artists": artists(e.slug), "title": e.title, "check": "; ".join(e.flags)} for e in coming]
    return Report(days=days, generated=now, uploads=uploads, totals=totals(uploads), queue=queue,
                  queue_until=coming[-1].when.date() if coming else None,
                  pairs=log.pair_rows(everything) if has_numbers else [], has_numbers=has_numbers, notes=notes)


# ----------------------------------------------------------------------------- tables (shared by print, text, HTML)
def number(value: Any) -> str:
    return f"{value:,}" if isinstance(value, int) else "—"


def tables(report: Report) -> list[tuple[str, str, list[str], list[list[str]]]]:
    """(heading, line under it, column names, rows) for each part of the report. Numeric columns end in ' #'."""
    blank = not report.has_numbers
    uploads = [["Short" if u["kind"] == "short" else "Video", u["title"],
                *(["—"] * 3 if blank else ["gone", "", ""] if not u["found"] else
                  [number(u["views"]), number(u["likes"]), number(u["comments"])]), u["published"]]
               for u in report.uploads]
    sums = [[t["what"], str(t["count"]), *("—" if blank else number(t[k]) for k in ("views", "likes", "comments"))]
            for t in report.totals]
    queue = [[q["date"], q["time"], q["slug"], q["status"], q["artists"], q["title"], q["check"]] for q in report.queue]
    pairs = [[p["pair"], str(p["videos"]), number(p["views"]), number(p["avg_views"]), number(p["likes"]),
              number(p["comments"]), str(p["shorts"]), number(p["short_views"])] for p in report.pairs]
    since = f"uploaded in the last {report.days} day{'s' if report.days != 1 else ''}"
    return [
        ("Uploads", f"{len(uploads)} {since}; numbers are totals since upload" if uploads else f"nothing was {since}",
         ["type", "title", "views #", "likes #", "comments #", "publish date"], uploads),
        ("Totals", "", ["", "uploads #", "views #", "likes #", "comments #"], sums if uploads else []),
        ("Queue", report.queue_line, ["date", "time", "beat", "status", "artists", "title", "check"], queue),
        ("By artist pair", "all uploads so far, best views per video first" if pairs else
         "no upload has a logged artist pair yet" if report.has_numbers else "needs YouTube's numbers",
         ["artists", "videos #", "views #", "per video #", "likes #", "comments #", "shorts #", "short views #"], pairs),
    ]


def to_text(report: Report) -> str:
    parts = [report.title, f"generated {report.generated:%a %d %b %Y, %H:%M}", *report.notes]
    for heading, line, columns, rows in tables(report):
        parts += ["", heading.upper()] + ([line] if line else [])
        names = [c.removesuffix(" #") for c in columns]
        widths = [max(len(str(x)) for x in col) for col in zip(names, *rows)] if rows else []
        for row in ([names] + rows) if rows else []:
            parts.append("  ".join(str(cell).rjust(w) if columns[i].endswith(" #") else str(cell).ljust(w)
                                   for i, (cell, w) in enumerate(zip(row, widths))).rstrip())
    return "\n".join(parts) + "\n"


def to_html(report: Report) -> str:
    cell = "padding:6px 10px;border-bottom:1px solid #e3e3e3;"
    out = ['<html><body style="font-family:Arial,Helvetica,sans-serif;color:#222;font-size:14px">',
           f'<h2 style="margin-bottom:2px">{html.escape(report.title)}</h2>',
           f'<p style="color:#777;margin-top:0">generated {report.generated:%a %d %b %Y, %H:%M}</p>']
    out += [f'<p style="color:#b45309"><b>{html.escape(note)}</b></p>' for note in report.notes]
    for heading, line, columns, rows in tables(report):
        out.append(f'<h3 style="margin-bottom:4px">{html.escape(heading)}</h3>')
        if line:
            out.append(f'<p style="color:#555;margin-top:0">{html.escape(line)}</p>')
        if not rows:
            continue
        aligns = ["right" if c.endswith(" #") else "left" for c in columns]
        out.append('<table cellspacing="0" style="border-collapse:collapse">')
        out.append("<tr>" + "".join(f'<th style="{cell}text-align:{a};background:#f4f4f4">'
                                    f'{html.escape(c.removesuffix(" #"))}</th>' for c, a in zip(columns, aligns)) + "</tr>")
        for row in rows:
            out.append("<tr>" + "".join(f'<td style="{cell}text-align:{a}">{html.escape(str(value))}</td>'
                                        for value, a in zip(row, aligns)) + "</tr>")
        out.append("</table>")
    out.append("</body></html>")
    return "\n".join(out)


# ----------------------------------------------------------------------------- mail
def password_path(config: Config) -> Path:
    return config.root / PASSWORD_NAME


def save_password(config: Config, password: str) -> Path:
    """Store the Gmail app password (Google shows it in four groups; the spaces are not part of it)."""
    cleaned = "".join(password.split())
    if not cleaned:
        raise ReportError("no password given — nothing was stored")
    if not re.fullmatch(r"[A-Za-z]{16}", cleaned):         # never echo what was typed
        odd = sum(1 for char in cleaned if not re.fullmatch(r"[A-Za-z]", char))
        what = f"{len(cleaned)} characters" + (f", {odd} of them not a plain letter a–z" if odd else "")
        raise ReportError(f"that is not a Gmail app password: it is exactly 16 plain letters a–z (no digits, no "
                          f"accented letters), and this was {what} — nothing was stored. Copy it from "
                          f"{APP_PASSWORD_URL} and paste it instead of typing it")
    path = password_path(config)
    path.write_text(cleaned + "\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def read_password(config: Config) -> str:
    try:
        password = password_path(config).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        password = ""
    if not password:
        raise ReportError("no app password is stored for the report mail — run `beatpub report --set-password` "
                          f"(create one at {APP_PASSWORD_URL})")
    return password


def stored_password_ok(config: Config) -> bool:
    """Whether the stored app password can be one at all (16 ASCII letters); says nothing about what it is."""
    try:
        return bool(re.fullmatch(r"[A-Za-z]{16}", read_password(config)))
    except ReportError:
        return False


def check_mail_settings(config: Config) -> None:
    missing = [name for name, value in (("email_to", config.report.email_to), ("smtp_user", config.report.smtp_user))
               if "@" not in value]
    if missing:
        raise ReportError(f"set {' and '.join('report.' + m for m in missing)} in {LOCAL_NAME} (next to config.yaml) to mail the report")


def build_message(report: Report, sender: str, to: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = report.subject, sender, to
    message.set_content(to_text(report))
    message.add_alternative(to_html(report), subtype="html")
    return message


def send(message: EmailMessage, user: str, password: str, smtp: Callable[..., Any] | None = None) -> None:
    """Gmail SMTP: smtp.gmail.com, port 587, STARTTLS, login with the app password."""
    again = "run `beatpub report --set-password` again and paste the 16 letters"
    if not password.isascii():                             # smtplib would die with a UnicodeEncodeError
        raise ReportError(f"the stored app password has a character that cannot be in one (an accented letter?) — "
                          f"{again} from {APP_PASSWORD_URL}")
    if not user.isascii():
        raise ReportError(f"report.smtp_user ({user}) has a character that cannot be in a Gmail address — "
                          f"correct it in {LOCAL_NAME}")
    try:
        with (smtp or smtplib.SMTP)(SMTP_HOST, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise ReportError(f"Gmail refused the login for {user} — the app password is wrong or was revoked; create a "
                          f"new one at {APP_PASSWORD_URL} and run `beatpub report --set-password`") from None
    except UnicodeEncodeError:
        raise ReportError(f"the mail login or an address has a character Gmail cannot take — check report.email_to "
                          f"and report.smtp_user in {LOCAL_NAME}, then {again}") from None
    except (smtplib.SMTPException, OSError) as exc:
        raise ReportError(f"could not send the report through {SMTP_HOST}:{SMTP_PORT} "
                          f"({type(exc).__name__}) — check the internet connection and try again") from None


# ----------------------------------------------------------------------------- the weekly task
def is_windows() -> bool:
    return os.name == "nt"


def beatpub_exe() -> Path:
    """The beatpub.exe of the environment this is running in (.venv\\Scripts\\beatpub.exe)."""
    return Path(sys.executable).with_name("beatpub.exe")


def schedule_command(exe: Path) -> list[str]:
    """schtasks: run `beatpub report --send` every Monday at 09:00 (replaces a task of the same name)."""
    return ["schtasks", "/Create", "/TN", TASK_NAME, "/TR", f'"{exe}" report --send',
            "/SC", "WEEKLY", "/D", TASK_DAY, "/ST", TASK_TIME, "/F"]
