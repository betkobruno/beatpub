"""
The producer tag: a short audio file laid over the beat at 0 s and every N seconds.
The tag track is built with numpy and mixed in by ffmpeg, with a limiter behind the mix;
the beat file itself is never changed.
(Not to be confused with YouTube's search tags, which live in drafting.py.)
"""
from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import Config
from .render import RenderError, Say, probe

AFORMAT = "aformat=sample_fmts=fltp:channel_layouts=stereo"
LIMIT_DB = -0.3                    # the ceiling of the limiter behind the tag mix, dBFS
# level=disabled: alimiter would otherwise turn its output back up to 0 dBFS
LIMITER = f"alimiter=limit={10 ** (LIMIT_DB / 20):.6f}:level=disabled"


@dataclass(frozen=True)
class TagSpec:
    """The producer tag as one output uses it."""
    path: Path
    at_start: bool = True
    every_seconds: float = 30.0
    gain_db: float = -3.0
    short_position: str = "middle"

    @property
    def params(self) -> list:
        """What the video and the MP3 depend on besides the file itself (for skipping finished work)."""
        return [self.at_start, self.every_seconds, self.gain_db, f"limit {LIMIT_DB:g} dB"]

    @property
    def short_params(self) -> list:
        """The same for the Short, which has its own position instead of `at_start`."""
        return [self.short_position, self.every_seconds, self.gain_db, f"limit {LIMIT_DB:g} dB"]


def spec_for(config: Config, output: str) -> TagSpec | None:
    """The tag for one output (video | short | mp3), or None when that output gets none."""
    path = config.tag_path
    if path is None or output not in config.tag.apply_to:
        return None
    return TagSpec(path, config.tag.at_start, config.tag.every_seconds, config.tag.gain_db,
                   config.tag.short_position)


def tag_positions(duration: float, tag_length: float, every: float, at_start: bool = True) -> list[float]:
    """
    Where the tag starts, in seconds: 0 when `at_start`, then every `every` seconds —
    only where the whole tag still fits before the end.
    """
    if every <= 0 or tag_length <= 0:
        return []
    positions = [0.0] if at_start else []
    k = 1
    while k * every + tag_length <= duration + 1e-6:
        positions.append(k * every)
        k += 1
    return [p for p in positions if p + tag_length <= duration + 1e-6]


def short_positions(length: float, tag_length: float, every: float, position: str = "middle") -> list[float]:
    """
    Where the tag starts in a Short of `length` seconds: the Short's own tag — at its start,
    centred on its middle, or none — plus one every `every` seconds counted from the start
    of the clip. An interval tag that would overlap the Short's own is left out.
    """
    interval = tag_positions(length, tag_length, every, at_start=False)
    if position == "none" or tag_length <= 0 or tag_length > length + 1e-6:
        return interval
    own = 0.0 if position == "start" else round(max(0.0, (length - tag_length) / 2), 3)
    return sorted([own] + [p for p in interval if abs(p - own) >= tag_length])


def build_track(tag: np.ndarray, sr: int, duration: float, positions: list[float], gain_db: float) -> np.ndarray:
    """A silent track as long as the beat with the tag (samples × channels) at each position, at gain_db."""
    tag = np.atleast_2d(np.asarray(tag, dtype=np.float32).T).T          # mono → one column
    track = np.zeros((int(round(duration * sr)), tag.shape[1]), dtype=np.float32)
    scaled = tag * np.float32(10 ** (gain_db / 20))
    for position in positions:
        start = int(round(position * sr))
        end = min(start + len(scaled), len(track))
        if end > start:
            track[start:end] += scaled[: end - start]
    return track


def audio_rate(path: Path) -> int:
    """The sample rate of a file's audio stream."""
    for stream in probe(path).get("streams", []):
        if stream.get("codec_type") == "audio" and stream.get("sample_rate"):
            return int(stream["sample_rate"])
    raise RenderError(f"{path.name} has no audio in it")


def decode_stereo(path: Path, sr: int) -> np.ndarray:
    """
    Any audio file as float32 stereo at `sr` (samples × 2), decoded by ffmpeg. A mono file
    is decoded as mono and doubled here, so each side carries it at full level (ffmpeg's own
    mono → stereo conversion would turn it down by 3 dB).
    """
    streams = [s for s in probe(path).get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise RenderError(f"the producer tag {path.name} has no audio in it")
    channels = 1 if int(streams[0].get("channels") or 2) == 1 else 2
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg could not read the producer tag {path.name}: "
                          f"{proc.stderr.decode(errors='replace')[-2000:]}")
    samples = np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, channels)
    return np.repeat(samples, 2, axis=1) if channels == 1 else samples


def write_wav(path: Path, samples: np.ndarray, sr: int) -> None:
    """16-bit PCM WAV."""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(pcm.shape[1])
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(pcm.tobytes())


def clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}".removesuffix(".0")


def check(spec: TagSpec) -> None:
    if not spec.path.is_file():
        raise RenderError(f"the producer tag {spec.path} was not found — put the file there, or empty "
                          "`file:` under `tag:` in config.yaml to render without a tag")


def make_track(spec: TagSpec, audio: Path, duration: float, track: Path, *, short: bool = False,
               say: Say = print, dry_run: bool = False) -> bool:
    """
    Write the tag track for `duration` seconds of `audio` (at that file's sample rate) to
    `track`. `short`: the positions of a Short (`short_position`) instead of the beat's
    (`at_start`). Returns False when no tag goes in, so the output is made without one.
    A dry run writes nothing.
    """
    check(spec)
    tag_length = float(probe(spec.path)["format"]["duration"])
    if short:
        positions = short_positions(duration, tag_length, spec.every_seconds, spec.short_position)
    else:
        positions = tag_positions(duration, tag_length, spec.every_seconds, spec.at_start)
    if not positions:
        if tag_length > duration + 1e-6:
            say(f"tag: {spec.path.name} ({tag_length:.1f} s) does not fit into {duration:.1f} s — no tag")
        else:
            say(f"tag: none — nothing is due within {duration:.1f} s "
                f"({'short_position: none' if short else 'at_start: false'}, every {spec.every_seconds:g} s)")
        return False
    say(f"tag: {spec.path.name} at {', '.join(clock(p) for p in positions)}  ({spec.gain_db:+g} dB)")
    if not dry_run:
        sr = audio_rate(audio)
        track.parent.mkdir(parents=True, exist_ok=True)
        write_wav(track, build_track(decode_stereo(spec.path, sr), sr, duration, positions, spec.gain_db), sr)
    return True


def mix_filter(beat: str, tag: str) -> str:
    """
    The filter chain that lays the tag track over the beat, without an output label.
    `beat` is an input pad ("[1:a]") or a chain that ends in the beat's audio; `tag` the
    track's input pad. normalize=0: amix adds the two and leaves the beat's level alone;
    the limiter behind it holds the sum under LIMIT_DB, so a beat mastered near 0 dBFS
    does not clip where the tag plays.
    """
    joint = "" if beat.endswith("]") else ","
    return (f"{beat}{joint}{AFORMAT}[beat];{tag}{AFORMAT}[tag];"
            f"[beat][tag]amix=inputs=2:duration=first:normalize=0,{LIMITER}")
