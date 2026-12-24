"""Probe a video, extract one audio track to a Subber FLAC, validate it.

The rules are those of docs/subberconverter-spec.md in the Subber repository,
and follow Subber's own app/media.py. One differs: the spec prefers a Japanese
track, and here no language is preferred unless the user names one. Standard
library only; ffmpeg and ffprobe do the media work.
"""

from __future__ import annotations

import datetime as _dt
import functools
import json
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

SUBBER_FORMAT = "1"
STANDARD_RATE = 16000
CHANNEL_MODES = ("center", "downmix", "left", "right")
OUTPUT_MODES = ("standard", "source")
OUTPUT_SUFFIX = ".subber.flac"

# ffmpeg's default layout per channel count, for streams that report none.
_DEFAULT_LAYOUT = {1: "mono", 2: "stereo", 3: "2.1", 4: "4.0", 5: "5.0(side)", 6: "5.1(side)", 7: "6.1", 8: "7.1"}

# Files tag one language in several ways: ISO 639-1, 639-2/B (MKV) and 639-2/T (MP4).
_LANGUAGE_ALIASES = {
    "ar": "ara", "de": "deu", "ger": "deu", "en": "eng", "es": "spa", "fr": "fra", "fre": "fra", "hi": "hin",
    "id": "ind", "it": "ita", "ja": "jpn", "ko": "kor", "ms": "msa", "may": "msa", "nl": "nld", "dut": "nld",
    "pl": "pol", "pt": "por", "ru": "rus", "th": "tha", "tl": "tgl", "tr": "tur", "vi": "vie",
    "zh": "zho", "chi": "zho",
}

# SUBBER_TRACK_TITLE is left out: ffmpeg drops empty tags.
REQUIRED_TAGS = (
    "SUBBER_FORMAT", "SUBBER_MODE", "SUBBER_SOURCE_FILENAME", "SUBBER_SOURCE_DURATION",
    "SUBBER_TRACK_INDEX", "SUBBER_TRACK_LANGUAGE", "SUBBER_TRACK_CODEC", "SUBBER_TRACK_LAYOUT",
    "SUBBER_CHANNEL_MODE", "SUBBER_OFFSET_MS", "SUBBER_CONVERTER", "SUBBER_CREATED",
)


class MediaError(RuntimeError):
    """A problem to show to the user as it is."""


class Cancelled(Exception):
    pass


@dataclass
class AudioTrack:
    index: int  # absolute stream index, for -map 0:<index>
    codec: str
    channels: int
    layout: str
    sample_rate: int
    language: str  # "und" when missing
    title: str
    default: bool
    start_time: float

    @property
    def has_center(self) -> bool:
        return self.channels >= 3 and "FC" in _layout_table().get(self.layout, ())

    @property
    def is_commentary(self) -> bool:
        return "commentary" in self.title.lower()

    @property
    def channel_modes(self) -> tuple[str, ...]:
        """The channel modes this track can be extracted with, the default first."""
        if self.channels < 2:
            return ("downmix",)
        if self.has_center:
            return CHANNEL_MODES
        return ("downmix", "left", "right")

    def describe(self) -> str:
        parts = [self.language, self.title, self.codec, self.layout or f"{self.channels} ch"]
        return " · ".join(p for p in parts if p)


@dataclass
class MediaInfo:
    path: Path
    start_time: float  # container start, the origin of the timeline
    duration: float
    tracks: list[AudioTrack]
    tags: dict[str, str] = field(default_factory=dict)  # keys upper-cased

    def track(self, index: int) -> AudioTrack:
        for t in self.tracks:
            if t.index == index:
                return t
        raise MediaError(f"{self.path.name} has no audio track with index {index}")


@dataclass
class Result:
    path: Path
    sample_rate: int
    channels: int
    offset_ms: float
    duration: float
    size: int
    warnings: list[str]


# ---------------------------------------------------------------- probing

def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise MediaError(f"{cmd[0]} was not found. Install ffmpeg to use SubberConverter.") from None


@functools.lru_cache(maxsize=1)
def _layout_table() -> dict[str, tuple[str, ...]]:
    """Layout name -> channel names, from `ffmpeg -layouts`."""
    table: dict[str, tuple[str, ...]] = {}
    started = False
    for line in _run(["ffmpeg", "-hide_banner", "-layouts"]).stdout.splitlines():
        if line.startswith("Standard channel layouts"):
            started = True
            continue
        parts = line.split()
        if started and len(parts) == 2 and parts[0] != "NAME":
            table[parts[0]] = tuple(parts[1].split("+"))
    return table


def _float(value) -> float:
    """ffprobe writes N/A, or nothing, for what it does not know."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def probe(path: str | Path) -> MediaInfo:
    path = Path(path).absolute()  # absolute, so "a:b.mkv" or "-x.mkv" is never a protocol or a flag
    if not path.is_file():
        raise MediaError(f"File not found: {path}")
    r = _run(["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", str(path)])
    if r.returncode != 0:
        raise MediaError(f"{path.name} is not a video or audio file ffmpeg can read")
    data = json.loads(r.stdout)
    fmt = data.get("format", {})

    tracks = []
    for s in data.get("streams", []):
        if s.get("codec_type") != "audio":
            continue
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        channels = int(s.get("channels") or 0)
        tracks.append(AudioTrack(
            index=int(s["index"]),
            codec=s.get("codec_name", "unknown"),
            channels=channels,
            layout=s.get("channel_layout") or _DEFAULT_LAYOUT.get(channels, f"{channels} channels"),
            sample_rate=int(_float(s.get("sample_rate"))),
            language=tags.get("language") or "und",
            title=tags.get("title") or "",
            default=bool((s.get("disposition") or {}).get("default")),
            start_time=_float(s.get("start_time")),
        ))
    return MediaInfo(
        path=path,
        start_time=_float(fmt.get("start_time")),
        duration=_float(fmt.get("duration")),
        tracks=tracks,
        tags={k.upper(): v for k, v in (fmt.get("tags") or {}).items()},
    )


def probe_source(path: str | Path) -> MediaInfo:
    """Probe a file to convert, refusing what cannot or need not be converted."""
    info = probe(path)
    if "SUBBER_FORMAT" in info.tags:
        raise MediaError(f"{info.path.name} is already converted. Upload it to Subber as it is.")
    if not info.tracks:
        raise MediaError(f"{info.path.name} has no audio track")
    return info


# ---------------------------------------------------------------- decisions

def normalize_language(tag: str) -> str:
    """One name per language: ja and jpn are jpn, pt-BR is por."""
    tag = re.split(r"[-_]", tag.strip().lower())[0]
    return _LANGUAGE_ALIASES.get(tag, tag)


def candidates(info: MediaInfo, language: str | None = None) -> list[AudioTrack]:
    """The tracks to pick from; more than one means the user should check the choice.

    Commentaries are left out, and so are other languages when the file has the wanted one.
    """
    tracks = [t for t in info.tracks if not t.is_commentary] or info.tracks
    if language:
        wanted = normalize_language(language)
        tracks = [t for t in tracks if normalize_language(t.language) == wanted] or tracks
    return tracks


def pick_track(info: MediaInfo, language: str | None = None) -> AudioTrack:
    """The default one of the candidates, else the first."""
    if not info.tracks:
        raise MediaError(f"{info.path.name} has no audio track")
    tracks = candidates(info, language)
    return next((t for t in tracks if t.default), tracks[0])


def output_path(source: Path, folder: Path | None = None, track: AudioTrack | None = None) -> Path:
    """Where the output goes. Pass `track` when several tracks of one video are exported."""
    name = source.stem
    if track is not None:
        language = re.sub(r"[^A-Za-z0-9-]", "", track.language) or "und"
        name += f".{language}-{track.index}"
    return (folder or source.parent) / (name + OUTPUT_SUFFIX)


def build_filter(track: AudioTrack, channel_mode: str, mode: str, offset_samples: int) -> tuple[str, int, int]:
    """Return (filtergraph, output sample rate, output channels)."""
    if channel_mode not in CHANNEL_MODES:
        raise MediaError(f"Unknown channel mode: {channel_mode}")
    if mode not in OUTPUT_MODES:
        raise MediaError(f"Unknown output mode: {mode}")
    if channel_mode not in track.channel_modes:
        raise MediaError(f"Track {track.index} ({track.layout}) cannot be extracted as “{channel_mode}”")

    channels = 1
    if channel_mode == "downmix":
        if mode == "source" and track.channels >= 2:
            channels = 2
        steps = [f"aformat=channel_layouts={'stereo' if channels == 2 else 'mono'}"]
    else:
        steps = ["pan=mono|c0=" + {"center": "FC", "left": "FL", "right": "FR"}[channel_mode]]

    rate = track.sample_rate
    if mode == "standard":
        rate = STANDARD_RATE
        steps.append(f"aresample={rate}")
    if offset_samples > 0:
        steps.append(f"adelay=delays={offset_samples}S:all=1")
    return ",".join(steps), rate, channels


# ---------------------------------------------------------------- conversion

def convert(
    source: str | Path,
    output: str | Path,
    *,
    track_index: int | None = None,
    channel_mode: str | None = None,
    mode: str = "standard",
    overwrite: bool = False,
    on_progress: Callable[[float], None] | None = None,
    cancel: threading.Event | None = None,
) -> Result:
    """Extract one track to `output`. The output only appears once it is complete and valid."""
    output = Path(output).absolute()
    if output.exists() and not overwrite:
        raise FileExistsError(f"{output} already exists")
    info = probe_source(source)
    track = info.track(track_index) if track_index is not None else pick_track(info)
    channel_mode = channel_mode or track.channel_modes[0]

    warnings = []
    offset = track.start_time - info.start_time
    if offset < 0:
        warnings.append(f"The track starts {-offset:.3f} s before the video; no silence was added.")
        offset = 0.0
    offset_samples = round(offset * (STANDARD_RATE if mode == "standard" else track.sample_rate))
    graph, rate, channels = build_filter(track, channel_mode, mode, offset_samples)
    offset_ms = offset_samples * 1000 / rate if rate else 0.0

    tags = {
        "SUBBER_FORMAT": SUBBER_FORMAT,
        "SUBBER_MODE": mode,
        "SUBBER_SOURCE_FILENAME": info.path.name,
        "SUBBER_SOURCE_DURATION": f"{info.duration:.3f}",
        "SUBBER_TRACK_INDEX": str(track.index),
        "SUBBER_TRACK_LANGUAGE": track.language,
        "SUBBER_TRACK_TITLE": track.title,
        "SUBBER_TRACK_CODEC": track.codec,
        "SUBBER_TRACK_LAYOUT": track.layout,
        "SUBBER_CHANNEL_MODE": channel_mode,
        "SUBBER_OFFSET_MS": f"{offset_ms:.3f}",
        "SUBBER_CONVERTER": f"subberconverter {__version__}",
        "SUBBER_CREATED": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        # A name of its own in the same folder, so nothing of the user's is touched
        # and the final rename is atomic.
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".subberconverter-",
                                         suffix=".part", delete=False) as f:
            part = Path(f.name)
        part.chmod(0o644)
    except OSError as e:
        raise MediaError(f"Cannot write to {output.parent}: {e.strerror}. Choose another folder.") from None

    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-y",
        "-i", str(info.path),
        "-map", f"0:{track.index}", "-vn", "-sn", "-dn", "-map_metadata", "-1",
        "-af", graph,
        "-ar", str(rate), "-ac", str(channels), "-sample_fmt", "s16", "-c:a", "flac",
    ]
    for key, value in tags.items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd += ["-f", "flac", str(part)]

    try:
        _run_ffmpeg(cmd, info.duration, on_progress, cancel)
        out, more = validate(part, rate=rate, channels=channels, source_duration=info.duration)
        size = part.stat().st_size
        if output.exists() and not overwrite:  # it appeared while ffmpeg was working
            raise FileExistsError(f"{output} already exists")
        try:
            part.replace(output)
        except OSError as e:
            raise MediaError(f"Cannot write {output.name}: {e.strerror}") from None
    finally:
        part.unlink(missing_ok=True)
    return Result(output, rate, channels, offset_ms, out.duration, size, warnings + more)


def _run_ffmpeg(cmd, duration, on_progress, cancel) -> None:
    # stderr goes to a file: a pipe nobody reads would fill up on a damaged source.
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, text=True)
        except FileNotFoundError:
            raise MediaError("ffmpeg was not found. Install it to use SubberConverter.") from None
        try:
            for line in proc.stdout:
                if cancel is not None and cancel.is_set():
                    raise Cancelled
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and on_progress and duration > 0:
                    on_progress(min(1.0, max(0.0, _float(value) / 1e6 / duration)))
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        if cancel is not None and cancel.is_set():
            raise Cancelled
        if code != 0:
            err.seek(0)
            message = err.read().decode("utf-8", "replace").strip()
            raise MediaError(f"ffmpeg failed: {message[-1000:] or f'exit code {code}'}")


def validate(path: Path, *, rate: int, channels: int, source_duration: float) -> tuple[MediaInfo, list[str]]:
    """Raise MediaError on a broken output; return its info and any soft warnings."""
    info = probe(path)
    if len(info.tracks) != 1:
        raise MediaError("The output does not have exactly one audio stream")
    t = info.tracks[0]
    if (t.codec, t.sample_rate, t.channels) != ("flac", rate, channels):
        raise MediaError(f"The output is {t.codec} {t.sample_rate} Hz {t.channels} ch, "
                         f"expected flac {rate} Hz {channels} ch")
    r = _run(["ffprobe", "-v", "error", "-show_entries", "stream=sample_fmt,bits_per_raw_sample",
              "-of", "json", str(path)])
    s = json.loads(r.stdout)["streams"][0]
    if s.get("sample_fmt") != "s16" and str(s.get("bits_per_raw_sample")) != "16":
        raise MediaError("The output is not 16-bit")
    missing = [k for k in REQUIRED_TAGS if k not in info.tags]
    if missing:
        raise MediaError(f"The output is missing tags: {', '.join(missing)}")
    warnings = []
    if source_duration and abs(info.duration - source_duration) > 2.0:
        warnings.append(f"The audio is {format_duration(info.duration)} long but the video is "
                        f"{format_duration(source_duration)}. The track may simply be shorter.")
    return info, warnings


# ---------------------------------------------------------------- display

def format_duration(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def format_size(size: int) -> str:
    return f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, round(size / 1e3))} kB"
