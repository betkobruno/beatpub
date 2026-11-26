from pathlib import Path

import pytest

from beatpub.config import ConfigError, find_root, load_config, merge_local, parse_config

ROOT = Path(__file__).resolve().parent.parent


def test_the_owners_config_loads():
    config = load_config(ROOT)
    assert config.artist and config.privacy_default in ("private", "unlisted", "public")
    assert config.client_secret_path == ROOT / "client_secret.json"
    assert config.beats_dir == ROOT / "beats"


def test_defaults():
    config = parse_config({"artist": "CapryBeats"}, ROOT)
    assert config.privacy_default == "private" and config.audit_passed is False
    assert config.category_id == "10" and config.shorts.enabled and config.shorts.publish_offset_hours == 2
    assert config.warnings == ()


def test_unknown_keys_and_unaudited_public_warn():
    config = parse_config({"artist": "A", "privacy_default": "public", "colour": "red",
                           "shorts": {"lenght": 3}, "category_id": 10}, ROOT)
    text = " | ".join(config.warnings)
    assert "colour" in text and "shorts.lenght" in text and "audit" in text
    assert config.category_id == "10"


@pytest.mark.parametrize("data", [
    None, [], {}, {"artist": ""}, {"artist": "A", "privacy_default": "secret"},
    {"artist": "A", "audit_passed": "yes"}, {"artist": "A", "shorts": "on"},
    {"artist": "A", "shorts": {"publish_offset_hours": -1}}, {"artist": "A", "category_id": "music"},
])
def test_invalid_config(data):
    with pytest.raises(ConfigError):
        parse_config(data, ROOT)


def test_find_root(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BEATPUB_HOME", raising=False)
    (tmp_path / "config.yaml").write_text("artist: A\n", encoding="utf-8")
    deep = tmp_path / "beats" / "Používateľ beat"
    deep.mkdir(parents=True)
    assert find_root(deep) == tmp_path.resolve()
    monkeypatch.setenv("BEATPUB_HOME", str(tmp_path))
    assert find_root(ROOT) == tmp_path.resolve()
    monkeypatch.setenv("BEATPUB_HOME", str(deep))
    with pytest.raises(ConfigError):
        find_root()


def test_the_committed_config_holds_no_mail_address():
    text = (ROOT / "config.yaml").read_text(encoding="utf-8")
    report = text[text.index("\nreport:"):]
    assert "email_to:" not in report and "smtp_user:" not in report
    assert "config.local.yaml" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


def test_config_local_overrides_config(tmp_path: Path):
    (tmp_path / "config.yaml").write_text(
        "artist: A\nplaylist_default: Shared\n"
        "report:\n  days: 7\n"
        "tag:\n  file: assets/tag.wav\n  every_seconds: 30\n  apply_to: [video, short, mp3]\n"
        "rotation:\n  pairs:\n    - [X, Y]\n    - [Z, W]\n", encoding="utf-8")
    plain = load_config(tmp_path)
    assert plain.report.email_to == "" and plain.local_keys == ()      # no local file: config.yaml alone

    (tmp_path / "config.local.yaml").write_text(
        "playlist_default: Mine\n"
        "report:\n  email_to: owner@example.com\n  smtp_user: sender@example.com\n"
        "tag:\n  apply_to: [video]\n  gain_db:\n"
        "rotation:\n  pairs:\n    - [Only, One]\n", encoding="utf-8")
    config = load_config(tmp_path)
    assert (config.report.email_to, config.report.smtp_user) == ("owner@example.com", "sender@example.com")
    assert config.report.days == 7 and config.tag.file == "assets/tag.wav"       # blocks are merged, not replaced
    assert config.tag.apply_to == ("video",) and config.tag.gain_db == -3.0       # a list is replaced; empty = unset
    assert config.rotation.pairs == (("Only", "One"),) and config.playlist_default == "Mine"
    assert config.artist == "A" and config.warnings == ()
    assert config.local_keys == ("playlist_default", "report.email_to", "report.smtp_user", "tag.apply_to",
                                 "rotation.pairs")

    (tmp_path / "config.local.yaml").write_text("", encoding="utf-8")   # an empty file changes nothing
    assert load_config(tmp_path).playlist_default == "Shared"
    (tmp_path / "config.local.yaml").write_text("report:\n  colour: red\n", encoding="utf-8")
    assert "report.colour" in " ".join(load_config(tmp_path).warnings)
    (tmp_path / "config.local.yaml").write_text("report:\n  days: 0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="report.days"):               # validated like config.yaml
        load_config(tmp_path)
    for broken in ("- a\n- b\n", "report: [unclosed\n"):
        (tmp_path / "config.local.yaml").write_text(broken, encoding="utf-8")
        with pytest.raises(ConfigError, match="config.local.yaml"):
            load_config(tmp_path)


def test_merge_local_does_not_change_its_inputs():
    base = {"report": {"days": 7}, "tag": {"file": "t.wav"}}
    merged, names = merge_local(base, {"report": {"email_to": "a@b.c"}, "tag": "off"})
    assert merged == {"report": {"days": 7, "email_to": "a@b.c"}, "tag": "off"} and names == ["report.email_to", "tag"]
    assert base == {"report": {"days": 7}, "tag": {"file": "t.wav"}}
