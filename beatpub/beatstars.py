"""
The BeatStars loop: `pack` gathers what the BeatStars upload form asks for, `relink`
brings the beat's BeatStars link back into meta.yaml and the YouTube descriptions.
Nothing here talks to BeatStars; the owner uploads there by hand.
"""
from __future__ import annotations

import json
import re
import shutil
from difflib import SequenceMatcher
from pathlib import Path

import yaml

from .drafting import DESCRIPTION_MAX, DraftError, byte_length
from .meta import META_NAME, Meta, MetaError
from .render import Say

PACK_DIR = "beatstars"            # out/beatstars/
INFO_NAME = "info.txt"
URL_KEY = "beatstars_url"


# ----------------------------------------------------------------------------- pack
def info_text(meta: Meta, tags: list[str]) -> str:
    """The lines to copy into the BeatStars form."""
    return (f"Title: {meta.title}\n"
            f"BPM: {meta.bpm or ''}\n"
            f"Key: {meta.key}\n"
            f"Tags: {', '.join(tags)}\n")


def _same(source: Path, target: Path) -> bool:
    return (target.is_file() and target.stat().st_size == source.stat().st_size
            and target.stat().st_mtime_ns == source.stat().st_mtime_ns)


def pack(folder: Path, audio: Path, cover: Path, meta: Meta, tags: list[str], *, force: bool = False,
         dry_run: bool = False, say: Say = print) -> bool:
    """
    out/beatstars/ ← out/beat.mp3 (the tagged MP3), a copy of the source audio as exported,
    the cover and info.txt. Files that are already there and unchanged are left alone;
    anything else in that folder is removed. Returns False when nothing had to be done.
    """
    mp3 = folder / "out" / "beat.mp3"
    if not mp3.is_file():
        raise MetaError(f"{mp3.name} is not in {mp3.parent} — run `beatpub render` for this beat first "
                        "(add --force if the beat was cleaned after uploading)")
    target = folder / "out" / PACK_DIR
    copies = [(mp3, target / mp3.name), (audio, target / audio.name), (cover, target / cover.name)]
    if len({path.name.casefold() for _, path in copies} | {INFO_NAME}) < 4:
        raise MetaError(f"two of the files for {target} have the same name — rename the beat or the cover")
    info, info_path = info_text(meta, tags), target / INFO_NAME
    todo = [(source, path) for source, path in copies if force or not _same(source, path)]
    info_stale = force or not info_path.is_file() or info_path.read_text(encoding="utf-8") != info
    wanted = {path.name for _, path in copies} | {INFO_NAME}
    strays = [p for p in target.iterdir() if p.name not in wanted] if target.is_dir() else []
    if not todo and not info_stale and not strays:
        say(f"pack: up to date in {target} — nothing to do (use --force to copy again)")
        return False
    for source, path in todo:
        say(f"  {'would copy' if dry_run else 'copy'} {source.name} → {PACK_DIR}/{path.name}  "
            f"({source.stat().st_size / 1e6:.1f} MB)")
    if info_stale:
        say(f"  {'would write' if dry_run else 'write'} {PACK_DIR}/{INFO_NAME}:")
        for line in info.splitlines():
            say("    " + line)
    if dry_run:
        say("dry run — nothing written")
        return True
    try:
        target.mkdir(parents=True, exist_ok=True)
        for stray in strays:
            shutil.rmtree(stray) if stray.is_dir() else stray.unlink()
        for source, path in todo:
            shutil.copy2(source, path)
        info_path.write_text(info, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise MetaError(f"could not write {target}: {exc.strerror or exc}") from None
    return True


# ----------------------------------------------------------------------------- relink: meta.yaml
def check_url(url: str) -> str:
    url = url.strip()
    if not re.fullmatch(r"https?://[^\s<>\"']+\.[^\s<>\"']+", url):
        raise MetaError(f"'{url}' is not a link — it should look like https://bsta.rs/nUkiAU")
    return url


_URL_LINE = re.compile(r"^(?P<off>#[ \t]*)?" + URL_KEY + r"[ \t]*:[ \t]*"
                       r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^#\s]*)[ \t]*(?P<comment>#.*)?$", re.M)


def set_meta_url(folder: Path, url: str) -> bool:
    """
    Write `beatstars_url: "<url>"` into the beat's meta.yaml, keeping everything else in the
    file (comments too): the line that is there is replaced — a switched-off "# beatstars_url"
    line from `beatpub new` is switched on — else the line is added. Returns False when the
    file already said exactly that.
    """
    path = folder / META_NAME
    line = f"{URL_KEY}: {json.dumps(url, ensure_ascii=False)}"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    matches = list(_URL_LINE.finditer(text))
    match = next((m for m in matches if not m["off"]), matches[0] if matches else None)
    if match:
        fresh = line + (f"   {match['comment']}" if match["comment"] else "")
        updated = text[: match.start()] + fresh + text[match.end():]
    else:
        updated = text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"
    try:
        data = yaml.safe_load(updated)
    except yaml.YAMLError as exc:
        raise MetaError(f"{path} is not valid YAML, so the link was not written: {exc}") from None
    if not isinstance(data, dict) or data.get(URL_KEY) != url:
        raise MetaError(f"could not place {URL_KEY} in {path} — add this line to it by hand: {line}")
    if updated == text:
        return False
    path.write_text(updated, encoding="utf-8", newline="\n")
    return True


# ----------------------------------------------------------------------------- relink: descriptions
def _find(lines: list[str], wanted: str, last: bool = False) -> int:
    hits = [i for i, line in enumerate(lines) if line.strip() == wanted.strip()]
    return (hits[-1] if last else hits[0]) if hits else -1


def link_lines(plain: str, linked: str, url: str) -> list[tuple[int, list[str]]]:
    """What the link adds to the template's description: (line number in `plain`, the lines put in there)."""
    a, b = plain.split("\n"), linked.split("\n")
    inserts = [(i1, b[j1:j2]) for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
               if op == "insert"]
    if not any(url in line for _, block in inserts for line in block):
        raise DraftError("the description template has no line of its own for the beat's link "
                         "(a line that only appears when beatstars_url is set), so there is nothing to add")
    return inserts


def patch_description(current: str, plain: str, linked: str, old_url: str, new_url: str) -> tuple[str, str]:
    """
    Bring the beat's link into a description that is already on YouTube, changing nothing else.
    `plain` / `linked` = the description template rendered without / with the link: the
    lines the link adds and the lines next to them say what to add where.
    → (description, "same" | "replaced" | "added")
      same      the new link is already in it
      replaced  the old link was in it (or the template's link line with another link) and is now the new one
      added     the template's line(s) for the link were put in at the template's place
                (at the top if the lines next to it are no longer there)
    """
    if new_url in current:
        return current, "same"
    if old_url and old_url in current:
        return _checked(current.replace(old_url, new_url)), "replaced"
    a = plain.split("\n")
    inserts = link_lines(plain, linked, new_url)
    lines = current.split("\n")
    replaced = False
    for _, block in inserts:                         # the same line with some other link: swap the line
        for fresh in (line for line in block if new_url in line):
            shape = re.compile(re.escape(fresh.strip()).replace(re.escape(new_url), r"\S+"))
            for index, line in enumerate(lines):
                if shape.fullmatch(line.strip()):
                    lines[index], replaced = fresh, True
    if replaced:
        return _checked("\n".join(lines)), "replaced"
    for at, block in reversed(inserts):
        after = next((n for n in range(at, len(a)) if a[n].strip()), None)        # the next line with text …
        before = next((m for m in range(at - 1, -1, -1) if a[m].strip()), None)   # … and the one before
        hit = _find(lines, a[after]) if after is not None else -1
        if hit >= 0:
            gap = after - at                                    # blank lines between the link and that line
            spot = hit - gap if gap <= hit and not any(l.strip() for l in lines[hit - gap:hit]) else hit
        else:
            hit = _find(lines, a[before], last=True) if before is not None else -1
            if hit >= 0:
                gap = at - 1 - before
                spot = hit + 1 + gap if not any(l.strip() for l in lines[hit + 1:hit + 1 + gap]) else hit + 1
                spot = min(spot, len(lines))
            else:
                spot, block = 0, [line for line in block if line.strip()] + [""]
        lines[spot:spot] = block
    return _checked("\n".join(lines)), "added"


def _checked(description: str) -> str:
    if byte_length(description) > DESCRIPTION_MAX:
        raise DraftError(f"with the link the description would be {byte_length(description)} bytes; "
                         f"YouTube allows {DESCRIPTION_MAX}")
    return description
