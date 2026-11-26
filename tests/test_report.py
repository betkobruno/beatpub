"""`beatpub report`: what is in it, the mail, the stored password, the weekly task. No network, no mail."""
import shutil
import smtplib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from beatpub import cli, log, report, youtube
from beatpub.cli import app
from beatpub.config import load_config
from beatpub.schedule import QueueEntry
from beatpub.youtube import YouTubeError

ROOT = Path(__file__).resolve().parent.parent
UTC = timezone.utc
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
PASSWORD = "abcdwxyzabcdwxyz"
CONFIG_DATA = {
    "artist": "CapryBeats",
    "rotation": {"pairs": [["Dro Kenji", "Juice WRLD"], ["Polo G", "Lil Durk"]]},
    "schedule": {"enabled": True, "time": "02:00", "every_days": 1},
    "report": {"email_to": "owner@example.com", "smtp_user": "sender@example.com", "days": 7},
}


def row(video_id: str, kind: str, title: str, days_ago: float, pair: str = "", **extra: str) -> dict[str, str]:
    return {"videoId": video_id, "kind": kind, "slug": video_id.lower(), "title": title, "privacy": "private",
            "uploadedAt": (NOW - timedelta(days=days_ago)).isoformat(), "publishAt": "", "artist_pair": pair,
            "url": f"https://youtu.be/{video_id}", **extra}


ROWS = [
    row("OLD", "video", "Old One", 30, "Polo G x Lil Durk", privacy="public"),
    row("V1", "video", "First <b> & Co", 3, "Dro Kenji x Juice WRLD", publishAt="2026-11-25T02:00:00+00:00"),
    row("S1", "short", "First Short", 3, "Dro Kenji x Juice WRLD", publishAt="2026-11-25T04:00:00+00:00"),
    row("V2", "video", "Second", 1, "Polo G x Lil Durk"),
    row("GONE", "video", "Deleted", 2, "Polo G x Lil Durk"),
]
STATS = {"OLD": {"views": 900, "likes": 9, "comments": 1}, "V1": {"views": 1500, "likes": 40, "comments": 3},
         "S1": {"views": 4000, "likes": 80, "comments": 0}, "V2": {"views": 200, "likes": 5, "comments": 2}}
QUEUE = [
    QueueEntry("gone-by", "uploaded", NOW - timedelta(days=2), "Past"),
    QueueEntry("b-later", "approved", NOW + timedelta(days=2), "Later", flags=("gap: 2 days after a-soon",)),
    QueueEntry("a-soon", "uploaded", NOW + timedelta(hours=5), "Soon"),
    QueueEntry("undated", "new"),
]


def make(**kw) -> report.Report:
    return report.build(ROWS, STATS, QUEUE, lambda slug: f"artists of {slug}", 7, NOW, UTC, **kw)


def test_report_contents():
    r = make()
    assert r.title == "BeatPub report — last 7 days" and r.subject == "BeatPub report — last 7 days (27 Nov 2026)"
    # per upload, the last 7 days only: videos first, best first; a deleted one is still listed
    assert [(u["videoId"], u["kind"], u["views"], u["likes"], u["comments"]) for u in r.uploads] == [
        ("V1", "video", 1500, 40, 3), ("V2", "video", 200, 5, 2), ("GONE", "video", "", "", ""), ("S1", "short", 4000, 80, 0)]
    assert [u["published"] for u in r.uploads] == ["Wed 25 Nov 2026, 02:00", "private (uploaded Thu 26 Nov 2026)",
                                                   "private (uploaded Wed 25 Nov 2026)", "Wed 25 Nov 2026, 04:00"]
    assert r.totals == [{"what": "Videos", "count": 3, "views": 1700, "likes": 45, "comments": 5},
                        {"what": "Shorts", "count": 1, "views": 4000, "likes": 80, "comments": 0},
                        {"what": "All", "count": 4, "views": 5700, "likes": 125, "comments": 5}]
    # the queue from today through its last date, by date
    assert [(q["slug"], q["status"], q["artists"]) for q in r.queue] == [
        ("a-soon", "uploaded", "artists of a-soon"), ("b-later", "approved", "artists of b-later")]
    assert r.queue_until == (NOW + timedelta(days=2)).date() and r.queue[1]["check"].startswith("gap")
    assert r.queue_line == "2 videos in the queue, through Sun 29 Nov 2026."
    # the artist pairs over everything uploaded so far
    assert [(p["pair"], p["videos"], p["views"], p["avg_views"], p["shorts"], p["short_views"]) for p in r.pairs] == [
        ("Dro Kenji x Juice WRLD", 1, 1500, 1500, 1, 4000), ("Polo G x Lil Durk", 2, 1100, 550, 0, 0)]


def test_publish_text():
    assert report.publish_text({"privacy": "public", "uploadedAt": "2026-11-20T10:30:00+00:00"}, UTC) == "Fri 20 Nov 2026, 10:30"
    assert report.publish_text({"privacy": "unlisted", "uploadedAt": "2026-11-20T10:30:00+00:00"}, UTC) \
        == "unlisted (uploaded Fri 20 Nov 2026)"
    assert report.publish_text({}, UTC) == "private (uploaded ?)"


def test_empty_report_and_missing_numbers():
    empty = report.build([], {}, [], lambda slug: "", 7, NOW, UTC)
    assert empty.uploads == [] and empty.queue_until is None and empty.pairs == []
    text = report.to_text(empty)
    assert "nothing was uploaded in the last 7 days" in text and "The queue is empty" in text
    assert "<table" not in report.to_html(empty)
    blank = make(has_numbers=False, notes=("YouTube's numbers are missing: login expired",))
    text = report.to_text(blank)
    assert "login expired" in text and "1,500" not in text and "needs YouTube's numbers" in text and "—" in text
    assert "<b>YouTube&#x27;s numbers are missing: login expired</b>" in report.to_html(blank)


def test_html_and_text():
    r = make()
    page = report.to_html(r)
    assert page.startswith("<html>") and page.count("<table") == 4
    for heading in ("Uploads", "Totals", "Queue", "By artist pair"):
        assert f">{heading}</h3>" in page
    assert "First &lt;b&gt; &amp; Co" in page and "<b> & Co" not in page         # titles are escaped
    assert "text-align:right\">1,500</td>" in page and ">gone</td>" in page and ">5,700</td>" in page
    assert "2 videos in the queue, through Sun 29 Nov 2026." in page
    text = report.to_text(r)
    assert "UPLOADS" in text and "First <b> & Co" in text and "Dro Kenji x Juice WRLD" in text and "5,700" in text

    message = report.build_message(r, "sender@example.com", "owner@example.com")
    assert (message["From"], message["To"], message["Subject"]) == ("sender@example.com", "owner@example.com", r.subject)
    assert message.get_body(("html",)).get_content().strip() == page
    assert "UPLOADS" in message.get_body(("plain",)).get_content()


class FakeSMTP:
    """Stands in for smtplib.SMTP: notes what it is asked to do."""
    log: list = []
    fail_with: Exception | None = None

    def __init__(self, host, port, timeout=None):
        FakeSMTP.log.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        FakeSMTP.log.append(("starttls",))

    def login(self, user, password):
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with
        FakeSMTP.log.append(("login", user, password))

    def send_message(self, message):
        FakeSMTP.log.append(("send", message["To"], message["Subject"], message.get_body(("html",)).get_content()))


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.log, FakeSMTP.fail_with = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def test_send_uses_gmail_smtp_with_starttls(smtp):
    message = report.build_message(make(), "sender@example.com", "owner@example.com")
    report.send(message, "sender@example.com", PASSWORD)
    assert [step[0] for step in smtp.log] == ["connect", "starttls", "login", "send"]
    assert smtp.log[0] == ("connect", "smtp.gmail.com", 587) and smtp.log[2] == ("login", "sender@example.com", PASSWORD)
    smtp.fail_with = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    with pytest.raises(report.ReportError, match="app password is wrong") as caught:
        report.send(message, "sender@example.com", PASSWORD)
    assert PASSWORD not in str(caught.value)
    smtp.fail_with = OSError("network down")
    with pytest.raises(report.ReportError, match="could not send"):
        report.send(message, "sender@example.com", PASSWORD)


def test_schedule_command():
    exe = Path(r"C:\Users\Používateľ\Desktop\beatpub\.venv\Scripts\beatpub.exe")
    assert report.schedule_command(exe) == [
        "schtasks", "/Create", "/TN", "BeatPub weekly report", "/TR", f'"{exe}" report --send',
        "/SC", "WEEKLY", "/D", "MON", "/ST", "09:00", "/F"]
    assert report.beatpub_exe().name == "beatpub.exe"


# ----------------------------------------------------------------------------- the command
@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "Používateľ pub"
    shutil.copytree(ROOT / "templates", root / "templates", ignore=shutil.ignore_patterns("learned"))
    (root / "config.yaml").write_text(yaml.safe_dump(CONFIG_DATA, allow_unicode=True), encoding="utf-8")
    (root / "beats").mkdir()
    monkeypatch.setenv("BEATPUB_HOME", str(root))
    now = datetime.now(UTC)
    for item in ROWS:
        age = NOW - datetime.fromisoformat(item["uploadedAt"])
        log.append_published(root / "published.csv", {**item, "uploadedAt": (now - age).isoformat()})
    monkeypatch.setattr(youtube, "get_service", lambda config: object())
    monkeypatch.setattr(youtube, "fetch_stats", lambda service, ids: {i: STATS[i] for i in ids if i in STATS})
    return root


def run(*args: str, code: int = 0, input: str | None = None) -> str:
    result = CliRunner().invoke(app, list(args), input=input, env={"COLUMNS": "220"})
    assert result.exit_code == code, result.output
    return result.output


def no_network(*args, **kw):
    raise AssertionError("this must not touch the network")


def test_report_prints_and_dry_run_asks_nobody(project: Path, monkeypatch, smtp):
    output = run("report")
    assert "last 7 days" in output and "1,500" in output and "5,700" in output and "Old One" not in output
    assert "By artist pair" in output and "Polo G x Lil Durk" in output and "The queue is empty" in output
    assert "Old One" in run("report", "--days", "60") and smtp.log == []

    monkeypatch.setattr(youtube, "get_service", no_network)
    dry = run("report", "--send", "--dry-run")
    assert "part=statistics" in dry and "smtp.gmail.com:587" in dry and "owner@example.com" in dry
    assert "Nothing was sent" in dry and "1,500" not in dry and smtp.log == []


def test_set_password_then_send(project: Path, smtp):
    assert "beatpub report --set-password" in run("report", "--send", code=1)          # nothing stored yet
    assert smtp.log == []
    output = run("report", "--set-password", input="abcd wxyz abcd wxyz\n")
    assert PASSWORD not in output and "abcd wxyz" not in output and "stored in report_password.txt" in output
    assert (project / "report_password.txt").read_text(encoding="utf-8").strip() == PASSWORD
    assert report.read_password(load_config(project)) == PASSWORD

    output = run("report", "--send")
    assert "sent to owner@example.com" in output and PASSWORD not in output
    assert smtp.log[0] == ("connect", "smtp.gmail.com", 587) and smtp.log[2] == ("login", "sender@example.com", PASSWORD)
    to, subject, page = smtp.log[3][1:]
    assert to == "owner@example.com" and subject.startswith("BeatPub report — last 7 days")
    assert "1,500" in page and "By artist pair" in page and "First &lt;b&gt;" in page

    smtp.log.clear()
    smtp.fail_with = smtplib.SMTPAuthenticationError(535, b"no")
    assert "app password is wrong" in run("report", "--send", code=1)


def test_the_mail_still_goes_out_when_the_youtube_login_has_expired(project: Path, monkeypatch, smtp):
    def expired(config):
        raise YouTubeError("the saved YouTube login has expired or was revoked — run `beatpub auth` again")

    monkeypatch.setattr(youtube, "get_service", expired)
    report.save_password(load_config(project), PASSWORD)
    output = run("report", "--send")
    assert "numbers are missing" in output and "sent to owner@example.com" in output
    assert "run `beatpub auth` again" in smtp.log[3][3] and "First &lt;b&gt;" in smtp.log[3][3]


def test_mail_settings_are_needed(project: Path, smtp):
    data = {**CONFIG_DATA, "report": {"days": 3}}
    (project / "config.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert "last 3 days" in run("report")                               # printing needs no mail settings
    error = run("report", "--send", code=1)
    assert "report.email_to" in error and "report.smtp_user" in error and smtp.log == []
    assert "config.local.yaml" in error
    assert "report.email_to" in run("report", "--set-password", code=1, input="x\n")
    with pytest.raises(report.ReportError, match="nothing was stored"):
        report.save_password(load_config(project), "   ")


def test_schedule_registers_the_weekly_task(project: Path, monkeypatch, tmp_path: Path):
    exe = tmp_path / "venv scripts" / "beatpub.exe"
    exe.parent.mkdir()
    exe.touch()
    calls: list = []

    class Done:
        returncode, stdout, stderr = 0, "SUCCESS", ""

    def fake_run(command, **kw):
        calls.append(command)
        return Done()

    monkeypatch.setattr(report, "beatpub_exe", lambda: exe)
    monkeypatch.setattr(report, "is_windows", lambda: True)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    dry = run("report", "--schedule", "--dry-run")
    assert "schtasks /Create" in dry and "nothing is registered" in dry and calls == []

    output = run("report", "--schedule")
    assert calls == [report.schedule_command(exe)]
    assert calls[0][calls[0].index("/TR") + 1] == f'"{exe}" report --send'
    assert "every Monday at 09:00" in output and "schtasks /Delete" in output

    Done.returncode, Done.stderr = 1, "ERROR: Access is denied."
    assert "Access is denied" in run("report", "--schedule", code=1)
    exe.unlink()
    assert "not found" in run("report", "--schedule", code=1)
    monkeypatch.setattr(report, "is_windows", lambda: False)
    assert "Windows Task Scheduler" in run("report", "--schedule", code=1)
    assert len(calls) == 2


def test_the_password_file_is_gitignored():
    assert "report_password.txt" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


def test_mail_settings_come_from_config_local(project: Path, smtp):
    data = {**CONFIG_DATA, "report": {"days": 7}}
    (project / "config.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    (project / "config.local.yaml").write_text(
        "report:\n  email_to: private@example.com\n  smtp_user: mailer@example.com\n", encoding="utf-8")
    report.save_password(load_config(project), PASSWORD)
    assert "sent to private@example.com" in run("report", "--send")
    assert smtp.log[2] == ("login", "mailer@example.com", PASSWORD) and smtp.log[3][1] == "private@example.com"


@pytest.mark.parametrize("typed, says", [
    ("abcd wxyz abcd wxyň", "16 characters, 1 of them not a plain letter"),      # the crash: an accented letter
    ("abcd wxyz abcd wxy", "15 characters"),
    ("abcd wxyz abcd wxyz a", "17 characters"),
    ("abcd wxyz abcd wxy1", "16 characters, 1 of them not a plain letter"),
    ("my-normal-password!", "19 characters, 3 of them not a plain letter"),
])
def test_set_password_takes_16_plain_letters_only(project: Path, typed: str, says: str):
    output = run("report", "--set-password", code=1, input=typed + "\n")
    assert "not a Gmail app password" in output and "nothing was stored" in output
    assert says in " ".join(output.split())
    assert typed not in output and "".join(typed.split()) not in output and "ň" not in output
    assert "Traceback" not in output and not (project / "report_password.txt").exists()


def test_set_password_strips_the_spaces_google_shows(project: Path):
    run("report", "--set-password", input="  ABCD wxyz\tabcd  wxyz \n")
    assert (project / "report_password.txt").read_text(encoding="utf-8") == "ABCDwxyzabcdwxyz\n"


def test_a_stored_password_with_an_accented_letter_is_explained_not_a_traceback(project: Path, smtp, monkeypatch):
    bad = "abcdwxyzabcdwxyň"                                    # stored by a version that did not check
    (project / "report_password.txt").write_text(bad + "\n", encoding="utf-8")
    output = run("report", "--send", code=1)
    assert "beatpub report --set-password" in " ".join(output.split()) and "again" in output
    assert "Traceback" not in output and "UnicodeEncodeError" not in output and bad not in output and "ň" not in output
    assert smtp.log == []                                       # refused before anything is sent to Gmail
    doctor = " ".join(run("doctor").split())
    assert "the stored app password is not 16 plain letters" in doctor and bad not in doctor

    message = report.build_message(make(), "sender@example.com", "owner@example.com")
    with pytest.raises(report.ReportError, match="report.smtp_user"):
        report.send(message, "sendeň@example.com", PASSWORD)

    # the real smtplib raises UnicodeEncodeError from inside login(); that is caught as well
    class Encodes(FakeSMTP):
        def login(self, user, password):
            "\0ň".encode("ascii")

    monkeypatch.setattr(smtplib, "SMTP", Encodes)
    with pytest.raises(report.ReportError, match="--set-password") as caught:
        report.send(message, "sender@example.com", PASSWORD)
    assert PASSWORD not in str(caught.value)


def test_the_real_smtplib_cannot_log_in_with_a_non_ascii_password():
    """Why send() checks first: this is the crash, straight from the standard library."""
    server = smtplib.SMTP()
    server.user, server.password = "sender@example.com", "abcdwxyzabcdwxyň"
    with pytest.raises(UnicodeEncodeError):
        server.auth("PLAIN", server.auth_plain)                 # encodes before it sends anything
