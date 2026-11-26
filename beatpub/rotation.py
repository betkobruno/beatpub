"""Artist rotation: which pair of artists the title of each new draft gets."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from . import log
from .config import Config
from .meta import own_type_beat
from .schedule import beat_folders

PICK_NAME = "pair.json"       # out/pair.json: the artists this beat's draft was written with


@dataclass(frozen=True)
class Pick:
    """A beat's title artists and where they come from."""
    artists: tuple[str, ...] = ()
    source: str = ""              # rotation | meta | defaults | "" (unknown: drafted before the rotation)
    index: int = -1               # position in config.rotation.pairs when source is rotation

    @property
    def label(self) -> str:
        return " x ".join(self.artists)


def read_pick(folder: Path) -> Pick | None:
    """The pick stored with a beat's draft, or None if there is none (or it is unreadable)."""
    try:
        data = json.loads((folder / "out" / PICK_NAME).read_text(encoding="utf-8"))
        artists = tuple(str(a) for a in data["artists"] if str(a).strip())
        return Pick(artists, str(data.get("source") or "")) if artists else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_pick(folder: Path, pick: Pick) -> None:
    out = folder / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / PICK_NAME).write_text(json.dumps({"artists": list(pick.artists), "source": pick.source},
                                            indent=2, ensure_ascii=False), encoding="utf-8")


def holders(config: Config, skip_slug: str = "") -> set[str]:
    """
    The beats that have used up a turn of the rotation: every video row in published.csv
    and every drafted beat folder whose artists came from the rotation. A beat with its
    own type_beat in meta.yaml holds no turn. For a beat that is in both, its folder wins.
    """
    held: dict[str, bool] = {}
    for row in log.read_published(config.root / log.PUBLISHED_NAME):
        if (row.get("kind") or "video") == "video" and row.get("slug"):
            held[row["slug"]] = row.get("pair_from") == "rotation"
    for slug, folder in beat_folders(config.beats_dir):
        pick = read_pick(folder)
        if pick:
            held[slug] = pick.source == "rotation"
    return {slug for slug, yes in held.items() if yes and slug != skip_slug}


def pick_for(config: Config, slug: str, folder: Path, also: Iterable[str] = ()) -> Pick:
    """
    The title artists of a beat: its own `type_beat:` in meta.yaml if it has one; else the
    pair it already took from the rotation (while that pair is still in config.yaml); else
    the next pair, round-robin, counting the drafts and uploads so far. `also` = beats that
    took a pair in this run without it being written down (a --folder dry run).
    Without a rotation: config.defaults.type_beat. Nothing is written here.
    """
    own = own_type_beat(folder)
    if own:
        return Pick(tuple(own), "meta")
    pairs = config.rotation.pairs
    if not pairs:
        return Pick(tuple(config.defaults.type_beat), "defaults" if config.defaults.type_beat else "")
    stored = read_pick(folder)
    if stored and stored.source == "rotation" and stored.artists in pairs:
        return Pick(stored.artists, "rotation", pairs.index(stored.artists))
    turn = len(holders(config, slug) | (set(also) - {slug})) % len(pairs)
    return Pick(pairs[turn], "rotation", turn)


def logged_pick(folder: Path) -> Pick:
    """What to log for an upload: the pick its draft was written with (empty if that is unknown)."""
    stored = read_pick(folder)
    if stored:
        return stored
    own = own_type_beat(folder)
    return Pick(tuple(own), "meta") if own else Pick()
