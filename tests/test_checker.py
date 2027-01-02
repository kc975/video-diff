"""Tests of the measurements that came from shorts-qa. Its own repository tests them in more depth."""
import json
import random
import re
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from video_diff import checker, decode, measure, pictures, tools  # noqa: E402
from video_diff.compare import judge  # noqa: E402
from video_diff.scene_align import Moment as SceneMoment  # noqa: E402

CUTS = "negate=enable='lt(mod(t,4),2)'"  # flips the colours every 2 seconds, like a hard cut
BRIGHT = "testsrc2=size=1080x1920:rate=30:duration=6,eq=brightness=0.3"


def ffmpeg(*words):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, words)], check=True)


def box(where, when="1", color="0x161616"):
    return f"drawbox={where}:color={color}:t=fill:enable='{when}'"


class Measurements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.work = Path(folder.name).resolve()
        cls.good = cls.make("good.mp4")

    @classmethod
    def make(cls, name, size="1080x1920", video=CUTS, sound="anull", picture=None, seconds=8):
        path = cls.work / name
        ffmpeg("-f", "lavfi", "-i", picture or f"testsrc2=size={size}:rate=10:duration={seconds}",
               "-f", "lavfi", "-i", f"sine=duration={seconds}", "-af", sound, "-c:a", "aac",
               "-vf", video, "-c:v", "mpeg4", "-q:v", "3", path)
        return path

    def assert_found(self, video, **expected):
        """Every check that is not named in `expected` must be fine. Return the data of all checks."""
        report = checker.check(video)
        found = {c["id"]: c["status"] for c in report["checks"] if c["status"] not in ("PASS", "INFO")}
        self.assertEqual(found, expected, report)
        return {c["id"]: c["data"] for c in report["checks"]}

    def test_good_videos_of_any_shape(self):
        self.assert_found(self.good)
        for size in ("1920x1080", "1080x1080", "640x360"):
            with self.subTest(size):
                video = self.make(f"{size}.mp4", size)
                self.assert_found(video)
                self.assertEqual("{width}x{height}".format(**checker.check(video)), size)

    def test_bars_in_a_tall_and_a_wide_video(self):
        tall = self.make("letter.mp4", video=f"{CUTS},scale=1080:608,pad=1080:1920:-1:-1:black,setsar=1")
        self.assertEqual(self.assert_found(tall, black_bars="FAIL")["black_bars"]["side"], "top and bottom")
        wide = self.make("pillar.mp4", "1440x1080", video=f"{CUTS},pad=1920:1080:-1:-1:black")
        self.assertEqual(self.assert_found(wide, black_bars="FAIL")["black_bars"]["side"], "left and right")

    def test_picture_on_a_black_background_is_not_called_bars(self):
        card = self.make("card.mp4", video=f"{CUTS},scale=720:720,pad=1080:1920:-1:-1:black,setsar=1")
        self.assertFalse(self.assert_found(card, black_bars="WARN")["black_bars"]["certain"])

    def test_sound(self):
        gap = self.assert_found(self.make("gap.mp4", sound="volume=enable='between(t,3,5)':volume=0"), dead_air="WARN")
        self.assertAlmostEqual(gap["dead_air"]["gaps"][0][0], 3, delta=0.25)
        self.assert_found(self.make("early.mp4", sound="atrim=end=5"), dead_air="WARN")
        self.assert_found(self.make("mute.mp4", sound="volume=0.002"), loudness="FAIL", dead_air="SKIP")
        self.assert_found(self.make("loud.mp4", sound="volume=40"), loudness="WARN")

    def test_frozen_picture_and_picture_that_ends_early(self):
        frozen = self.assert_found(self.make("photo.mp4", video="loop=loop=-1:size=1,trim=end=8"), frozen_picture="WARN")
        self.assertAlmostEqual(frozen["frozen_picture"]["stretches"][0][1], 8, delta=0.25)
        self.assert_found(self.make("lost.mp4", video=f"{CUTS},trim=end=5"), duration="WARN")

    def test_strips_and_flicker(self):
        clean = self.make("clean.mp4", picture=BRIGHT, video="null", seconds=6)
        self.assert_found(clean)
        strip = self.make("strip.mp4", picture=BRIGHT, video=box("y=1584:w=iw:h=336", "between(t,1.99,3.99)"), seconds=6)
        self.assertEqual(list(self.assert_found(strip, glitches="WARN")["glitches"]["strips"]), ["bottom"])
        blinks = "+".join(f"eq(n,{n})" for n in (90, 92, 93, 95, 97))
        slab = self.make("slab.mp4", picture=BRIGHT, video=box("w=650:h=900", blinks, "black"), seconds=6)
        self.assertEqual(len(self.assert_found(slab, glitches="WARN")["glitches"]["slabs"]), 1)
        # Compared with the clean video, both are new, and going back fixes them.
        clean, strip, slab = map(measure.measure, (clean, strip, slab))
        result = judge(clean, strip)
        self.assertEqual((result["status"], result["verdict"]),
                         ("warn", "Worth a look: there is an empty dark strip at the bottom of the picture from 0:02 to 0:04."))
        self.assertEqual([p["id"] for p in judge(clean, slab)["groups"]["new"]], ["flicker"])
        self.assertEqual([p["id"] for p in judge(slab, clean)["groups"]["fixed"]], ["flicker"])

    def test_black_at_the_end_runs_only_as_far_as_the_picture(self):
        """Sound can go on after the picture, and not every file says how long its picture lasts."""
        def black(name, start, sound=5, late=0, untagged=False):  # 4 seconds of picture, black from `start` on
            path = self.work / name
            ffmpeg("-itsoffset", late, "-f", "lavfi", "-i",
                   f"testsrc2=s=180x320:r=20:d=4,{box('w=iw:h=ih', f'gte(t,{start})', 'black')}",
                   "-f", "lavfi", "-i", f"sine=duration={sound}", "-c:v", "libx264", "-preset", "ultrafast",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", path)
            if untagged:  # Matroska's note of how long the picture is, under a name nobody looks for
                path.write_bytes(path.read_bytes().replace(b"DURATION", b"XURATION"))
            return measure.measure(path)["black"]
        for case, name, options in (("FLV never says", "tail.flv", {}), ("FLV, sound ends with it", "tail.flv", {"sound": 4}),
                                    ("MKV", "tail.mkv", {}), ("MKV that does not say", "tail.mkv", {"untagged": True}),
                                    ("MKV that starts late", "tail.mkv", {"late": 1}), ("MP4", "tail.mp4", {})):
            with self.subTest(case):
                (start, end), = black(name, 3, **options)  # a full second, to the end of the last picture
                self.assertAlmostEqual(start, 3.0, delta=0.051)
                self.assertAlmostEqual(end, 4.0, delta=0.051)
                self.assertGreaterEqual(round(end - start, 2), 1.0)
                self.assertEqual(black(name, 3.7, **options), [])  # 0.3 seconds, however long the sound goes on

    def test_gradual_fade_out_at_the_end_is_not_called_black(self):
        """A dark scene fading smoothly out over its last second is a fade, while a 1 s flat black tail fails."""
        def dark_ui(name, fade_start, fade_dur, audio=6):
            path = self.work / name
            ffmpeg("-f", "lavfi", "-i", "color=c=0x1e1e1e:s=180x320:r=30:d=6",
                   "-f", "lavfi", "-i", f"sine=duration={audio}",
                   "-vf", f"drawbox=x=20:y=40:w=140:h=160:color=0x383838:t=fill,fade=t=out:st={fade_start}:d={fade_dur}",
                   "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", path)
            return measure.measure(path)["problems"]
        # Gradual fade-outs (even with longer sound) must not fail as black or almost_black.
        for name, start, dur, audio in (("fade-1s.mp4", 5.0, 1.0, 6), ("fade-1.5s.mp4", 4.5, 1.5, 6),
                                        ("fade-long-sound.mp4", 4.5, 1.5, 7)):
            with self.subTest(name):
                found = dark_ui(name, start, dur, audio)
                self.assertNotIn("black", found)
                self.assertNotIn("almost_black", found)
        # A 0.5 s fade followed by a full 1.0 s flat black tail must still fail.
        found = dark_ui("fade-then-black.mp4", 4.5, 0.5, 6)
        self.assertIn("black", found)

    def test_valid_one_to_three_frame_clips_are_not_damaged(self):
        for ext in ("mp4", "mkv", "flv"):
            for frames in (1, 2, 3):
                for fps in (10, 24, 30, 60):
                    with self.subTest((ext, frames, fps)):
                        path = self.work / f"valid_{frames}f_{fps}r.{ext}"
                        ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=160x120:r={fps},trim=end_frame={frames}",
                               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "1",
                               *(["-movflags", "faststart"] if ext == "mp4" else []), path)
                        self.assertNotIn("cutoff", measure.measure(path)["problems"])

    def test_damage_to_short_clips_is_caught(self):
        """Zeroed packets, cut packets, clean FLV packet-boundary cuts and 10 fps damaged last frames all fail."""
        for fps, ext in ((30, "mp4"), (30, "mkv"), (24, "flv"), (10, "mp4"), (10, "mkv"), (10, "flv")):
            src = self.work / f"short_{fps}.{ext}"
            ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=160x120:r={fps},trim=end_frame=3",
                   "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "1",
                   *(["-movflags", "faststart"] if ext == "mp4" else []), src)
            self.assertNotIn("cutoff", measure.measure(src)["problems"])
            raw = src.read_bytes()
            packets = subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pos,size", "-of", "json", str(src)],
                text=True)
            pkts = json.loads(packets)["packets"]
            for kind, idx in (("middle_zero", 1), ("last_zero", 2), ("last_cut", 2), ("boundary", 2), ("corrupt_tail", 2)):
                with self.subTest((fps, ext, kind)):
                    pos, size = int(pkts[idx]["pos"]), int(pkts[idx]["size"])
                    if kind == "boundary":
                        broken = raw[:pos]
                    elif kind == "last_cut":
                        broken = raw[:pos + size // 3]
                    elif kind == "corrupt_tail":
                        tail = pos + size // 3
                        broken = raw[:tail] + bytes(b ^ 0xAA for b in raw[tail:pos + size]) + raw[pos + size:]
                    else:
                        broken = raw[:pos] + bytes(size) + raw[pos + size:]
                    out = self.work / f"short_{fps}_{kind}.{ext}"
                    out.write_bytes(broken)
                    try:
                        problems = measure.measure(out)["problems"]
                        self.assertIn("cutoff", problems, f"{out.name} passed with {problems}")
                    except tools.BadFile:
                        pass  # unreadable damaged file is caught too

        # Clean packet-boundary FLV truncation at 75% and 90% of a 3 s clip must also fail as cutoff.
        flv3 = self.work / "three_sec.flv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=20:d=3",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "1", flv3)
        self.assertNotIn("cutoff", measure.measure(flv3)["problems"])
        flv_raw = flv3.read_bytes()
        flv_pkts = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pos", "-of", "json", str(flv3)],
            text=True))["packets"]
        for share in (0.75, 0.90):
            with self.subTest(("flv_boundary", share)):
                cut = self.work / f"three_sec_{int(share * 100)}.flv"
                cut.write_bytes(flv_raw[:int(flv_pkts[int(len(flv_pkts) * share)]["pos"])])
                self.assertIn("cutoff", measure.measure(cut)["problems"])

    def test_file_that_was_cut_off(self):
        whole, cut = self.work / "whole.mp4", self.work / "cut.mp4"
        ffmpeg("-i", self.good, "-c", "copy", "-movflags", "+faststart", whole)
        self.assert_found(whole)
        cut.write_bytes(whole.read_bytes()[:int(whole.stat().st_size * 0.9)])
        self.assert_found(cut, duration="FAIL")
        result = judge(measure.measure(whole), measure.measure(cut))
        self.assertEqual((result["exit_code"], result["groups"]["new"][0]["id"]), (1, "cutoff"))

    def test_file_that_is_damaged_in_the_middle(self):
        whole, hurt = self.work / "sound.mp4", self.work / "hurt.mp4"
        ffmpeg("-i", self.make("source.mp4", video="null"), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p",
               "-c:a", "copy", whole)
        data = bytearray(whole.read_bytes())
        start = len(data) // 3
        data[start:start + len(data) // 8] = random.Random(1).choices(range(256), k=len(data) // 8)
        hurt.write_bytes(data)
        self.assert_found(whole)
        found = next(check for check in checker.check(hurt)["checks"] if check["id"] == "whole_file")
        self.assertEqual("FAIL", found["status"])
        self.assertRegex(found["detail"], r"damaged: ffmpeg reported \d+ errors")
        result = judge(measure.measure(whole), measure.measure(hurt))
        self.assertEqual((result["exit_code"], result["groups"]["new"][0]["id"]), (1, "cutoff"))

    def test_a_very_short_video_that_is_all_black(self):
        path = self.make("short-black.mp4", video="drawbox=color=black:t=fill", seconds=0.9)
        problems = measure.measure(path)["problems"]
        self.assertEqual("the picture is black", problems["black"]["text"])
        self.assertNotIn("bars", problems)

    def test_a_render_that_stopped_almost_at_once(self):
        clip, longer = (self.make(f"{n}s.mp4", video="null", seconds=n) for n in (1, 2))
        good, clip, longer = map(measure.measure, (self.good, clip, longer))
        self.assertEqual([p["id"] for p in judge(good, clip)["groups"]["new"]], ["too_short"])
        self.assertEqual(judge(longer, clip)["exit_code"], 0, "both were short on purpose")

    def test_a_long_video_has_no_length_limit(self):
        long = self.work / "long.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=180x320:rate=5:duration=200", "-f", "lavfi", "-i", "sine=duration=200",
               "-c:v", "mpeg4", "-c:a", "aac", long)
        self.assert_found(long)
        self.assertAlmostEqual(checker.check(long)["seconds"], 200, delta=0.5)

    def test_videos_without_a_stated_length(self):
        def piped(source, name, fmt="matroska"):
            path = self.work / name
            data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-c", "copy", "-f", fmt, "-"],
                                  capture_output=True, check=True).stdout
            path.write_bytes(data)
            return path

        good = self.good
        nodur = piped(good, "nodur.mkv")
        # Files that do state their length are read exactly as before, without an extra ffprobe run.
        with mock.patch.object(checker, "picture_length", wraps=checker.picture_length) as counted:
            self.assert_found(good)
        counted.assert_not_called()

        # Two files without a stated length can be compared, and the length shown is within 0.1 seconds of the real one.
        found = checker.check(nodur)
        self.assertAlmostEqual(found["seconds"], checker.check(good)["seconds"], delta=0.1)

        # Compare two files that differ too: exact copies are only measured once.
        broken = self.make("broken-black.mp4", video=f"{CUTS},drawbox=w=iw:h=ih:color=black:t=fill:enable='gt(t,4)'")
        broken_nodur = piped(broken, "broken-nodur.mkv")
        good_m, broken_m = measure.measure(nodur), measure.measure(broken_nodur)
        result = judge(good_m, broken_m)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any(p["id"] == "black" for p in result["groups"]["new"]))
        from video_diff import cli
        same_copy = self.work / "nodur2.mkv"
        same_copy.write_bytes(nodur.read_bytes())
        same_old, same_new, _, same = cli.measure_both(
            type("A", (), {"old": str(nodur), "new": str(same_copy), "old_optional": False})())
        self.assertTrue(same)
        self.assertEqual(same_old["path"], Path(nodur).resolve())

        # An MP4 compared with the same video as an MKV without a length does not report a changed length.
        result = judge(measure.measure(good), measure.measure(nodur))
        self.assertNotIn("length", [p["id"] for p in result["groups"].get("new", []) + result["groups"].get("gone", [])])
        self.assertNotIn("Length changed", result["verdict"])

        # A black scene in such a file is found, at the right time.
        black_at = self.make("black-at.mp4", video=f"{CUTS},drawbox=w=iw:h=ih:color=black:t=fill:enable='between(t,2,3.4)'")
        black_nodur = piped(black_at, "black-at.mkv")
        problems = measure.measure(black_nodur)["problems"]
        self.assertEqual("the picture is black", problems["black"]["text"])
        self.assertAlmostEqual(problems["black"]["stretches"][0][0], 2, delta=0.3)
        self.assertAlmostEqual(problems["black"]["stretches"][0][1], 3.4, delta=0.3)

        # A file where no length can be worked out still gives exit code 2 and a clear message.
        with mock.patch.object(checker, "picture_length", return_value=0):
            with self.assertRaisesRegex(tools.CannotCheck, "duration could not be read"):
                checker.details(nodur)

        # A file whose pictures add up to more than the allowed number of hours is still refused.
        with mock.patch.object(checker, "picture_length", return_value=checker.MAX_HOURS * 3600 + 1):
            with self.assertRaisesRegex(tools.CannotCheck, "hours"):
                checker.details(nodur)

    def test_files_that_are_not_videos(self):
        ffmpeg("-i", self.good, "-frames:v", "1", "-update", "1", self.work / "photo.png")
        ffmpeg("-i", self.good, "-vn", "-c", "copy", self.work / "sound.m4a")
        for name, says in (("photo.png", "is a picture"), ("sound.m4a", "no video in it")):
            with self.assertRaisesRegex(tools.CannotCheck, says):
                checker.check(self.work / name)


class PlayedOnce(unittest.TestCase):
    """Everything is read in one go to save time. That must never change an answer."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.work = Path(folder.name).resolve()
        cls.good = cls.make("good.mp4", "null")

    @classmethod
    def make(cls, name, video, *words):
        path = cls.work / name
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=8", "-f", "lavfi", "-i", "sine=duration=8", "-vf", video,
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", *words, path)
        return path

    def test_black_parts_match_ffmpeg_and_cover_the_last_frame(self):
        dark = "drawbox=color=black:t=fill:enable='between(t,{0},{1})',drawbox=x=30:y=50:w=60:h=40:color=white:t=fill:enable='between(t,{0},{1})'"
        for name, look in (("middle", box("w=iw", "between(t,2,3.4)", "black")), ("ending", box("w=iw", "gt(t,6)", "black")),
                           ("title", dark.format(2, 4)), ("both", f"{dark.format(2, 5)},{box('w=iw', 'between(t,3,4)', 'black')}"),
                           ("blink", box("w=iw", "between(t,2,2.3)", "black")), ("all", box("w=iw", "1", "black"))):
            with self.subTest(name):
                video = self.make(f"{name}.mp4", look)
                expected = []
                for share in (0.998, 0.98):  # one ffmpeg run for each, which is slower but can't mix them up
                    printed = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", video, "-map", "0:V:0", "-vf",
                                              f"scale=270:-2,blackdetect=d=0.5:pic_th={share}:pix_th=0.10", "-f", "null", "-"],
                                             capture_output=True, text=True).stderr
                    expected.append([[float(a), float(b)] for a, b in re.findall(r"black_start:(\S+) black_end:(\S+)", printed)])
                if name in ("ending", "all"):
                    for stretches in expected:
                        stretches[-1][1] = 8.0
                self.assertEqual(checker.check(video)["black_parts"], expected)

    def test_small_copies_give_the_same_moments_as_the_videos(self):
        looks = {"clear": "drawbox=x=40:y=400:w=90:h=60:color=white:t=fill:enable='between(t,3,5)'",
                 "soft": "eq=brightness=0.06:enable='between(t,2,4)'", "none": "null"}
        old = measure.measure(self.good)
        without = {**old, "copies": {}}
        for name, look in looks.items():
            with self.subTest(name):
                new = measure.measure(self.make(f"{name}.mp4", look, "-crf", "26"))
                self.assertEqual(sorted(new["copies"]), ["blocks", "colour", "gray", "thumbs"])
                moments = pictures.biggest_changes(old, new)
                self.assertEqual(moments, pictures.biggest_changes(without, {**new, "copies": {}}))
                self.assertEqual(bool(moments), name != "none")
                self.assertEqual(pictures.most_different(old, new, 2), pictures.most_different(without, {**new, "copies": {}}, 2))

    def test_videos_that_store_colours_differently_are_matched_first(self):
        ways = {"full": ("-vf", "scale=out_range=pc,format=yuvj420p"), "tagged": ("-colorspace", "bt709", "-color_range", "tv"),
                "finer": ("-pix_fmt", "yuv444p")}
        old = measure.measure(self.good)
        for name, words in ways.items():
            with self.subTest(name):
                path = self.work / f"stored-{name}.mp4"
                ffmpeg("-i", self.good, *words, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-c:a", "copy", path)
                new = measure.measure(path)
                self.assertNotEqual(old["colours"], new["colours"])
                found = pictures.biggest_changes(old, new)
                self.assertEqual(found, pictures.biggest_changes({**old, "copies": {}}, {**new, "copies": {}}))
                if name == "full":  # its small copy has other numbers for the same colours, which is not a change
                    self.assertEqual(found, [])

    def test_a_long_video_keeps_no_large_copies(self):
        self.assertEqual(len(decode.copy_jobs(decode.COPY_UP_TO + 1)), 1)

    def test_memory_does_not_grow_with_every_picture(self):
        peaks = []
        for seconds in (25, 85):  # both long enough for the 40 larger pictures it always keeps
            path = self.work / f"tiny-{seconds}.mp4"
            ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=64x112:rate=60:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                   "-pix_fmt", "yuv420p", path)
            with mock.patch.object(decode, "COPY_UP_TO", 0):
                tracemalloc.start()
                try:
                    checker.check(path)
                    peaks.append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
        self.assertLess((peaks[1] - peaks[0]) / (60 * 60), 1000, "bytes for each extra picture")

    def test_the_whole_video_is_played_only_once(self):
        with mock.patch.object(decode, "run", wraps=decode.run) as played, mock.patch.object(checker, "run", wraps=checker.run) as others:
            checker.check(self.good)
        self.assertEqual(played.call_count, 1)
        self.assertEqual([call.args[0][0] for call in others.call_args_list if "-af" not in call.args[0]], ["ffprobe"])

    def test_a_healthy_file_without_an_index_is_not_called_damaged(self):
        stream = self.work / "good.ts"  # jumping to a place near its end can fail, though every picture is there
        ffmpeg("-i", self.good, "-c", "copy", stream)
        self.assertEqual(measure.measure(stream)["problems"], {})

    def test_an_error_stops_the_other_runs(self):
        with self.assertRaisesRegex(tools.CannotCheck, "on purpose"), tools.helpers(2) as pool:
            slow = pool.submit(tools.run, ["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "color=d=60", "-f", "null", "-"])
            while not tools._running:
                pass
            raise tools.CannotCheck("on purpose")
        self.assertNotEqual(slow.result(timeout=0).returncode, 0)
        self.assertEqual(tools.run(["ffmpeg", "-version"]).returncode, 0, "the next video must work again")


if __name__ == "__main__":
    unittest.main()


class PictureThatStays(unittest.TestCase):
    def test_a_moment_in_a_long_hold_shows_the_picture_that_is_on_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=160x90:r=30:d=12", "-vf",
                            "drawbox=color=white:t=fill:enable='gte(t,10)',select='lt(t,1)+gte(t,10)'",
                            "-pix_fmt", "yuv420p", str(path)], check=True)
            video = measure.measure(path)
            for at, white in ((0.5, False), (1.5, False), (9.5, False), (10.5, True)):
                with self.subTest(at=at):
                    picture, = pictures.grab(video, at, (160, 90))
                    self.assertEqual(white, max(picture) > 200)


class PictureThatStartsLate(unittest.TestCase):
    def test_a_moment_is_right_when_the_sound_starts_before_the_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            plain, late = Path(folder, "plain.mp4"), Path(folder, "late.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=160x90:r=30:d=3", "-vf",
                            "drawbox=color=white:t=fill:enable='eq(n,60)'", "-pix_fmt", "yuv420p", str(plain)], check=True)
            for delay in ("0.05", "1.5"):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-itsoffset", delay, "-i", str(plain), "-f", "lavfi", "-i",
                                "sine=d=5", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", str(late)], check=True)
                video = measure.measure(late)
                for number, white in ((59, False), (60, True), (61, False)):
                    with self.subTest(delay=delay, number=number):
                        picture, = pictures.grab(video, number / 30 + 0.01, (160, 90))
                        self.assertEqual(white, max(picture) > 200)


class SoundThatStartsLongBeforeThePicture(unittest.TestCase):
    """Most times count from the first picture, but lining up scenes and jumping into a file count from the start of the file."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def clip(self, name, seconds, draw, back="gray"):
        """A video without sound, and the same pictures after 5 seconds of only sound."""
        plain, late = self.folder / f"{name}.mp4", self.folder / f"{name}-late.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={back}:s=180x320:r=10:d={seconds}", "-vf", draw,
                        "-pix_fmt", "yuv420p", str(plain)], check=True, timeout=60)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=d={seconds + 5}", "-itsoffset", "5", "-i", str(plain),
                        "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-c:a", "aac", str(late)], check=True, timeout=60)
        return plain, late

    def check(self, old, new):
        done = subprocess.run([sys.executable, "-m", "video_diff", str(old), str(new), "--json", "--no-pictures", "--out",
                               str(self.folder / "out")], capture_output=True, text=True, timeout=120,
                              cwd=Path(__file__).resolve().parent.parent)
        return json.loads(done.stdout)

    def test_the_sound_does_not_go_on_after_the_picture(self):
        for path in self.clip("whole", 6, "drawbox=x='mod(40*t,120)':y=20:w=40:h=40:color=white:t=fill"):
            self.assertNotIn("picture_ends", measure.measure(path)["problems"])

    def test_a_stuck_recording_is_found(self):
        def boxes(*times):
            return ",".join(f"drawbox=x=10:y={20 + 70 * n}:w=160:h=50:color=white:t=fill:enable='gte(t,{at})'" for n, at in enumerate(times))
        for old, new in zip(self.clip("old", 30, boxes(10, 24, 28)), self.clip("new", 30, boxes(10))):
            with self.subTest(new=new.name):
                self.assertIn("frozen", [problem["id"] for problem in self.check(old, new)["new_problems"]])

    def test_pictures_come_from_the_right_scene(self):
        # Every scene has its own shade. The new video has one more, 8 to 12 seconds in.
        shades = [40, 90, 140, 190]

        def scenes(shades):
            return ",".join(f"drawbox=color=0x{shade:02x}{shade:02x}{shade:02x}:t=fill:enable='gte(t,{4 * n - 0.01})'"
                            for n, shade in enumerate(shades))
        olds = [measure.measure(path) for path in self.clip("old", 16, scenes(shades))]
        news = [measure.measure(path) for path in self.clip("new", 20, scenes([*shades[:2], 240, *shades[2:]]))]
        for old in olds:
            for new in news:
                with self.subTest(old=old["late"], new=new["late"]):
                    scene = SceneMoment("added", None, 10 + new["late"], 1.0, None, False, None, None, 10 + new["late"])
                    (_, after), = pictures.grab_both(old, new, [pictures.shown_at(pictures.Moment(scene.new_at, "", scene=scene), old, new)],
                                                     (18, 32)).values()
                    self.assertAlmostEqual(240, after[0][0], delta=4)
                    # What is at 14 seconds in the new video was at 10 in the old one. The scenes say so in times of the file.
                    found = mock.Mock(**{"covers.return_value": True, "old_time.side_effect": lambda at: at - 4 - new["late"] + old["late"]})
                    moment, = pictures.placed([pictures.Moment(14.0, "")], found, old, new)
                    (before, after), = pictures.grab_both(old, new, [pictures.shown_at(moment, old, new)], (18, 32)).values()
                    self.assertAlmostEqual(before[0][0], after[0][0], delta=4)


class FrozenPartAndAnotherChange(unittest.TestCase):
    def test_a_frozen_part_does_not_hide_a_change_elsewhere_or_count_as_one(self):
        with tempfile.TemporaryDirectory() as folder:
            def clip(name, freeze, box):
                path = Path(folder, name)
                moved = "if(between(t,2,7),2,t)" if freeze else "t"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=navy:s=320x180:r=30:d=12", "-f", "lavfi",
                                "-i", "color=white:s=60x60:r=30:d=12", "-filter_complex",
                                f"[0][1]overlay=x='mod(60*({moved}),260)':y=60:shortest=1{box}", "-pix_fmt", "yuv420p", str(path)], check=True)
                return path
            old = clip("old.mp4", False, "")
            green = ",drawbox=x=0:y=130:w=320:h=50:color=green:t=fill:enable='gte(t,9)'"
            for name, box in (("alone.mp4", ""), ("and-a-box.mp4", green)):
                with self.subTest(name=name):
                    done = subprocess.run([sys.executable, "-m", "video_diff", str(old), str(clip(name, True, box)), "--json",
                                           "--out", str(Path(folder, "out"))], capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
                    report = json.loads(done.stdout)
                    self.assertEqual(["frozen"], [problem["id"] for problem in report["new_problems"]])
                    others = [moment["at"] for moment in report["moments"] if moment["kind"] == "changed"]
                    self.assertEqual(bool(box), bool(others), report["moments"])
                    self.assertTrue(all(at >= 8.5 for at in others), others)  # the box comes in at 9


class SoundLongerThanThePicture(unittest.TestCase):
    def test_a_file_that_only_knows_the_length_of_its_sound_is_healthy(self):
        with tempfile.TemporaryDirectory() as folder:
            for extra in (0.1, 0.2, 0.25, 0.3, 0.6):
                with self.subTest(extra=extra):
                    path = Path(folder, f"{extra}.flv")
                    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-f", "lavfi", "-i",
                                    f"sine=d={4 + extra}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
                    self.assertNotIn("cutoff", measure.measure(path)["problems"])


class NeverStuck(unittest.TestCase):
    """ffmpeg 9 waited forever on these healthy videos, until the time limit of 10 minutes."""

    def check(self, video, *words):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tools, "TIMEOUT_SECONDS", 30):
            path = Path(folder, "clip.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", video, *words, "-pix_fmt", "yuv420p", str(path)], check=True)
            return measure.measure(path)

    def test_only_seven_pictures(self):
        self.assertEqual(["no_audio"], list(self.check("testsrc2=s=320x180:r=60", "-frames:v", "7")["problems"]))

    def test_one_picture_a_second(self):
        self.assertEqual(["no_audio"], list(self.check("testsrc2=s=320x180:r=1", "-frames:v", "14")["problems"]))

    def test_a_screen_recording_that_holds_one_picture(self):
        # Screen recorders save no new pictures while nothing moves.
        found = self.check("testsrc2=s=320x180:r=30:d=23", "-vf", "select='lt(t,1)+gt(t,21)'")
        self.assertEqual({"no_audio", "frozen"}, set(found["problems"]))
        (start, end), = found["problems"]["frozen"]["stretches"]
        self.assertAlmostEqual(1, start, delta=0.1)
        self.assertAlmostEqual(21, end, delta=0.1)


class FramesWithoutADuration(unittest.TestCase):
    """Chrome writes some frames with no duration; they still take up time in the file."""

    def measured(self, *lines):
        answer = subprocess.CompletedProcess([], 0, stdout="\n".join(lines) + "\n", stderr="")
        with mock.patch.object(checker, "run", return_value=answer):
            return checker.picture_length(Path("clip.mkv"), {"index": 0})

    def test_a_frame_with_no_duration_still_counts_where_it_starts(self):
        # a 6 s recording whose last frames carry no duration used to read as about 4.6 s
        length = self.measured("0.000000,0.033333", "4.600000,0.033333", "4.633333,N/A", "5.966667,N/A")
        self.assertAlmostEqual(length, 5.966667, places=3)

    def test_an_empty_duration_counts_as_zero(self):
        self.assertAlmostEqual(self.measured("0.000000,1.000000", "1.000000,"), 1.0, places=3)

    def test_a_frame_with_no_start_is_skipped(self):
        self.assertAlmostEqual(self.measured("0.000000,1.000000", "N/A,0.033333"), 1.0, places=3)
