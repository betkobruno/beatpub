"""The `beatpub` command line."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from dataclasses import replace

from rich.panel import Panel
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn, TransferSpeedColumn
from rich.table import Table
from rich.text import Text

from . import __version__, audiotag, beatstars, drafting, log, rotation, schedule, youtube
from . import report as reporting
from .youtube import YouTubeError
from .config import Config, ConfigError, find_root, load_config
from .drafting import DRAFT_NAME, SHORT_DRAFT_NAME, Draft, DraftError
from .meta import (META_NAME, Meta, MetaError, beat_dir, collabs_from_handles, credit_line, find_audio,
                   find_cover, find_inputs, load_meta, meta_yaml_text, next_pool_cover, normalize_slug, parse_beat_name,
                   pool_covers, take_pool_cover)
from .render import FFMPEG_HINT, RenderError, render_beat
from .short import render_short

app = typer.Typer(add_completion=False,
                  help="Beat + cover photo → YouTube video and Short, in the channel's house style.")
short_app = typer.Typer(add_completion=False, help="The vertical Short of a beat.")
app.add_typer(short_app, name="short")
console = Console(highlight=False)


def say(message: str) -> None:
    """Plain progress line (file names and ffmpeg commands contain [brackets]; no markup)."""
    console.print(message, markup=False, soft_wrap=True)


def fail(message: str, code: int = 1) -> typer.Exit:
    console.print("[red]error:[/red]", end=" ")
    console.print(message, markup=False, soft_wrap=True)
    return typer.Exit(code)


def get_config() -> Config:
    try:
        config = load_config()
    except ConfigError as exc:
        raise fail(str(exc)) from None
    for warning in config.warnings:
        console.print(f"[yellow]warning:[/yellow] {warning}")
    return config


# ----------------------------------------------------------------------------- doctor
def tool_version(name: str) -> tuple[bool, str]:
    """(found, 'version — path') for ffmpeg/ffprobe, or (False, install hint)."""
    path = shutil.which(name)
    if not path:
        return False, f"not found on PATH — {FFMPEG_HINT}"
    try:
        out = subprocess.run([path, "-version"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=15)
        words = out.stdout.split()
        version = words[2] if out.returncode == 0 and len(words) > 2 else "unknown version"
    except (OSError, subprocess.SubprocessError):
        return False, f"found at {path} but it does not run — reinstall ffmpeg"
    return True, f"{version} — {path}"


def secret_status(path: Path, expect_key: tuple[str, ...]) -> tuple[bool, str]:
    """Is the JSON secret there and shaped right? Never returns any of its content."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, "missing"
    except (OSError, ValueError):
        return False, "present but not readable JSON — download it again"
    if not isinstance(data, dict) or not any(k in data for k in expect_key):
        return False, "present but not the expected kind of file"
    return True, "present"


@app.command()
def doctor() -> None:
    """Check ffmpeg, ffprobe, config.yaml, client_secret.json and the YouTube token."""
    rows: list[tuple[str, str, str]] = []          # (status, what, detail); status: ok | warn | FAIL

    py_ok = sys.version_info >= (3, 11)
    rows.append(("ok" if py_ok else "FAIL", "python",
                 f"{sys.version.split()[0]}" + ("" if py_ok else " — BeatPub needs 3.11 or newer")))
    for tool in ("ffmpeg", "ffprobe"):
        found, detail = tool_version(tool)
        rows.append(("ok" if found else "FAIL", tool, detail))

    config: Config | None = None
    try:
        root = find_root()
        rows.append(("ok", "project folder", str(root)))
        config = load_config(root)
        rows.append(("ok", "config.yaml", f"artist {config.artist} · default privacy {config.privacy_default} · "
                     f"audit {'passed' if config.audit_passed else 'not passed (uploads stay private)'}"))
        rows += [("warn", "config.yaml", w.removeprefix("config.yaml: ")) for w in config.warnings]
        if config.local_keys:
            rows.append(("ok", "config.local.yaml", f"sets {', '.join(config.local_keys)}"))
    except ConfigError as exc:
        rows.append(("FAIL", "config.yaml", str(exc)))

    if config:
        beats = config.beats_dir
        count = len(schedule.beat_folders(beats))
        rows.append(("ok" if beats.is_dir() else "warn", "beats folder",
                     f"{count} beat folder(s) in {beats}" if beats.is_dir() else f"{beats} does not exist yet"))

        if config.tag_path:
            t = config.tag
            found = config.tag_path.is_file()
            rows.append(("ok" if found else "FAIL", "producer tag",
                         f"{t.file} · {'at 0:00 and ' if t.at_start else ''}every {t.every_seconds:g} s at "
                         f"{t.gain_db:+g} dB · on {', '.join(t.apply_to) or 'nothing'} · the Short's own tag: "
                         f"{t.short_position}" if found else
                         f"{config.tag_path} not found — put the tag there or empty `file:` under `tag:` in config.yaml"))
        if config.covers_dir:
            waiting = len(pool_covers(config.covers_dir))
            rows.append(("ok", "cover pool", f"{waiting} photo(s) waiting in {config.covers_dir}" + (
                "" if waiting else " — until you add some, every beat folder needs its own picture")))

        ok, detail = secret_status(config.client_secret_path, ("installed", "web"))
        if not ok and detail == "missing":
            stray = sorted(p.name for p in config.root.glob("client_secret*.json*") if p.name != "client_secret.json")
            detail = (f"missing, but found '{stray[0]}' — rename it to exactly client_secret.json "
                      "(Windows hides the real extension)") if stray else \
                "missing — needed for YouTube only; see docs/YOUTUBE_API_SETUP.md"
        rows.append(("ok" if ok else "warn", "client_secret.json", detail))

        if config.report.email_to:
            stored = reporting.password_path(config).is_file()
            usable = stored and reporting.stored_password_ok(config)
            rows.append(("ok" if usable else "warn", "report mail",
                         f"to {config.report.email_to} · app password stored" if usable else
                         "the stored app password is not 16 plain letters — run `beatpub report --set-password` again"
                         if stored else
                         "no app password stored — run `beatpub report --set-password` before `beatpub report --send`"))

        ok, detail = secret_status(config.token_path, ("refresh_token", "token"))
        rows.append(("ok" if ok else "warn", "token.json",
                     detail if ok else f"{detail} — run `beatpub auth` before the first upload"))

    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    colors = {"ok": "green", "warn": "yellow", "FAIL": "red"}
    for status, what, detail in rows:
        table.add_row(f"[{colors[status]}]{status}[/]", what, detail)
    console.print(f"beatpub {__version__}")
    console.print(table)

    failed = [what for status, what, _ in rows if status == "FAIL"]
    if failed:
        console.print(f"\n[red]not ready:[/red] fix {', '.join(dict.fromkeys(failed))}")
        raise typer.Exit(1)
    warned = any(status == "warn" for status, _, _ in rows)
    console.print("\nready to render" + (" — the warnings only matter for YouTube uploads" if warned else " and upload"))


# ----------------------------------------------------------------------------- new
@app.command()
def new(
    slug: str = typer.Argument(..., help="Folder name under beats/, e.g. tuesday-night"),
    title: str = typer.Option("", "--title", help="Beat title; default: read from the audio file name"),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing meta.yaml"),
) -> None:
    """Create beats/<slug>/meta.yaml, prefilled from the audio file name in that folder."""
    config = get_config()
    slug = normalize_slug(slug)
    try:
        folder = beat_dir(config.beats_dir, slug)
        created = not folder.exists()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / META_NAME
        if path.exists() and not force:
            console.print(f"{path} already exists — nothing changed (use --force to overwrite it)")
            return
        audio = find_audio(folder)
        cover = find_cover(folder)
    except MetaError as exc:
        raise fail(str(exc)) from None

    parsed = parse_beat_name(audio.stem) if audio else {"title": "", "bpm": 0, "key": "", "handles": []}
    collabs = collabs_from_handles(parsed["handles"], config.artist)
    beat_title = title.strip() or parsed["title"]
    path.write_text(meta_yaml_text(beat_title, parsed["bpm"], parsed["key"], collabs, config.defaults,
                                   source=audio.name if audio else "", rotation=bool(config.rotation.pairs)),
                    encoding="utf-8", newline="\n")

    if created:
        console.print(f"created folder {folder}")
    console.print(f"wrote {path}")
    if audio:
        console.print(f"  audio   {audio.name}", markup=False)
        console.print(f"  title   {beat_title}", markup=False)
        console.print(f"  bpm     {parsed['bpm'] or '? (not in the file name — set it in meta.yaml)'}", markup=False)
        console.print(f"  key     {parsed['key'] or '? (not in the file name — set it in meta.yaml)'}", markup=False)
        console.print(f"  credit  {credit_line(config.artist, collabs)}", markup=False)
    else:
        console.print("  no audio file in the folder yet — drop the beat in (keep its usual name); "
                      "title, BPM, key and @handles are read from the name")
    console.print(f"  cover   {cover.name}" if cover else "  cover   none yet — add a JPG or PNG"
                  + (f" (or the render takes the oldest one from {config.covers.folder})" if config.covers_dir else ""),
                  markup=False)
    d = config.defaults
    if config.rotation.pairs:
        say(f"  artists: the next pair of the rotation in config.yaml, taken when the draft is written"
            f"{' · free' if d.free else ''}{' · ' + ', '.join(d.mood) if d.mood else ''}")
        say(f"next: beatpub render {slug}   (edit meta.yaml only if this beat is different)")
    elif d.type_beat:
        say(f"  from config.yaml defaults: {' x '.join(d.type_beat)} type beat"
            f"{' · free' if d.free else ''}{' · ' + ', '.join(d.mood) if d.mood else ''}")
        say(f"next: beatpub render {slug}   (edit meta.yaml only if this beat is different)")
    else:
        say("next: list artist pairs under rotation: in config.yaml (or set type_beat in this meta.yaml)")


# ----------------------------------------------------------------------------- render
def beat_pick(config: Config, slug: str, folder: Path) -> rotation.Pick:
    """The beat's title artists: its own type_beat, the pair it holds, or the next one of the rotation."""
    if not folder.is_dir():
        raise MetaError(f"beat folder not found: {folder}")
    return rotation.pick_for(config, slug, folder, also=_batch["rotated"])


def load_beat(slug: str, for_draft: bool = False) -> tuple[Config, Path, Meta]:
    """Config + beat folder + resolved meta, with warnings and a one-line summary printed."""
    config = get_config()
    try:
        folder = beat_dir(config.beats_dir, slug)
        meta = load_meta(folder, config, for_draft=for_draft, pair=beat_pick(config, slug, folder).artists)
    except MetaError as exc:
        raise fail(str(exc)) from None
    if _announce[0]:
        for warning in meta.warnings:
            console.print("[yellow]warning:[/yellow]", end=" ")
            say(warning)
        say(f'beat: "{meta.title}"  {meta.bpm or "?"} BPM  {meta.key or "key ?"}  '
            f'{credit_line(config.artist, meta.collabs)}')
    return config, folder, meta


_announce = [True]      # `run` switches the beat line off after its first step instead of repeating it six times


PRESET_HELP = "x264 preset: veryfast … slow (veryfast is fine for a still picture)"
SLUG_HELP = "Beat folder under beats/, e.g. tuesday-night or 2027-01/03-tuesday-night"
FOLDER_HELP = "Instead of one beat: every beat in this folder under beats/ (e.g. 2027-01), in name order"


class Declined(typer.Exit):
    """The owner answered no at the approve question. Ends one beat, not a whole --folder batch."""


# The --folder batch being worked through: its beats, the day each one's video draft holds so far
# (handed out in this run, or in a draft that is being kept), and whether the kept ones were looked up.
# In a dry run nothing is written, so it also notes who took a pair of the artist rotation and which
# picture of the cover pool each beat would get.
_batch: dict = {"slugs": (), "days": {}, "looked": False, "rotated": set(), "covers": {}}


def interactive() -> bool:
    return sys.stdin.isatty()


def batch_days(config: Config, slug: str, ai: bool, force: bool) -> tuple:
    """
    In a --folder batch: the days the other beats of the batch hold, so that no two share
    one although none is approved yet. A beat holds the day of the draft written for it in
    this run, or of an existing draft that will be kept (not --force, not out of date).
    """
    if not _batch["slugs"]:
        return ()
    if not _batch["looked"]:
        _batch["looked"] = True
        templates = config.root / "templates"
        for other in _batch["slugs"] if not force else ():
            try:
                folder = beat_dir(config.beats_dir, other)
                meta = load_meta(folder, config, for_draft=True, pair=beat_pick(config, other, folder).artists)
                names = tuple(path.name for path, _ in draft_files(folder, meta, config))
                fingerprint = drafting.inputs_fingerprint(meta, config, templates, ai)
                if drafting.draft_status(folder / "out", fingerprint, names) in ("current", "edited"):
                    when = schedule.parse_when(drafting.read_draft(folder / "out" / DRAFT_NAME).publish_at)
                    if when:
                        _batch["days"][other] = when.date()
            except (MetaError, DraftError, OSError):
                continue                                   # that beat reports its own problem when its turn comes
    return tuple(day for other, day in _batch["days"].items() if other != slug)


def fully_uploaded(config: Config, folder: Path, no_short: bool = False) -> bool:
    """Is nothing left to send for this beat: the video is on YouTube, and the Short too if it gets one?"""
    out = folder / "out"
    if not log.read_publish(out / log.PUBLISH_JSON):
        return False
    if no_short or log.read_publish(out / log.SHORT_PUBLISH_JSON) or not config.shorts.enabled:
        return True
    try:
        return not load_meta(folder, config).short
    except MetaError:
        return False


def say_uploaded(folder: Path) -> None:
    for label, name in (("video", log.PUBLISH_JSON), ("Short", log.SHORT_PUBLISH_JSON)):
        record = log.read_publish(folder / "out" / name)
        if record:
            say(f"{label} already uploaded: {record.get('url')}")


def each_beat(slug: str, folder: str, action, *, no_short: bool = False) -> None:
    """
    Run `action(slug)` for one beat, or with --folder for every beat of a month folder in
    name order. Beats that are completely uploaded are skipped; a "no" at the approve
    question moves on to the next beat; an error stops the batch (running it again continues).
    """
    if bool(slug.strip()) == bool(folder.strip()):
        raise fail("name one beat folder, or use --folder <folder> for all beats in it (one of the two)")
    if slug.strip():
        action(normalize_slug(slug))
        return
    config = get_config()
    try:
        beats = schedule.folder_beats(config.beats_dir, folder)
    except ValueError as exc:
        raise fail(str(exc)) from None
    total, done, skipped, declined = len(beats), 0, 0, []
    _batch.update(slugs=tuple(s for s, _ in beats), days={}, looked=False, rotated=set(), covers={})
    try:
        for number, (beat_slug, path) in enumerate(beats, 1):
            console.rule(Text(f"{beat_slug}  ({number}/{total})", style="bold"), align="left", style="cyan")
            if fully_uploaded(config, path, no_short):
                say_uploaded(path)
                say("nothing left to do for this beat — skipped")
                skipped += 1
                continue
            try:
                action(beat_slug)
                done += 1
            except Declined:
                declined.append(beat_slug)
            except typer.Exit as exc:
                if exc.exit_code:
                    say(f"stopped at {beat_slug} ({number} of {total}). Fix what the error says and run the same "
                        "command again — it continues here; finished beats are skipped.")
                raise
    finally:
        _batch.update(slugs=(), days={}, looked=False, rotated=set(), covers={})
    console.rule(style="cyan")
    say(f"{folder}: {done} done, {skipped} already uploaded" + (f", {len(declined)} not approved" if declined else "")
        + f" — {total} beats")
    if declined:
        say("not approved: " + ", ".join(declined))
        raise typer.Exit(1)


@app.command()
def render(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP),
    force: bool = typer.Option(False, "--force", help="Render again even if the outputs are up to date"),
    preset: str = typer.Option("medium", "--preset", help=PRESET_HELP),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the ffmpeg commands; write nothing"),
) -> None:
    """Audio + cover → out/video.mp4 (1920×1080), beat.mp3 (tagged), thumb.jpg, frame.png, artwork.jpg."""
    each_beat(slug, folder, lambda s: render_one(s, force=force, preset=preset, dry_run=dry_run))


def pool_cover(config: Config, slug: str, folder: Path, dry_run: bool) -> Path | None:
    """
    A beat folder with a beat but no picture takes the oldest one from the cover pool: it is
    copied into the beat folder and the original moves to <pool>/used. A dry run moves
    nothing and returns the pool picture the render would use (otherwise None).
    """
    pool = config.covers_dir
    if pool is None or not folder.is_dir() or find_audio(folder) is None or find_cover(folder) is not None:
        return None                            # no pool, or nothing to do; the render reports a missing beat itself
    if dry_run:
        promised = tuple(path for other, path in _batch["covers"].items() if other != slug)
        source = _batch["covers"][slug] = next_pool_cover(pool, folder, skip=promised)
        say(f"cover: would take {source.name} from the cover pool ({pool.name})")
        return source
    taken = take_pool_cover(pool, folder)
    say(f"cover: took {taken.name} from the cover pool — {len(pool_covers(pool))} left in {pool.name}, "
        f"the original is in {pool.name}/used")
    return None


def render_one(slug: str, *, force: bool = False, preset: str = "medium", dry_run: bool = False) -> None:
    config, folder, meta = load_beat(slug)
    try:
        render_beat(folder, meta, config.artist, force=force, dry_run=dry_run, preset=preset, say=say,
                    tag_video=audiotag.spec_for(config, "video"), tag_mp3=audiotag.spec_for(config, "mp3"),
                    cover=pool_cover(config, slug, folder, dry_run))
    except (MetaError, RenderError) as exc:
        raise fail(str(exc), getattr(exc, "code", 1)) from None


@short_app.command("render")
def short_render(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP),
    force: bool = typer.Option(False, "--force", help="Render again even if the outputs are up to date"),
    preset: str = typer.Option("medium", "--preset", help=PRESET_HELP),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the ffmpeg command; write nothing"),
) -> None:
    """The beat's best 30 s → out/short.mp4 (1080×1920), short_cover.jpg, short_pick.json."""
    each_beat(slug, folder, lambda s: short_render_one(s, force=force, preset=preset, dry_run=dry_run))


def short_render_one(slug: str, *, force: bool = False, preset: str = "medium", dry_run: bool = False) -> None:
    config, folder, meta = load_beat(slug)
    if not meta.short:
        say("short: false in meta.yaml — no Short for this beat")
        return
    if not config.shorts.enabled:
        say("shorts.enabled is false in config.yaml — no Shorts are made")
        return
    try:
        render_short(folder, meta, config.artist, force=force, dry_run=dry_run, preset=preset, say=say,
                     tag=audiotag.spec_for(config, "short"), cover=pool_cover(config, slug, folder, dry_run))
    except (MetaError, RenderError) as exc:
        raise fail(str(exc), getattr(exc, "code", 1)) from None


# ----------------------------------------------------------------------------- draft + approve
def slot_notes(meta: Meta, config: Config) -> list[str]:
    """What to say next to the slot of the video draft and of the Short draft ('' = just the date)."""
    if not config.schedule.enabled or meta.publish:
        return ["", ""]
    hours = config.shorts.publish_offset_hours
    short = "" if meta.short_publish else f"{hours:g} h after the video" if hours else "with the video"
    return ["next free slot in the schedule chain", short]


def show_draft(draft: Draft, heading: str, slot_note: str = "") -> None:
    """One draft as the owner will see it on YouTube, plus the numbers that have limits."""
    body = Text()
    body.append(draft.title + "\n", style="bold")
    body.append(f"{drafting.text_length(draft.title)}/{drafting.TITLE_MAX} characters\n\n", style="dim")
    body.append(draft.description + "\n\n")
    body.append(f"tags ({len(draft.tags)}, {drafting.tags_length(draft.tags)}/{drafting.TAGS_MAX} characters)\n", style="dim")
    body.append(", ".join(draft.tags) + "\n\n")
    when = f"private, goes public {draft.publish_at}" if draft.publish_at else draft.privacy
    body.append(f"privacy   {when}\n")
    slot = schedule.parse_when(draft.publish_at)
    if slot:
        body.append(f"slot      {schedule.slot_text(slot)}" + (f"  ({slot_note})" if slot_note else "") + "\n")
    body.append(f"playlist  {draft.playlist or '(none)'}\n")
    body.append(f"approved  {'yes' if draft.approved else 'no'}")
    console.print(Panel(body, title=heading, title_align="left", border_style="green" if draft.approved else "yellow"))
    for note in draft.notes:
        console.print("[yellow]note:[/yellow]", end=" ")
        say(note)


def draft_files(folder: Path, meta: Meta, config: Config) -> list[tuple[Path, str]]:
    """(path, heading) of the drafts this beat has: the video, and the Short unless it is switched off."""
    files = [(folder / "out" / DRAFT_NAME, "YouTube video draft")]
    if meta.short and config.shorts.enabled:
        files.append((folder / "out" / SHORT_DRAFT_NAME, "YouTube Short draft"))
    return files


@app.command()
def draft(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP),
    ai: bool = typer.Option(False, "--ai", help="Let Claude refine the template draft (needs ai_model + ANTHROPIC_API_KEY)"),
    force: bool = typer.Option(False, "--force", help="Write the drafts again, discarding edits and approval"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the drafts; write nothing, call nothing"),
) -> None:
    """Title, description and tags in the channel's style → out/draft.yaml + out/short_draft.yaml."""
    each_beat(slug, folder, lambda s: make_drafts(s, ai=ai, force=force, dry_run=dry_run))


def make_drafts(slug: str, *, ai: bool = False, force: bool = False, dry_run: bool = False,
                show: bool = True) -> list[Draft]:
    """The `draft` step. Returns the drafts as they now stand (video first, then the Short if there is one)."""
    config, folder, meta = load_beat(slug, for_draft=True)
    templates, out = config.root / "templates", folder / "out"
    try:
        pick = beat_pick(config, slug, folder)
    except MetaError as exc:
        raise fail(str(exc)) from None
    if config.rotation.pairs:
        say(f"artists: {' x '.join(meta.type_beat)}  " + (
            f"(pair {pick.index + 1} of {len(config.rotation.pairs)} in the rotation)" if pick.source == "rotation"
            else "(type_beat in meta.yaml — this beat does not use up a pair of the rotation)"))
    files = draft_files(folder, meta, config)
    names = tuple(path.name for path, _ in files)
    notes = slot_notes(meta, config)

    def reserve(video: Draft) -> None:                     # the next beat of a --folder batch goes after this one
        when = schedule.parse_when(video.publish_at)
        if when and _batch["slugs"]:
            _batch["days"][slug] = when.date()

    try:
        fingerprint = drafting.inputs_fingerprint(meta, config, templates, ai)
        status = drafting.draft_status(out, fingerprint, names)
        if status in ("current", "edited") and not force and not dry_run:
            existing = [drafting.read_draft(path, slug) for path, _ in files]
            reserve(existing[0])
            if show:
                for (_, heading), item, note in zip(files, existing, notes):
                    show_draft(item, heading, note)
            if status == "current":
                say(f"drafts are up to date in {out} — nothing to do (use --force to write them again)")
            else:
                say("meta.yaml, config.yaml or a template changed after these drafts were written, but you have "
                    "edited or approved them, so they were kept. `beatpub draft " + slug + " --force` rewrites them.")
            return existing

        slot = None if meta.publish else schedule.assign_slot(
            config, slug, reserved=batch_days(config, slug, ai, force))
        video, short = drafting.build_drafts(meta, config, templates, slot=slot)
        reserve(video)
        if pick.source == "rotation" and _batch["slugs"]:
            _batch["rotated"].add(slug)
        if ai:
            reason = drafting.ai_unavailable(config)
            if reason:
                say(f"--ai skipped ({reason}) — using the template draft")
            elif dry_run:
                request = drafting.ai_request(meta, config, video, drafting.load_examples(templates))
                say("dry run — this would be sent to the Claude API:")
                say(json.dumps(request, indent=2, ensure_ascii=False))
            else:
                try:
                    say(f"asking {config.ai_model} for a refined draft …")
                    video = drafting.ai_draft(meta, config, video, templates)
                except DraftError as exc:
                    say(f"--ai failed ({exc}) — using the template draft")
        drafts = [video, short][: len(files)]
        for (path, heading), item, note in zip(files, drafts, notes):
            if not dry_run:
                drafting.write_draft(path, item, heading, slug)
            if show:
                show_draft(item, heading, note)
        if slot:
            say(f"scheduled: {schedule.slot_text(slot)} — the next free slot in the chain (`beatpub queue` shows all)")
        reminder = drafting.audit_reminder(config, *drafts)
        if reminder and show:
            console.print("[yellow]" + reminder + "[/yellow]")
        if dry_run:
            say("dry run — nothing written")
            return drafts
        rotation.write_pick(folder, pick)                  # from now on this beat holds its turn of the rotation
        drafting.save_state(out, fingerprint, names)
    except DraftError as exc:
        raise fail(str(exc)) from None
    say(f"wrote {', '.join(names)} in {out}")
    if show:
        say(f"next: beatpub approve {slug}   (edit the files first if you want to change anything)")
    return drafts


def open_in_editor(path: Path) -> bool:
    """Open a file in $VISUAL / $EDITOR and wait. False when no editor is set or it failed to start."""
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if not editor:
        return False
    try:
        subprocess.run([*shlex.split(editor, posix=os.name != "nt"), str(path)], check=False)
        return True
    except (OSError, ValueError):
        say(f"could not start the editor '{editor}' — edit {path} by hand")
        return False


@app.command()
def approve(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP + "; one question per beat"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve without asking"),
    edit: bool = typer.Option(True, "--edit/--no-edit", help="Open the drafts in $EDITOR first (when it is set)"),
) -> None:
    """Review the drafts (in $EDITOR if set), check them against YouTube's limits, set approved: true."""
    each_beat(slug, folder, lambda s: approve_one(s, yes=yes, edit=edit))


def approve_one(slug: str, *, yes: bool = False, edit: bool = True) -> None:
    config, folder, meta = load_beat(slug)
    files = draft_files(folder, meta, config)
    try:
        for path, _ in files:
            drafting.read_draft(path, slug)                # both must exist before anything opens
        if edit and not yes and interactive():
            for path, _ in files:
                open_in_editor(path)
        drafts = [drafting.read_draft(path, slug) for path, _ in files]
    except DraftError as exc:
        raise fail(str(exc)) from None

    problems: list[str] = []
    for (path, heading), item, note in zip(files, drafts, slot_notes(meta, config)):
        show_draft(item, heading, note)
        problems += [f"{path.name}: {p}" for p in drafting.validate_draft(item)]
    slot = schedule.parse_when(drafts[0].publish_at)
    taken = schedule.used_dates(config, skip_slug=slug).get(slot.date()) if slot else None
    if taken:
        console.print("[yellow]warning:[/yellow]", end=" ")
        say(f"{slot:%a %d %b %Y} already has a video ({', '.join(taken)}) — `beatpub draft {slug} --force` "
            "picks the next free slot")
    if problems:
        for problem in problems:
            console.print("[red]problem:[/red]", end=" ")
            say(problem)
        raise fail("not approved — fix the draft file(s) and run approve again")
    reminder = drafting.audit_reminder(config, *drafts)
    if reminder:
        console.print("[yellow]" + reminder + "[/yellow]")
    if all(item.approved for item in drafts):
        say("already approved — nothing to do")
        return
    if not yes:
        if not interactive():
            raise fail("not approved: no terminal to ask in — run `beatpub approve " + slug + " --yes`")
        if not typer.confirm("Approve these drafts for upload?", default=False):
            say("not approved — edit the files in " + str(folder / "out") + " and run approve again")
            raise Declined(1)
    try:
        for path, heading in files:
            drafting.approve_file(path, heading, slug)
    except DraftError as exc:
        raise fail(str(exc)) from None
    say(f"approved: {', '.join(path.name for path, _ in files)}")


# ----------------------------------------------------------------------------- upload
API = "https://www.googleapis.com"
DRY_RUN_URL = "https://youtu.be/VIDEO_ID"      # stands in for the video's link while it does not exist yet


def size_text(path: Path) -> str:
    if not path.is_file():
        return "not made yet"
    size = path.stat().st_size
    return f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, size // 1024)} kB"


def link_short_description(description: str, url: str | None) -> str:
    """Put the video's link into the Short's description; with no link, drop the lines that wanted one."""
    if url:
        return description.replace(drafting.URL_PLACEHOLDER, url)
    kept = [line for line in description.split("\n") if drafting.URL_PLACEHOLDER not in line]
    return drafting.clean_block("\n".join(kept))


def print_upload_plan(body: dict, media: Path, thumb: Path, playlist: str, notify: bool, record: Path) -> None:
    """Exactly what an upload sends, in order. Used by --dry-run; touches nothing."""
    say("dry run — this is what would be sent (nothing leaves this computer):")
    say(f"1. POST {API}/upload/youtube/v3/videos?part=snippet,status&notifySubscribers={str(notify).lower()}"
        "&uploadType=resumable")
    say(f"   file: {media}  ({size_text(media)}, video/mp4, sent in {youtube.CHUNK_BYTES // 2**20} MiB chunks)")
    say("   body:")
    say(json.dumps(body, indent=2, ensure_ascii=False))
    say(f"2. GET {API}/youtube/v3/videos?part=processingDetails&id=<the new video's id>   (every "
        f"{youtube.PROCESSING_POLL_SECONDS} s until YouTube has processed it, at most "
        f"{youtube.PROCESSING_TIMEOUT_SECONDS // 60} min)")
    say(f"   POST {API}/upload/youtube/v3/thumbnails/set?videoId=<the new video's id>")
    say(f"   file: {thumb}  ({size_text(thumb)}, image/jpeg)")
    if playlist:
        say(f"3. GET {API}/youtube/v3/playlists?part=snippet&mine=true&maxResults=50   (to find the playlist "
            f"named \"{playlist}\")")
        say(f"   POST {API}/youtube/v3/playlistItems?part=snippet")
        say('   body: {"snippet": {"playlistId": "<that playlist\'s id>", "resourceId": {"kind": "youtube#video", '
            '"videoId": "<the new video\'s id>"}}}')
    else:
        say("3. no playlist set — nothing more is sent")
    say(f"then: write {record} and add a row to {log.PUBLISHED_NAME}")


def wait_for_processing(service: object, video_id: str) -> None:
    """After an upload: wait until YouTube has processed the video (it refuses thumbnails before that)."""
    minutes = youtube.PROCESSING_TIMEOUT_SECONDS // 60
    with console.status(f"waiting for YouTube to finish processing (up to {minutes} min) …"):
        status = youtube.wait_until_processed(service, video_id)
    say({"succeeded": "YouTube finished processing",
         "processing": f"YouTube is still processing after {minutes} min — trying the thumbnail anyway",
         "": "could not ask YouTube whether processing is finished — trying the thumbnail anyway"}
        .get(status, f"YouTube reports processing as \"{status}\" — trying the thumbnail anyway"))


def apply_thumbnail(service: object, record: dict, thumb: Path, *, after_upload: bool = False) -> bool:
    """
    Set the custom thumbnail of an uploaded video and note the result in its record. Never raises.
    Right after an upload: wait for YouTube's processing first, and try a refusal again a couple of times.
    """
    try:
        if not thumb.is_file():
            raise YouTubeError(f"{thumb.name} not found in {thumb.parent}")
        if after_upload:
            wait_for_processing(service, record["videoId"])
        youtube.set_thumbnail(service, record["videoId"], thumb, say=say,
                              retries=youtube.THUMBNAIL_RETRIES if after_upload else 0)
    except YouTubeError as exc:
        record["thumbnail_ok"] = False
        record["thumbnail_error"] = str(exc)
        console.print("[yellow]thumbnail not set:[/yellow]", end=" ")
        say(str(exc))
        return False
    record["thumbnail_ok"] = True
    record.pop("thumbnail_error", None)
    say(f"thumbnail set: {thumb.name} → {record.get('url', '')}")
    return True


def do_upload(kind: str, slug: str, *, yes: bool, dry_run: bool, force: bool, no_link: bool = False,
              override: Draft | None = None) -> None:
    """Upload the video (kind 'video') or the Short (kind 'short') of a beat, then thumbnail, playlist, log."""
    config, folder, meta = load_beat(slug)
    out, is_short = folder / "out", kind == "short"
    label = "Short" if is_short else "video"
    if is_short and not (meta.short and config.shorts.enabled):
        say("no Short for this beat (short: false in meta.yaml or shorts.enabled: false in config.yaml)")
        return
    media = out / ("short.mp4" if is_short else "video.mp4")
    thumb = out / ("short_cover.jpg" if is_short else "thumb.jpg")
    record_path = out / (log.SHORT_PUBLISH_JSON if is_short else log.PUBLISH_JSON)
    draft_path = out / (SHORT_DRAFT_NAME if is_short else DRAFT_NAME)

    previous = log.read_publish(record_path)
    if previous and not force:
        say(f"{label} already uploaded: {previous.get('url')} — nothing to do (--force uploads a second copy)")
        return
    try:
        item = override or drafting.read_draft(draft_path, slug)
    except DraftError as exc:
        raise fail(str(exc)) from None

    linked = ""
    if is_short:
        video_record = log.read_publish(out / log.PUBLISH_JSON)
        if no_link:
            item = replace(item, description=link_short_description(item.description, None))
        elif video_record:
            linked = str(video_record.get("url") or "")
            item = replace(item, description=link_short_description(item.description, linked))
        elif dry_run:
            say(f"note: the video is not uploaded yet — {DRY_RUN_URL} stands in for its link below")
            item = replace(item, description=link_short_description(item.description, DRY_RUN_URL))
        elif drafting.URL_PLACEHOLDER in item.description:
            raise fail(f"the video has not been uploaded yet, so the Short cannot link to it — run "
                       f"`beatpub upload {slug}` first (or pass --no-link)")

    problems = drafting.validate_draft(item)
    if problems:
        for problem in problems:
            console.print("[red]problem:[/red]", end=" ")
            say(f"{draft_path.name}: {problem}")
        raise fail(f"not uploaded — fix {draft_path.name} (or run `beatpub draft {slug} --force`) and approve again")
    if not item.approved and not yes:
        if not dry_run:
            raise fail(f"{draft_path.name} is not approved — run `beatpub approve {slug}` first (or pass --yes)")
        say(f"note: {draft_path.name} is not approved yet — a real upload would be refused until it is")
    if not media.is_file() and not dry_run:
        command = f"beatpub short render {slug}" if is_short else f"beatpub render {slug}"
        raise fail(f"{media.name} not found — run `{command}` first")

    body = youtube.build_body(item, config.default_language)
    reminder = drafting.audit_reminder(config, item)
    if reminder:
        console.print("[yellow]" + reminder + "[/yellow]")
    if dry_run:
        print_upload_plan(body, media, thumb, item.playlist, config.notify_subscribers, record_path)
        return

    try:
        service = youtube.get_service(config)
        say(f"uploading the {label}: {item.title}")
        with Progress(TextColumn("{task.description}"), BarColumn(), DownloadColumn(), TransferSpeedColumn(),
                      TimeRemainingColumn(), console=console) as bar:
            task = bar.add_task(media.name, total=media.stat().st_size)
            response = youtube.upload_video(service, media, body, notify_subscribers=config.notify_subscribers,
                                            progress=lambda sent, total: bar.update(task, completed=sent, total=total))
    except YouTubeError as exc:
        raise fail(str(exc)) from None

    video_id = response["id"]
    actual = response.get("status") or {}
    record = {
        "kind": kind, "slug": slug, "videoId": video_id, "url": youtube.video_url(video_id), "title": item.title,
        "privacy": actual.get("privacyStatus") or item.privacy, "requestedPrivacy": item.privacy,
        "publishAt": actual.get("publishAt") or "", "requestedPublishAt": item.publish_at,
        "uploadedAt": log.now_iso(), "thumbnail_ok": False, "playlist_ok": None, "playlist": item.playlist,
    }
    try:
        pick = rotation.logged_pick(folder)
    except MetaError:
        pick = rotation.Pick()
    record.update({"artist_pair": pick.label, "pair_from": pick.source})
    if is_short:
        record.update({"linked_video": linked, "hook_text": meta.hook_text, "short_layout": meta.short_layout})
    log.write_publish(record_path, record)                 # first thing: a second run must not upload it again
    say(f"uploaded: {record['url']}")
    if record["privacy"] != item.privacy:
        say(f"note: asked for {item.privacy}, YouTube set it to {record['privacy']}")
    if item.publish_at and not record["publishAt"]:
        say(f"note: asked to publish at {item.publish_at}, but YouTube did not keep the schedule")

    # follow-up steps are best-effort: a failure is reported, the upload stays
    if not apply_thumbnail(service, record, thumb, after_upload=True):
        say(f"the {label} itself is uploaded. Try the thumbnail again with: beatpub thumbnail {slug}")
    if item.playlist:
        try:
            playlist_id = youtube.find_playlist(service, item.playlist)
            if not playlist_id:
                raise YouTubeError(f"no playlist named \"{item.playlist}\" on the channel")
            youtube.add_to_playlist(service, playlist_id, video_id)
            record["playlist_ok"] = True
            say(f"added to playlist: {item.playlist}")
        except YouTubeError as exc:
            record["playlist_ok"] = False
            record["playlist_error"] = str(exc)
            console.print("[yellow]not added to a playlist:[/yellow]", end=" ")
            say(str(exc))
    log.write_publish(record_path, record)
    log.append_published(config.root / log.PUBLISHED_NAME, record)
    say(f"logged in {record_path.name} and {log.PUBLISHED_NAME}")
    say(record["url"])


@app.command()
def upload(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help="Upload even if the draft is not approved"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the full request; send nothing"),
    force: bool = typer.Option(False, "--force", help="Upload again although publish.json exists (a NEW video)"),
) -> None:
    """Upload out/video.mp4 with the approved draft, set the thumbnail, add it to the playlist → out/publish.json."""
    each_beat(slug, folder, lambda s: do_upload("video", s, yes=yes, dry_run=dry_run, force=force))


@short_app.command("upload")
def short_upload(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP),
    yes: bool = typer.Option(False, "--yes", "-y", help="Upload even if the draft is not approved"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the full request; send nothing"),
    force: bool = typer.Option(False, "--force", help="Upload again although short_publish.json exists (a NEW Short)"),
    no_link: bool = typer.Option(False, "--no-link", help="Upload without the link to the long video"),
) -> None:
    """Upload out/short.mp4; its description links to the video uploaded before → out/short_publish.json."""
    each_beat(slug, folder, lambda s: do_upload("short", s, yes=yes, dry_run=dry_run, force=force, no_link=no_link))


@app.command()
def thumbnail(
    slug: str = typer.Argument(..., help="Folder name under beats/"),
    force: bool = typer.Option(False, "--force", help="Set the thumbnails again even if they were set before"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the requests; send nothing"),
) -> None:
    """Set the thumbnails of an already-uploaded beat again (video: thumb.jpg, Short: short_cover.jpg)."""
    slug = normalize_slug(slug)
    config, folder, _ = load_beat(slug)
    out = folder / "out"
    targets = [("video", out / log.PUBLISH_JSON, out / "thumb.jpg"),
               ("Short", out / log.SHORT_PUBLISH_JSON, out / "short_cover.jpg")]
    todo = []
    for label, record_path, thumb in targets:
        record = log.read_publish(record_path)
        if not record:
            say(f"{label}: not uploaded yet — nothing to do")
        elif record.get("thumbnail_ok") and not force:
            say(f"{label}: the thumbnail is already set — nothing to do (--force sets it again)")
        else:
            todo.append((label, record_path, thumb, record))
    if not todo:
        return
    if dry_run:
        say("dry run — this is what would be sent (nothing leaves this computer):")
        for label, _, thumb, record in todo:
            say(f"{label}: POST {API}/upload/youtube/v3/thumbnails/set?videoId={record['videoId']}")
            say(f"   file: {thumb}  ({size_text(thumb)}, image/jpeg)")
        return
    try:
        service = youtube.get_service(config)
    except YouTubeError as exc:
        raise fail(str(exc)) from None
    failed = 0
    for label, record_path, thumb, record in todo:
        say(f"{label}: {record.get('title', '')}")
        failed += not apply_thumbnail(service, record, thumb)
        log.write_publish(record_path, record)
    if failed:
        raise fail(f"{failed} thumbnail(s) not set — see the message above, then run "
                   f"`beatpub thumbnail {slug}` again, or set them by hand in YouTube Studio")


@app.command()
def run(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help=FOLDER_HELP + "; one approve question per beat"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not stop to ask for approval"),
    ai: bool = typer.Option(False, "--ai", help="Let Claude refine the draft"),
    no_short: bool = typer.Option(False, "--no-short", help="Skip the Short"),
    preset: str = typer.Option("medium", "--preset", help=PRESET_HELP),
    dry_run: bool = typer.Option(False, "--dry-run", help="Go through every step; render, write and send nothing"),
) -> None:
    """Everything for one beat (or a --folder of beats): render → Short → draft → approve → upload → Short upload."""
    each_beat(slug, folder, lambda s: run_one(s, yes=yes, ai=ai, no_short=no_short, preset=preset, dry_run=dry_run),
              no_short=no_short)
    if not dry_run:
        console.rule("[bold]done[/bold]", align="left")
        say("check everything in YouTube Studio: https://studio.youtube.com/")


def run_one(slug: str, *, yes: bool = False, ai: bool = False, no_short: bool = False, preset: str = "medium",
            dry_run: bool = False) -> None:
    def step(title: str) -> None:
        console.rule(f"[bold]{title}[/bold]", align="left")

    config = get_config()
    try:
        path = beat_dir(config.beats_dir, slug)
    except MetaError as exc:
        raise fail(str(exc)) from None
    if fully_uploaded(config, path, no_short):         # also keeps a cleaned beat from being rendered again
        say_uploaded(path)
        say("nothing left to do for this beat")
        return

    try:
        step("render the video")
        if log.read_publish(path / "out" / log.PUBLISH_JSON):
            say("the video is already uploaded — not rendered again")
        else:
            render_one(slug, force=False, preset=preset, dry_run=dry_run)
        _announce[0] = False
        if not no_short:
            step("render the Short")
            short_render_one(slug, force=False, preset=preset, dry_run=dry_run)
        step("draft title, description and tags")
        asks = not yes and not dry_run
        drafts = make_drafts(slug, ai=ai, dry_run=dry_run, show=not asks)     # approve shows them when it asks
        if asks:
            step("approve")
            approve_one(slug, yes=False, edit=True)
        step("upload the video")
        do_upload("video", slug, yes=yes, dry_run=dry_run, force=False, override=drafts[0] if dry_run else None)
        if not no_short:
            step("upload the Short")
            do_upload("short", slug, yes=yes, dry_run=dry_run, force=False,
                      override=drafts[1] if dry_run and len(drafts) > 1 else None)
    finally:
        _announce[0] = True


# ----------------------------------------------------------------------------- clean
CLEAN_FILES = ("video.mp4", "short.mp4", "frame.png", "short_frame.png", "beat.mp3", "artwork.jpg")


def megabytes(size: int) -> str:
    return f"{size / 1e9:.2f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"


@app.command()
def clean(
    slug: str = typer.Argument("", help=SLUG_HELP),
    folder: str = typer.Option("", "--folder", help="Every beat in this folder under beats/ (e.g. 2027-01)"),
    everything: bool = typer.Option(False, "--all", help="Every beat folder"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be deleted; delete nothing"),
) -> None:
    """Free disk space: delete the big rendered files of beats that are already uploaded. Sources are never touched."""
    config = get_config()
    if sum((bool(slug.strip()), bool(folder.strip()), everything)) != 1:
        raise fail("name one beat folder, or use --folder <folder>, or --all (one of the three)")
    try:
        if everything:
            beats = schedule.beat_folders(config.beats_dir)
        elif folder.strip():
            beats = schedule.folder_beats(config.beats_dir, folder)
        else:
            path = beat_dir(config.beats_dir, slug)
            if not path.is_dir():
                raise MetaError(f"beat folder not found: {path}")
            beats = [(normalize_slug(slug), path)]
    except (MetaError, ValueError) as exc:
        raise fail(str(exc)) from None

    freed = cleaned = kept = failed = 0
    for beat_slug, path in beats:
        out = path / "out"
        if not log.read_publish(out / log.PUBLISH_JSON):
            say(f"{beat_slug}: not uploaded yet — kept")
            kept += 1
            continue
        if not fully_uploaded(config, path):
            say(f"{beat_slug}: the video is uploaded but the Short is not yet — kept")
            kept += 1
            continue
        files = [out / name for name in CLEAN_FILES if (out / name).is_file()]
        if not files:
            say(f"{beat_slug}: already clean")
            continue
        size = 0
        for file in files:
            file_size = file.stat().st_size
            if not dry_run:
                try:
                    file.unlink()
                except OSError as exc:
                    failed += 1
                    console.print("[yellow]warning:[/yellow]", end=" ")
                    say(f"could not delete {file} ({exc.strerror or exc}) — is it open in another program?")
                    continue
            size += file_size
        freed += size
        cleaned += 1
        say(f"{beat_slug}: {'would delete' if dry_run else 'deleted'} {', '.join(f.name for f in files)} "
            f"— {megabytes(size)}")
    say(f"{'dry run — would free' if dry_run else 'freed'} {megabytes(freed)} in {cleaned} beat(s)"
        + (f"; {kept} not uploaded yet, left alone" if kept else ""))
    if not dry_run and cleaned:
        say("kept: drafts, thumbnails, publish.json and your beat and cover. "
            "`beatpub render <folder> --force` makes the files again if you ever need them.")
    if failed:
        raise typer.Exit(1)


def queue_artists(config: Config, slug: str) -> str:
    """The title artists a drafted or uploaded beat has; '' while it has no draft yet."""
    try:
        folder = beat_dir(config.beats_dir, slug)
        record = log.read_publish(folder / "out" / log.PUBLISH_JSON) or {}
        return str(record.get("artist_pair") or "") or rotation.logged_pick(folder).label
    except MetaError:
        return ""


@app.command()
def queue() -> None:
    """Every beat folder with its publish date and status, sorted by date; flags duplicates and gaps."""
    config = get_config()
    entries = schedule.queue(config)
    if not entries:
        say(f"no beat folders in {config.beats_dir}")
        return
    table = Table(title="Queue — sorted by publish date", title_justify="left")
    for name in ("date", "time", "beat", "status", "artists", "title", "check"):
        table.add_column(name, overflow="fold")
    colors = {"uploaded": "green", "approved": "cyan", "drafted": "yellow"}
    for entry in entries:
        if entry.when:
            day, clock = f"{entry.when:%a %d %b %Y}", f"{entry.when:%H:%M}"
        elif entry.status in ("drafted", "approved", "uploaded"):
            day, clock = "no date", entry.privacy
        else:
            day, clock = "—", ""
        table.add_row(day, clock, Text(entry.slug), Text(entry.status, style=colors.get(entry.status, "")),
                      Text(queue_artists(config, entry.slug)), Text(entry.title),
                      Text("; ".join(entry.flags), style="red"))
    console.print(table)
    flagged = sum(1 for entry in entries if entry.flags)
    s = config.schedule
    say(f"chain: one video every {s.every_days} day{'s' if s.every_days != 1 else ''} at {s.time}"
        + ("" if s.enabled else "  (schedule.enabled is false in config.yaml — no slots are assigned)"))
    if config.rotation.pairs:
        upcoming = rotation.pick_for(config, "", config.beats_dir)
        say(f"rotation: {len(config.rotation.pairs)} artist pairs — the next new draft gets {upcoming.label}")
    if flagged:
        say(f"{flagged} beat(s) break the chain — `beatpub draft <folder> --force` gives a beat the next free slot")
    elif any(entry.when for entry in entries):
        say("no duplicates or gaps from today on")


@app.command()
def stats(
    days: int = typer.Option(30, "--days", min=0, help="Only what was uploaded in the last N days (0 = everything)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the request; send nothing"),
) -> None:
    """Views, likes and comments (totals so far) of everything in published.csv → stats.csv and a table."""
    config = get_config()
    everything = log.read_published(config.root / log.PUBLISHED_NAME)
    rows = log.recent_rows(everything, days)
    if not rows:
        say(f"nothing was uploaded in the last {days} days ({len(everything)} rows in {log.PUBLISHED_NAME})"
            if everything else f"{log.PUBLISHED_NAME} is empty — nothing has been uploaded with beatpub yet")
        if everything:
            say("`beatpub stats --days 0` shows everything")
        return
    ids = [row["videoId"] for row in rows]
    if dry_run:
        say("dry run — this read-only request would be sent:")
        for start in range(0, len(ids), 50):
            say(f"  GET {API}/youtube/v3/videos?part=statistics&maxResults=50&id={','.join(ids[start:start + 50])}")
        say(f"result would be written to {config.root / log.STATS_NAME}")
        return
    try:
        numbers = youtube.fetch_stats(youtube.get_service(config), ids)
    except YouTubeError as exc:
        raise fail(str(exc)) from None
    lines = log.stats_rows(rows, numbers, log.now_iso())
    log.write_stats(config.root / log.STATS_NAME, lines)

    for kind in dict.fromkeys(line["kind"] for line in lines):
        is_short = kind == "short"
        table = Table(title=("Shorts" if is_short else "Videos" if kind == "video" else kind) + " — sorted by views",
                      title_justify="left")
        columns = [("title", "left"), ("views", "right"), ("likes", "right"), ("comments", "right"), ("uploaded", "left")]
        columns += [("layout", "left"), ("hook", "left")] if is_short else []
        for name, justify in columns:
            table.add_column(name, justify=justify, overflow="fold")
        for line in (l for l in lines if l["kind"] == kind):
            cells = [Text(line["title"])]
            cells += [f"{line[k]:,}" for k in ("views", "likes", "comments")] if line["found"] else ["gone", "", ""]
            cells.append(line["uploadedAt"][:10])
            cells += [line["short_layout"], Text(line["hook_text"])] if is_short else []
            table.add_row(*cells)
        console.print(table)
    pairs = log.pair_rows(lines)
    if pairs:
        table = Table(title="By artist pair — sorted by views per video", title_justify="left")
        for name, justify in (("artists", "left"), ("videos", "right"), ("views", "right"), ("per video", "right"),
                              ("likes", "right"), ("comments", "right"), ("shorts", "right"), ("short views", "right")):
            table.add_column(name, justify=justify, overflow="fold")
        for row in pairs:
            table.add_row(Text(row["pair"]), str(row["videos"]), f"{row['views']:,}", f"{row['avg_views']:,}",
                          f"{row['likes']:,}", f"{row['comments']:,}", str(row["shorts"]), f"{row['short_views']:,}")
        console.print(table)
    missing = sum(1 for line in lines if not line["found"])
    if missing:
        say(f"note: {missing} upload(s) are no longer on YouTube (deleted?) — shown as \"gone\"")
    say(f"wrote {config.root / log.STATS_NAME}  (totals since upload; the --days filter is by upload date)")


# ----------------------------------------------------------------------------- report
def print_report(report: reporting.Report) -> None:
    console.rule(Text(report.title, style="bold"), align="left")
    for note in report.notes:
        console.print("[yellow]note:[/yellow]", end=" ")
        say(note)
    for heading, line, columns, rows in reporting.tables(report):
        if not rows:
            say(f"{heading}: {line}")
            continue
        table = Table(title=heading + (f" — {line}" if line else ""), title_justify="left")
        for name in columns:
            table.add_column(name.removesuffix(" #"), justify="right" if name.endswith(" #") else "left", overflow="fold")
        for row in rows:
            table.add_row(*(Text(str(cell)) for cell in row))
        console.print(table)


@app.command()
def report(
    send: bool = typer.Option(False, "--send", help="Also mail it as HTML to report.email_to (Gmail SMTP)"),
    set_password: bool = typer.Option(False, "--set-password", help="Store the Gmail app password for --send, then exit"),
    schedule_task: bool = typer.Option(False, "--schedule", help="Windows: run `beatpub report --send` every Monday 09:00"),
    days: int = typer.Option(0, "--days", min=0, help="How many days back (default: report.days in config.yaml)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would be asked, sent or registered; do none of it"),
) -> None:
    """The last days' uploads with views, likes and comments, totals, the queue and the artist pairs; --send mails it."""
    config = get_config()
    try:
        if set_password:
            reporting.check_mail_settings(config)
            if dry_run:
                say(f"dry run — would ask for the app password of {config.report.smtp_user} and store it in "
                    f"{reporting.PASSWORD_NAME}")
                return
            say(f"The app password for {config.report.smtp_user} — 16 letters from {reporting.APP_PASSWORD_URL} "
                "(not your normal Google password). It is not shown while you type or paste.")
            path = reporting.save_password(config, typer.prompt("App password", hide_input=True))
            say(f"stored in {path.name} (gitignored, never printed) — try it with: beatpub report --send")
            return
        if schedule_task:
            register_report_task(dry_run)
            return
        if send:
            reporting.check_mail_settings(config)
            password = "" if dry_run else reporting.read_password(config)
    except reporting.ReportError as exc:
        raise fail(str(exc)) from None

    span = days or config.report.days
    rows = log.read_published(config.root / log.PUBLISHED_NAME)
    ids = [row["videoId"] for row in log.recent_rows(rows, 0)]
    stats: dict = {}
    notes: list[str] = []
    has_numbers = bool(ids) and not dry_run
    if dry_run:
        say("dry run — this read-only request would be sent:" if ids else "dry run — nothing uploaded yet, no request")
        for start in range(0, len(ids), 50):
            say(f"  GET {API}/youtube/v3/videos?part=statistics&maxResults=50&id={','.join(ids[start:start + 50])}")
        notes.append("dry run: YouTube was not asked, so the numbers are left out")
    elif ids:
        try:
            stats = youtube.fetch_stats(youtube.get_service(config), ids)
        except YouTubeError as exc:                         # the report still goes out, and says why it is thin
            has_numbers = False
            notes.append(f"YouTube's numbers are missing: {exc}")
    result = reporting.build(rows, stats, schedule.queue(config), lambda slug: queue_artists(config, slug), span,
                             has_numbers=has_numbers or not ids, notes=tuple(notes))
    print_report(result)
    if not send:
        return
    r = config.report
    if dry_run:
        say(f"dry run — would log in to {reporting.SMTP_HOST}:{reporting.SMTP_PORT} (STARTTLS) as {r.smtp_user} and "
            f"mail the report above as HTML to {r.email_to}, subject \"{result.subject}\". Nothing was sent.")
        return
    try:
        reporting.send(reporting.build_message(result, r.smtp_user, r.email_to), r.smtp_user, password)
    except reporting.ReportError as exc:
        raise fail(str(exc)) from None
    say(f"sent to {r.email_to}: {result.subject}")


def register_report_task(dry_run: bool) -> None:
    """Windows Task Scheduler: `beatpub report --send` every Monday at 09:00, with this environment's beatpub.exe."""
    exe = reporting.beatpub_exe()
    command = reporting.schedule_command(exe)
    shown = subprocess.list2cmdline(command)
    if dry_run:
        say("dry run — this would be run to register the weekly task (nothing is registered):")
        say("  " + shown)
        return
    if not reporting.is_windows():
        raise reporting.ReportError("--schedule uses the Windows Task Scheduler; on macOS add a cron or launchd job "
                                    "that runs `beatpub report --send`")
    if not exe.is_file():
        raise reporting.ReportError(f"{exe} not found — run this from the project's environment (.venv)")
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise reporting.ReportError(f"could not run schtasks ({type(exc).__name__})") from None
    if done.returncode != 0:
        raise reporting.ReportError(f"schtasks refused the task: {(done.stderr or done.stdout).strip()[-500:]}")
    say(f"registered \"{reporting.TASK_NAME}\": every Monday at {reporting.TASK_TIME}, while you are logged in to Windows")
    say("  runs: " + command[command.index("/TR") + 1])
    say(f"  remove it with: schtasks /Delete /TN \"{reporting.TASK_NAME}\" /F")
    say("  it needs the app password (`beatpub report --set-password`) and a working YouTube login; when the login "
        "has expired the mail still comes, with a note instead of the numbers")


# ----------------------------------------------------------------------------- BeatStars: pack + relink
@app.command()
def pack(
    slug: str = typer.Argument(..., help=SLUG_HELP),
    force: bool = typer.Option(False, "--force", help="Copy everything again"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be copied and written; write nothing"),
) -> None:
    """Everything for the BeatStars upload form → out/beatstars/: tagged MP3, your clean beat file, cover, info.txt."""
    slug = normalize_slug(slug)
    config, folder, meta = load_beat(slug)
    try:
        audio, cover = find_inputs(folder)
        draft_path = folder / "out" / DRAFT_NAME
        if draft_path.is_file():
            tags = drafting.read_draft(draft_path, slug).tags
        else:
            tags = drafting.build_tags(meta, drafting.load_tag_pools(config.root / "templates"))[0] if meta.type_beat else []
            say("tags: from the templates — this beat has no draft yet, so its artist pair is not fixed")
        if not meta.title:
            raise MetaError("no title: put it in the audio file name or set `title:` in meta.yaml")
        done = beatstars.pack(folder, audio, cover, meta, tags, force=force, dry_run=dry_run, say=say)
    except (MetaError, DraftError) as exc:
        raise fail(str(exc)) from None
    if audiotag.spec_for(config, "mp3") is None:
        say("note: beat.mp3 has no producer tag in it (mp3 is not in tag.apply_to in config.yaml)")
    if audio.suffix.lower() != ".wav":
        say(f"note: your beat file is {audio.suffix.lower()}, not WAV — it was copied as it is")
    if done and not dry_run:
        say(f"packed: {folder / 'out' / beatstars.PACK_DIR}")
        say(f"next: upload it on BeatStars, then: beatpub relink {slug} <the beat's link>")


def link_plan(config: Config, folder: Path, meta: Meta, url: str, is_short: bool, video_link: str) -> tuple[str, str]:
    """The description template without and with the link, as it stands on YouTube (the Short's video link filled in)."""
    name = "short_description.txt" if is_short else "description.txt"
    plain, linked = drafting.description_pair(meta, config, config.root / "templates", name, url)
    if is_short and video_link:
        plain, linked = (text.replace(drafting.URL_PLACEHOLDER, video_link) for text in (plain, linked))
    return plain, linked


@app.command()
def relink(
    slug: str = typer.Argument(..., help=SLUG_HELP),
    url: str = typer.Argument(..., help="The beat's BeatStars link, e.g. https://bsta.rs/nUkiAU"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Change the YouTube descriptions without asking"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print what would be written and sent; change nothing"),
) -> None:
    """Store the beat's BeatStars link in meta.yaml and add the Purchase line to its uploaded video and Short."""
    slug = normalize_slug(slug)
    config, folder, meta = load_beat(slug)
    out, old = folder / "out", meta.beatstars_url
    try:
        url = beatstars.check_url(url)
        kinds = [("video", False, out / log.PUBLISH_JSON, out / DRAFT_NAME, "YouTube video draft"),
                 ("Short", True, out / log.SHORT_PUBLISH_JSON, out / SHORT_DRAFT_NAME, "YouTube Short draft")]
        records = {label: log.read_publish(path) for label, _, path, _, _ in kinds}
        video_link = str((records["video"] or {}).get("url") or "")
        plans = {label: link_plan(config, folder, meta, url, is_short,
                                  str((records[label] or {}).get("linked_video") or video_link) if is_short else "")
                 for label, is_short, _, _, _ in kinds}

        # 1) meta.yaml
        line = f'{beatstars.URL_KEY}: "{url}"'
        if dry_run:
            say(f"dry run — would write into {folder / META_NAME}: {line}" if old != url else
                f"dry run — {META_NAME} already has this link")
        elif beatstars.set_meta_url(folder, url):
            say(f"{META_NAME}: {line}" + (f"   (was {old})" if old else ""))
        else:
            say(f"{META_NAME} already has this link")

        # 2) drafts that are still to be uploaded get the line too, keeping edits and approval
        names = tuple(path.name for path, _ in draft_files(folder, meta, config))
        templates = config.root / "templates"
        was_current = drafting.draft_status(out, drafting.inputs_fingerprint(meta, config, templates, False),
                                            names) == "current"
        patched = False
        for label, is_short, _, draft_path, heading in kinds:
            if records[label] or not draft_path.is_file():
                continue
            item = drafting.read_draft(draft_path, slug)
            plain, linked = drafting.description_pair(meta, config, templates,
                                                      "short_description.txt" if is_short else "description.txt", url)
            text, how = beatstars.patch_description(item.description, plain, linked, old, url)
            if how == "same":
                continue
            say(f"{draft_path.name}: {'would get' if dry_run else 'now has'} the link ({how})")
            if not dry_run:
                drafting.write_draft(draft_path, replace(item, description=text), heading, slug)
                patched = True
        if patched and was_current:                         # still exactly what `draft` would write: keep them current
            fresh = load_meta(folder, config, pair=beat_pick(config, slug, folder).artists)
            drafting.save_state(out, drafting.inputs_fingerprint(fresh, config, templates, False), names)
    except (MetaError, DraftError) as exc:
        raise fail(str(exc)) from None

    # 3) what is already on YouTube: fetch the snippet, change only the description, send it back
    uploaded = [(label, records[label]) for label, _, _, _, _ in kinds if records[label]]
    if not uploaded:
        say("nothing of this beat is on YouTube yet — the link will be in its description when it is uploaded")
        return
    if dry_run:
        say("dry run — this is what would be sent (nothing leaves this computer):")
        for label, record in uploaded:
            added = [l for _, block in beatstars.link_lines(*plans[label], url) for l in block if l.strip()]
            say(f"{label}: GET {API}/youtube/v3/videos?part=snippet&id={record['videoId']}")
            say(f"   PUT {API}/youtube/v3/videos?part=snippet")
            say('   body: {"id": "' + record["videoId"] + '", "snippet": {the title, tags, categoryId and language exactly '
                'as just fetched, "description": the fetched description with the link put in}}')
            say("   the link goes in as: " + " / ".join(added)
                + "   (a line that already carries a link is changed to this one)")
        return
    try:
        service = youtube.get_service(config)
    except YouTubeError as exc:
        raise fail(f"{exc} — {META_NAME} has the link; run the same command again to update YouTube") from None
    changes, failed = [], 0
    for label, record in uploaded:
        try:
            snippet = youtube.get_snippet(service, record["videoId"])
            if snippet is None:
                raise YouTubeError("it is no longer on YouTube")
            text, how = beatstars.patch_description(str(snippet.get("description") or ""), *plans[label], old, url)
        except (YouTubeError, DraftError) as exc:
            failed += 1
            console.print(f"[yellow]{label} not changed:[/yellow]", end=" ")
            say(f"{record.get('url')}: {exc}")
            continue
        if how == "same":
            say(f"{label}: {record.get('url')} already has the link — nothing to do")
            continue
        before = str(snippet.get("description") or "").split("\n")
        say(f"{label}: {record.get('url')} — \"{snippet.get('title', '')}\", the description gets ({how}):")
        for new_line in (l for l in text.split("\n") if l.strip() and l not in before):
            say("   + " + new_line)
        changes.append((label, record, snippet, text))
    if changes and not yes:
        if not interactive():
            raise fail("YouTube not changed: no terminal to ask in — run the same command with --yes")
        if not typer.confirm(f"Change {'these descriptions' if len(changes) > 1 else 'this description'} on YouTube?",
                             default=False):
            say(f"YouTube not changed. {META_NAME} has the link; run the same command again to update YouTube.")
            raise typer.Exit(1)
    for label, record, snippet, text in changes:
        try:
            youtube.update_description(service, record["videoId"], snippet, text)
        except YouTubeError as exc:
            failed += 1
            console.print(f"[yellow]{label} not changed:[/yellow]", end=" ")
            say(str(exc))
            continue
        record.update({"beatstars_url": url, "relinkedAt": log.now_iso()})
        log.write_publish(out / (log.SHORT_PUBLISH_JSON if label == "Short" else log.PUBLISH_JSON), record)
        say(f"{label} updated: {record.get('url')}")
    if failed:
        raise fail(f"{failed} description(s) not changed — see above; the same command can be run again")


# ----------------------------------------------------------------------------- YouTube: auth + learn
@app.command()
def auth(
    revoke: bool = typer.Option(False, "--revoke", help="Log out: revoke access at Google and delete token.json"),
    force: bool = typer.Option(False, "--force", help="Log in again even if a login is already saved"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Say what would happen; contact nobody"),
) -> None:
    """Log in to YouTube in the browser (once); the login is kept in token.json."""
    config = get_config()
    try:
        if revoke:
            if dry_run:
                say(f"dry run — would POST the saved token to {youtube.REVOKE_URL} and delete {config.token_path.name}")
                return
            say(youtube.revoke(config))
            return
        if dry_run:
            youtube.check_client_secret(config.client_secret_path)
            say("dry run — would open the browser for Google's consent screen "
                f"(scope {youtube.SCOPES[0]}) and save the login to {config.token_path.name}")
            return
        if youtube.has_token(config) and not force:
            try:
                channel = youtube.my_channel(youtube.get_service(config))
                say(f"already logged in — channel: {channel['title']}")
                say("(`beatpub auth --force` logs in again, `beatpub auth --revoke` logs out)")
                return
            except YouTubeError as exc:
                say(f"the saved login no longer works: {exc}")
                say("logging in again …")
        youtube.login(config)
        channel = youtube.my_channel(youtube.get_service(config))
    except YouTubeError as exc:
        raise fail(str(exc)) from None
    say(f"logged in — channel: {channel['title']}")
    say(f"the login is saved in {config.token_path.name} (keep it private; it is gitignored)")
    say("next: beatpub learn")


@app.command()
def learn(
    max_videos: int = typer.Option(50, "--max", min=1, max=500, help="How many of the newest videos to read"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the API calls; contact nobody"),
) -> None:
    """Read your own channel's videos → templates/learned/examples.json, plus what your best titles and tags are."""
    config = get_config()
    templates = config.root / "templates"
    if dry_run:
        say("dry run — these read-only requests would be sent (nothing is changed on YouTube):")
        for line in youtube.learn_plan(max_videos):
            say("  " + line)
        say(f"result would be written to {templates / 'learned' / youtube.EXAMPLES_NAME}")
        return
    try:
        data = youtube.learn(youtube.get_service(config), max_videos)
        path = youtube.save_examples(templates, data)
    except YouTubeError as exc:
        raise fail(str(exc)) from None
    videos = data["videos"]
    say(f"channel: {data['channel']} — {len(videos)} videos read → {path}")
    if not videos:
        say("no public videos found on this channel yet")
        return

    shapes = Table(title="Most common title shapes (sorted by views)", title_justify="left")
    for column, justify in (("shape", "left"), ("videos", "right"), ("views", "right"), ("best example", "left")):
        shapes.add_column(column, justify=justify, overflow="fold")
    for row in youtube.title_shapes(videos):
        shapes.add_row(Text(row["shape"]), str(row["videos"]), f"{row['views']:,}", Text(row["example"]))
    console.print(shapes)
    total_views = sum(v["viewCount"] for v in videos)
    shown = youtube.title_shapes(videos)
    rest = len(videos) - sum(r["videos"] for r in shown)
    if rest:
        say(f"({rest} more videos with other title shapes have {total_views - sum(r['views'] for r in shown):,} views; "
            f"all {len(videos)} videos together: {total_views:,})")

    tags = Table(title="Tags (sorted by the views of the videos that use them)", title_justify="left")
    for column, justify in (("tag", "left"), ("videos", "right"), ("views", "right"), ("avg views", "right")):
        tags.add_column(column, justify=justify)
    every_row = youtube.tag_frequency(videos)
    # A tag that is on every video has the whole channel's numbers — it says nothing, so it is not a table row.
    on_all = [row for row in every_row if row["videos"] == len(videos)] if len(videos) > 1 else []
    rows = [row for row in every_row if row["videos"] != len(videos)] if on_all else every_row
    for row in rows[:40]:
        tags.add_row(Text(row["tag"]), str(row["videos"]), f"{row['views']:,}", f"{row['avg_views']:,}")
    if rows:
        console.print(tags)
        say("a video's views count for each of its tags, so these totals overlap and add up to more than the channel's")
    if len(rows) > 40:
        say(f"({len(rows) - 40} more tags are in the file)")
    if on_all:
        say(f"{len(on_all)} tags are on all {len(videos)} videos, so each one simply has the channel's numbers "
            f"({total_views:,} views, {round(total_views / len(videos)):,} per video) and they cannot be compared:")
        say("  " + ", ".join(row["tag"] for row in on_all))
    untagged = sum(1 for v in videos if not v["tags"])
    if untagged:
        say(f"note: {untagged} of {len(videos)} videos have no tags")
    say("compare the top tags with templates/tags.yaml; `beatpub draft <slug> --ai` also uses this file")


@app.callback(invoke_without_command=True)
def _main(ctx: typer.Context,
          version: bool = typer.Option(False, "--version", help="Show the version and exit.", is_eager=True)) -> None:
    if version:
        console.print(f"beatpub {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit()


def main() -> None:
    # A cp1250/cp852 Windows console or a redirected output must not crash on emoji or "→".
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    app()


if __name__ == "__main__":
    main()
