"""The artist rotation, the pair in the log / queue / stats, and the cover pool. No network, no ffmpeg."""
import csv
import os
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from beatpub import cli, drafting, log, rotation, youtube
from beatpub.cli import app
from beatpub.config import ConfigError, load_config, parse_config
from beatpub.meta import MetaError, build_meta, load_meta, meta_yaml_text, pool_covers, take_pool_cover
from fixtures import cover_image

ROOT = Path(__file__).resolve().parent.parent
PAIRS = [["Dro Kenji", "Juice WRLD"], ["Shaun Sloan", "Dro Kenji"], ["Polo G", "Lil Durk"]]
CONFIG_DATA = {
    "artist": "CapryBeats",
    "playlist_default": "",
    "defaults": {"mood": ["melodic", "pain"]},
    "rotation": {"pairs": PAIRS, "similar_from_pool": True},
    "schedule": {"enabled": True, "time": "02:00", "every_days": 1},
    "covers": {"folder": "covers"},
}
STEM = "Ran Away 142 Bpm Fm @caprybeats"


# ----------------------------------------------------------------------------- config + meta
def test_rotation_config():
    config = parse_config(CONFIG_DATA, ROOT)
    assert config.rotation.pairs == (("Dro Kenji", "Juice WRLD"), ("Shaun Sloan", "Dro Kenji"), ("Polo G", "Lil Durk"))
    assert config.rotation.pool == ("Dro Kenji", "Juice WRLD", "Shaun Sloan", "Polo G", "Lil Durk")
    assert config.rotation.similar_from_pool and config.warnings == ()
    assert parse_config({"artist": "A"}, ROOT).rotation.pairs == ()
    single = parse_config({"artist": "A", "rotation": {"pairs": [["Rod Wave"]]}}, ROOT)
    assert single.rotation.pairs == (("Rod Wave",),) and not single.rotation.similar_from_pool


@pytest.mark.parametrize("block", [
    "on", {"pairs": "Dro Kenji"}, {"pairs": ["Dro Kenji", "Juice WRLD"]}, {"pairs": [[]]},
    {"pairs": [["A", {"b": 1}]]}, {"pairs": PAIRS, "similar_from_pool": "yes"},
])
def test_invalid_rotation_config(block):
    with pytest.raises(ConfigError, match="rotation"):
        parse_config({"artist": "A", "rotation": block}, ROOT)


def test_the_owners_config_has_the_rotation_tag_covers_and_report():
    config = load_config(ROOT)
    assert len(config.rotation.pairs) == 8 and config.rotation.pairs[0] == ("Dro Kenji", "Juice WRLD")
    assert config.rotation.pairs[-1] == ("The Kid LAROI", "Iann Dior") and len(config.rotation.pool) == 13
    assert config.defaults.mood == ("melodic", "pain") and config.defaults.type_beat == ()
    assert (config.tag.file, config.tag.every_seconds, config.tag.gain_db) == ("assets/tag.wav", 30.0, -3.0)
    assert config.covers_dir == ROOT / "covers" and config.report.days == 7
    assert config.warnings == ()
    pools = drafting.load_tag_pools(ROOT / "templates")
    for pair in config.rotation.pairs:                                 # every pair: all priority tags fit
        meta = build_meta(None, STEM, config.artist, config.defaults, pair=pair, pool=config.rotation.pool)
        tags, dropped = drafting.build_tags(meta, pools)
        assert dropped == [] and 470 <= drafting.tags_length(tags) <= 500
        assert "rap" in tags and "free pain type beat" in tags


def test_the_pair_is_the_type_beat_and_the_rest_of_the_pool_is_similar():
    pool = ("Dro Kenji", "Juice WRLD", "Shaun Sloan", "Polo G", "Lil Durk")
    meta = build_meta(None, STEM, "CapryBeats", pair=("Shaun Sloan", "Dro Kenji"), pool=pool, for_draft=True)
    assert meta.type_beat == ["Shaun Sloan", "Dro Kenji"] and meta.similar == ["Juice WRLD", "Polo G", "Lil Durk"]
    own = build_meta({"type_beat": ["Lil Tecca"]}, STEM, "CapryBeats", pair=("Shaun Sloan", "Dro Kenji"), pool=pool)
    assert own.type_beat == ["Lil Tecca"] and own.similar == list(pool)       # meta.yaml wins over the rotation
    picked = build_meta({"similar": ["NoCap"]}, STEM, "CapryBeats", pair=("Polo G", "Lil Durk"), pool=pool)
    assert picked.similar == ["NoCap"]
    assert build_meta(None, STEM, "CapryBeats", pair=("Polo G", "Lil Durk")).similar == []   # similar_from_pool off
    text = meta_yaml_text("Ran Away", 142, "F minor", [], source=STEM + ".wav", rotation=True)
    assert "next pair" in text and yaml.safe_load(text) == {"title": "Ran Away", "bpm": 142, "key": "F minor"}


# ----------------------------------------------------------------------------- the commands
class FakeService:
    def __init__(self) -> None:
        self.uploads = 0


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "Používateľ pub"
    shutil.copytree(ROOT / "templates", root / "templates", ignore=shutil.ignore_patterns("learned"))
    (root / "config.yaml").write_text(yaml.safe_dump(CONFIG_DATA, allow_unicode=True), encoding="utf-8")
    for name in ("a-one", "b-two", "c-three", "d-four", "e-five"):
        add_beat(root, name)
    monkeypatch.setenv("BEATPUB_HOME", str(root))
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)

    service = FakeService()

    def upload_video(svc, media, body, **kw):
        svc.uploads += 1
        return {"id": f"VID{svc.uploads}", "status": {"privacyStatus": body["status"]["privacyStatus"]}}

    def fetch_stats(svc, ids):
        return {video_id: {"views": 100 * int(video_id[3:]), "likes": int(video_id[3:]), "comments": 0}
                for video_id in ids}

    monkeypatch.setattr(youtube, "get_service", lambda config: service)
    monkeypatch.setattr(youtube, "upload_video", upload_video)
    monkeypatch.setattr(youtube, "wait_until_processed", lambda svc, video_id: "succeeded")
    monkeypatch.setattr(youtube, "set_thumbnail", lambda *a, **kw: None)
    monkeypatch.setattr(youtube, "fetch_stats", fetch_stats)
    return root


def add_beat(root: Path, slug: str, cover: bool = True) -> Path:
    folder = root / "beats" / Path(*slug.split("/"))
    folder.mkdir(parents=True)
    title = folder.name.split("-", 1)[-1].title()
    (folder / f"{title} 142 Bpm Fm @caprybeats.mp3").touch()
    if cover:
        (folder / "cover.jpg").touch()
    return folder


def run(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(args), env={"COLUMNS": "250"})
    assert result.exit_code == code, result.output
    return result.output


def title_of(project: Path, slug: str) -> str:
    return drafting.read_draft(project / "beats" / Path(*slug.split("/")) / "out" / "draft.yaml").title


def test_each_new_draft_takes_the_next_pair_and_wraps_around(project: Path):
    assert "nothing written" in run("draft", "a-one", "--dry-run")
    assert not (project / "beats" / "a-one" / "out").exists()         # a dry run takes no turn
    output = run("draft", "a-one")
    assert "artists: Dro Kenji x Juice WRLD  (pair 1 of 3 in the rotation)" in output
    assert title_of(project, "a-one") == "(FREE) One Type Beat | Dro Kenji x Juice WRLD Vibes"
    video = drafting.read_draft(project / "beats" / "a-one" / "out" / "draft.yaml")
    assert video.tags[:3] == ["dro kenji type beat", "dro kenji beats", "free dro kenji type beat"]
    assert video.tags[6:10] == ["melodic type beat", "free melodic type beat", "pain type beat", "free pain type beat"]
    assert video.tags[-1] in ("shaun sloan type beat", "polo g type beat", "lil durk type beat")   # the pool fills up

    assert "pair 2 of 3" in run("draft", "b-two")
    assert title_of(project, "b-two") == "(FREE) Two Type Beat | Shaun Sloan x Dro Kenji Vibes"
    assert "up to date" in run("draft", "a-one") and "pair 1 of 3" in run("draft", "a-one", "--force")
    assert title_of(project, "a-one").endswith("Dro Kenji x Juice WRLD Vibes")       # a redraft keeps its pair

    run("draft", "c-three")
    run("draft", "d-four")
    assert title_of(project, "c-three").endswith("| Polo G x Lil Durk Vibes")
    assert title_of(project, "d-four").endswith("| Dro Kenji x Juice WRLD Vibes")    # round-robin: back to the top
    assert "the next new draft gets Shaun Sloan x Dro Kenji" in run("queue")


def test_a_beat_with_its_own_type_beat_is_skipped(project: Path):
    run("draft", "a-one")
    (project / "beats" / "b-two" / "meta.yaml").write_text("type_beat: [Lil Tecca]\n", encoding="utf-8")
    output = run("draft", "b-two")
    assert "does not use up a pair" in output and title_of(project, "b-two") == "(FREE) Two Type Beat | Lil Tecca Vibes"
    video = drafting.read_draft(project / "beats" / "b-two" / "out" / "draft.yaml")
    assert "lil tecca type beat" in video.tags and "dro kenji type beat" in video.tags          # the pool as similar
    run("draft", "c-three")
    assert title_of(project, "c-three").endswith("| Shaun Sloan x Dro Kenji Vibes")            # pair 2, not pair 3
    # a beat that had a pair and then gets its own type_beat gives the turn back
    (project / "beats" / "c-three" / "meta.yaml").write_text("type_beat: [Rod Wave]\n", encoding="utf-8")
    run("draft", "c-three")
    run("draft", "d-four")
    assert title_of(project, "d-four").endswith("| Shaun Sloan x Dro Kenji Vibes")


def test_a_folder_dry_run_hands_out_consecutive_pairs(project: Path):
    for name in ("01-first", "02-second", "03-third", "04-fourth"):
        add_beat(project, f"2027-01/{name}")
    run("draft", "a-one")                                              # pair 1 is taken
    dry = run("draft", "--folder", "2027-01", "--dry-run")
    assert [dry.index(f"pair {n} of 3") for n in (2, 3, 1)] == sorted(dry.index(f"pair {n} of 3") for n in (2, 3, 1))
    assert dry.count("in the rotation)") == 4 and dry.count("pair 2 of 3") == 2
    assert not (project / "beats" / "2027-01" / "01-first" / "out").exists()
    run("draft", "--folder", "2027-01")
    assert [title_of(project, f"2027-01/{n}").split("| ")[1] for n in ("01-first", "02-second", "03-third", "04-fourth")] \
        == ["Shaun Sloan x Dro Kenji Vibes", "Polo G x Lil Durk Vibes", "Dro Kenji x Juice WRLD Vibes",
            "Shaun Sloan x Dro Kenji Vibes"]


def test_the_pair_is_logged_shown_in_the_queue_and_in_stats(project: Path, monkeypatch):
    rendered: list = []
    monkeypatch.setattr(cli, "render_beat", lambda folder, meta, artist, **kw: rendered.append(kw))
    monkeypatch.setattr(cli, "render_short", lambda folder, meta, artist, **kw: rendered.append(kw))
    for name in ("a-one", "b-two"):
        out = project / "beats" / name / "out"
        out.mkdir()
        for file in ("video.mp4", "short.mp4", "thumb.jpg", "short_cover.jpg"):
            (out / file).write_bytes(b"0")
    (project / "beats" / "b-two" / "meta.yaml").write_text("type_beat: [Lil Tecca]\n", encoding="utf-8")
    run("run", "a-one", "--yes")
    run("run", "b-two", "--yes")
    rows = log.read_published(project / "published.csv")
    assert [(r["kind"], r["slug"], r["artist_pair"], r["pair_from"]) for r in rows] == [
        ("video", "a-one", "Dro Kenji x Juice WRLD", "rotation"), ("short", "a-one", "Dro Kenji x Juice WRLD", "rotation"),
        ("video", "b-two", "Lil Tecca", "meta"), ("short", "b-two", "Lil Tecca", "meta")]
    record = log.read_publish(project / "beats" / "a-one" / "out" / "publish.json")
    assert record["artist_pair"] == "Dro Kenji x Juice WRLD" and record["pair_from"] == "rotation"

    run("draft", "c-three")
    queue = run("queue")
    assert "artists" in queue and "Lil Tecca" in queue and "Shaun Sloan x Dro Kenji" in queue
    assert queue.count("Dro Kenji x Juice WRLD") >= 1 and "the next new draft gets Polo G x Lil Durk" in queue

    stats = run("stats")
    assert "By artist pair" in stats and stats.index("By artist pair") > stats.index("Shorts")
    with (project / "stats.csv").open(encoding="utf-8", newline="") as fh:
        assert {r["videoId"]: r["artist_pair"] for r in csv.DictReader(fh)} == {
            "VID1": "Dro Kenji x Juice WRLD", "VID2": "Dro Kenji x Juice WRLD", "VID3": "Lil Tecca", "VID4": "Lil Tecca"}

    # the upload still counts after its beat folder is gone: the next pair is not handed out twice
    shutil.rmtree(project / "beats" / "a-one")
    shutil.rmtree(project / "beats" / "c-three")
    run("draft", "d-four")
    assert title_of(project, "d-four").endswith("| Shaun Sloan x Dro Kenji Vibes")


def test_pair_rows():
    lines = [
        {"kind": "video", "artist_pair": "Dro Kenji x Juice WRLD", "views": 300, "likes": 10, "comments": 1, "found": True},
        {"kind": "video", "artist_pair": "Dro Kenji x Juice WRLD", "views": 100, "likes": 2, "comments": 0, "found": True},
        {"kind": "short", "artist_pair": "Dro Kenji x Juice WRLD", "views": 900, "likes": 5, "comments": 0, "found": True},
        {"kind": "video", "artist_pair": "Polo G x Lil Durk", "views": 250, "likes": 4, "comments": 2, "found": True},
        {"kind": "video", "artist_pair": "Polo G x Lil Durk", "views": "", "likes": "", "comments": "", "found": False},
        {"kind": "video", "artist_pair": "", "views": 5000, "likes": 1, "comments": 0, "found": True},
    ]
    rows = log.pair_rows(lines)
    assert [(r["pair"], r["videos"], r["views"], r["avg_views"], r["shorts"], r["short_views"]) for r in rows] == [
        ("Polo G x Lil Durk", 1, 250, 250, 0, 0), ("Dro Kenji x Juice WRLD", 2, 400, 200, 1, 900)]
    assert rows[1]["likes"] == 12 and log.pair_rows([]) == []


def test_an_older_published_csv_gets_the_new_columns(tmp_path: Path):
    path = tmp_path / "published.csv"
    old_fields = [f for f in log.FIELDS if f not in ("artist_pair", "pair_from")]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=old_fields)
        writer.writeheader()
        writer.writerow({"uploadedAt": "2026-11-17T15:34:57+00:00", "kind": "video", "slug": "TuesdayNight",
                         "videoId": "OLD1", "url": "https://youtu.be/OLD1", "title": 'Say "Less", 🔥', "privacy": "private"})
    before = log.read_published(path)
    log.append_published(path, {"uploadedAt": "2026-11-27T10:00:00+00:00", "kind": "video", "slug": "new", "videoId": "NEW1",
                                "title": "N", "artist_pair": "Polo G x Lil Durk", "pair_from": "rotation"})
    rows = log.read_published(path)
    with path.open(encoding="utf-8", newline="") as fh:
        assert next(csv.reader(fh)) == list(log.FIELDS)
    assert {k: v for k, v in rows[0].items() if k in old_fields} == before[0]         # the old row, value for value
    assert rows[0]["artist_pair"] == "" and rows[1]["artist_pair"] == "Polo G x Lil Durk" and None not in rows[1]
    assert not path.with_name("published.csv.tmp").exists()


# ----------------------------------------------------------------------------- the cover pool
def fill_pool(pool: Path, names: tuple[str, ...]) -> None:
    pool.mkdir(parents=True, exist_ok=True)
    for age, name in enumerate(names):                                 # first name = oldest
        cover_image((60, 80)).save(pool / name)
        stamp = 1_700_000_000 + age * 3600
        os.utime(pool / name, (stamp, stamp))


def test_take_pool_cover(tmp_path: Path):
    pool, beat = tmp_path / "covers", tmp_path / "beats" / "a"
    beat.mkdir(parents=True)
    with pytest.raises(MetaError, match="cover pool .* is empty"):     # no folder at all yet
        take_pool_cover(pool, beat)
    fill_pool(pool, ("zz oldest ô.jpg", "aa newer.png"))
    (pool / "notes.txt").write_text("not a picture", encoding="utf-8")
    original = (pool / "zz oldest ô.jpg").read_bytes()
    taken = take_pool_cover(pool, beat)
    assert taken == beat / "zz oldest ô.jpg" and taken.read_bytes() == original       # oldest by date, not by name
    assert (pool / "used" / "zz oldest ô.jpg").read_bytes() == original and not (pool / "zz oldest ô.jpg").exists()
    assert [p.name for p in pool_covers(pool)] == ["aa newer.png"]                    # used/ is not part of the pool

    other = tmp_path / "beats" / "b"
    other.mkdir()
    cover_image((60, 80)).save(pool / "zz oldest ô.jpg")              # the same name again later
    os.utime(pool / "zz oldest ô.jpg", (1_600_000_000, 1_600_000_000))
    take_pool_cover(pool, other)
    assert sorted(p.name for p in (pool / "used").iterdir()) == ["zz oldest ô (2).jpg", "zz oldest ô.jpg"]
    take_pool_cover(pool, tmp_path / "beats" / "a")                    # (a helper never checks for an existing cover)
    (pool / "IMG_1.HEIC").touch()
    with pytest.raises(MetaError, match="HEIC"):
        take_pool_cover(pool, other)


def test_render_takes_a_cover_from_the_pool_only_when_the_folder_has_none(project: Path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(cli, "render_beat", lambda folder, meta, artist, **kw: calls.append(("video", kw["cover"])))
    monkeypatch.setattr(cli, "render_short", lambda folder, meta, artist, **kw: calls.append(("short", kw["cover"])))
    pool = project / "covers"
    fill_pool(pool, ("first.jpg", "second.jpg", "third.jpg"))
    bare, bare2 = add_beat(project, "no-cover", cover=False), add_beat(project, "no-cover-2", cover=False)

    run("render", "a-one")                                             # has its own picture: the pool is not touched
    assert len(pool_covers(pool)) == 3

    dry = run("run", "no-cover", "--dry-run")
    assert "would take first.jpg" in dry and len(pool_covers(pool)) == 3 and not (bare / "first.jpg").exists()
    assert calls[-2:] == [("video", pool / "first.jpg"), ("short", pool / "first.jpg")]

    output = run("render", "no-cover")
    assert "took first.jpg from the cover pool — 2 left" in output
    assert (bare / "first.jpg").is_file() and (pool / "used" / "first.jpg").is_file()
    assert [p.name for p in pool_covers(pool)] == ["second.jpg", "third.jpg"] and calls[-1] == ("video", None)
    run("short", "render", "no-cover")                                 # the folder has its picture now
    run("render", "no-cover", "--force")
    assert len(pool_covers(pool)) == 2

    run("short", "render", "no-cover-2")                               # whichever step comes first takes it
    assert (bare2 / "second.jpg").is_file()
    empty = add_beat(project, "no-cover-3", cover=False)
    run("render", "no-cover-3")
    assert (empty / "third.jpg").is_file()
    last = add_beat(project, "no-cover-4", cover=False)
    error = run("render", "no-cover-4", code=1)
    assert "cover pool" in error and "is empty" in error and not list(last.glob("*.jpg"))
    (project / "beats" / "nothing").mkdir()
    fill_pool(pool, ("fourth.jpg",))
    run("render", "nothing")                                           # no beat in the folder: it takes no cover
    assert len(pool_covers(pool)) == 1


def test_a_folder_dry_run_promises_each_beat_its_own_cover(project: Path, monkeypatch):
    monkeypatch.setattr(cli, "render_beat", lambda folder, meta, artist, **kw: None)
    monkeypatch.setattr(cli, "render_short", lambda folder, meta, artist, **kw: None)
    fill_pool(project / "covers", ("first.jpg", "second.jpg"))
    for name in ("01-x", "02-y", "03-z"):
        add_beat(project, f"2027-02/{name}", cover=False)
    dry = run("render", "--folder", "2027-02", "--dry-run", code=1)
    assert dry.index("would take first.jpg") < dry.index("would take second.jpg") and "is empty" in dry
    assert len(pool_covers(project / "covers")) == 2


def test_load_meta_and_rotation_pick(project: Path):
    config = load_config(project)
    folder = project / "beats" / "a-one"
    pick = rotation.pick_for(config, "a-one", folder)
    assert (pick.artists, pick.source, pick.index, pick.label) == (("Dro Kenji", "Juice WRLD"), "rotation", 0,
                                                                   "Dro Kenji x Juice WRLD")
    meta = load_meta(folder, config, for_draft=True, pair=pick.artists)
    assert meta.type_beat == ["Dro Kenji", "Juice WRLD"] and meta.similar == ["Shaun Sloan", "Polo G", "Lil Durk"]
    with pytest.raises(MetaError, match="rotation"):                   # nobody chose the artists
        load_meta(folder, parse_config({"artist": "A"}, project), for_draft=True)
    assert rotation.logged_pick(folder) == rotation.Pick()             # nothing drafted yet: nothing to log
    plain = parse_config({"artist": "A", "defaults": {"type_beat": ["Polo G"]}}, project)
    assert rotation.pick_for(plain, "a-one", folder) == rotation.Pick(("Polo G",), "defaults")
