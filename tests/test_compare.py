"""Tests of the comparison itself, with tiny made-up videos."""
import contextlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from video_diff import checker, cli, compare, decode, measure, page, pictures, report, words  # noqa: E402

COLORS = ("0x1d2b64", "0xffd95c", "0x6a2a80", "0x9ff0d8")
SCENE = 2  # seconds


def make_video(path, black=(), letterbox=False, audio=True, silent=(), seconds=(SCENE,) * 4):
    """A moving box on a new background colour per scene, with a steady tone."""
    width, height = (1080, 1080) if letterbox else (1080, 1920)
    chains = []
    for number, length in enumerate(seconds):
        color = "black" if number in black else COLORS[number % len(COLORS)]
        chain = f"color={color}:s={width}x{height}:r=10:d={length}"
        if number not in black:
            chain += (f"[bg{number}];color=red:s=500x500:r=10:d={length}[box{number}];"
                      f"[bg{number}][box{number}]overlay=x='100+300*t':y='200+100*t':shortest=1")
        chains.append(f"{chain},format=yuv420p[v{number}]")
    joined = "".join(f"[v{n}]" for n in range(len(seconds)))
    graph = ";".join(chains) + f";{joined}concat=n={len(seconds)},pad=1080:1920:-1:-1:black[v]"
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_complex", graph]
    if audio:
        total = sum(seconds)
        mute = "".join(f",volume=0:enable='between(t,{a},{b})'" for a, b in silent)
        command[4:4] = ["-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=22050:duration={total}"]
        command += ["-map", "[v]", "-map", "0:a", "-af", f"volume=2{mute}", "-c:a", "aac"]
    else:
        command += ["-map", "[v]"]
    command += ["-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", str(path)]
    subprocess.run(command, check=True)


class Matching(unittest.TestCase):
    def test_same_stretch_is_not_new(self):
        self.assertEqual(compare.match_stretches([[2, 7]], [[2.1, 7]], False), ([], []))

    def test_shifted_stretch_is_not_new_when_length_changed(self):
        self.assertEqual(compare.match_stretches([[2, 7]], [[9, 14]], True), ([], []))

    def test_extra_stretch_is_the_only_new_one(self):
        self.assertEqual(compare.match_stretches([[2, 7]], [[2, 7], [10, 15]], False), ([[10, 15]], []))

    def test_much_longer_stretch_is_worse(self):
        self.assertEqual(compare.match_stretches([[2, 7]], [[2, 12]], False)[0], [[2, 12]])

    def test_a_part_that_is_still_black_is_not_called_fixed(self):
        def video(black, seconds=8.0):
            found = {"black": {"id": "black", "level": "FAIL", "text": "the picture is black", "stretches": black}}
            return {"seconds": seconds, "width": 180, "height": 320, "ratio": 0.5625, "problems": found}
        for case, old, new in (("two parts became one", video([[1, 2], [2.8, 3.8]]), video([[1, 3.8]])),
                               ("it moved and grew in a longer video", video([[1, 2]]), video([[3, 6]], 10.0))):
            with self.subTest(case):
                groups = compare.compare(old, new)
                self.assertEqual(([p["stretches"] for p in groups["new"]], groups["fixed"]), ([new["problems"]["black"]["stretches"]], []))

    def test_multi_still_regression_catches_frozen_shots_without_flagging_slideshows(self):
        def video(still, seconds=18.0, picture_seconds=None, black=()):
            problems = {}
            if black:
                problems["black"] = {"id": "black", "level": "FAIL", "text": "the picture is black", "stretches": list(black)}
            return {"path": "x.mp4", "seconds": seconds, "picture_seconds": picture_seconds or seconds,
                    "width": 180, "height": 320, "ratio": 0.5625, "problems": problems,
                    "black": list(black), "still": still}
        five_3s = [[3, 6], [6, 9], [9, 12], [12, 15], [15, 18]]
        with mock.patch.object(compare, "nearly_still", return_value=False):
            # Moving video that turned into five 3 s still shots warns as frozen.
            groups = compare.compare(video([]), video(five_3s))
            self.assertEqual([(p["id"], p["level"], p["stretches"]) for p in groups["new"]],
                             [("frozen", "WARN", five_3s)])
            # Pre-existing black in BOTH old and new does not disable multi-still detection.
            groups = compare.compare(video([], black=[[1, 1.8]]), video(five_3s, black=[[1, 1.8]]))
            self.assertEqual([p["id"] for p in groups["new"]], ["frozen"])
            # Longer audio does not dilute picture_seconds share below 50%.
            three_2p5s = [[2, 4.5], [5, 7.5], [8, 10.5]]
            groups = compare.compare(video([], seconds=12.0), video(three_2p5s, seconds=20.0, picture_seconds=12.0))
            self.assertEqual([p["id"] for p in groups["new"]], ["frozen"])
            # Single 3.7 s pause in a 5.7 s clip (not multiple shots) does not trigger.
            self.assertEqual(compare.compare(video([[0.2, 1.4], [1.4, 2.6]], 5.7), video([[0.4, 1.9], [1.9, 5.6]], 5.7))["new"], [])
            # Slideshow whose 1.5 s holds grew to 2.5 s does not trigger (hysteresis).
            self.assertEqual(compare.compare(video([[0, 1.5], [3, 4.5], [6, 7.5], [9, 10.5]], 12.0),
                                             video([[0, 2.5], [3, 5.5], [6, 8.5], [9, 11.5]], 12.0))["new"], [])
            # Two brief 2.1 s title cards (< 6 s total and < 50% share) do not trigger.
            self.assertEqual(compare.compare(video([], 12.0), video([[0, 2.1], [6, 8.1]], 12.0))["new"], [])
            # Length-changed video that was moving and turned into four 3 s frozen shots triggers.
            four_3s = [[3, 6], [6, 9], [9, 12], [12, 15]]
            groups = compare.compare(video([], 12.0), video(four_3s, 15.0))
            self.assertEqual([p["id"] for p in groups["new"]], ["frozen"])
            # Trimming out a moving half to keep pre-existing static slides does not trigger.
            four_2p5s = [[10, 12.5], [12.5, 15], [15, 17.5], [17.5, 20]]
            trimmed = [[0, 2.5], [2.5, 5], [5, 7.5], [7.5, 10]]
            self.assertEqual(compare.compare(video(four_2p5s, 20.0), video(trimmed, 10.0))["new"], [])
            # Fixing pre-existing black into static slides with a length change does not trigger.
            self.assertEqual(compare.compare(video([], 12.0, black=[[3, 12]]), video([[3, 6], [6, 9], [9, 12]], 12.5))["new"], [])
            # Appending static outro cards while keeping all prior motion intact does not trigger.
            self.assertEqual(compare.compare(video([], 10.0), video([[10, 13.5], [13.5, 17], [17, 20.5]], 20.5))["new"], [])

    def test_slides_that_lose_every_animation_are_reported(self):
        def video(still, seconds=12.0, black=()):
            return {"path": "x.mp4", "seconds": seconds, "picture_seconds": seconds, "width": 180, "height": 320,
                    "ratio": 0.5625, "problems": {}, "black": list(black), "still": still}
        animated = video([[0.5, 4], [4.5, 8], [8.5, 12]])  # three short slide-ins
        cuts = video([[0, 3], [3, 6], [6, 9], [9, 12]])
        new = compare.compare(animated, cuts)["new"]
        self.assertEqual([(p["id"], p["level"], p["stretches"]) for p in new], [("frozen", "WARN", [[0, 0.5], [4, 4.5], [8, 8.5]])])
        for case, old, changed in (("one animation is left", animated, video([[0, 3], [3, 6], [6.5, 12]])),
                                   ("only two animations before", video([[0.5, 4], [4.5, 12]]), cuts),
                                   ("the old one only cut too", cuts, cuts),
                                   ("another length", animated, video([[0, 5], [5, 10], [10, 15]], 15.0)),
                                   ("the gaps were black", video(animated["still"], black=[[0, 0.5], [4, 4.5]]), cuts)):
            with self.subTest(case):
                self.assertEqual(compare.compare(old, changed)["new"], [])

    def test_a_stopped_animation_in_real_slides_is_found(self):
        def slides(path, x, black=""):
            graph = ("color=0xfcfaf2:s=180x320:r=10:d=16[bg];color=0x283c5a:s=60x60:r=10:d=16[box];"
                     f"[bg][box]overlay=x='{x}':y=100:shortest=1{black},format=yuv420p")
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_complex", graph, "-c:v", "libx264",
                            "-preset", "ultrafast", "-threads", "2", str(path)], check=True, timeout=120)
            return measure.measure(path)
        with tempfile.TemporaryDirectory() as folder:
            old = slides(Path(folder, "old.mp4"), "20+200*max(0,0.5-mod(t,4))")  # slides in every 4 s
            new = slides(Path(folder, "new.mp4"), "20+30*floor(t/3)")  # only jumps
            self.assertEqual([p["id"] for p in compare.judge(old, new)["groups"]["new"]], ["frozen"])
            self.assertEqual(compare.judge(old, old)["groups"]["new"], [])
            # Black at the start or the end is not movement either.
            for name, black in (("start", "lt(t,0.6)"), ("end", "gte(t,14.5)")):
                with self.subTest(black=name):
                    dark = [slides(Path(folder, f"{name}-{number}.mp4"), x, f",drawbox=color=black:t=fill:enable='{black}'")
                            for number, x in enumerate(("20+200*max(0,0.5-mod(t,4))", "20+30*floor(t/3)"))]
                    self.assertEqual([p["id"] for p in compare.judge(*dark)["groups"]["new"]], ["frozen"])
                    self.assertEqual(compare.judge(dark[0], dark[0])["groups"]["new"], [])

    def test_a_mostly_still_recording_that_gets_stuck_is_found(self):
        def recording(path, x):
            graph = ("color=0xfcfaf2:s=180x320:r=10:d=24[bg];color=0x283c5a:s=50x200:r=10:d=24[box];"
                     f"[bg][box]overlay=x='{x}':y=60:shortest=1,format=yuv420p")
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_complex", graph, "-c:v", "libx264",
                            "-preset", "ultrafast", "-threads", "2", str(path)], check=True, timeout=120)
            return measure.measure(path)
        with tempfile.TemporaryDirectory() as folder:
            old = recording(Path(folder, "old.mp4"), "10+40*floor(t/6)")  # a new page every 6 s
            stuck = recording(Path(folder, "stuck.mp4"), "10+40*floor(min(t,7)/6)")  # never gets past the second one
            new = compare.judge(old, stuck)["groups"]["new"]
            self.assertEqual([(p["id"], p["stretches"]) for p in new], [("frozen", [[6, 24]])])
            # One page that stays longer, with the next one shorter, is a change of timing.
            later = recording(Path(folder, "later.mp4"), "10+40*(gte(t,6)+gte(t,16)+gte(t,18))")
            self.assertEqual(compare.judge(old, later)["groups"]["new"], [])
            self.assertEqual(compare.judge(old, old)["groups"]["new"], [])

    def test_untrusted_text_is_made_harmless(self):
        text = report.safe("a\n@team <img src=x> [link](http://x.test) #12 `code` |")
        for bad in ("\n", "@team", "<img", "[link", " #1", "http://", " `", " |"):
            self.assertNotIn(bad, text)

    def test_github_reads_codes_before_it_looks_for_names_and_links(self):
        """GitHub turns "&#64;name" into "@name" first, and that into a mention. So this reads the text the way it does."""
        hostile = "@octocat #12 GH-12 gh-7 www.evil.example http://evil.example a@b.example $x$ [a](b) ![c](d) `e` ~~f~~ &#64;you " \
                  "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d 7FD1A60 x@7fd1a60b CVE-2021-44228 ghsa-jfh8-c2jp-5v3q"
        seen = html.unescape(re.sub(r"\\([^\w\s])", r"\1", report.safe(hostile)))
        for wrong in (r"@\w", r"#\d", r"(?i)gh-\d", r"(?i)[0-9a-f]{7}", r"(?i)(cve|ghsa)-"):
            self.assertNotRegex(seen, wrong)
        self.assertNotRegex(report.safe(hostile), r"(?i)www\.|://|(?<!\\)[\[\]`~]")
        self.assertEqual(seen.replace("\u200b", ""), hostile, "a reader must still see the same text")

    def test_every_cell_of_the_table_is_made_harmless(self):
        bad = {"id": "x", "name": "@a | b", "status": "<b>", "detail": "[c](d) @e", "data": {}}
        table = "\n".join(report.checks_table({"checks": [bad], "black": []}, {"checks": [bad], "black": []}))
        for wrong in ("@a", "@e", "<b>", "[c]"):
            self.assertNotIn(wrong, table)
        self.assertEqual(table.count("|") - table.count("\\|"), 5 * 4)


class Wording(unittest.TestCase):
    def test_times_are_not_rounded_to_another_second(self):
        for stretch, says in (((5, 7.5), "0:05.0 to 0:07.5"), ((5.6, 6.2), "0:05.6 to 0:06.2"), ((4, 6), "0:04 to 0:06"),
                              ((4.98, 6.03), "0:05 to 0:06"), ((59.96, 60), "1:00"), ((0, 62.25), "0:00.0 to 1:02.2")):
            self.assertEqual(words.span(*stretch), says)
        self.assertEqual(words.clocks(3.5, 4), ["0:03.5", "0:04.0"])

    def test_the_frame_rate_is_only_named_if_it_really_changed(self):
        for was, now, says in ((30, 24, "The frame rate changed from 30 to 24 fps."), (29.97, 60, "The frame rate changed from 29.97 to 60 fps."),
                               (30, 29.97, ""), (24, 23.976, ""), (30, 30, ""), (None, 30, ""), (30, None, "")):
            self.assertEqual(says, compare.rate_change({"fps": was}, {"fps": now}))
        plain = {"path": Path("x.mp4"), "seconds": 8.0, "width": 180, "height": 320, "ratio": 0.5625, "problems": {}, "checks": [], "fps": 30.0}
        result = compare.judge(plain, dict(plain, fps=24.0))
        self.assertEqual(("ok", "Nothing got worse. The frame rate changed from 30 to 24 fps."), (result["status"], result["verdict"]))
        verdict = compare.looks_different(result, plain, dict(plain, fps=24.0), [2.0], 1)["verdict"]
        self.assertTrue(verdict.endswith("so check the picture. The frame rate changed from 30 to 24 fps."), verdict)

    def test_a_video_whose_pixels_are_stretched(self):
        plain = {"path": Path("x.mp4"), "seconds": 8.0, "width": 180, "height": 320, "ratio": 0.5625, "problems": {}, "checks": []}
        verdict = compare.judge(plain, dict(plain, ratio=1.125))["verdict"]
        self.assertIn("the video is still 180x320, but its pixels are stretched, so it is shown in another shape", verdict)
        self.assertNotIn("from 180x320 to 180x320", verdict)


class StyleIsNotABreak(unittest.TestCase):
    """On a real project, dark backgrounds caused many alarms, and nothing was broken."""

    def groups(self, *problems):
        found = {key: {"id": key, "level": "WARN", "text": text, "stretches": None} for key, text in problems}
        plain = {"path": "x.mp4", "seconds": 8.0, "width": 1920, "height": 1080, "ratio": 1.7778, "problems": {}}
        return compare.compare(plain, dict(plain, problems=found)), compare.compare(dict(plain, problems=found), plain)

    def test_dark_edges_are_left_out(self):
        for groups in self.groups(("bars", measure.DARK_EDGES)):
            self.assertEqual(groups, {"new": [], "fixed": [], "existing": []})

    def test_real_black_bars_still_count(self):
        added, removed = self.groups(("bars", "there are black bars above and below the picture"))
        self.assertEqual([p["id"] for p in added["new"]], ["bars"])
        self.assertEqual([p["id"] for p in removed["fixed"]], ["bars"])


class TinyNumbers(unittest.TestCase):
    """ffmpeg writes 0.000015 as 1.5e-05. Reading that as 1.5 makes a still picture look like it moves."""
    VIDEO = {"path": "x.mp4", "seconds": 8.0, "width": 1080, "height": 1920, "ratio": 0.5625}

    def with_output(self, text, module=measure):
        return mock.patch.object(module, "run", return_value=subprocess.CompletedProcess([], 0, text, ""))

    def test_still_part(self):
        with self.with_output("YDIF=0\n" + "YDIF=1.54321e-05\n" * 9):
            self.assertTrue(measure.nearly_still(self.VIDEO, [0, 5]))
        with self.with_output("YDIF=0\n" + "YDIF=1.54321\n" * 9):
            self.assertFalse(measure.nearly_still(self.VIDEO, [0, 5]))

    def test_dark_part(self):
        with self.with_output("YAVG=9.2e-05\n" * 5):
            self.assertLess(measure.lit(self.VIDEO, [0, 2]), 0.001)

    def test_unchanged_picture(self):
        with self.with_output("frame:0 pts:0 pts_time:0.5\nlavfi.signalstats.YAVG=3.5e-05\n", pictures) as ran, \
                mock.patch.object(pictures, "small_changes", return_value={}), mock.patch.object(pictures, "grab") as grab:
            self.assertEqual(pictures.biggest_changes(self.VIDEO, self.VIDEO), [])
        grab.assert_not_called()
        self.assertEqual(ran.call_count, 3, "a look at brightness, colour and soft changes, then it should stop")


class YellowBox(unittest.TestCase):
    """Only a change that covers a small part of the picture gets outlined."""
    size = (200, 100)

    def picture(self, *parts):
        canvas = pictures.Canvas(*self.size, (20, 20, 20))
        for part in parts:
            canvas.fill(*part, (240, 240, 240))
        return bytes(canvas.pixels)

    def box(self, *parts):
        return pictures.changed_box(self.picture(), self.picture(*parts), *self.size)

    def test_small_change_is_outlined(self):
        self.assertEqual(self.box((40, 20, 60, 30)), (40, 20, 100, 50))

    def test_big_change_or_none_is_not(self):
        self.assertIsNone(self.box((10, 10, 180, 80)))
        self.assertIsNone(self.box())

    def test_a_lone_pixel_does_not_stretch_it(self):
        self.assertEqual(self.box((40, 20, 60, 30), (190, 90, 2, 2)), (40, 20, 100, 50))

    def test_the_line_stays_outside_what_changed(self):
        canvas = pictures.Canvas(*self.size, (20, 20, 20))
        pictures.outline(canvas, 0, 0, self.size, (40, 20, 100, 50))
        inside = [canvas.pixels[(y * 200 + x) * 3] for y in range(20, 50) for x in range(40, 100)]
        self.assertEqual(set(inside), {20})
        self.assertIn(bytes((255, 214, 10)), bytes(canvas.pixels))


class SmallYellowBox(YellowBox):
    """One other number or word in a picture of the usual size."""
    size = (360, 640)
    test_the_line_stays_outside_what_changed = None

    def test_big_change_or_none_is_not(self):
        self.assertIsNone(self.box((10, 10, 340, 500)))
        self.assertIsNone(self.box())

    def test_one_changed_number_is_outlined(self):
        self.assertEqual(self.box((40, 20, 24, 8)), (40, 20, 64, 28))

    def test_a_lone_pixel_does_not_hide_it(self):
        self.assertEqual(self.box((40, 20, 24, 8), (300, 600, 2, 2)), (40, 20, 64, 28))

    def test_loose_pixels_are_not_outlined(self):
        self.assertIsNone(self.box(*((x, y, 2, 2) for x in range(0, 360, 60) for y in range(0, 640, 80))))
        self.assertIsNone(self.box(*((x, y, 6, 4) for x in (0, 350) for y in (0, 300, 630))))

    def test_a_soft_change_everywhere_is_not_outlined_at_one_detail(self):
        canvas = pictures.Canvas(*self.size, (55, 20, 20))
        canvas.fill(300, 600, 24, 8, (240, 240, 240))
        self.assertIsNone(pictures.changed_box(self.picture(), bytes(canvas.pixels), *self.size))


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.work = Path(cls.folder.name)
        videos = {"good": {}, "black": {"black": (2,)}, "letterbox": {"letterbox": True},
                  "mute": {"audio": False}, "gap": {"silent": [(1, 2.5)]},
                  "two_gaps": {"silent": [(1, 2.5), (5, 6.5)]}, "shorter": {"seconds": (2, 2, 2)}}
        for name, options in videos.items():
            make_video(cls.work / f"{name}.mp4", **options)
        # Checking the same file again gives the same answer, so only do it once.
        real, cache = checker.check, {}

        def cached(video):
            stat = Path(video).stat()
            key = (str(video), stat.st_mtime_ns, stat.st_size)
            if key not in cache:
                cache[key] = real(video)
            return cache[key]
        patch = mock.patch.object(checker, "check", cached)
        patch.start()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.addClassCleanup(patch.stop)

    def video(self, name):
        return self.work / f"{name}.mp4"

    def twin(self, video):
        """The same video in another file. Comparing a file with itself is refused, because that is always a mistake."""
        copy = video.with_name(f"twin-{video.name}")
        shutil.copy(video, copy)
        return copy

    def check(self, old, new, *extra):
        out = self.work / "out" / self.id()
        words = ["--new", str(new), "--out", str(out), "--comment", *extra]
        if old:
            words += ["--old", str(old), "--old-optional"]
        with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(words)
        self.printed = printed.getvalue()
        comment = (out / "comment.md").read_text(encoding="utf-8")
        result = json.loads((out / "video-diff.json").read_text(encoding="utf-8"))
        self.assertTrue(comment.startswith(report.MARKER + "\n"))
        for text in (comment, json.dumps(result)):
            self.assertNotIn(str(self.work), text, "a local folder path leaked")
        saved = sorted(out.glob("*.jpg"))
        self.assertLessEqual(len(saved), pictures.MAX_PICTURES)
        self.assertEqual([p.name for p in saved], result["pictures"])
        for p in saved:
            self.assertLess(p.stat().st_size, 200_000)
            self.assertEqual(p.read_bytes()[:2], b"\xff\xd8")
        return code, comment, result

    def ids(self, result, group="new_problems"):
        return [p["id"] for p in result[group]]

    def test_nothing_changed_is_one_line(self):
        code, comment, result = self.check(self.video("good"), self.twin(self.video("good")))
        self.assertEqual(code, 0)
        self.assertEqual(comment.splitlines()[1:], ["\u2705 Nothing got worse."])
        self.assertEqual(result["pictures"], [])

    def test_black_scene_shorter_than_the_freeze_limit_fails(self):
        code, comment, result = self.check(self.video("good"), self.video("black"))
        self.assertEqual(code, 1)
        self.assertEqual(self.ids(result), ["black"])
        self.assertIn("This change broke the video: the picture is black from 0:04 to 0:06", comment)
        self.assertEqual(result["pictures"], ["before-after-1.jpg"])

    def card(self, name, text=True, seconds=2, height=50):
        """The good video with one scene swapped for black, with or without a line of small text-like blocks."""
        path = self.work / f"{name}.mp4"
        blocks = "".join(f",drawbox=x={300 + 60 * n}:y=900:w=40:h={height}:color=white:t=fill:enable='between(t,2,{1.95 + seconds})'"
                         for n in range(8 if text else 0))
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf",
                        f"drawbox=color=black:t=fill:enable='between(t,2,{1.95 + seconds})'{blocks}", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "copy", str(path)], check=True)
        return path

    def test_dark_title_card_is_not_called_black(self):
        card, plain = self.card("card"), self.card("plain", text=False)
        code, comment, result = self.check(card, self.twin(card))  # it was always there
        self.assertEqual((code, self.ids(result)), (0, []))
        code, comment, result = self.check(self.video("good"), card)  # it is new, so point it out but do not fail
        self.assertEqual((code, self.ids(result)), (0, ["almost_black"]))
        self.assertIn("almost all black", comment)
        code, comment, result = self.check(card, plain)  # its text went missing
        self.assertEqual((code, self.ids(result)), (1, ["black"]))
        code, comment, result = self.check(plain, card)  # better, not worse
        self.assertEqual((code, self.ids(result)), (0, []))
        code, comment, result = self.check(None, card)  # with nothing to compare, a title card is not a problem
        self.assertNotIn("almost_black", self.ids(result))

    def test_harmless_change_is_shown_but_not_judged(self):
        moved = self.work / "moved.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf",
                        "drawbox=x=200:y=1500:w=400:h=200:color=white:t=fill:enable='between(t,5,5.9)'", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "copy", str(moved)], check=True)
        code, comment, result = self.check(self.video("good"), moved)
        self.assertEqual((code, self.ids(result), result["pictures"]), (0, [], ["before-after-1.jpg"]))
        self.assertTrue(comment.splitlines()[1].startswith("\U0001f440 The video looks different."))
        self.assertNotIn("\u2705", comment)  # a tick would tell people not to look
        self.assertNotIn("<details>", comment)
        self.assertIn("![Before and after", comment)
        self.assertIn("at 0:05", comment)
        self.assertIn("a yellow box marks it", comment)
        _, comment, _ = self.check(self.video("good"), moved, "--unlinked-pictures")
        self.assertIn("downloadable files", comment)
        self.assertNotIn("![", comment)

    def test_page_plays_both_videos_and_jumps_to_the_problem(self):
        odd = self.work / ('a "b" & <i>.mp4' if sys.platform != "win32" else "a & \U0001f3a5 #1 100%.mp4")
        shutil.copy(self.video("black"), odd)
        self.check(self.video("good"), odd, "--page")
        out = self.work / "out" / self.id()
        page = (out / "before-after.html").read_text(encoding="utf-8")
        sources = re.findall(r'<video [^>]*src="([^"]+)"', page)
        self.assertNotRegex("".join(sources), r"[ #]")
        self.assertEqual([(out / unquote(html.unescape(s))).resolve().name for s in sources], ["good.mp4", odd.name])
        self.assertTrue(all((out / unquote(html.unescape(s))).is_file() for s in sources))
        self.assertIn('data-at="5.00"', page)  # the middle of the black scene
        self.assertIn("the picture is black from 0:04 to 0:06", page)
        self.assertNotIn(str(self.work), page, "a local folder path leaked")
        self.assertNotIn("<i>", page)
        self.assertTrue(self.printed.startswith("\u274c This change broke the video: the picture is black from 0:04 to 0:06."))
        self.assertIn(f"Side by side: {out.resolve() / 'before-after.html'}\n", self.printed)
        # The paths at the end use real backslashes on Windows.
        self.assertNotRegex(self.printed.replace(str(out.resolve()) + os.sep, ""), r"<!--|\*\*|\\|&#")
        self.check(self.video("good"), odd)
        self.assertFalse((out / "before-after.html").exists(), "an old page was left behind")

    def test_soft_colour_change_is_shown(self):
        warmer = self.work / "warmer.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf",
                        "hue=h=12:enable='between(t,2,3.9)'", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy",
                        str(warmer)], check=True)
        code, comment, result = self.check(self.video("good"), warmer)
        self.assertEqual((code, self.ids(result), len(result["pictures"])), (0, [], 1))
        self.assertIn("The video looks different", comment)
        self.assertRegex(comment, r"at 0:0[23]")
        with mock.patch.object(pictures, "SOFT_SHARE", 2):  # without the soft check this change would be missed
            self.assertIn("Nothing got worse", self.check(self.video("good"), warmer)[1])

    def test_a_change_as_small_as_one_word_is_found_if_it_stays(self):
        """A mark that covers 0.07% of the picture, like one new word on a slide."""
        def slide(name, filters="null", crf="23"):
            path = self.work / f"slide-{name}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=0x101428:s=360x640:r=30:d=6",
                            "-vf", filters, "-c:v", "libx264", "-preset", "veryfast", "-crf", crf, str(path)],
                           check=True, timeout=60)
            return measure.measure(path)

        mark = "drawbox=x=100:y=300:w=16:h=10:color=white:t=fill:enable="
        old, new = slide("old"), slide("new", mark + "'between(t,2,3.9)'")
        found = pictures.biggest_changes(old, new)
        self.assertEqual(1, len(found))
        self.assertTrue(2 <= found[0] < 4, found)
        self.assertEqual([], pictures.biggest_changes(old, slide("again", crf="35")))
        self.assertEqual([], pictures.biggest_changes(old, slide("blink", mark + "'between(t,2,2.4)'")), "on one picture only")

    def test_a_frozen_part_is_not_searched_for_small_changes(self):
        """Nearly every pixel can differ there, and looking for groups in all of them made a long video look stuck."""
        def clip(name, filters):
            path = self.work / f"held-{name}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=black:s=360x640:r=30:d=6",
                            "-vf", filters, "-c:v", "libx264", "-preset", "veryfast", str(path)], check=True, timeout=60)
            return measure.measure(path)

        old, new = clip("old", "null"), clip("new", "drawbox=color=white:t=fill:enable='between(t,1,4.9)'")
        with mock.patch.object(pictures, "biggest_group", wraps=pictures.biggest_group) as searched:
            self.assertEqual([], pictures.biggest_changes(old, new, known=[(0.5, 5.5)]))
        self.assertGreater(searched.call_count, 0)
        self.assertEqual(0, max(call.args[0].count(b"\xff") for call in searched.call_args_list))

    def titled(self, name, colour, *words, seconds=6):
        """A dark video with a small title in this colour from 0:02 to 0:04, over a moving picture with strong colours."""
        path = self.work / f"title-{name}.mp4"
        title = ",".join(f"drawbox=x={60 + 30 * n}:y=250:w=18:h=36:color={colour}:t=fill:enable='between(t,2,4)'" for n in range(8))
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", f"color=0x101428:s=360x640:r=30:d={seconds}",
                        "-f", "lavfi", "-i", f"testsrc2=s=360x120:r=30:d={seconds}", "-f", "lavfi", "-i", f"sine=d={seconds}", "-filter_complex",
                        f"[0][1]overlay=y=500,{title}", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", *words, str(path)], check=True)
        return path

    def test_a_title_in_another_colour_of_the_same_brightness_is_found(self):
        """In grey, this cyan and this pink are the same. The title covers 2% of the picture, too little for the soft check."""
        cyan, pink = self.titled("cyan", "0x22D3EE"), self.titled("pink", "0xFF6FB0")
        old, new = map(measure.measure, (cyan, pink))
        gray = [(path, decode.GRAY, 6) for path in (cyan, pink)]
        self.assertLess(max(pictures.clear_changes(*gray).values()), pictures.CHANGED_SHARE, "not the same brightness")
        found = pictures.biggest_changes(old, new)
        self.assertEqual(1, len(found))
        self.assertTrue(2 <= found[0] <= 4, found)
        self.assertEqual(found, pictures.biggest_changes({**old, "copies": {}}, {**new, "copies": {}}), "without the small copies")
        code, comment, result = self.check(cyan, pink)
        self.assertEqual((code, result["status"], len(result["pictures"])), (0, "changed", 1))
        self.assertIn(page.BOX_NOTE, comment)

    def test_strong_colours_saved_again_are_not_a_change(self):
        """Saving a video again blurs colours more than brightness, most of all at the edges."""
        first = measure.measure(self.titled("sharp", "0xFF2020", "-crf", "16"))
        for name, words in (("small", ("-crf", "34")), ("blurry", ("-crf", "30", "-preset", "ultrafast")), ("full", ("-pix_fmt", "yuv444p", "-crf", "30"))):
            with self.subTest(name):
                again = measure.measure(self.titled(name, "0xFF2020", *words))
                self.assertEqual([], pictures.biggest_changes(first, again))
                found = pictures.colour_changes(*((video["path"], decode.COLOUR, 6) for video in (first, again)))
                self.assertEqual(12, len(found))
                self.assertLess(max(found.values()), pictures.COLOUR_SHARE / 2, "too close to an alarm")

    def test_another_frame_rate_is_named(self):
        """Cuts land on other frames then, which looks like a changed scene if nobody says why."""
        slower = self.work / "24.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-r", "24", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "copy", str(slower)], check=True)
        code, comment, result = self.check(self.video("good"), slower)
        says = f"The frame rate changed from {result['old']['fps']:g} to 24 fps."
        self.assertEqual((0, 24), (code, result["new"]["fps"]))
        for text in (result["verdict"], comment, self.printed):
            self.assertIn(says, text)
        self.assertNotIn("frame rate changed", self.check(self.video("good"), self.video("black"))[1])

    def test_same_picture_saved_again_shows_nothing(self):
        again = self.work / "again.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-c:v", "libx264",
                        "-crf", "34", "-c:a", "copy", str(again)], check=True)
        code, comment, result = self.check(self.video("good"), again)
        self.assertEqual((code, comment.splitlines()[1:], result["pictures"]), (0, ["\u2705 Nothing got worse."], []))

    def test_lost_text_on_a_dark_background_is_black_and_smaller_text_is_not(self):
        text, dot = self.card("text", height=200), self.card("dot", height=2)  # almost nothing left, but not quite nothing
        code, comment, result = self.check(text, dot)
        self.assertEqual((code, self.ids(result)), (1, ["black"]))
        code, comment, result = self.check(text, self.card("smaller", height=90))
        self.assertEqual((code, self.ids(result)), (0, []))

    def test_quiet_sound_is_not_called_loud(self):
        faint = self.work / "faint.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-c:v", "copy",
                        "-af", "volume=-18dB", "-c:a", "aac", str(faint)], check=True)
        code, comment, result = self.check(self.video("good"), faint)
        self.assertNotIn("distort", comment)
        self.assertIn(self.ids(result), (["quiet"],))

    def test_frozen_stretch_is_a_warning_only(self):
        still = self.work / "still.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf",
                        "trim=0:2,tpad=stop_mode=clone:stop_duration=6", "-c:v", "libx264", "-preset",
                        "ultrafast", "-c:a", "copy", str(still)], check=True)
        code, comment, result = self.check(self.video("good"), still)
        self.assertEqual(code, 0)
        self.assertEqual(self.ids(result), ["frozen"])
        self.assertIn("Worth a look", comment)

    def edited(self, name, filters):
        """The good video with something drawn on it or stopped."""
        path = self.work / f"{name}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf", filters,
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", str(path)], check=True)
        return path

    def test_part_that_was_already_still_is_neither_new_nor_fixed(self):
        stop = "trim=0:2,tpad=stop_mode=clone:stop_duration=6"
        still = self.edited("still_all_along", stop)
        word = self.edited("still_with_a_word", f"{stop},drawbox=x=100:y=1500:w=500:h=200:color=white:t=fill:enable='gt(t,5)'")
        self.assertIn("frozen", measure.measure(still)["problems"])
        self.assertNotIn("frozen", measure.measure(word)["problems"])
        for old, new in ((word, still), (still, word)):
            code, comment, result = self.check(old, new)
            self.assertEqual((code, self.ids(result), self.ids(result, "fixed_problems")), (0, [], []))

    def test_slow_zoom_that_stops_is_still_noticed(self):
        stopped = self.edited("zoom_stopped", "trim=0:0.1,loop=79:1,setpts=N/10/TB")
        for speed in (0.02, 0.05):  # slower than this and the checker calls the zoom itself frozen
            zoom = self.edited(f"zoom{speed}", "trim=0:0.1,loop=79:1,setpts=N/10/TB,"
                                               f"zoompan=z='1+{speed}*on/10':d=1:s=1080x1920:fps=10")
            code, comment, result = self.check(zoom, stopped)
            self.assertEqual((code, self.ids(result)), (0, ["frozen"]), speed)

    def test_changes_in_different_scenes_each_get_a_picture(self):
        two = self.edited("two_changes", "drawbox=x=100:y=1500:w=800:h=300:color=white:t=fill:enable='between(t,0.5,1.9)',"
                                         "drawbox=x=300:y=1500:w=200:h=100:color=white:t=fill:enable='between(t,6.5,7.9)'")
        code, comment, result = self.check(self.video("good"), two)
        self.assertEqual((code, self.ids(result), len(result["pictures"])), (0, [], 2))
        self.assertIn("check the pictures", comment)

    def test_picture_waits_until_an_animation_has_settled(self):
        # The wide bar covers more of the picture while it slides past, but the small one is there to stay.
        plain = self.work / "slide_plain.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=0x1d2b64:s=1080x1920:r=10:d=8",
                        "-c:v", "libx264", "-preset", "ultrafast", str(plain)], check=True)
        slide = self.work / "slide.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(plain), "-vf",
                        "drawbox=x=0:y=300+600*(t-2):w=1080:h=500:color=white:t=fill:enable='between(t,2,3.05)',"
                        "drawbox=x=0:y=900:w=1080:h=350:color=white:t=fill:enable='between(t,3.1,6)'",
                        "-c:v", "libx264", "-preset", "ultrafast", str(slide)], check=True)
        old, new = (measure.measure(p) for p in (plain, slide))
        first = pictures.biggest_changes(old, new)[0]
        self.assertTrue(3.5 <= first <= 5, first)

    def test_letterbox_fails(self):
        code, comment, result = self.check(self.video("good"), self.video("letterbox"))
        self.assertEqual(code, 1)
        self.assertEqual(self.ids(result), ["bars"])
        self.assertIn("black bars above and below", comment)
        self.assertTrue(result["pictures"])

    def test_lost_audio_fails_without_pictures(self):
        code, comment, result = self.check(self.video("good"), self.video("mute"))
        self.assertEqual(code, 1)
        self.assertEqual(self.ids(result), ["no_audio"])
        self.assertEqual(result["fixed_problems"], [])
        self.assertEqual(result["pictures"], [])
        self.assertIn("This change broke the video: there is no sound", comment)

    def test_problem_fixed(self):
        code, comment, result = self.check(self.video("black"), self.video("good"))
        self.assertEqual(code, 0)
        self.assertEqual(self.ids(result, "fixed_problems"), ["black"])
        self.assertIn("No longer a problem: the picture is black", comment.splitlines()[1])
        self.assertEqual(result["pictures"], ["before-after-1.jpg"])  # to show the fix

    def test_restored_sound_and_size_read_correctly(self):
        _, comment, _ = self.check(self.video("mute"), self.video("good"))
        self.assertIn("No longer a problem: there is no sound", comment)
        _, comment, _ = self.check(self.video("letterbox"), self.video("good"))
        self.assertIn("No longer a problem: there are black bars", comment)

    def test_first_run_without_sound_does_not_claim_a_change(self):
        _, comment, result = self.check(None, self.video("mute"))
        self.assertIn("The new video has 1 problem: there is no sound", result["verdict"])
        for word in ("broke", "gone", "is now"):
            self.assertNotIn(word, comment)

    def test_long_black_stretch_is_one_problem(self):
        new = self.work / "three_black.mp4"
        make_video(new, black=(1, 2, 3))
        _, comment, result = self.check(self.video("good"), new)
        self.assertEqual(self.ids(result), ["black"])
        self.assertNotIn("more problem", comment)

    def test_problem_past_the_end_of_the_old_video(self):
        new = self.work / "longer.mp4"
        make_video(new, black=(4,), seconds=(2,) * 5)
        code, _, result = self.check(self.video("good"), new)
        self.assertEqual((code, self.ids(result), len(result["pictures"])), (1, ["black"], 1))

    def test_old_warning_is_not_new(self):
        code, comment, result = self.check(self.video("gap"), self.twin(self.video("gap")))
        self.assertEqual((code, self.ids(result), self.ids(result, "older_problems")), (0, [], ["silence"]))
        self.assertIn("1 older problem still there", comment)
        self.assertEqual(len(comment.splitlines()), 2)

    def test_only_the_added_gap_is_new(self):
        code, _, result = self.check(self.video("gap"), self.video("two_gaps"))
        self.assertEqual(code, 0)  # a new warning shows up but does not fail
        self.assertEqual(self.ids(result), ["silence"])
        self.assertEqual(len(result["new_problems"][0]["times"]), 1)
        self.assertAlmostEqual(result["new_problems"][0]["times"][0][0], 5, delta=0.2)

    def test_different_length_is_mentioned(self):
        code, comment, _ = self.check(self.video("good"), self.video("shorter"))
        self.assertEqual(code, 0)
        self.assertIn("Length changed from 0:08.0 to 0:06.0", comment)
        self.assertIn("watch it once", comment)
        self.assertNotIn("\u2705", comment)

    def test_first_run_never_says_broke(self):
        code, comment, result = self.check(None, self.video("black"))
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "first_run")
        self.assertIn("Nothing to compare with yet", comment)
        self.assertIn("no earlier video", comment)
        self.assertNotIn("broke", comment)
        self.assertTrue(result["pictures"])

    def test_old_render_failed(self):
        code, comment, _ = self.check(self.work / "nowhere.mp4", self.video("black"))
        self.assertEqual(code, 0)
        self.assertIn("old code did not produce a video", comment)

    def test_missing_new_video(self):
        code, comment, result = self.check(self.video("good"), self.work / "nowhere.mp4")
        self.assertEqual((code, result["exit_code"]), (2, 2))
        self.assertIn("no file found named 'nowhere.mp4'. Did the render fail?", comment)

    def test_broken_new_video(self):
        junk = self.work / "junk.mp4"
        junk.write_bytes(b"this is not a video")
        code, comment, _ = self.check(self.video("good"), junk)
        self.assertEqual(code, 2)
        self.assertIn("Could not check the new video", comment)

    def test_wide_project(self):
        """A wide project is judged against its own old video, not against vertical apps."""
        def make(name, size):
            path = self.work / name
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=6", "-f", "lavfi",
                            "-i", "sine=f=300:d=6", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                            str(path)], check=True)
            return path
        wide, same, tall = make("w.mp4", "1920x1080"), make("w2.mp4", "1920x1080"), make("t.mp4", "1080x1920")
        code, comment, result = self.check(wide, same)
        self.assertEqual((code, self.ids(result)), (0, []))
        code, comment, result = self.check(wide, tall)
        self.assertEqual((code, self.ids(result)), (1, ["shape"]))
        self.assertIn("from 1920x1080 to 1080x1920", comment)

    def test_different_size(self):
        small = self.work / "small.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.video("good")), "-vf",
                        "scale=640:640", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", str(small)],
                       check=True)
        code, comment, result = self.check(self.video("good"), small)
        self.assertEqual(code, 1)
        self.assertEqual(self.ids(result), ["shape"])
        self.assertIn("640x640", comment)

    def test_odd_file_names(self):
        if sys.platform == "win32":
            old = self.work / "-old @team \U0001f3a5 [x](y) `z` #1.mp4"
            new = self.work / "new video's 'final' 100% (v2).mp4"
        else:
            old = self.work / "-old @team <b> [x](y) `z` | #1.mp4"
            new = self.work / "new video's \"final\" 100% (v2).mp4"
        shutil.copy(self.video("good"), old)
        shutil.copy(self.video("black"), new)
        code, comment, _ = self.check(old, new)
        self.assertEqual(code, 1)
        for bad in ("@team", "<b>", "[x](y)"):
            self.assertNotIn(bad, comment)
        self.assertIn("@&#8203;team", comment)

    def test_picture_links(self):
        url = "https://example.test/blob/pictures/pr-1/abc/"
        _, comment, _ = self.check(self.video("good"), self.video("black"), "--picture-url", url)
        self.assertIn(f"]({url}before-after-1.jpg?raw=true)", comment)
        _, comment, _ = self.check(self.video("good"), self.video("black"), "--unlinked-pictures")
        self.assertNotIn("![", comment)
        self.assertIn("downloadable files", comment)


if __name__ == "__main__":
    unittest.main()
