"""The producer tag: where it goes, the numpy track, the ffmpeg mix. No ffmpeg is run here."""
from pathlib import Path

import numpy as np
import pytest

from beatpub import audiotag
from beatpub.audiotag import TagSpec, build_track, mix_filter, tag_positions
from beatpub.config import ConfigError, parse_config
from beatpub.render import mp3_command, video_command
from beatpub.short import short_command
from fixtures import tag_onsets

ROOT = Path(__file__).resolve().parent.parent
TAG = {"file": "assets/tag.wav", "at_start": True, "every_seconds": 30, "gain_db": -3,
       "apply_to": ["video", "short", "mp3"]}


def test_tag_config():
    config = parse_config({"artist": "A", "tag": TAG}, ROOT)
    assert config.tag_path == ROOT / "assets" / "tag.wav" and config.warnings == ()
    assert audiotag.spec_for(config, "video") == TagSpec(ROOT / "assets" / "tag.wav", True, 30.0, -3.0)
    only_video = parse_config({"artist": "A", "tag": {**TAG, "apply_to": ["video"]}}, ROOT)
    assert audiotag.spec_for(only_video, "video") and audiotag.spec_for(only_video, "mp3") is None
    assert audiotag.spec_for(only_video, "short") is None
    none = parse_config({"artist": "A"}, ROOT)                        # no tag block = no tag anywhere
    assert none.tag_path is None and audiotag.spec_for(none, "video") is None
    assert parse_config({"artist": "A", "tag": {"file": ""}}, ROOT).tag_path is None
    assert "tag.loud" in " ".join(parse_config({"artist": "A", "tag": {"loud": 1}}, ROOT).warnings)


@pytest.mark.parametrize("block", [
    "on", {"every_seconds": 0}, {"every_seconds": "often"}, {"gain_db": 40}, {"at_start": "yes"},
    {"apply_to": ["video", "instagram"]}, {"file": 3},
])
def test_invalid_tag_config(block):
    with pytest.raises(ConfigError, match="tag"):
        parse_config({"artist": "A", "tag": block}, ROOT)


def test_tag_positions():
    assert tag_positions(180, 4.9, 30) == [0, 30, 60, 90, 120, 150]   # 180 itself is the end of the beat
    assert tag_positions(180, 4.9, 30, at_start=False) == [30, 60, 90, 120, 150]
    assert tag_positions(154, 4.9, 30) == [0, 30, 60, 90, 120]        # a tag at 150 would run past 154
    assert tag_positions(155, 5.0, 30)[-1] == 150                     # ending exactly with the beat is fine
    assert tag_positions(30.42, 4.9, 30) == [0]                       # a 30 s Short: only its start
    assert tag_positions(65, 4.9, 30) == [0, 30, 60]
    assert tag_positions(3, 4.9, 30) == [] and tag_positions(3, 4.9, 30, at_start=False) == []
    assert tag_positions(60, 1, 20) == [0, 20, 40]


def test_build_track_puts_the_tag_at_each_position_at_gain():
    sr = 1000
    tag = np.ones((100, 2), dtype=np.float32) * 0.5
    track = build_track(tag, sr, 10.0, [0.0, 3.0, 9.95], -6.0)
    assert track.shape == (10_000, 2) and track.dtype == np.float32
    level = 0.5 * 10 ** (-6 / 20)
    assert np.allclose(track[0:100], level) and np.allclose(track[3000:3100], level)
    assert np.all(track[100:3000] == 0) and np.all(track[3100:9950] == 0)
    assert np.allclose(track[9950:], level)                           # cut at the end, never longer than the beat
    assert build_track(np.ones(50, dtype=np.float32), sr, 1.0, [0.5], 0.0).shape == (1000, 1)      # a mono tag


def test_the_onsets_of_a_built_track_are_found_again():
    sr = 22050
    t = np.arange(int(0.5 * sr)) / sr
    tag = (0.5 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32)
    track = build_track(tag, sr, 30.0, tag_positions(30.0, 0.5, 10), -3.0)[:, 0]
    assert tag_onsets(track, sr) == [0.0, 10.0, 20.0]


def test_ffmpeg_commands_mix_with_amix_and_leave_the_untagged_ones_alone():
    frame, audio, track = Path("out/frame.png"), Path("My Beat 142 Bpm.wav"), Path("out/tag_track.wav")
    mix = mix_filter("[1:a]", "[2:a]")
    assert "amix=inputs=2:duration=first:normalize=0" in mix and mix.startswith("[1:a]aformat=")

    plain = video_command(frame, audio, Path("out/video.mp4"), 60.0)
    assert "amix" not in " ".join(plain) and plain[plain.index("-map") + 3] == "1:a"
    tagged = video_command(frame, audio, Path("out/video.mp4"), 60.0, tag_track=track)
    assert tagged.count("-i") == 3 and tagged[tagged.index("-filter_complex") + 1] == mix + "[a]"
    assert [tagged[i + 1] for i, part in enumerate(tagged) if part == "-map"] == ["0:v", "[a]"]
    zoom = video_command(frame, audio, Path("out/video.mp4"), 60.0, zoom=True, tag_track=track)
    graph = zoom[zoom.index("-filter_complex") + 1]
    assert graph.startswith("[0:v]zoompan") and graph.endswith(mix + "[a]")
    assert [zoom[i + 1] for i, part in enumerate(zoom) if part == "-map"] == ["[v]", "[a]"]

    assert "amix" not in " ".join(mp3_command(audio, Path("out/beat.mp3")))
    mp3 = mp3_command(audio, Path("out/beat.mp3"), tag_track=track)
    assert mp3[mp3.index("-filter_complex") + 1] == mix_filter("[0:a]", "[1:a]") + "[a]" and "320k" in mp3
    assert str(audio) in mp3 and mp3[-1] == str(Path("out/beat.mp3"))

    assert "amix" not in " ".join(short_command(frame, audio, Path("out/short.mp4"), 13.5, 30.4))
    short = short_command(frame, audio, Path("out/short.mp4"), 13.5, 30.4, tag_track=track)
    graph = short[short.index("-filter_complex") + 1]
    assert short.count("-i") == 3 and "normalize=0[a];[0:v]format=yuv420p[v]" in graph
    assert graph.index("afade=t=out") < graph.index("amix")           # the beat is faded, then the tag goes on top
    wave = short_command(frame, audio, Path("out/short.mp4"), 13.5, 30.4, wave=True, tag_track=track)
    assert "normalize=0,asplit=2[a][aw]" in wave[wave.index("-filter_complex") + 1]


def test_a_missing_tag_file_is_a_clear_error(tmp_path: Path):
    from beatpub.render import RenderError
    with pytest.raises(RenderError, match="producer tag"):
        audiotag.make_track(TagSpec(tmp_path / "tag.wav"), tmp_path / "beat.wav", 60.0, tmp_path / "t.wav")
