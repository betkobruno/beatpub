"""Load and validate config.yaml, and locate the project root."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields, replace
from datetime import time
from pathlib import Path
from typing import Any

import yaml

CONFIG_NAME = "config.yaml"
LOCAL_NAME = "config.local.yaml"     # optional, gitignored: its values override config.yaml on this machine
PRIVACY_VALUES = ("private", "unlisted", "public")


class ConfigError(Exception):
    """config.yaml is missing or invalid; the message is safe to show to the owner."""


@dataclass(frozen=True)
class ShortsConfig:
    enabled: bool = True
    playlist: str = ""
    publish_offset_hours: float = 2.0


@dataclass(frozen=True)
class ScheduleConfig:
    """The scheduling chain: a beat without its own `publish:` gets the next free slot."""
    enabled: bool = False
    time: str = "18:00"               # local time of day, HH:MM
    every_days: int = 1

    @property
    def clock(self) -> time:
        hours, minutes = self.time.split(":")
        return time(int(hours), int(minutes))


@dataclass(frozen=True)
class Defaults:
    """Channel defaults: used for every beat unless its meta.yaml overrides the key."""
    type_beat: tuple[str, ...] = ()
    similar: tuple[str, ...] = ()
    mood: tuple[str, ...] = ()
    free: bool = True
    tags_extra: tuple[str, ...] = ()
    playlist: str = ""


@dataclass(frozen=True)
class RotationConfig:
    """Artist rotation: each new draft takes the next pair, round-robin."""
    pairs: tuple[tuple[str, ...], ...] = ()
    similar_from_pool: bool = False

    @property
    def pool(self) -> tuple[str, ...]:
        """Every artist of the rotation once, in order of first appearance."""
        seen: dict[str, str] = {}
        for pair in self.pairs:
            for name in pair:
                seen.setdefault(name.lower(), name)
        return tuple(seen.values())


TAG_OUTPUTS = ("video", "short", "mp3")
SHORT_TAG_POSITIONS = ("start", "middle", "none")


@dataclass(frozen=True)
class TagConfig:
    """The producer tag (a short audio file) mixed over the beat in the rendered outputs."""
    file: str = ""                    # relative to the project folder; empty = no tag
    at_start: bool = True
    every_seconds: float = 30.0
    gain_db: float = -3.0
    apply_to: tuple[str, ...] = TAG_OUTPUTS
    short_position: str = "middle"    # the Short's own tag: start | middle | none (the interval applies either way)


@dataclass(frozen=True)
class CoversConfig:
    """The cover pool: a beat folder without a picture takes the oldest one from here."""
    folder: str = ""                  # relative to the project folder; empty = no pool


@dataclass(frozen=True)
class ReportConfig:
    """`beatpub report`: how many days it covers and, for --send, who mails it to whom (Gmail)."""
    email_to: str = ""
    smtp_user: str = ""
    days: int = 7


@dataclass(frozen=True)
class Config:
    root: Path
    artist: str
    beat_store_url: str = ""
    contact_email: str = ""
    socials: str = ""
    privacy_default: str = "private"
    audit_passed: bool = False
    playlist_default: str = ""
    notify_subscribers: bool = True
    category_id: str = "10"
    default_language: str = "en"
    ai_model: str = ""
    defaults: Defaults = field(default_factory=Defaults)
    shorts: ShortsConfig = field(default_factory=ShortsConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    rotation: RotationConfig = field(default_factory=RotationConfig)
    tag: TagConfig = field(default_factory=TagConfig)
    covers: CoversConfig = field(default_factory=CoversConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    warnings: tuple[str, ...] = ()
    local_keys: tuple[str, ...] = ()       # what config.local.yaml set, as dotted names (for `doctor`)

    @property
    def beats_dir(self) -> Path:
        return self.root / "beats"

    @property
    def client_secret_path(self) -> Path:
        return self.root / "client_secret.json"

    @property
    def token_path(self) -> Path:
        return self.root / "token.json"

    @property
    def tag_path(self) -> Path | None:
        """The producer tag file, or None when no tag is configured."""
        return self.root / self.tag.file if self.tag.file else None

    @property
    def covers_dir(self) -> Path | None:
        """The cover pool folder, or None when there is no pool."""
        return self.root / self.covers.folder if self.covers.folder else None


def find_root(start: Path | None = None) -> Path:
    """
    The project root is the folder that holds config.yaml:
    $BEATPUB_HOME, else the current folder or one of its parents, else the folder this
    package was installed from (`pip install -e .`), so `beatpub` works from anywhere.
    """
    env = os.environ.get("BEATPUB_HOME")
    if env:
        root = Path(env).expanduser()
        if not (root / CONFIG_NAME).is_file():
            raise ConfigError(f"BEATPUB_HOME is set to {root}, but there is no {CONFIG_NAME} in it")
        return root.resolve()
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG_NAME).is_file():
            return folder
    package_parent = Path(__file__).resolve().parent.parent
    if (package_parent / CONFIG_NAME).is_file():
        return package_parent
    raise ConfigError(f"{CONFIG_NAME} not found: run beatpub from the project folder (or set BEATPUB_HOME)")


def _typed(data: dict[str, Any], key: str, kind: type | tuple[type, ...], default: Any, where: str = "") -> Any:
    value = data.get(key)
    if value is None:
        return default
    if isinstance(value, bool) and kind is not bool:      # bool is an int in Python; don't accept it as one
        raise ConfigError(f"{CONFIG_NAME}: {where}{key} must not be true/false")
    if not isinstance(value, kind):
        wanted = "true or false" if kind is bool else "a number" if kind == (int, float) else "text"
        raise ConfigError(f"{CONFIG_NAME}: {where}{key} must be {wanted} (got {value!r})")
    return value


def _names(data: dict[str, Any], key: str, where: str) -> tuple[str, ...]:
    """A YAML list of names; a single name is accepted as a one-item list."""
    value = data.get(key)
    if value is None or value == "":
        return ()
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list) or any(isinstance(v, (dict, list, bool)) for v in value):
        raise ConfigError(f"{CONFIG_NAME}: {where}{key} must be a list like [\"Dro Kenji\", \"Juice WRLD\"]")
    return tuple(str(v).strip() for v in value if v is not None and str(v).strip())


def parse_defaults(raw: Any) -> tuple[Defaults, list[str]]:
    if raw is None:
        return Defaults(), []
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_NAME}: defaults must be a block of indented `key: value` lines")
    known = {f.name for f in fields(Defaults)}
    warnings = [f"{CONFIG_NAME}: unknown key 'defaults.{k}' (ignored)" for k in raw if k not in known]
    return Defaults(
        type_beat=_names(raw, "type_beat", "defaults."),
        similar=_names(raw, "similar", "defaults."),
        mood=_names(raw, "mood", "defaults."),
        free=_typed(raw, "free", bool, True, "defaults."),
        tags_extra=_names(raw, "tags_extra", "defaults."),
        playlist=str(_typed(raw, "playlist", str, "", "defaults.")).strip(),
    ), warnings


def parse_schedule(raw: Any) -> tuple[ScheduleConfig, list[str]]:
    if raw is None:
        return ScheduleConfig(), []
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_NAME}: schedule must be a block of indented `key: value` lines")
    known = {f.name for f in fields(ScheduleConfig)}
    warnings = [f"{CONFIG_NAME}: unknown key 'schedule.{k}' (ignored)" for k in raw if k not in known]
    value = raw.get("time", "18:00")
    if isinstance(value, int) and not isinstance(value, bool):   # YAML reads an unquoted 18:00 as the number 1080
        value = f"{value // 60:02d}:{value % 60:02d}"
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip()) if isinstance(value, str) else None
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ConfigError(f"{CONFIG_NAME}: schedule.time must be a time like \"18:00\" (got {raw.get('time')!r})")
    every = _typed(raw, "every_days", int, 1, "schedule.")
    if every < 1:
        raise ConfigError(f"{CONFIG_NAME}: schedule.every_days must be 1 or more")
    return ScheduleConfig(enabled=_typed(raw, "enabled", bool, False, "schedule."),
                          time=f"{int(match[1]):02d}:{match[2]}", every_days=every), warnings


def _block(data: dict[str, Any], key: str, kind: type) -> tuple[dict[str, Any], list[str]]:
    """A nested `key:` block of config.yaml and the warnings for keys it does not know."""
    raw = data.get(key)
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_NAME}: {key} must be a block of indented `key: value` lines")
    known = {f.name for f in fields(kind)}
    return raw, [f"{CONFIG_NAME}: unknown key '{key}.{k}' (ignored)" for k in raw if k not in known]


def parse_rotation(data: dict[str, Any]) -> tuple[RotationConfig, list[str]]:
    raw, warnings = _block(data, "rotation", RotationConfig)
    pairs_raw = raw.get("pairs") or []
    example = 'rotation.pairs must be a list of artist lists like [["Dro Kenji", "Juice WRLD"], ["Polo G", "Lil Durk"]]'
    if not isinstance(pairs_raw, list):
        raise ConfigError(f"{CONFIG_NAME}: {example}")
    pairs = []
    for item in pairs_raw:
        if not isinstance(item, list):
            raise ConfigError(f"{CONFIG_NAME}: {example}")
        names = _names({"pairs": item}, "pairs", "rotation.")
        if not names:
            raise ConfigError(f"{CONFIG_NAME}: rotation.pairs has an empty entry")
        pairs.append(names)
    return RotationConfig(pairs=tuple(pairs),
                          similar_from_pool=_typed(raw, "similar_from_pool", bool, False, "rotation.")), warnings


def parse_tag(data: dict[str, Any]) -> tuple[TagConfig, list[str]]:
    raw, warnings = _block(data, "tag", TagConfig)
    every = float(_typed(raw, "every_seconds", (int, float), 30.0, "tag."))
    if every <= 0:
        raise ConfigError(f"{CONFIG_NAME}: tag.every_seconds must be more than 0")
    gain = float(_typed(raw, "gain_db", (int, float), -3.0, "tag."))
    if not -60 <= gain <= 12:
        raise ConfigError(f"{CONFIG_NAME}: tag.gain_db must be between -60 and 12 (got {gain:g})")
    apply_to = _names(raw, "apply_to", "tag.") if "apply_to" in raw else TAG_OUTPUTS
    apply_to = tuple(name.lower() for name in apply_to)
    unknown = [name for name in apply_to if name not in TAG_OUTPUTS]
    if unknown:
        raise ConfigError(f"{CONFIG_NAME}: tag.apply_to may list {', '.join(TAG_OUTPUTS)} (got {', '.join(unknown)})")
    position = str(_typed(raw, "short_position", str, "middle", "tag.")).strip().lower()
    if position not in SHORT_TAG_POSITIONS:
        raise ConfigError(f"{CONFIG_NAME}: tag.short_position must be one of {', '.join(SHORT_TAG_POSITIONS)} "
                          f"(got {position!r})")
    return TagConfig(file=str(_typed(raw, "file", str, "", "tag.")).strip(),
                     at_start=_typed(raw, "at_start", bool, True, "tag."),
                     every_seconds=every, gain_db=gain, apply_to=apply_to, short_position=position), warnings


def parse_config(data: Any, root: Path) -> Config:
    """Validate the parsed YAML of config.yaml. Unknown keys become warnings, not errors."""
    if not isinstance(data, dict):
        raise ConfigError(f"{CONFIG_NAME} must be a list of `key: value` lines")
    known = {f.name for f in fields(Config)} - {"root", "warnings", "local_keys"}
    warnings = [f"{CONFIG_NAME}: unknown key '{k}' (ignored)" for k in data if k not in known]

    artist = str(_typed(data, "artist", str, "")).strip()
    if not artist:
        raise ConfigError(f"{CONFIG_NAME}: artist is required (your producer name)")

    privacy = str(_typed(data, "privacy_default", str, "private")).strip().lower()
    if privacy not in PRIVACY_VALUES:
        raise ConfigError(f"{CONFIG_NAME}: privacy_default must be one of {', '.join(PRIVACY_VALUES)} (got {privacy!r})")
    audit_passed = _typed(data, "audit_passed", bool, False)
    if privacy != "private" and not audit_passed:
        warnings.append(f"{CONFIG_NAME}: privacy_default is {privacy} but audit_passed is false — "
                        "YouTube forces every upload to private until the API audit passes")

    defaults, defaults_warnings = parse_defaults(data.get("defaults"))
    warnings += defaults_warnings

    schedule, schedule_warnings = parse_schedule(data.get("schedule"))
    warnings += schedule_warnings

    raw_shorts = data.get("shorts") or {}
    if not isinstance(raw_shorts, dict):
        raise ConfigError(f"{CONFIG_NAME}: shorts must be a block of indented `key: value` lines")
    shorts_known = {f.name for f in fields(ShortsConfig)}
    warnings += [f"{CONFIG_NAME}: unknown key 'shorts.{k}' (ignored)" for k in raw_shorts if k not in shorts_known]
    offset = float(_typed(raw_shorts, "publish_offset_hours", (int, float), 2.0, "shorts."))
    if offset < 0:
        raise ConfigError(f"{CONFIG_NAME}: shorts.publish_offset_hours must be 0 or more")
    shorts = ShortsConfig(
        enabled=_typed(raw_shorts, "enabled", bool, True, "shorts."),
        playlist=str(_typed(raw_shorts, "playlist", str, "", "shorts.")).strip(),
        publish_offset_hours=offset,
    )

    rotation, rotation_warnings = parse_rotation(data)
    tag, tag_warnings = parse_tag(data)
    raw_covers, covers_warnings = _block(data, "covers", CoversConfig)
    covers = CoversConfig(folder=str(_typed(raw_covers, "folder", str, "", "covers.")).strip())
    raw_report, report_warnings = _block(data, "report", ReportConfig)
    report_days = _typed(raw_report, "days", int, 7, "report.")
    if report_days < 1:
        raise ConfigError(f"{CONFIG_NAME}: report.days must be 1 or more")
    report = ReportConfig(email_to=str(_typed(raw_report, "email_to", str, "", "report.")).strip(),
                          smtp_user=str(_typed(raw_report, "smtp_user", str, "", "report.")).strip(),
                          days=report_days)
    warnings += rotation_warnings + tag_warnings + covers_warnings + report_warnings

    category = data.get("category_id", "10")              # `category_id: 10` without quotes is fine too
    if isinstance(category, bool) or not str(category).strip().isdigit():
        raise ConfigError(f"{CONFIG_NAME}: category_id must be a number like \"10\" (got {category!r})")

    return Config(
        root=root,
        artist=artist,
        beat_store_url=str(_typed(data, "beat_store_url", str, "")).strip(),
        contact_email=str(_typed(data, "contact_email", str, "")).strip(),
        socials=str(_typed(data, "socials", str, "")).strip(),
        privacy_default=privacy,
        audit_passed=audit_passed,
        playlist_default=str(_typed(data, "playlist_default", str, "")).strip(),
        notify_subscribers=_typed(data, "notify_subscribers", bool, True),
        category_id=str(category).strip(),
        default_language=str(_typed(data, "default_language", str, "en")).strip() or "en",
        ai_model=str(_typed(data, "ai_model", str, "")).strip(),
        defaults=defaults,
        shorts=shorts,
        schedule=schedule,
        rotation=rotation,
        tag=tag,
        covers=covers,
        report=report,
        warnings=tuple(warnings),
    )


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{path} not found") from None
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from None


def merge_local(base: dict[str, Any], local: dict[str, Any], where: str = "") -> tuple[dict[str, Any], list[str]]:
    """
    `base` with the values of `local` laid over it, and the dotted names of what was set.
    Blocks are merged key by key; anything else (also a list) replaces the value; an empty
    value in `local` changes nothing.
    """
    merged, names = dict(base), []
    for key, value in local.items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key], inner = merge_local(merged[key], value, f"{where}{key}.")
            names += inner
        else:
            merged[key] = value
            names.append(f"{where}{key}")
    return merged, names


def load_config(root: Path | None = None) -> Config:
    """config.yaml, with config.local.yaml (when there is one) laid over it."""
    root = root or find_root()
    data = _read_yaml(root / CONFIG_NAME)
    names: list[str] = []
    local_path = root / LOCAL_NAME
    if local_path.is_file():
        local = _read_yaml(local_path)
        if local is not None and not isinstance(local, dict):
            raise ConfigError(f"{LOCAL_NAME} must be a list of `key: value` lines, like {CONFIG_NAME}")
        if local and isinstance(data, dict):
            data, names = merge_local(data, local)
    return replace(parse_config(data, root), local_keys=tuple(names))
