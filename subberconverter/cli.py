"""subberconverter-cli: the converter without a window."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import SUBBER_URL, __version__, core


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="subberconverter-cli",
        description="Extract the audio of videos into small FLAC files, ready to upload to Subber.",
        epilog=f"SubberConverter is a companion to Subber: {SUBBER_URL}",
    )
    p.add_argument("files", nargs="+", type=Path, metavar="FILE")
    p.add_argument("-l", "--list", action="store_true", help="list the audio tracks and convert nothing")
    p.add_argument("-t", "--track", type=int, action="append", metavar="INDEX",
                   help="stream index of the track, as --list shows it; repeat for several "
                        "(default: the file's default track, commentaries aside)")
    p.add_argument("-a", "--language", metavar="LANG",
                   help="pick the track in this language when there is one, such as jpn, eng or ko")
    p.add_argument("-c", "--channels", choices=core.CHANNEL_MODES,
                   help="default: center when the track has a center channel, else downmix")
    p.add_argument("-m", "--mode", choices=core.OUTPUT_MODES, default="standard",
                   help="standard: 16 kHz mono (default). source: the source's sample rate, for vocal separation")
    p.add_argument("-o", "--output-dir", type=Path, metavar="FOLDER", help="default: next to each source")
    p.add_argument("-y", "--overwrite", action="store_true", help="replace existing output files without asking")
    p.add_argument("--version", action="version", version=f"subberconverter {__version__}")
    return p


def _print_tracks(info: core.MediaInfo, language: str | None) -> None:
    picked = core.pick_track(info, language)
    for t in info.tracks:
        flags = " (default)" if t.default else ""
        print(f"  {'*' if t is picked else ' '} {t.index}: {t.describe()}{flags}")


def _choose_tracks(info: core.MediaInfo, wanted: list[int] | None, language: str | None) -> list[core.AudioTrack]:
    if wanted:
        return [info.track(i) for i in dict.fromkeys(wanted)]
    picked = core.pick_track(info, language)
    if len(core.candidates(info, language)) > 1:
        print("  Several audio tracks:")
        _print_tracks(info, language)
        if sys.stdin.isatty():
            while True:
                answer = input(f"  Track to extract [{picked.index}]: ").strip()
                if not answer:
                    break
                try:
                    return [info.track(int(answer))]
                except (ValueError, core.MediaError):
                    print("  Type one of the indexes above.")
        print(f"  Using track {picked.index}. Choose another with --track or --language.")
    return [picked]


def _may_write(output: Path, overwrite: bool) -> bool:
    if overwrite or not output.exists():
        return True
    if sys.stdin.isatty():
        return input(f"  {output} exists. Replace it? [y/N] ").strip().lower() in ("y", "yes")
    return False


def _convert(path: Path, args, written: set[Path]) -> bool:
    info = core.probe_source(path)
    tracks = _choose_tracks(info, args.track, args.language)
    ok = True
    for track in tracks:
        output = core.output_path(info.path, args.output_dir, track if len(tracks) > 1 else None).absolute()
        if output in written:
            raise core.MediaError(f"{output.name} was already written from another file in this run")
        if not _may_write(output, args.overwrite):
            print(f"  Skipped: {output} exists (use --overwrite to replace it)", file=sys.stderr)
            ok = False
            continue
        print(f"  Track {track.index}: {track.describe()}")
        show = None
        if sys.stderr.isatty():
            show = lambda f: print(f"\r  {f:4.0%}", end="", file=sys.stderr, flush=True)
        try:
            r = core.convert(info.path, output, track_index=track.index, channel_mode=args.channels,
                             mode=args.mode, overwrite=True, on_progress=show)
        finally:
            if show:
                print("\r      \r", end="", file=sys.stderr)
        written.add(output)
        print(f"  {r.path} ({core.format_size(r.size)}, {core.format_duration(r.duration)})")
        for w in r.warnings:
            print(f"  Warning: {w}", file=sys.stderr)
    return ok


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    failed = False
    written: set[Path] = set()
    for path in args.files:
        print(path.name)
        try:
            if args.list:
                _print_tracks(core.probe_source(path), args.language)
            elif not _convert(path, args, written):
                failed = True
        except (core.MediaError, OSError) as e:
            print(f"  Error: {e}", file=sys.stderr)
            failed = True
        except (KeyboardInterrupt, EOFError):
            print("\nCancelled", file=sys.stderr)
            return 130
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
