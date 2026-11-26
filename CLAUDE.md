# BeatPub — project spec for Claude Code

BeatPub turns a finished beat (an audio file + a cover photo + a few lines of metadata)
into a 1080p YouTube video **and** a vertical YouTube Short, and publishes both to the
owner's channel with titles, descriptions and tags in the channel's house style. One
command per beat, with one approval step before anything leaves the machine.

Owner: Bruno (producer name **CapryBeats**). Beats are exported from FL Studio as WAV or
MP3 and are named like `Tuesday Night 160 Bpm A#m @caprybeats @sinfulyts @1parkerhill` —
title, BPM, key and @handles (the owner's own handle plus co-producers) live in the file
name, and the owner does not want to rename files. Cover photos come straight from a phone
(portrait, EXIF-rotated, JPG or PNG) — handle that.

## Scope

**Phase 1:** render — audio + cover → `video.mp4` (16:9), `beat.mp3` (tagged), `thumb.jpg`,
and `short.mp4` (9:16, the beat's best 30 s).
**Phase 2:** YouTube — learn the channel's existing titles/descriptions/tags, draft new ones
from templates, upload the video (thumbnail + playlist), then upload the Short with a link
to the video, log both.
**Phase 3 (later, NOT now):** BeatStars upload. Do not build it. What exists is the loop
around the owner's manual upload: `beatpub pack` gathers the files and texts for the
BeatStars form, `beatpub relink` brings the beat's link back into `meta.yaml`
(`beatstars_url`) and the YouTube descriptions. Nothing talks to BeatStars.

Also: `beatpub report` — a weekly overview, printed or mailed to the owner.

YouTube only. No Instagram, no TikTok. Non-goals: GUI, a daemon, stems, multiple channels,
anything cloud-hosted.

## Hard constraints

- Must run on Windows (owner's machine; PowerShell; user folder contains non-ASCII
  characters — use `pathlib`, never `shell=True`, open files with `encoding="utf-8"`) and
  macOS. Python 3.11+. ffmpeg/ffprobe found on PATH; fail with a one-line install hint if
  not.
- Nothing is uploaded without an approved draft (`out/draft.yaml` with `approved: true`)
  unless `--yes` is passed. `--dry-run` must work on every command and print exactly what
  would be sent.
- Secrets (`client_secret.json`, `token.json`, `report_password.txt`) live in the project
  root, are gitignored, and are never printed.
- `config.local.yaml` (project root, gitignored, optional) is laid over `config.yaml` by
  `load_config`: nested blocks are merged key by key, any other value (also a list) replaces
  the one in `config.yaml`, an empty value changes nothing; the result is validated as one
  config. Personal values — `report.email_to`, `report.smtp_user` — live there and are not
  in the committed `config.yaml`. `doctor` lists the keys it sets.
- Nothing already on YouTube is changed, with one exception: `relink` rewrites a
  description to add the beat's link, after showing the change and asking (unless `--yes`).
- **Until the YouTube API compliance audit passes, every upload is forced to private by
  YouTube regardless of what we send.** `config.yaml` → `privacy_default: private`.
  Print a reminder when a non-private status is requested while `audit_passed: false`.

## Stack

`typer` (CLI) · `rich` (output) · `Pillow` (frames) · `numpy` (section picker) · `mutagen`
(ID3) · `PyYAML` · `Jinja2` (templates) · `google-api-python-client` +
`google-auth-oauthlib` (YouTube) · `tzdata` (Windows needs it for zoneinfo) · `pytest`.
Optional: `anthropic` for `draft --ai`. Package with `pyproject.toml`, console script
`beatpub`. Use a venv (`.venv/`).

## Repo layout

```
beatpub/
  CLAUDE.md                 this file
  README.md                 install + usage (you write it; keep it short and current)
  pyproject.toml
  config.yaml               owner-editable settings (already filled with the owner's links)
  config.local.yaml         this machine's overrides of config.yaml, e.g. the report's mail addresses (gitignored)
  .gitignore
  beatpub/
    __init__.py
    cli.py                  typer app: new, render, learn, draft, approve, upload, thumbnail, run, auth, doctor, short, stats, queue, clean, report, pack, relink
    config.py               load/validate config.yaml (+ config.local.yaml laid over it)
    meta.py                 beats/<slug>/meta.yaml + the file-name parser + input discovery
    render.py               16:9 frame, thumbnail, ffmpeg video, mp3 + tags   (port of scripts/render.py)
    short.py                9:16 frame, section picker, ffmpeg short            (port of scripts/short.py)
    drafting.py             titles/descriptions/tags from templates (+ optional AI)
    youtube.py              OAuth, learn, upload, thumbnail, playlist, stats
    log.py                  published.csv
    schedule.py             the scheduling chain: next free slot, queue; finding beat and month folders
    rotation.py             the artist rotation: which pair a beat's draft gets
    audiotag.py             the producer tag: positions, the numpy tag track, the amix + limiter filter
    report.py               `beatpub report`: contents, text + HTML, Gmail SMTP, the schtasks command
    beatstars.py            `pack` (out/beatstars/) and `relink` (meta.yaml line, description patch)
  assets/
    tag.wav                 the owner's producer tag (media: gitignored)
  covers/                   the cover pool; covers/used/ holds the pictures already given to a beat
  scripts/
    render.py               TESTED reference implementation of the video step — read it first
    short.py                TESTED reference implementation of the Short step
  templates/
    title.txt               Jinja2 — the channel's title pattern (already in house style)
    description.txt         Jinja2 — the channel's description pattern
    tags.yaml               tag pools copied from the channel's best videos
    short_title.txt         Jinja2
    short_description.txt   Jinja2
    learned/                written by `beatpub learn` (gitignored)
  beats/
    _example/meta.yaml      the schema, as an example
    <month>/<slug>/         optional: one level of grouping, e.g. 2027-01/03-tuesday-night (slug "2027-01/03-tuesday-night")
    <slug>/                 one folder per beat:
      <any name>.wav|mp3    input (first *.wav, else *.mp3/*.flac/*.aiff); title/BPM/key/@handles parsed from the name
      <any name>.jpg|png    input (first *.jpg/*.jpeg/*.png/*.webp; HEIC → clear error); none → taken from covers/
      meta.yaml             input (optional for render; needed for draft — it holds type_beat)
      out/                  everything generated: frame.png thumb.jpg artwork.jpg video.mp4 beat.mp3
                            short.mp4 short_frame.png short_cover.jpg short_pick.json
                            draft.yaml publish.json short_draft.yaml short_publish.json
                            pair.json (the title artists the draft was written with, and where they came from)
                            beatstars/ (written by `beatpub pack`: beat.mp3, the source audio, the cover, info.txt)
  docs/
    SETUP_WINDOWS.md        the owner's walkthrough
    YOUTUBE_API_SETUP.md    Google Cloud + audit walkthrough (owner reads this, you don't need to)
    privacy-policy.md, terms.md, evidence/   audit material
  published.csv             append-only log of what went out (videos and shorts)
  report_password.txt       the Gmail app password for `report --send` (gitignored)
```

## `meta.yaml` schema

```yaml
title: "Ran Away"                # DEFAULTS to the file name's title (parse_beat_name)
bpm: 142                         # default from the file name
key: "F minor"                   # default from the file name
collabs: ["sinfulyts"]           # default: @handles in the file name minus the owner's own
type_beat: ["Dro Kenji", "Juice WRLD"]   # ordered; title says "Dro Kenji x Juice WRLD Vibes"; empty = the rotation's next pair
similar: ["Shaun Sloan", "Polo G"]       # same-lane artists: tags only; empty = the rest of the rotation pool
mood: ["melodic"]                # feeds tags; optional
free: true                       # "(FREE)" prefix and free hashtags ("free …" tags stay either way)
beatstars_url: ""                # the beat's own bsta.rs link → "Purchase:" line; empty = no Purchase line
playlist: ""                     # playlist NAME on the channel; falls back to config.playlist_default
publish: ""                      # "" (= next free slot when config.schedule.enabled), private, unlisted, public, or an ISO datetime
tags_extra: []                   # added after the base tags, before the similar artists
text_overlay: false              # title/credit on the 16:9 frame
zoom: false                      # slow zoom on the 16:9 video
video_layout: fit                # fit = full height, uncropped (default) | fill = cropped to 16:9
video_margin: 0                  # fraction of the height to leave around the picture (fit only)
short: true                      # false = no Short for this beat
short_start: ""                  # force the section start ("1:04" or 64); empty = loudest bar-aligned window
short_length: 30                 # seconds, rounded to whole bars; ≤ 180
short_layout: fill               # fill | wide | card
short_text: false                # true = title + credit written on the picture
short_wave: false                # true = moving waveform across the lower part
hook_text: ""                    # optional one line under the picture
short_publish: ""                # like publish; empty = config.shorts.publish_offset_hours after the video
```

**Channel defaults.** The owner uses the same moods and tags for every video and only the
beat and the artists change, so `config.yaml` has a `defaults:` block (`type_beat`,
`similar`, `mood`, `free`, `tags_extra`, `playlist`; the owner sets `mood: ["melodic",
"pain"]` and leaves the artists to the rotation). Resolution order for every meta key:
value in `meta.yaml` if present and non-empty → the artist rotation (`type_beat`, `similar`)
→ `config.defaults` → the file name (title, bpm, key, collabs) → built-in default.
`beatpub new` therefore writes a `meta.yaml` that holds only what it read from the file
name, with the channel defaults shown as comments so the owner sees what will be used and
can override one line when a beat is different. A beat folder with no `meta.yaml` at all is
still valid: `beatpub run <slug>` works on file name + rotation + defaults alone.

**Artist rotation.** `config.yaml` → `rotation: {pairs: [[a, b], …], similar_from_pool}`.
Each new draft takes the next pair round-robin: `pairs[n % len(pairs)]`, where n = the
number of other beats holding a rotation pair — drafted beat folders (`out/pair.json` with
`source: rotation`) and video rows in `published.csv` with `pair_from: rotation` (so a
deleted beat folder still counts), one per slug. A beat whose `meta.yaml` sets `type_beat`
keeps that, holds no pair and is skipped in the count. The pair is written to
`out/pair.json` when the draft is written and reused on every later draft of that beat
(also with `--force`) while it is still in `rotation.pairs`; a dry run writes nothing, and
a `--folder` dry run hands out consecutive pairs in memory. With `similar_from_pool: true`
every artist of the pool (all pairs, deduped, in order) that is not in the beat's
`type_beat` becomes `similar` unless `meta.yaml` sets `similar`. The pair is printed by
`draft`, logged in `publish.json` and `published.csv` (`artist_pair`, `pair_from` =
rotation | meta | defaults), shown in `queue` (plus "the next new draft gets …") and
grouped in `stats`.

Validation: `title` (from meta or the file name) and `type_beat` (from meta, the
rotation or `config.defaults`, ≥1) required for `draft`; `bpm` 40–300; `publish` datetime must be in the future and implies `private` +
`publishAt`. Unknown keys → warning, not error. The file-name convention is
`parse_beat_name()` / `find_inputs()` in `scripts/render.py` — port them into `meta.py`
and keep their unit cases (handles, `142bpm`, `C#min`, underscores, key before BPM, no
info at all). `beatpub new <slug>` writes `meta.yaml` prefilled from the audio file
already in the folder. Credit line everywhere = `"prod. " + " x ".join([artist] + collabs)`;
ID3 TPE1 = the same.

## Commands

```
beatpub new <slug> [--title ...]        create beats/<slug>/meta.yaml, prefilled from the audio file name
beatpub render <slug> [--force]         → out/frame.png thumb.jpg artwork.jpg video.mp4 beat.mp3
beatpub short render <slug> [--force]   → out/short.mp4 short_cover.jpg short_pick.json
beatpub learn [--max 50]                pull own channel's videos → templates/learned/examples.json
beatpub draft <slug> [--ai] [--force]   → out/draft.yaml (title, description, tags, privacy, playlist) + out/short_draft.yaml
beatpub approve <slug>                  opens both drafts in $EDITOR / prints them; sets approved: true
beatpub upload <slug> [--yes] [--dry-run]         video + thumbnail + playlist → out/publish.json
beatpub short upload <slug> [--yes] [--dry-run]   the Short, description carries the video URL → out/short_publish.json
beatpub thumbnail <slug> [--force] [--dry-run]    set the thumbnails of an already-uploaded video and Short again
beatpub run <slug> [--yes] [--ai] [--no-short]    render → short render → draft → (approve unless --yes) → upload → short upload
beatpub auth [--revoke]                 OAuth login; stores token.json
beatpub stats [--days 30]               views/likes/comments per published video and Short → stats.csv
beatpub queue                           every beat folder: publish date/time + status, sorted by date; flags duplicates/gaps
beatpub clean <slug> | --folder X | --all [--dry-run]   uploaded beats only: delete video.mp4 short.mp4 frame.png
                                        short_frame.png beat.mp3 artwork.jpg from out/, print the space freed
beatpub report [--send] [--days N] [--dry-run]    the last report.days days: uploads + numbers, totals, queue, artist pairs
beatpub report --set-password | --schedule        store the Gmail app password | register the weekly Windows task
beatpub pack <slug> [--force] [--dry-run]         → out/beatstars/: beat.mp3, the source audio, the cover, info.txt
beatpub relink <slug> <url> [--yes] [--dry-run]   beatstars_url → meta.yaml; Purchase line → uploaded descriptions / drafts
beatpub doctor                          checks ffmpeg, ffprobe, client_secret.json, token, config, tag, cover pool, report mail
```

`run`, `render`, `short render`, `draft`, `approve`, `upload` and `short upload` take
`--folder <month>` instead of a slug: every beat in `beats/<month>/` in name order.
Completely uploaded beats are skipped; a "no" at an approve question moves on to the next
beat; an error stops the batch (a re-run continues there). Within a batch the chain hands
out consecutive slots in that order even though the drafts are not approved yet. A folder
under `beats/` is a month folder when it has no audio file, `meta.yaml` or `out/` of its
own and at least one sub-folder. "Uploaded" for skipping and `clean` = `publish.json`
exists, and `short_publish.json` too unless the beat gets no Short.

All commands are idempotent: skip work whose outputs are newer than their inputs unless
`--force`. `upload` / `short upload` refuse to run twice for the same slug if the matching
`publish.json` exists (unless `--force`, which is a new upload, not an update).

## Render spec — video (phase 1)

`scripts/render.py` is tested and correct. Port it into `beatpub/render.py` as functions
(`build_frame`, `make_thumbnail`, `encode_video`, `encode_mp3`, `tag_mp3`, `verify`) and keep
behaviour identical. Keep `scripts/render.py` runnable on its own.

- Frame: 1920×1080, saved as PNG (an RGB source makes ffmpeg produce limited-range
  yuv420p; a JPEG source produced full-range `yuvj420p` on the owner's ffmpeg 8).
  Background = cover scaled to fill, Gaussian blur 40, darkened 45%. Foreground = cover
  scaled UP or DOWN (never `Image.thumbnail`, which only shrinks — a 720×900 phone
  picture must still fill the frame) to the full frame height for a portrait, full width
  for a landscape, centred, no margin (`video_margin` adds one; `video_layout: fill`
  crops to 16:9 instead). `ImageOps.exif_transpose` first (phone photos). Alpha →
  flattened on black. Optional text overlay bottom-left with a dark gradient behind it.
- Thumbnail: the same frame at 1280×720 JPEG, re-saved at lower quality until < 2 MB.
- Artwork for ID3: the cover itself, max 1400 px on the long side, JPEG q90.
- Video (static):
  `ffmpeg -y -loop 1 -framerate 30 -i frame.png -i <audio> -map 0:v -map 1:a
   -c:v libx264 -preset medium -tune stillimage -crf 20 -pix_fmt yuv420p -r 30
   -c:a aac -b:a 384k -ar 48000 -movflags +faststart -t <duration> -shortest video.mp4`
- Video (zoom): render the frame at 3840×2160 and use
  `zoompan=z='1+0.08*on/N':d=N:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1920x1080:fps=30,format=yuv420p`
  with N = round(duration × fps). Slower; keep it opt-in.
- MP3: `ffmpeg -i <audio> -vn -c:a libmp3lame -b:a 320k beat.mp3` — unless the source is
  already MP3, in which case copy it unchanged (no second lossy pass; print a one-line
  note that WAV is better). Then ID3v2.3 via mutagen: TIT2 title, TPE1 credit, TBPM,
  TKEY, TDRC year, COMM = beatstars_url if set, APIC = artwork.jpg. Never touch the source.
- Verify with ffprobe: 1920×1080, yuv420p (accept yuvj420p with a printed note), |video
  duration − audio duration| < 0.5 s. Non-zero exit on mismatch.
- **Producer tag** (`beatpub/audiotag.py`; package only, the stand-alone scripts do not have
  it). `config.yaml` → `tag: {file, at_start, every_seconds, gain_db, apply_to: [video,
  short, mp3], short_position}`; no block or `file: ""` = no tag (the owner has `at_start:
  false`). Positions = 0 s when `at_start`, then
  `k × every_seconds`, kept only where `position + tag length ≤ duration` (never past the
  end of the beat). The tag is decoded by ffmpeg to float32 stereo at the beat's sample
  rate (a mono tag is doubled in numpy, not by ffmpeg, which would turn it down 3 dB),
  placed on a silent numpy track of the beat's length at `gain_db`, written as a 16-bit WAV
  work file (`out/tag_track.wav`, deleted after the render) and mixed over the beat by
  ffmpeg: `[beat]aformat=sample_fmts=fltp:channel_layouts=stereo[beat];[track]aformat=…[tag];
  [beat][tag]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.966051:level=disabled`
  — amix leaves the beat's level alone, and the limiter behind it (ceiling −0.3 dBFS;
  `level=disabled`, or alimiter turns its output back up to 0 dBFS) keeps a beat mastered
  near 0 dB from clipping under the tag. Only tagged outputs get the limiter; an output
  without a tag is the beat as exported. Applied to the outputs in `apply_to`; with `mp3`, an MP3 source is encoded again
  (it can no longer be copied) and the note says so. The source audio file is never
  modified. The tag file and its settings are part of the render fingerprint (only when a
  tag is configured), so changing them re-renders — each output by what it uses: `at_start`
  the video and the MP3, `short_position` the Short. Missing tag file → clear error.
- **Cover pool.** `config.yaml` → `covers: {folder}`. A beat folder that has an audio file
  but no image takes the oldest file (mtime, then name) with an image extension from the
  pool at `render` / `short render`: copied into the beat folder, then the original is
  moved to `<pool>/used/` (numbered if that name exists). A folder with a picture never
  touches the pool; an empty pool is a one-line error and nothing is rendered; `--dry-run`
  names the picture it would take and moves nothing (a `--folder` dry run promises each
  beat a different one).
- Speed note for the README: a 3-minute beat takes ~1–3 min at `-preset medium`;
  `--preset veryfast` is fine for a still image.

## Render spec — Short (phase 1)

`scripts/short.py` is tested. Port it into `beatpub/short.py`; keep it runnable on its own.

- Section: decode to mono 22.05 kHz via ffmpeg pipe, 50 ms RMS frames; candidates start
  on bar lines (`bar = 240/bpm`, from `offset`); window = `short_length` rounded to whole
  bars (30 s @ 142 BPM → 18 bars = 30.42 s); score = mean RMS dB + up to 3 dB bonus when
  the first bar is louder than the bar before (prefers the drop over a loud outro).
  `short_start` forces the start. Without BPM: candidates every 0.5 s, no bonus. Write
  `short_pick.json`.
- Frame 1080×1920 (Pillow), saved as PNG. Layouts (`short_layout`): **fill** (default —
  the photo covers the whole frame, `ImageOps.fit` centred at (0.5, 0.45); dark gradients
  top 0–520 and bottom 1080–1920 only when text is drawn), **wide** (full width uncropped
  on a blurred background), **card** (900×760 card on a blurred background, rounded
  corners, shadow). Text is off by default; `short_text: true` draws the title at y=240
  (84 px, 68 px if > 14 chars) + sub line "prod. {credit} · {bpm} BPM · {key}" and the
  credit at y=1548; `hook_text` draws one line at y=1215 (46 px, wrapped ≤ 900 px). Nothing
  important in the top 220 px, the bottom 320 px or the right 150 px — the Shorts player
  covers them.
- Encode: `-loop 1` frame + `-ss start -t len` audio; `afade` in 0.15 s / out ≤ 0.6 s;
  `format=yuv420p` on the video (explicit RGB → limited-range YUV; never let
  `format=auto` decide); libx264 crf 20, 30 fps, `-g 60 -keyint_min 60 -sc_threshold 0`;
  AAC 128k 48 kHz stereo; `+faststart`. Default = the still picture only. `short_wave:
  true` overlays `showwaves=s=1080x200:mode=cline:rate=30:colors=white@0.85:scale=sqrt`
  at y=1330 (frame converted to rgba first, then `format=yuv420p`).
- Producer tag (when `short` is in `tag.apply_to`): the Short's own tag where
  `tag.short_position` says — `middle` (default: centred, at `(length − tag length) / 2`),
  `start` (0 s) or `none` — independent of `at_start`; plus one every `every_seconds`
  within the clip, counted from its start, same fit rule (with `none` these are the only
  ones); an interval tag that would overlap the Short's own is left out. Mixed with amix
  after the fades, so the tag itself is not faded; the limiter comes last.
- Verify: 1080×1920, h264/yuv420p (accept yuvj420p with a note), aac/48000, duration =
  section ± 0.3 s, ≤ 180 s. `short_cover.jpg` = the still.

## YouTube spec (phase 2)

**Auth.** `InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)` with
`run_local_server(port=0)`; persist to `token.json`; refresh silently; on `RefreshError`
tell the owner to run `beatpub auth` again and print Google's own reason next to the hint
("… (Google says: invalid_grant: Token has been expired or revoked.)" — the `error`,
`error_description` and `error_subtype` of the token endpoint's answer, one line, never
the token), at the silent refresh, in a request and in an upload alike. One scope:
`https://www.googleapis.com/auth/youtube` (covers upload, thumbnails, playlists, list).

**learn.** `channels.list(part=contentDetails, mine=true)` → uploads playlist id →
`playlistItems.list(part=contentDetails, maxResults=50)` (paginate up to `--max`) →
`videos.list(part=snippet,statistics, id=<batch of 50>)`. Save title, description, tags,
publishedAt, viewCount per video to `templates/learned/examples.json`; print a
tag-frequency table and the three most common title shapes, sorted by views. This is the
owner's own channel data; re-run to refresh. The templates already follow the channel's
style (see below); `learn` is for checking and for mining tags of the top videos.

**draft.** Render `templates/title.txt` and `templates/description.txt` (Jinja2) with
meta + config; build tags from `templates/tags.yaml` in this order: `per_artist` for each
`type_beat`, `per_mood` for each `mood`, `base`, `tags_extra` — deduped case-insensitively
and trimmed from the end to the limit — and then `per_similar` for each `similar`, one tag
at a time as long as it still fits, so the similar artists only fill the space that is left
(a tag that does not fit is passed over for a shorter one; they are not reported as
dropped). The "free …" tags stay in even when `free` is false (the owner markets every
beat with them; `free` only switches the "(FREE)" title prefix and the free hashtags).
YouTube's limits:
- title ≤ 100 chars (trim the type-beat list first, then the title, never mid-word);
  description ≤ 5000; neither may contain `<` or `>`
- tags: total ≤ 500 chars where commas between tags count and any tag containing a
  space is counted as if wrapped in quotes (that is how YouTube counts) — drop from the
  end of the priority list until it fits
- `keyword_line` = the final tag list joined with ", " (the "(TAGS)" block in the
  description, as on the channel)
**Scheduling chain.** `config.yaml` → `schedule: {enabled, time: "HH:MM" local, every_days}`.
When `meta.publish` is empty and `schedule.enabled` is true, `draft` assigns the next free
slot: the later of tomorrow and (the latest publish date used by any other beat's approved
video draft or any video row in `published.csv`) + `every_days`, at `schedule.time`, local
time zone → `privacy: private` + `publish_at`. The Short follows by
`shorts.publish_offset_hours` as usual and never pushes the chain. An explicit `publish:`
wins. The slot is printed by `draft` and in the approve box. `beatpub queue` lists every
beat folder (status new / rendered / drafted / approved / uploaded) sorted by date and
flags duplicates, gaps and beats closer than `every_days`, from today on.

Write `out/draft.yaml`: `title, description, tags, privacy, publish_at, playlist,
category_id, approved: false`. Also write `out/short_draft.yaml` from `short_title.txt`
and `short_description.txt` with `youtube_url` left as a placeholder (`{youtube_url}`)
that `short upload` fills in after the video exists; Short tags = the first 10 of the
video's tags + "shorts". Print both with rich. `--ai`: send meta + the learned examples
(if present) + the template output to the Claude API (official `anthropic` SDK, model and
key from config/env — a pay-as-you-go API key, separate from the owner's claude.ai
subscription) and ask for a title, description and tag list in the same style; still
write `approved: false`. If the key is missing, fall back to the template draft and say so.

**upload.** `videos.insert(part="snippet,status", notifySubscribers=config)` with
resumable `MediaFileUpload(video.mp4, mimetype="video/mp4", chunksize=8 MiB)`; loop on
`next_chunk()`; retry with exponential backoff (max 10) on HttpError 500/502/503/504 and
on socket/httplib2 errors; show a progress bar. Body:

```json
{"snippet": {"title": ..., "description": ..., "tags": [...], "categoryId": "10",
             "defaultLanguage": "en"},
 "status":  {"privacyStatus": "private|unlisted|public", "publishAt": "<RFC3339, only with private>",
             "selfDeclaredMadeForKids": false, "license": "youtube",
             "embeddable": true, "publicStatsViewable": true}}
```

Then wait until `videos.list(part=processingDetails)` reports `processingStatus: succeeded`
(poll every 10 s, at most 10 min — YouTube answers 403 to a thumbnail for a video it is still
processing), then `thumbnails.set(videoId, media image/jpeg)` with `out/thumb.jpg` (a refusal
is retried twice, 20 s apart; after that the owner is told to run `beatpub thumbnail <slug>`), then resolve the
playlist name via `playlists.list(part=snippet, mine=true)` (paginate) and
`playlistItems.insert`. Each follow-up step is best-effort: log the failure, keep the
video. Write `out/publish.json` (`videoId, url, title, privacy, publishAt, uploadedAt,
thumbnail_ok, playlist_ok`) and append a row to `published.csv` (`kind=video`). Print
`https://youtu.be/<id>`.

**short upload.** Same call with `out/short.mp4`; YouTube classifies a vertical video
≤ 3 min as a Short automatically — no "#Shorts" needed in the title (the template puts
`#shorts` in the description anyway). Description = `short_draft.yaml` with
`{youtube_url}` replaced by the video's `https://youtu.be/<id>` (refuse to run before
`publish.json` exists unless `--no-link`). Thumbnail = `short_cover.jpg` (custom
thumbnails on Shorts are accepted by the API; best-effort). Playlist =
`config.shorts.playlist` if set. Privacy/schedule: `short_publish` if set, else the
video's `publishAt` + `config.shorts.publish_offset_hours` (if the video is public now,
the Short is public now too). Write `out/short_publish.json`, log `kind=short`.

**stats.** For every row in `published.csv`: `videos.list(part=statistics,
id=<batch of 50>)` → `viewCount, likeCount, commentCount` → `stats.csv` plus a table
grouped by `kind`, sorted by views, and a "by artist pair" table (videos, views, views per
video, likes, comments, and the same pair's Shorts and their views; best views per video
first; uploads without a logged pair are left out). (That's the "which hook / which look /
which artists work" comparison; `hook_text` and `short_layout` are logged with each Short,
`artist_pair` with every upload. An older `published.csv` gets the new columns added, empty,
the first time a row is appended.)

**report.** `report: {email_to, smtp_user, days}` — `days` in `config.yaml`, the two
addresses in `config.local.yaml`. Rows of `published.csv`
uploaded in the last `days` days (`--days` overrides) with `videos.list(part=statistics)`
numbers: per upload kind (video / Short), title, views, likes, comments and publish date
(`publishAt`; else the upload time when public; else "private (uploaded …)"); totals for
videos, Shorts and all; the queue (`schedule.queue`) from today through its last date,
with artists and chain flags; and the artist-pair table over ALL uploads so far (a week of
uploads is too few to compare pairs). Printed with rich. `--send`: the same as a
multipart mail (plain text + HTML tables, every value escaped) via `smtplib.SMTP
("smtp.gmail.com", 587)` → `starttls()` → `login(report.smtp_user, app password)` →
`send_message`, From `smtp_user`, To `email_to`. The app password is stored by
`report --set-password` (hidden prompt; the spaces Google shows are stripped; anything
that is not then exactly 16 ASCII letters is refused with a message that counts the
characters without repeating them, and nothing is stored) in
`report_password.txt` in the project root — gitignored, chmod 600 off Windows, never
printed, not in any error message. A stored password or `smtp_user` with a non-ASCII
character (smtplib would raise `UnicodeEncodeError`) is refused before anything is sent,
with the hint to run `report --set-password` again. If YouTube cannot be asked (expired login), the
report still prints and is still mailed, with a note in place of the numbers. `--dry-run`
prints the statistics request and who would be mailed; it contacts nobody. `--schedule`
runs `schtasks /Create /TN "BeatPub weekly report" /TR "\"<venv>\Scripts\beatpub.exe\"
report --send" /SC WEEKLY /D MON /ST 09:00 /F` (argument list, no shell; Windows only;
`<venv>` = the folder of `sys.executable`; `/F` replaces an existing task); with
`--dry-run` it only prints that command.

**pack.** `beatpub pack <slug>` → `out/beatstars/`: `out/beat.mp3` (the tagged MP3 — error
with the render hint if it is missing), a copy of the source audio file exactly as exported
(clean, no producer tag; a non-WAV source is copied as it is, with a note), the cover, and
`info.txt` with four lines — `Title:`, `BPM:`, `Key:`, `Tags:` (comma-separated: the tags
of `out/draft.yaml`, else built from the templates). Files that are unchanged (size +
mtime) are not copied again; anything else in that folder is removed; `clean` leaves the
folder alone. Local only: no approval needed.

**relink.** `beatpub relink <slug> <url>`: validate the URL (http/https, no spaces or
`<>`), then (1) write `beatstars_url: "<url>"` into `meta.yaml` by replacing that line
(or switching on the commented one `beatpub new` wrote, keeping its trailing comment),
else appending it, else creating the file — every other line stays byte for byte; (2) for
drafts not uploaded yet, patch their descriptions, keeping edits and `approved`; (3) for
each of video / Short with a `publish.json`: `videos.list(part=snippet, id)` → patch only
the description → show the added line(s) → ask (unless `--yes`; no terminal = refuse) →
`videos.update(part=snippet, body={id, snippet})` where the snippet is the fetched
`title, tags, categoryId, defaultLanguage, defaultAudioLanguage` unchanged plus the new
description (videos.update replaces the snippet, so leaving tags out would delete them).
The patch is template-driven, nothing hard-coded: render the description template without
and with the link; the lines the link adds are inserted next to the same neighbouring
lines in the live text (at the top when those are gone); if the old link — or the
template's link line with any other link — is already there it is replaced; if the new
link is there nothing is sent. `publish.json` gets `beatstars_url` + `relinkedAt`;
`published.csv` is not touched. Each of the two is best-effort; a failure exits 1 and the
command can be run again. `--dry-run` prints the meta line and the GET / PUT it would
send and touches nothing.

Quota (default): 100 `videos.insert` per day in their own bucket, 10,000 units/day for
everything else — never a concern at this volume; no quota code needed beyond clear
error messages.

## Templates (already in the channel's house style — don't redesign them)

The owner's best videos look like this; `templates/` reproduces it exactly:

```
title:        (FREE) Ran Away Type Beat | Dro Kenji x Juice WRLD Vibes
description:  #typebeat #freebeat #freeforprofittypebeat

              Purchase: https://bsta.rs/nUkiAU        ← only when the beat has a beatstars_url;
                                                        without one the line is left out
              My other Beats: https://www.beatstars.com/capry

              IG: https://www.instagram.com/caprybeats/

              (TAGS)
              dro kenji type beat, dro kenji beats, free dro kenji type beat, juice wrld type beat, …
tags:         the same list (≈ 30 tags, ~490/500 chars)
playlist:     (FREE) Type Beats 2025
audience:     not made for kids
```

`config.yaml` holds the owner-specific parts (store URL, socials, playlist), the
channel defaults (moods, free), the artist rotation, the producer tag and the cover pool. `report:` holds the settings of `beatpub report`. Everything owner-specific comes from
`config.yaml` / `meta.yaml`, never hard-coded.

## Edge cases to handle

Portrait/landscape/square covers; PNG with alpha; HEIC (tell the owner to export JPG —
don't add a HEIC dependency); MP3 source (copy, don't re-encode); 24-bit/48 kHz WAV; mono
(encode stereo anyway); beats over 10 minutes; a Short section longer than the beat; `title`
with quotes/emoji; title that exceeds 100 chars after templating; folder and user names
with spaces and non-ASCII characters; ffmpeg missing; stale token; interrupted upload
(resume); running `upload` twice; `publish` datetime in the past; playlist name not found
(warn, skip); `short upload` before `upload`; a tag longer than the beat or the Short (no
tag, one-line note); a mono tag or a mono beat; the tag file missing; a beat mastered at 0 dBFS
under the tag; `at_start: false` with a beat shorter than the interval (no tag, one-line
note); a `config.local.yaml` that is empty, not a mapping or invalid YAML; an empty or missing
cover pool; the same file name twice in `covers/used/`; a rotation pair removed from
`config.yaml` after a beat took it (that beat takes the next pair at its next draft).

## Acceptance tests (must pass before you call a phase done)

Fixtures: generate them, don't commit media. A 60-second WAV with a quiet 8-bar intro and
a loud part from bar 8 at 142 BPM (build it with numpy: quiet sine melody for 8 bars,
kick + bass from bar 8) and a 1200×1600 PNG drawn with Pillow (portrait, like a phone
photo), in a folder named like the owner's files:
`Fixture Beat 142 Bpm Fm @caprybeats @someone.wav`.

Phase 1: `beatpub new` prefills title "Fixture Beat", 142, "F minor", collabs
["someone"]. `beatpub render` → 1920×1080 yuv420p mp4, duration 60.00 ± 0.1 s,
`+faststart`; thumb.jpg 1280×720 < 2 MB; beat.mp3 320 kbps with TIT2/TPE1/TBPM/TKEY/APIC.
`beatpub short render` picks `start = 8 × 240/142` ± 0.05 s, output 1080×1920, ≤ 180 s,
passes the ffprobe checks; `short_start: "0:47"` and `short_layout: card` work. Second
run without `--force` does nothing. `pytest` covers the file-name parser, meta
validation, title trimming and the tag-length rule (no ffmpeg in unit tests).

Producer tag + cover pool (`tests/test_acceptance_tag.py`): a generated 1 s, 3 kHz tag
(nothing in the fixture beat is near that frequency), `every_seconds: 20`, a pool of two
pictures and a fixture beat folder without one. `beatpub render` takes the older picture
(original now in `covers/used/`); the tag is detected in the decoded sound of `video.mp4`
and `beat.mp3` at 0, 20 and 40 s ± 0.1 s (not at 60) at −3 dB; `short.mp4` has it in the
middle of the clip (14.71 s) and at 20 s, at 0 and 20 s with `short_position: start`, at
20 s only with `none` (the video is not rendered again for that), and the section pick is
unchanged; a full-scale beat mixed with the tag peaks above 1.2 without the limiter and at
−0.3 dBFS with it; the source WAV is byte-identical; no
tag track is left in `out/`; a second run does nothing; `apply_to: [video]` re-renders the
MP3 and the Short without a tag; an MP3 source is tagged too; a missing tag file is a
one-line error. Unit tests cover the positions (beat and Short), the numpy track, the ffmpeg commands, the
rotation (round-robin, wrap-around, own `type_beat` skipped, redraft keeps the pair,
`--folder` dry run, log / queue / stats) and the pool (oldest first, `used/`, empty).

Report, pack, relink (unit tests, fakes for SMTP / schtasks / YouTube): the report's
window, totals, queue-through-last-date and pair table; HTML escaping; SMTP host, port,
STARTTLS, login; the password never appears in output; `--set-password` refuses what is
not 16 ASCII letters; a stored non-ASCII password is an error line, not a traceback; the
addresses come from `config.local.yaml`; the exact schtasks command; `pack`
contents and idempotence; `relink` on real template output — the patched description
equals a fresh draft with the link, a hand-edited description differs by the one line only,
the update body differs from the fetched snippet only in `description`, and the real
google client builds the `videos.update` request.

Phase 2: `beatpub learn` writes examples.json; `beatpub draft` reproduces the house
format above for the example meta and obeys all limits; `beatpub upload --dry-run` and
`beatpub short upload --dry-run` print the full request bodies and never touch the
network; one real `beatpub run <slug>` of the fixture as **private** shows the video in
YouTube Studio with the custom thumbnail, in the right playlist, and the Short with the
video's link in its description; `published.csv` has both rows; `beatpub stats` prints a
table. (The owner needs that real run for the audit evidence — make it easy to
screen-record.)

## Build order

1. Scaffold: pyproject, package, `doctor`, `config.py`, `meta.py` (incl. the file-name
   parser), `new`, `.gitignore`.
2. `render` by porting `scripts/render.py`; `short render` by porting `scripts/short.py`;
   acceptance test 1.
3. `templates/`, `drafting.py`, `draft`, `approve`; unit tests.
4. `youtube.py`: `auth`, `learn`.
5. `upload`, `short upload` (+thumbnail, playlist, log), `run`, `stats`.
6. README: install (ffmpeg via winget / brew), first-run steps pointing at
   `docs/YOUTUBE_API_SETUP.md`, the per-beat workflow in 5 lines.

Work one step at a time, run it, then move on. Keep functions small, typed, and free of
global state. Ask before adding any dependency not listed above.
