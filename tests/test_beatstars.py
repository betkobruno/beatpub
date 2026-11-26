"""The BeatStars loop: `pack` and `relink`. No network, no ffmpeg."""
import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from beatpub import beatstars, drafting, log, youtube
from beatpub.cli import app
from beatpub.config import parse_config
from beatpub.drafting import DraftError
from beatpub.meta import MetaError, build_meta

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
STEM = "Ran Away 142 Bpm Fm @caprybeats"
URL, URL2 = "https://bsta.rs/nUkiAU", "https://bsta.rs/zz99"
CONFIG_DATA = {
    "artist": "CapryBeats",
    "beat_store_url": "https://www.beatstars.com/capry",
    "socials": "IG: https://www.instagram.com/caprybeats/\n",
    "playlist_default": "",
    "defaults": {"type_beat": ["Dro Kenji", "Juice WRLD"], "mood": ["melodic"]},
}
CONFIG = parse_config(CONFIG_DATA, ROOT)
META = build_meta(None, STEM, "CapryBeats", CONFIG.defaults, for_draft=True)


def described(name: str, url: str = "") -> str:
    """A description as `draft` writes it, with or without the link."""
    meta = build_meta({"beatstars_url": url}, STEM, "CapryBeats", CONFIG.defaults, for_draft=True)
    video, short = drafting.build_drafts(meta, CONFIG, TEMPLATES)
    return (short if name.startswith("short") else video).description


def patch(current: str, name: str = "description.txt", old: str = "", new: str = URL) -> tuple[str, str]:
    plain, linked = drafting.description_pair(META, CONFIG, TEMPLATES, name, new)
    return beatstars.patch_description(current, plain, linked, old, new)


# ----------------------------------------------------------------------------- the description
def test_the_purchase_line_goes_where_the_template_puts_it():
    text, how = patch(described("description.txt"))
    assert how == "added" and text == described("description.txt", URL)            # exactly what a fresh draft has
    assert f"\n\nPurchase: {URL}\n\nMy other Beats: " in text
    short = described("short_description.txt").replace("{youtube_url}", "https://youtu.be/VID1")
    text, how = patch(short, "short_description.txt")
    assert how == "added" and text == described("short_description.txt", URL).replace("{youtube_url}", "https://youtu.be/VID1")
    assert text.startswith(f"Full beat: https://youtu.be/VID1\nPurchase: {URL}\n\nIG: ")


def test_only_the_link_changes_in_a_description_edited_by_hand():
    live = described("description.txt").replace("(TAGS)", "Mixed by a friend   \n\n\n\n(TAGS)") + "\n\nextra line"
    text, how = patch(live)
    assert how == "added" and text.replace(f"Purchase: {URL}\n\n", "", 1) == live     # every other byte as it was
    assert patch(text) == (text, "same")                                               # a second time: nothing

    moved, how = patch(text, old=URL, new=URL2)                                        # the beat got a new link
    assert how == "replaced" and moved == text.replace(URL, URL2) and moved.count("Purchase:") == 1
    again, how = patch(text, old="", new=URL2)                    # the old link is not known: the line is recognised
    assert how == "replaced" and again == moved

    rewritten = "my own text\nno lines of the template at all"
    text, how = patch(rewritten)
    assert how == "added" and text == f"Purchase: {URL}\n\n" + rewritten               # nothing to go by: at the top
    no_store = described("description.txt").replace("My other Beats: https://www.beatstars.com/capry\n\n", "")
    text, _ = patch(no_store)                                     # the line after is gone: after the line before
    assert text.startswith(f"#typebeat #freebeat #freeforprofittypebeat\n\nPurchase: {URL}\n\nIG: ")


def test_description_limits_and_templates_without_a_link_line(tmp_path: Path):
    with pytest.raises(DraftError, match="5000"):
        patch(described("description.txt") + "\n" + "é" * 2400)
    shutil.copytree(TEMPLATES, tmp_path / "t", ignore=shutil.ignore_patterns("learned"))
    (tmp_path / "t" / "description.txt").write_text("{{ title }} — all my beats: {{ beat_store_url }}\n", encoding="utf-8")
    plain, linked = drafting.description_pair(META, CONFIG, tmp_path / "t", "description.txt", URL)
    with pytest.raises(DraftError, match="no line of its own"):
        beatstars.patch_description("anything", plain, linked, "", URL)


# ----------------------------------------------------------------------------- meta.yaml
def test_set_meta_url(tmp_path: Path):
    assert beatstars.set_meta_url(tmp_path, URL) is True                               # no meta.yaml yet
    assert yaml.safe_load((tmp_path / "meta.yaml").read_text(encoding="utf-8")) == {"beatstars_url": URL}
    assert beatstars.set_meta_url(tmp_path, URL) is False                              # already there

    from beatpub.meta import meta_yaml_text
    text = meta_yaml_text("Ran Away", 142, "F minor", ["someone"], CONFIG.defaults, source=STEM + ".wav")
    (tmp_path / "meta.yaml").write_text(text, encoding="utf-8")
    assert beatstars.set_meta_url(tmp_path, URL)
    after = (tmp_path / "meta.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(after) == {"title": "Ran Away", "bpm": 142, "key": "F minor", "collabs": ["someone"],
                                     "beatstars_url": URL}
    changed = [(a, b) for a, b in zip(text.split("\n"), after.split("\n")) if a != b]
    assert len(changed) == 1 and changed[0][0].startswith('# beatstars_url: ""')       # one line, switched on
    assert changed[0][1].startswith(f'beatstars_url: "{URL}"   # this beat') and len(text.split("\n")) == len(after.split("\n"))

    (tmp_path / "meta.yaml").write_text('title: "X"   # keep me\nbeatstars_url: https://old.example/a  # the link\nfree: false',
                                        encoding="utf-8")
    assert beatstars.set_meta_url(tmp_path, URL2)
    assert (tmp_path / "meta.yaml").read_text(encoding="utf-8") == \
        f'title: "X"   # keep me\nbeatstars_url: "{URL2}"   # the link\nfree: false'
    (tmp_path / "meta.yaml").write_text("free: false", encoding="utf-8")               # no line, no final newline
    assert beatstars.set_meta_url(tmp_path, URL)
    assert (tmp_path / "meta.yaml").read_text(encoding="utf-8") == f'free: false\nbeatstars_url: "{URL}"\n'
    (tmp_path / "meta.yaml").write_text("free: [broken", encoding="utf-8")
    with pytest.raises(MetaError, match="not valid YAML"):
        beatstars.set_meta_url(tmp_path, URL)
    assert (tmp_path / "meta.yaml").read_text(encoding="utf-8") == "free: [broken"


@pytest.mark.parametrize("bad", ["", "bsta.rs/abc", "https://bsta.rs/a b", "https://<x>.com", "ftp://x.y/z", "https://nodot"])
def test_check_url(bad: str):
    assert beatstars.check_url(f"  {URL} ") == URL
    with pytest.raises(MetaError, match="not a link"):
        beatstars.check_url(bad)


# ----------------------------------------------------------------------------- videos.update
def test_the_update_body_keeps_everything_but_the_description(tmp_path: Path):
    fetched = {"title": "(FREE) Ran Away Type Beat", "description": "old", "tags": ["a", "b"], "categoryId": "10",
               "defaultLanguage": "en", "publishedAt": "2026-11-20T02:00:00Z", "channelId": "UC1", "channelTitle": "Capry",
               "thumbnails": {"default": {}}, "localized": {"title": "x", "description": "old"}, "liveBroadcastContent": "none"}
    body = youtube.description_body("VID1", fetched, "new text")
    assert body == {"id": "VID1", "snippet": {"title": "(FREE) Ran Away Type Beat", "description": "new text",
                                              "tags": ["a", "b"], "categoryId": "10", "defaultLanguage": "en"}}
    assert "tags" not in youtube.description_body("VID1", {"title": "T", "categoryId": "10"}, "d")["snippet"]

    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    service = build("youtube", "v3", credentials=Credentials(token="unused"), cache_discovery=False)
    request = service.videos().update(part="snippet", body=body)                       # the real client takes it
    assert request.method == "PUT" and "/youtube/v3/videos" in request.uri and json.loads(request.body) == body
    assert service.videos().list(part="snippet", id="VID1").method == "GET"


# ----------------------------------------------------------------------------- the commands
class Call:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


class FakeYouTube:
    """Holds the snippets of the 'uploaded' videos; videos.list(part=snippet) and videos.update work on them."""
    def __init__(self) -> None:
        self.videos_by_id: dict[str, dict] = {}
        self.updates: list[dict] = []

    def videos(self):
        store = self

        class R:
            def list(self, part, id):
                assert part == "snippet"
                items = [{"id": id, "snippet": copy.deepcopy(store.videos_by_id[id])}] if id in store.videos_by_id else []
                return Call({"items": items})

            def update(self, part, body):
                assert part == "snippet"
                store.updates.append(copy.deepcopy(body))
                store.videos_by_id[body["id"]] = {**copy.deepcopy(body["snippet"]), "channelTitle": "Capry"}
                return Call({"id": body["id"]})
        return R()


@pytest.fixture
def tube(monkeypatch) -> FakeYouTube:
    service = FakeYouTube()

    def upload_video(svc, media, body, **kw):
        video_id = f"VID{len(svc.videos_by_id) + 1}"
        svc.videos_by_id[video_id] = {**copy.deepcopy(body["snippet"]), "channelTitle": "Capry", "thumbnails": {}}
        return {"id": video_id, "status": {"privacyStatus": "private"}}

    monkeypatch.setattr(youtube, "get_service", lambda config: service)
    monkeypatch.setattr(youtube, "upload_video", upload_video)
    monkeypatch.setattr(youtube, "wait_until_processed", lambda svc, video_id: "succeeded")
    monkeypatch.setattr(youtube, "set_thumbnail", lambda *a, **kw: None)
    return service


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "Používateľ pub"
    shutil.copytree(TEMPLATES, root / "templates", ignore=shutil.ignore_patterns("learned"))
    (root / "config.yaml").write_text(yaml.safe_dump(CONFIG_DATA, allow_unicode=True), encoding="utf-8")
    beat = root / "beats" / "ran-away"
    (beat / "out").mkdir(parents=True)
    (beat / f"{STEM}.wav").write_bytes(b"RIFF" + b"\0" * 5000)
    (beat / "IMG_2041.jpg").write_bytes(b"\xff\xd8" + b"\0" * 300)
    for name in ("video.mp4", "short.mp4", "thumb.jpg", "short_cover.jpg"):
        (beat / "out" / name).write_bytes(b"0" * 64)
    (beat / "out" / "beat.mp3").write_bytes(b"ID3" + b"\0" * 2000)
    monkeypatch.setenv("BEATPUB_HOME", str(root))
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)
    return root


def run(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(args), env={"COLUMNS": "250"})
    assert result.exit_code == code, result.output
    return result.output


def test_pack(project: Path):
    beat = project / "beats" / "ran-away"
    pack = beat / "out" / "beatstars"
    dry = run("pack", "ran-away", "--dry-run")
    assert "would copy beat.mp3" in dry and "Title: Ran Away" in dry and not pack.exists()

    run("draft", "ran-away")
    output = run("pack", "ran-away")
    assert "beatpub relink ran-away" in output
    assert sorted(p.name for p in pack.iterdir()) == sorted(["beat.mp3", f"{STEM}.wav", "IMG_2041.jpg", "info.txt"])
    assert (pack / "beat.mp3").read_bytes() == (beat / "out" / "beat.mp3").read_bytes()
    assert (pack / f"{STEM}.wav").read_bytes() == (beat / f"{STEM}.wav").read_bytes()  # the clean source, as exported
    tags = drafting.read_draft(beat / "out" / "draft.yaml").tags
    assert (pack / "info.txt").read_text(encoding="utf-8") == \
        f"Title: Ran Away\nBPM: 142\nKey: F minor\nTags: {', '.join(tags)}\n"
    assert "has no producer tag" in output                             # this test config has no tag block

    before = {p.name: p.stat().st_mtime_ns for p in pack.iterdir()}
    assert "nothing to do" in run("pack", "ran-away")
    assert {p.name: p.stat().st_mtime_ns for p in pack.iterdir()} == before

    (beat / "out" / "beat.mp3").write_bytes(b"ID3" + b"\1" * 3000)     # rendered again: only that file is copied
    (pack / "old cover.png").touch()
    output = run("pack", "ran-away")
    assert "copy beat.mp3" in output and ".wav →" not in output
    assert (pack / "beat.mp3").stat().st_size == 3003 and not (pack / "old cover.png").exists()

    (beat / "out" / "beat.mp3").unlink()
    assert "run `beatpub render`" in run("pack", "ran-away", code=1)
    assert "beat folder not found" in run("pack", "nope", code=1)


def test_relink_updates_the_uploaded_video_and_short(project: Path, tube: FakeYouTube):
    out = project / "beats" / "ran-away" / "out"
    run("draft", "ran-away")
    run("upload", "ran-away", "--yes")
    run("short", "upload", "ran-away", "--yes")
    before = copy.deepcopy(tube.videos_by_id)
    assert "Purchase" not in before["VID1"]["description"] and "Purchase" not in before["VID2"]["description"]

    dry = run("relink", "ran-away", URL, "--dry-run")
    assert "videos?part=snippet&id=VID1" in dry and "PUT" in dry and f"Purchase: {URL}" in dry
    assert tube.updates == [] and not (project / "beats" / "ran-away" / "meta.yaml").exists()

    asked = run("relink", "ran-away", URL, code=1)                     # no terminal, no --yes: YouTube is not touched
    assert "no terminal to ask in" in asked and f"+ Purchase: {URL}" in asked and tube.updates == []
    assert yaml.safe_load((project / "beats" / "ran-away" / "meta.yaml").read_text(encoding="utf-8")) == {"beatstars_url": URL}

    output = run("relink", "ran-away", URL, "--yes")
    assert "video updated: https://youtu.be/VID1" in output and "Short updated: https://youtu.be/VID2" in output
    assert [u["id"] for u in tube.updates] == ["VID1", "VID2"]
    for update, video_id in zip(tube.updates, ("VID1", "VID2")):
        sent, was = update["snippet"], before[video_id]
        assert {k: v for k, v in sent.items() if k != "description"} == \
            {k: was[k] for k in ("title", "tags", "categoryId", "defaultLanguage")}    # only the description differs
    assert tube.updates[0]["snippet"]["description"] == \
        before["VID1"]["description"].replace("My other Beats:", f"Purchase: {URL}\n\nMy other Beats:")
    assert tube.updates[1]["snippet"]["description"].startswith(f"Full beat: https://youtu.be/VID1\nPurchase: {URL}\n\nIG:")
    record = log.read_publish(out / "publish.json")
    assert record["beatstars_url"] == URL and record["relinkedAt"] and record["videoId"] == "VID1"

    again = run("relink", "ran-away", URL, "--yes")
    assert "meta.yaml already has this link" in again and again.count("already has the link") == 2   # video, Short
    assert len(tube.updates) == 2

    run("relink", "ran-away", URL2, "--yes")                           # a new link replaces the old one
    assert tube.videos_by_id["VID1"]["description"].count("Purchase:") == 1
    assert f"Purchase: {URL2}" in tube.videos_by_id["VID1"]["description"] and URL not in tube.videos_by_id["VID2"]["description"]

    del tube.videos_by_id["VID2"]                                      # the Short was deleted on YouTube
    error = run("relink", "ran-away", URL, "--yes", code=1)
    assert "video updated" in error and "no longer on YouTube" in error
    assert "not a link" in run("relink", "ran-away", "bsta.rs/x", code=1)


def test_relink_before_upload_puts_the_link_into_the_drafts(project: Path, tube: FakeYouTube):
    out = project / "beats" / "ran-away" / "out"
    run("draft", "ran-away")
    run("approve", "ran-away", "--yes")
    output = run("relink", "ran-away", URL)
    assert "draft.yaml: now has the link" in output and "nothing of this beat is on YouTube yet" in output
    video, short = drafting.read_draft(out / "draft.yaml"), drafting.read_draft(out / "short_draft.yaml")
    assert video.approved and short.approved and tube.updates == []
    assert f"\n\nPurchase: {URL}\n\nMy other Beats:" in video.description
    assert short.description.startswith("Full beat: {youtube_url}\nPurchase: " + URL)
    assert "up to date" in run("draft", "ran-away")                    # exactly what draft would write now

    run("upload", "ran-away", "--yes")
    run("short", "upload", "ran-away", "--yes")
    assert f"Purchase: {URL}" in tube.videos_by_id["VID1"]["description"]
    assert tube.videos_by_id["VID2"]["description"].startswith(f"Full beat: https://youtu.be/VID1\nPurchase: {URL}")
