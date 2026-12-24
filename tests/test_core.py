"""The acceptance tests of the Subber spec, on media made with ffmpeg.

Standard library only, so they also run inside the Flatpak:
    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import re
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from subberconverter import cli, core

_encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
VCODEC = ["-c:v", "libx264" if " libx264 " in _encoders else "mpeg2video"]


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True)


def video(seconds):
    return ["-f", "lavfi", "-i", f"testsrc=duration={seconds}:rate=25:size=320x240"]


def tone(freq, seconds):
    return ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}"]


def measure(path, audio_filter):
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-af", audio_filter,
                           "-f", "null", "-"], capture_output=True, text=True).stderr


def max_volume(path):
    value = re.search(r"max_volume: (-?[\d.]+|-inf) dB", measure(path, "volumedetect")).group(1)
    return float(value.replace("-inf", "-200"))


def first_sound(path):
    out = measure(path, "silencedetect=noise=-50dB:d=0.1")
    starts = re.findall(r"silence_start: (-?[\d.]+)", out)
    ends = re.findall(r"silence_end: ([\d.]+)", out)
    return float(ends[0]) if starts and abs(float(starts[0])) < 0.01 and ends else 0.0


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.m = d = Path(tmp.name)
        ff(*video(20), *tone(440, 20), "-ac", 2, *VCODEC, "-c:a", "aac", d / "t1.mp4")
        ff(*video(20), *tone(440, 20), *tone(660, 20), "-filter_complex",
           "[1]pan=5.1(side)|FL=c0|FR=c0|FC=c0|LFE=c0|SL=c0|SR=c0[eng];[2]pan=5.1(side)|FC=c0[jpn]",
           "-map", 0, "-map", "[eng]", "-map", "[jpn]", *VCODEC, "-c:a", "ac3",
           "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn", d / "t2.mkv")
        ff(*video(10), *tone(440, 10), "-filter_complex", "[1]pan=5.1(side)|FL=c0|FR=c0|SL=c0|SR=c0[a]",
           "-map", 0, "-map", "[a]", *VCODEC, "-c:a", "ac3", d / "t2b.mkv")
        ff(*video(5), *tone(300, 5), *tone(500, 5), *tone(700, 5),
           "-map", 0, "-map", 1, "-map", 2, "-map", 3, *VCODEC, "-c:a", "aac",
           "-metadata:s:a:0", "language=jpn", "-metadata:s:a:0", "title=Director commentary",
           "-metadata:s:a:1", "language=jpn", "-metadata:s:a:2", "language=eng", d / "t2c.mkv")
        for ext in ("mkv", "mp4"):  # in MP4 the delay is an edit list
            ff(*video(10), "-itsoffset", 0.5, *tone(1000, 9.5), *VCODEC, "-c:a", "aac", d / f"t3.{ext}")
        ff("-i", d / "t3.mkv", "-c", "copy", d / "t3.ts")
        ff(*tone(440, 8), "-ac", 2, "-c:a", "aac", d / "t4.m4a")
        ff(*tone(440, 8), "-ac", 2, "-c:a", "flac", d / "t4.mka")
        ff(*video(3), *VCODEC, d / "t5.mp4")
        ff(*video(10), *tone(440, 5), *VCODEC, "-c:a", "aac", d / "short.mkv")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def convert(self, name, output="out.subber.flac", **kw):
        return core.convert(self.m / name, self.out / output, **kw)

    def test_1_stereo_mp4(self):
        seen = []
        r = self.convert("t1.mp4", on_progress=seen.append)
        self.assertEqual((r.sample_rate, r.channels, r.warnings), (16000, 1, []))
        self.assertAlmostEqual(r.duration, 20, delta=0.2)
        self.assertGreater(seen[-1], 0.95)
        tags = core.probe(r.path).tags
        self.assertEqual(tags["SUBBER_SOURCE_FILENAME"], "t1.mp4")
        self.assertEqual(tags["SUBBER_CHANNEL_MODE"], "downmix")
        self.assertRegex(tags["SUBBER_CONVERTER"], r"^subberconverter \d")

    def test_2_chosen_language_and_center(self):
        track = core.pick_track(core.probe(self.m / "t2.mkv"), "ja")
        r = self.convert("t2.mkv", track_index=track.index)
        tags = core.probe(r.path).tags
        self.assertEqual((tags["SUBBER_TRACK_INDEX"], tags["SUBBER_TRACK_LANGUAGE"], tags["SUBBER_CHANNEL_MODE"]),
                         ("2", "jpn", "center"))
        self.assertGreater(max_volume(r.path), -20)

    def test_2b_center_is_fc(self):
        self.assertLess(max_volume(self.convert("t2b.mkv", "c.flac", channel_mode="center").path), -60)
        self.assertGreater(max_volume(self.convert("t2b.mkv", "d.flac", channel_mode="downmix").path), -20)

    def test_2c_commentary_skipped(self):
        info = core.probe(self.m / "t2c.mkv")
        self.assertEqual(core.pick_track(info).index, 2)
        self.assertEqual([t.index for t in core.candidates(info)], [2, 3])
        self.assertEqual([t.index for t in core.candidates(info, "jpn")], [2])

    def test_no_language_is_preferred(self):
        def track(index, language, default=False, title=""):
            return core.AudioTrack(index, "aac", 2, "stereo", 48000, language, title, default, 0.0)

        def pick(language, *tracks):
            return core.pick_track(core.MediaInfo(Path("x"), 0, 1, list(tracks)), language).index

        two = track(1, "eng"), track(2, "jpn")
        self.assertEqual(pick(None, *two), 1)
        self.assertEqual(pick(None, track(1, "jpn"), track(2, "kor", True)), 2)
        self.assertEqual(pick("ja", *two), 2)
        self.assertEqual(pick("kor", *two), 1)  # not in the file
        self.assertEqual(pick("fr", track(1, "eng", True), track(2, "fre")), 2)
        self.assertEqual(pick("por", track(1, "eng", True), track(2, "pt-BR")), 2)
        self.assertEqual(pick(None, track(1, "eng", True, "Commentary"), track(2, "eng")), 2)
        self.assertEqual(pick(None, track(1, "eng", True, "Commentary")), 1)

    def test_3_audio_delay(self):
        for name in ("t3.mkv", "t3.ts", "t3.mp4"):
            with self.subTest(name):
                r = self.convert(name, name + ".flac")
                self.assertTrue(450 <= r.offset_ms <= 510, r.offset_ms)
                self.assertAlmostEqual(first_sound(r.path), 0.5, delta=0.03)
                self.assertAlmostEqual(r.duration, 10, delta=0.1)

    def test_3_source_quality(self):
        r = self.convert("t3.mkv", mode="source")
        self.assertEqual((r.sample_rate, r.channels), (44100, 1))
        self.assertAlmostEqual(first_sound(r.path), 0.5, delta=0.03)
        self.assertEqual(self.convert("t1.mp4", "s.flac", mode="source").channels, 2)

    def test_4_audio_only(self):
        for name in ("t4.m4a", "t4.mka"):
            with self.subTest(name):
                r = self.convert(name, name + ".flac")
                self.assertAlmostEqual(r.duration, 8, delta=0.1)
                self.assertEqual(first_sound(r.path), 0)

    def test_5_no_audio(self):
        with self.assertRaisesRegex(core.MediaError, "no audio"):
            self.convert("t5.mp4")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_6_no_silent_overwrite(self):
        old = self.out / "out.subber.flac"
        old.write_bytes(b"keep me")
        with self.assertRaises(FileExistsError):
            self.convert("t1.mp4")
        self.assertEqual(old.read_bytes(), b"keep me")
        self.convert("t1.mp4", overwrite=True)
        self.assertEqual(core.probe(old).tracks[0].codec, "flac")

    def test_failure_and_cancel_keep_the_old_file(self):
        old = self.out / "out.subber.flac"
        old.write_bytes(b"keep me")
        stop = threading.Event()
        stop.set()
        with self.assertRaises(core.Cancelled):
            self.convert("t1.mp4", overwrite=True, cancel=stop)
        with mock.patch.object(core, "validate", side_effect=core.MediaError("bad")):
            with self.assertRaises(core.MediaError):
                self.convert("t1.mp4", overwrite=True)
        self.assertEqual([(p.name, p.read_bytes()) for p in self.out.iterdir()], [(old.name, b"keep me")])

    def test_short_track_is_a_warning(self):
        self.assertEqual(len(self.convert("short.mkv").warnings), 1)

    def test_refusals(self):
        with self.assertRaisesRegex(core.MediaError, "cannot be extracted"):
            self.convert("t1.mp4", channel_mode="center")
        r = self.convert("t4.m4a")
        with self.assertRaisesRegex(core.MediaError, "already converted"):
            core.convert(r.path, self.out / "again.flac")
        text = self.out / "notes.txt"
        text.write_text("not a video")
        with self.assertRaisesRegex(core.MediaError, "not a video"):
            core.probe(text)

    def test_names(self):
        source = Path("/v/My Film (2024).mkv")
        track = core.probe(self.m / "t2.mkv").tracks[1]
        self.assertEqual(core.output_path(source), Path("/v/My Film (2024).subber.flac"))
        self.assertEqual(core.output_path(source, Path("/o"), track), Path("/o/My Film (2024).jpn-2.subber.flac"))

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", io.StringIO()):
            code = cli.main([str(a) for a in args])
        return code, out.getvalue() + err.getvalue()

    def test_cli(self):
        odd = self.out / "a:b 映画.mkv"
        odd.write_bytes((self.m / "t2.mkv").read_bytes())
        self.assertEqual(self.cli(odd, self.m / "t1.mp4", "-o", self.out)[0], 0)
        self.assertEqual(core.probe(self.out / "a:b 映画.subber.flac").tags["SUBBER_SOURCE_FILENAME"], odd.name)
        self.assertTrue((self.out / "t1.subber.flac").exists())
        code, text = self.cli(odd)
        self.assertEqual(code, 1)
        self.assertIn("Skipped", text)
        self.assertEqual(self.cli(odd, "-y", "-a", "ja")[0], 0)
        self.assertEqual(core.probe(self.out / "a:b 映画.subber.flac").tags["SUBBER_TRACK_LANGUAGE"], "jpn")
        self.assertEqual(self.cli(odd, "-t", 1, "-t", 2)[0], 0)
        self.assertTrue((self.out / "a:b 映画.eng-1.subber.flac").exists())
        # one bad file does not stop the others, and t3.mkv/t3.ts cannot overwrite each other
        code, text = self.cli(self.m / "t5.mp4", self.m / "t3.mkv", self.m / "t3.ts", "-y", "-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("no audio track", text)
        self.assertIn("already written from another file", text)
        self.assertEqual(core.probe(self.out / "t3.subber.flac").tags["SUBBER_SOURCE_FILENAME"], "t3.mkv")


if __name__ == "__main__":
    unittest.main()
