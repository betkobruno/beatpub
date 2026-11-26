"""
Acceptance test for the producer tag and the cover pool — the real CLI with real ffmpeg:
render a fixture beat and find the tag again in the rendered sound, at the right seconds.
Not part of the default run:   python -m pytest -m acceptance
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beatpub import audiotag, render
from beatpub.cli import app
from beatpub.short import SAMPLE_RATE, decode_mono
from fixtures import BAR, DROP_BAR, FIXTURE_STEM, TAG_SECONDS, cover_image, tag_onsets, write_tag, write_wav

pytestmark = [pytest.mark.acceptance,
              pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")]
runner = CliRunner()
CONFIG = """\
artist: CapryBeats
rotation:
  pairs:
    - ["Dro Kenji", "Juice WRLD"]
tag:
  file: assets/tag.wav
  at_start: true
  every_seconds: 20
  gain_db: -3
  apply_to: [{apply_to}]
  short_position: {short}
covers:
  folder: covers
"""


def beatpub(*args: str, code: int = 0) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output


def onsets(path: Path) -> list[float]:
    return tag_onsets(decode_mono(path), SAMPLE_RATE)


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory):
    """A project with a 1 s tag, a pool of two covers, and a 60 s fixture beat that has no picture."""
    root = tmp_path_factory.mktemp("Používateľ tag pub")
    (root / "config.yaml").write_text(CONFIG.format(apply_to="video, short, mp3", short="middle"), encoding="utf-8")
    (root / "assets").mkdir()
    write_tag(root / "assets" / "tag.wav")
    (root / "covers").mkdir()
    for age, name in enumerate(("older.png", "newer.png")):
        cover_image().save(root / "covers" / name)
        os.utime(root / "covers" / name, (1_700_000_000 + age * 60, 1_700_000_000 + age * 60))
    beat = root / "beats" / "fixture"
    beat.mkdir(parents=True)
    write_wav(beat / f"{FIXTURE_STEM}.wav")
    patch = pytest.MonkeyPatch()
    patch.setenv("BEATPUB_HOME", str(root))
    yield root
    patch.undo()


def test_1_the_fixture_beat_itself_has_no_tag(project: Path):
    assert onsets(project / "beats" / "fixture" / f"{FIXTURE_STEM}.wav") == []


def test_2_video_and_mp3_carry_the_tag_at_0_and_every_interval(project: Path):
    beat = project / "beats" / "fixture"
    source = beat / f"{FIXTURE_STEM}.wav"
    original = source.read_bytes()

    dry = beatpub("render", "fixture", "--dry-run")
    assert "would take older.png" in dry and "tag: tag.wav at 0:00, 0:20, 0:40" in dry and "normalize=0" in dry
    assert not (beat / "out").exists() and (project / "covers" / "older.png").is_file()

    output = beatpub("render", "fixture", "--preset", "veryfast")
    assert "took older.png from the cover pool" in output and "tag: tag.wav at 0:00, 0:20, 0:40  (-3 dB)" in output
    assert (beat / "older.png").is_file() and (project / "covers" / "used" / "older.png").is_file()
    assert [p.name for p in (project / "covers").iterdir() if p.is_file()] == ["newer.png"]

    out = beat / "out"
    # 60 s beat, 1 s tag, every 20 s: 0, 20 and 40 — a tag at 60 would run past the end
    assert onsets(out / "video.mp4") == pytest.approx([0.0, 20.0, 40.0], abs=0.1)
    assert onsets(out / "beat.mp3") == pytest.approx([0.0, 20.0, 40.0], abs=0.1)
    info = render.probe(out / "video.mp4")
    assert float(info["format"]["duration"]) == pytest.approx(60.0, abs=0.1)
    from mutagen.id3 import ID3
    from mutagen.mp3 import MP3
    assert MP3(out / "beat.mp3").info.bitrate == 320000 and str(ID3(out / "beat.mp3")["TIT2"]) == "Fixture Beat"
    assert source.read_bytes() == original                              # the beat file is never modified
    assert not (out / "tag_track.wav").exists()                         # the tag track is only a work file

    # the level, on the left channel: -3 dB of the tag's 0.5 peak on top of the quiet intro (0.03)
    left = audiotag.decode_stereo(out / "video.mp4", 44100)[:, 0]
    inside, outside = left[int(0.2 * 44100): int(0.8 * 44100)], left[int(2 * 44100): int(3 * 44100)]
    assert abs(inside).max() == pytest.approx(0.5 * 10 ** (-3 / 20) + 0.03, abs=0.03) and abs(outside).max() < 0.04


def test_3_the_short_has_its_own_tag_in_the_middle_and_the_interval(project: Path):
    out = project / "beats" / "fixture" / "out"
    output = beatpub("short", "render", "fixture", "--preset", "veryfast")
    assert "tag: tag.wav at 0:14.7, 0:20" in output and "cover pool" not in output
    pick = json.loads((out / "short_pick.json").read_text(encoding="utf-8"))
    assert pick["start"] == pytest.approx(DROP_BAR * BAR, abs=0.05)     # the tag does not change the section
    middle = (pick["length"] - TAG_SECONDS) / 2                         # 30.42 s clip, 1 s tag: 14.71
    assert onsets(out / "short.mp4") == pytest.approx([middle, 20.0], abs=0.1)    # its own, then the interval
    assert not (out / "tag_track.wav").exists()

    # short_position is the Short's alone: changing it renders the Short again, not the video
    for position, expected in (("start", [0.0, 20.0]), ("none", [20.0])):
        (project / "config.yaml").write_text(CONFIG.format(apply_to="video, short, mp3", short=position),
                                             encoding="utf-8")
        assert "nothing to do" in beatpub("render", "fixture")
        beatpub("short", "render", "fixture", "--preset", "veryfast")
        assert onsets(out / "short.mp4") == pytest.approx(expected, abs=0.1)
    (project / "config.yaml").write_text(CONFIG.format(apply_to="video, short, mp3", short="middle"), encoding="utf-8")
    beatpub("short", "render", "fixture", "--preset", "veryfast")


def test_4_second_run_does_nothing_and_a_tag_change_renders_again(project: Path):
    out = project / "beats" / "fixture" / "out"
    assert "nothing to do" in beatpub("render", "fixture") and "nothing to do" in beatpub("short", "render", "fixture")
    assert len(list((project / "covers").glob("*.png"))) == 1          # and takes no second cover

    # apply_to: only the video keeps the tag; the MP3 and the Short are made without it
    (project / "config.yaml").write_text(CONFIG.format(apply_to="video", short="middle"), encoding="utf-8")
    beatpub("render", "fixture", "--preset", "veryfast")
    beatpub("short", "render", "fixture", "--preset", "veryfast")
    assert onsets(out / "video.mp4") == pytest.approx([0.0, 20.0, 40.0], abs=0.1)
    assert onsets(out / "beat.mp3") == [] and onsets(out / "short.mp4") == []


def test_5_mp3_source_and_missing_tag_file(project: Path):
    beat = project / "beats" / "mp3-source"
    beat.mkdir()
    write_wav(beat / "tmp.wav", seconds=25, channels=1)
    source = beat / "Night Drive 150bpm C#min @caprybeats.mp3"
    render.run(["ffmpeg", "-y", "-i", str(beat / "tmp.wav"), "-b:a", "128k", str(source)], say=lambda _: None)
    (beat / "tmp.wav").unlink()
    (project / "config.yaml").write_text(CONFIG.format(apply_to="video, short, mp3", short="middle"), encoding="utf-8")
    original = source.read_bytes()
    output = beatpub("render", "mp3-source", "--preset", "ultrafast")
    assert "took newer.png" in output and "encoded again because the producer tag is mixed in" in output
    assert onsets(beat / "out" / "beat.mp3") == pytest.approx([0.0, 20.0], abs=0.1)   # mono source, stereo tag
    assert onsets(beat / "out" / "video.mp4") == pytest.approx([0.0, 20.0], abs=0.1)
    assert source.read_bytes() == original

    (project / "assets" / "tag.wav").unlink()
    error = beatpub("render", "mp3-source", "--force", code=1)
    assert "producer tag" in error and "was not found" in error


def test_6_the_limiter_keeps_a_beat_mastered_at_0_db_from_clipping_under_the_tag(tmp_path: Path):
    """A full-scale beat plus the tag: without the limiter the sum clips, with it the peak stays at -0.3 dBFS."""
    import wave

    import numpy as np

    sr = 44100
    t = np.arange(4 * sr) / sr
    beat = np.sin(2 * np.pi * 220 * t).astype(np.float32)               # peaks at 0 dBFS
    pcm = (beat * 32767).astype("<i2")
    with wave.open(str(tmp_path / "beat.wav"), "wb") as wav:
        wav.setnchannels(2), wav.setsampwidth(2), wav.setframerate(sr)
        wav.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())
    tag = write_tag(tmp_path / "tag.wav")
    track = tmp_path / "track.wav"
    audiotag.write_wav(track, audiotag.build_track(audiotag.decode_stereo(tag, sr), sr, 4.0, [1.0], -3.0), sr)

    def peaks(graph: str, name: str) -> tuple[float, float]:
        out = tmp_path / name
        render.run(["ffmpeg", "-y", "-i", str(tmp_path / "beat.wav"), "-i", str(track), "-filter_complex",
                    graph + "[a]", "-map", "[a]", "-c:a", "pcm_f32le", str(out)], say=lambda _: None)
        left = np.abs(audiotag.decode_stereo(out, sr)[:, 0])
        return float(left[int(1.1 * sr): int(1.9 * sr)].max()), float(left[int(2.5 * sr): int(3.5 * sr)].max())

    mix = audiotag.mix_filter("[0:a]", "[1:a]")
    under_tag, _ = peaks(mix.removesuffix("," + audiotag.LIMITER), "unlimited.wav")
    assert under_tag > 1.2                                              # this is what used to clip
    ceiling = 10 ** (audiotag.LIMIT_DB / 20)
    under_tag, elsewhere = peaks(mix, "limited.wav")
    assert under_tag <= ceiling + 0.002 and elsewhere <= ceiling + 0.002
    assert elsewhere > 0.9                                              # held at the ceiling, not turned down further
