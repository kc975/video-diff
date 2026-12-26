"""Tests of the whole command on videos whose length changed: the verdict, comment.md, video-diff.json and the page."""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tests import test_scene_align as made  # noqa: E402
from tests.test_report import Page  # noqa: E402
from tests.test_scene_align import CHART, END, INTRO, QUOTE, SLIDE, STORY, TITLE, box, ffmpeg, longer, scene, words  # noqa: E402
from video_diff import cli, compare, measure, page, pictures, scene_align  # noqa: E402

TALL = 360, 640
YELLOW = 255, 214, 10
GREY = 58, 60, 66
LABEL = made.SceneChanged.LABEL  # QUOTE with a small red label


class LengthCase(made.Videos):
    def with_sound(self, scenes, sound=True, **options):
        """The path of a video of these scenes with a steady tone. Without `sound`, it has an audio track less."""
        silent = self.video(scenes, **options)
        if not sound:
            return silent
        path = silent.with_name(f"sound-{silent.name}")
        if not path.exists():
            seconds = sum(part[1] for part in scenes)
            ffmpeg("-i", silent, "-f", "lavfi", "-i", f"sine=f=300:d={seconds}", "-c:v", "copy", "-c:a", "aac", path)
        return path

    def compare(self, old, new, *extra, code=0):
        """Run the command. Return (video-diff.json, comment.md, the page, what was printed)."""
        self.out = self.folder / "out" / self.id()
        shutil.rmtree(self.out, ignore_errors=True)
        with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()) as errors:
            got = cli.main([str(old), str(new), "--out", str(self.out), "--comment", "--page", *extra])
        self.assertEqual(code, got, printed.getvalue() + errors.getvalue())
        data = json.loads((self.out / "video-diff.json").read_text(encoding="utf-8"))
        comment = (self.out / "comment.md").read_text(encoding="utf-8")
        html = (self.out / "before-after.html").read_text(encoding="utf-8")
        for text in (json.dumps(data), comment, html):
            self.assertNotIn(str(self.folder), text, "a local folder path leaked")
        self.assertEqual(data["pictures"], sorted(path.name for path in self.out.glob("*.jpg")))
        return data, comment, Page(html), printed.getvalue()

    def assert_before_is_a_guess(self, data, comment, html, why):
        self.assertEqual({None}, {moment["old_at"] for moment in data["moments"]})
        self.assertIn(f"the picture before may be of another scene: {why}", data["note"])
        for text in (comment, html.words):
            self.assertIn("the picture before may be of another scene", text)
        self.assertIn("![Before may be another scene, after at ", comment)

    def share(self, number, color, side, wide):
        """How much of one half of a before/after picture has (nearly) this colour. A wide video has its halves stacked."""
        half = "0" if side == "before" else "1"
        crop = f"iw:(ih-52)/2:0:52+(ih-52)/2*{half}" if wide else f"iw/2:ih-52:iw/2*{half}:52"
        data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", f"before-after-{number}.jpg", "-vf", f"crop={crop},format=rgb24",
                               "-f", "rawvideo", "-"], cwd=self.out, capture_output=True, check=True).stdout
        near = sum(all(abs(value - wanted) < 12 for value, wanted in zip(data[i:i + 3], color)) for i in range(0, len(data), 3))
        return near / (len(data) / 3)


class WhatChanged(LengthCase):
    def test_added_intro(self):
        data, comment, html, printed = self.compare(self.with_sound(STORY), self.with_sound([INTRO] + STORY))
        self.assertEqual(("changed", []), (data["status"], data["new_problems"]))
        moment, = data["moments"]
        self.assertEqual(("added", None, "Added scene"), (moment["kind"], moment["old_at"], moment["title"]))
        self.assertTrue(0 < moment["new_at"] < 2)
        self.assertEqual(["before-after-1.jpg"], data["pictures"])
        # The scenes that only moved are not called changed
        found = data["scene_alignment"]
        self.assertEqual((True, ["added"]), (found["compared"], [change["kind"] for change in found["changes"]]))
        self.assertEqual(["added"] + ["same"] * 4, [part["kind"] for part in found["scenes"]])
        for part in found["scenes"][1:]:
            self.assertAlmostEqual(2, part["starts_later"], delta=0.11)
        for text in (data["verdict"], comment, printed, html.words):
            self.assertIn("Added: a scene of 2.0s at 0:00.0 in the new video", text)
            self.assertIn("Length changed from 0:10.5 to 0:12.5", text)
            self.assertNotIn("Changed:", text)
        self.assertEqual(1, comment.count("!["))
        # Only the old side says that it has no picture
        self.assertGreater(self.share(1, GREY, "before", wide=True), 0.5)
        self.assertLess(self.share(1, GREY, "after", wide=True), 0.1)
        pin, = html.having("pin")
        self.assertNotIn("data-old-at", pin)
        self.assertAlmostEqual(moment["new_at"], float(pin["data-new-at"]), delta=0.002)
        spot, = html.data["spots"]
        self.assertEqual(("before", 0), (spot["missing"]["side"], spot["missing"]["from"]))
        self.assertAlmostEqual(-2, spot["shift"], delta=0.11, msg="after the intro both videos should be in step")
        self.assertEqual(2, html.words.count("Not in this version"))

    def test_removed_middle_scene(self):
        old, new = self.with_sound(STORY, size=TALL), self.with_sound([TITLE, CHART, END], size=TALL)
        data, comment, html, _ = self.compare(old, new)
        moment, = data["moments"]
        self.assertEqual(("changed", "removed", None), (data["status"], moment["kind"], moment["new_at"]))
        self.assertTrue(5.5 < moment["old_at"] < 8.5)
        self.assertAlmostEqual(5.5, moment["at"], delta=0.15)  # where it is missing
        self.assertIn("Removed: a scene of 3.0s at 0:05.5 in the old video", comment)
        self.assertIn(f"![Before at 0:0{moment['old_at']:.1f}: removed scene](before-after-1.jpg)", comment)
        self.assertGreater(self.share(1, GREY, "after", wide=False), 0.5)
        self.assertGreater(self.share(1, (255, 255, 255), "after", wide=False), 0.005, "NOT IN THIS VERSION")
        self.assertLess(self.share(1, GREY, "before", wide=False), 0.1)
        for button in html.having("pin") + html.having("chip") + html.having("shot") + html.having("card"):
            self.assertAlmostEqual(moment["old_at"], float(button["data-old-at"]), delta=0.002)
            self.assertNotIn("data-new-at", button)
        spot, = html.data["spots"]
        self.assertEqual("after", spot["missing"]["side"])
        self.assertTrue(0 < spot["at"] + spot["shift"] - moment["old_at"] < 0.01, "a hair after, so the browser shows that frame")

    def test_shifted_scene_that_also_changed(self):
        old, new = self.with_sound(STORY), self.with_sound([INTRO, TITLE, CHART, LABEL, END])
        data, comment, html, printed = self.compare(old, new)
        added, changed = data["moments"]
        self.assertEqual(("added", "changed"), (added["kind"], changed["kind"]))
        self.assertTrue(5.5 < changed["old_at"] < 8.5)
        self.assertAlmostEqual(2, changed["new_at"] - changed["old_at"], delta=0.05)
        self.assertEqual(["added", "same", "same", "changed", "same"], [part["kind"] for part in data["scene_alignment"]["scenes"]])
        self.assertIn("The video looks different: 1 added scene, 1 changed scene.", data["verdict"])
        self.assertRegex(comment, r"- Changed: 0:0\d\.\d before, 0:\d\d\.\d after")
        self.assertRegex(comment, r"!\[Before at 0:0\d\.\d, after at 0:\d\d\.\d: changed scene - 2 of 2\]\(before-after-2\.jpg\)")
        self.assertIn(page.BOX_NOTE, comment)
        self.assertRegex(printed, r"\n   Changed: 0:0\d\.\d before")
        for side in ("before", "after"):
            self.assertGreater(self.share(2, YELLOW, side, wide=True), 0.002, f"{side} has no yellow outline")
            self.assertEqual(0, self.share(1, YELLOW, side, wide=True), "nothing to outline in an added scene")
        pin = html.having("pin")[1]
        self.assertAlmostEqual(changed["old_at"], float(pin["data-old-at"]), delta=0.002)
        self.assertAlmostEqual(changed["new_at"], float(pin["data-new-at"]), delta=0.002)
        self.assertAlmostEqual(changed["old_at"] - changed["new_at"], html.data["spots"][1]["shift"], delta=0.01)
        self.assertEqual(["before-after-1.jpg", "before-after-2.jpg"], [a["src"] for tag, a in html.tags if tag == "img"])

    def test_timing_only(self):
        old, new = self.with_sound([TITLE, SLIDE, END]), self.folder / "slower.mp4"
        ffmpeg("-i", old, "-f", "lavfi", "-i", "sine=f=300:d=8.7", "-map", "0:v", "-map", "1:a", "-vf", "setpts='if(lt(T,2.5),PTS,if(lt(T,5.5),(2.5+(T-2.5)*1.4)/TB,PTS+1.2/TB))',fps=30",
               "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", new)
        data, comment, html, printed = self.compare(old, new)
        self.assertEqual(("changed", [], [], []), (data["status"], data["new_problems"], data["moments"], data["pictures"]))
        self.assertEqual({"same"}, {part["kind"] for part in data["scene_alignment"]["scenes"]})
        for text in (data["verdict"], comment, html.words, printed):
            self.assertRegex(text, r"Timing only: the part from 0:0[23]\.\d now lasts \d\.\ds longer")
            self.assertNotIn("looks different", text)
        self.assertEqual(([], []), (html.having("pin"), html.having("card")))
        self.assertTrue(html.data["tracks"])

    def test_a_different_shape_is_still_a_failure(self):
        old, new = self.with_sound([TITLE, CHART]), self.with_sound([TITLE, CHART, END], size=TALL)
        with mock.patch.object(cli, "align_videos") as lined_up:
            data, comment, html, _ = self.compare(old, new, code=1)
        lined_up.assert_not_called()
        self.assertEqual(["shape"], [problem["id"] for problem in data["new_problems"]])
        self.assertIsNone(data["scene_alignment"])
        self.assertTrue(data["pictures"])
        self.assertNotIn("tracks", html.data)
        self.assert_before_is_a_guess(data, comment, html, "the video changed shape")


class NextToAProblem(LengthCase):
    def test_lost_sound_does_not_hide_a_changed_scene(self):
        data, comment, _, _ = self.compare(self.with_sound(STORY), self.with_sound([TITLE, CHART, LABEL, longer(END, 3)], sound=False), code=1)
        self.assertEqual(("fail", ["no_audio"]), (data["status"], [problem["id"] for problem in data["new_problems"]]))
        self.assertEqual(["changed"], [moment["kind"] for moment in data["moments"]])
        self.assertTrue(data["verdict"].startswith("This change broke the video: there is no sound"))
        self.assertIn("The picture changed too, so check the picture and watch it once.", data["verdict"])
        self.assertIn("\n- Changed: ", comment)
        self.assertIn("\n- Timing only: the part from 0:08.5 now lasts 1.0s longer", comment)
        self.assertIn("(before-after-1.jpg)", comment)

    def test_a_warning_you_can_see_does_not_hide_one_either(self):
        data, comment, html, printed = self.compare(self.with_sound(STORY), self.with_sound([INTRO, TITLE, CHART, QUOTE, longer(END, 7)]))
        self.assertEqual(("warn", ["frozen"]), (data["status"], [problem["id"] for problem in data["new_problems"]]))
        self.assertEqual(["problem", "added"], [moment["kind"] for moment in data["moments"]])
        self.assertEqual(2, len(data["pictures"]))
        self.assertEqual(2, len(html.having("card")))
        self.assertIn("Timing only: the part from 0:08.5 now lasts 5.0s longer", comment)
        self.assertRegex(printed, r"Look at: [^,\n]*\(frozen [^,\n]*\n")

    def test_a_broken_picture_is_shown_alone(self):
        black = scene("black", 2)
        with mock.patch.object(cli, "align_videos") as lined_up:
            data, comment, html, _ = self.compare(self.with_sound(STORY), self.with_sound([TITLE, black, CHART, QUOTE, END]), code=1)
        lined_up.assert_not_called()
        self.assertEqual(("black", None), (data["new_problems"][0]["id"], data["scene_alignment"]))
        moment = data["moments"][0]
        self.assertEqual(("problem", None, ""), (moment["kind"], moment["old_at"], data["note"]), data["moments"])  # the old one never had it
        self.assertGreater(self.share(1, GREY, "before", wide=True), 0.5, "NOT IN THIS VERSION")
        self.assertIn("![After at 0:03.5: black ", comment)
        self.assertEqual("before", html.data["spots"][0]["missing"]["side"])
        self.assertIn("The old video does not have this scene.", html.words)

    def test_before_shows_the_scene_that_went_black(self):
        """An intro moved every scene, so at the same time the old video shows another one than the one that broke."""
        old, new = self.with_sound(STORY), self.with_sound([INTRO, TITLE, scene("black", 3), QUOTE, END])
        data, comment, html, _ = self.compare(old, new, code=1)
        moment, = data["moments"]
        self.assertEqual(("problem", 6), (moment["kind"], moment["new_at"]))
        self.assertAlmostEqual(4, moment["old_at"], delta=0.05)  # CHART was there from 2.5 to 5.5
        self.assertIn("![Before at 0:04.0, after at 0:06.0: black 0:04.5 - 0:07.5](before-after-1.jpg)", comment)
        self.assertGreater(self.share(1, (32, 48, 64), "before", wide=True), 0.4, "the background of CHART")
        self.assertLess(self.share(1, (40, 48, 24), "before", wide=True), 0.01, "the background of QUOTE")
        spot, = html.data["spots"]
        self.assertAlmostEqual(-2, spot["shift"], delta=0.05)
        for name in ("pin", "chip", "shot", "card"):
            self.assertEqual(["4.000"], [f"{float(button['data-old-at']):.3f}" for button in html.having(name)], name)
        self.assertTrue(html.data["tracks"])

    def test_a_new_scene_right_next_to_the_black_one(self):
        """The new scene can take the place of the one that broke. Then the old video did have it, so nothing may say that it did not."""
        dark, card = scene("0x182040", 2, box(200, 190, 240, 6)), scene("0x101830", 2, box(220, 120, 200, 120))
        for name, scenes, start, end in (("intro before", [dark, scene("black", 2.5), CHART, QUOTE, END], 0, 2.5),
                                         ("after the first", [scene("black", 2.5), dark, CHART, QUOTE, END], 0, 2.5),
                                         ("before the last", [TITLE, CHART, QUOTE, card, scene("black", 2)], 8.5, 10.5),
                                         ("ending", [TITLE, CHART, QUOTE, scene("black", 2), card], 8.5, 10.5)):
            with self.subTest(name):
                data, comment, html, printed = self.compare(self.with_sound(STORY), self.with_sound(scenes), code=1)
                self.assertEqual([None], [moment["old_at"] for moment in data["moments"]])
                for text in (data["note"], printed, html.words):
                    self.assertIn("The picture before may be of another scene", text)
                self.assertIn("![Before may be another scene, after at ", comment)
                self.assertNotIn("The old video does not have this scene", html.words)
                spot, = html.data["spots"]
                self.assertIsNone(spot["missing"])
                self.assertTrue(start <= spot["old_at"] <= end, spot)
                self.assertLess(self.share(1, GREY, "before", wide=True), 0.1, "NOT IN THIS VERSION")
                ends = [track for track in html.data["tracks"] if track[0] > spot["at"]][0]
                self.assertTrue(start - 0.1 <= spot["at"] + ends[1] <= end, "playing to it shows the same scene")

    def test_nobody_knows_where_the_black_scene_was(self):
        old, new = self.with_sound(STORY), self.with_sound([INTRO, TITLE, scene("black", 3), QUOTE, END])
        with mock.patch.object(cli, "match_videos", side_effect=scene_align.CannotAlign("ffmpeg took longer than 600 seconds")):
            data, comment, html, printed = self.compare(old, new, code=1)
        self.assert_before_is_a_guess(data, comment, html, "ffmpeg took longer than 600 seconds")
        self.assertIn("the picture before may be of another scene", printed)
        self.assertGreater(self.share(1, (32, 34, 38), "before", wide=True), self.share(1, (32, 34, 38), "after", wide=True) + 0.02,
                           "MAY BE ANOTHER SCENE is on the picture")

    def test_a_dark_title_card_that_only_moved_is_not_new(self):
        card = scene("black", 2, "drawbox=x=280:y=170:w=60:h=10:color=white:t=fill")
        data, *_ = self.compare(self.with_sound([TITLE, card, END]), self.with_sound([INTRO, TITLE, card, END]))
        self.assertEqual(("changed", ["added"]), (data["status"], [moment["kind"] for moment in data["moments"]]))

    DARK = scene("0x080808", 2.5, box(60, 60, 220, 110, "0x303038"), box(360, 60, 100, 30, "0x303038"))  # a dark design: about 11% is lit
    DIM = scene("0x080808", 2, box(280, 170, 60, 10))

    def test_a_dark_design_that_got_longer_is_not_called_black(self):
        """The old video has another dark scene at that time, so how bright that one was says nothing about this one."""
        old, new = self.with_sound([self.DARK, TITLE, END]), self.with_sound([self.DIM, self.DARK, TITLE, END])
        self.assertIn("almost_black", measure.measure(new)["problems"])
        self.assertLess(measure.lit(measure.measure(old), (0, 2)), compare.LIT)
        data, *_ = self.compare(old, new)
        self.assertEqual(("changed", []), (data["status"], data["new_problems"]))

    def test_a_bright_scene_that_went_dark_still_counts(self):
        bright = scene("0x4060A0", 2, words(200, 150, 10))
        for more in ([], [INTRO]):  # as long as before, and longer
            data, *_ = self.compare(self.with_sound([bright, TITLE, END]), self.with_sound([self.DIM, TITLE, END] + more))
            self.assertEqual(("warn", ["almost_black"]), (data["status"], [problem["id"] for problem in data["new_problems"]]))

    def test_a_dark_scene_that_lost_most_of_its_text_still_counts(self):
        """In a video that is as long as before, the two moments are the same scene. So a little text is enough to compare."""
        text = scene("black", 3, *(words(120, y, 16, height=30) for y in (100, 150, 200)))
        old, new = self.with_sound([INTRO, text, END]), self.with_sound([INTRO, scene("black", 3, words(120, 100, 3)), END])
        self.assertLess(measure.lit(measure.measure(old), (2.1, 4.9)), compare.LIT / 2)
        data, *_ = self.compare(old, new)
        self.assertEqual(("warn", ["almost_black"]), (data["status"], [problem["id"] for problem in data["new_problems"]]))


class CannotBeLinedUp(LengthCase):
    def test_it_says_so_and_goes_on(self):
        new, mute = self.with_sound([INTRO] + STORY), self.with_sound([INTRO] + STORY, sound=False)
        for path, status, code in ((new, "changed", 0), (mute, "fail", 1)):
            with self.subTest(status), \
                    mock.patch.object(cli, "align_videos", side_effect=scene_align.CannotAlign("ffmpeg took longer than 600 seconds")):
                data, comment, html, printed = self.compare(self.with_sound(STORY), path, code=code)
                self.assertEqual((status, [], []), (data["status"], data["moments"], data["pictures"]))
                self.assertEqual((False, [], []), tuple(data["scene_alignment"][key] for key in ("compared", "changes", "scenes")))
                self.assertEqual(0, data["scene_alignment"]["compared_seconds"])
                self.assertNotIn("No moment stands out", html.words)
                for text in (comment, printed, html.words, *data["scene_alignment"]["summary"]):
                    self.assertIn("the scenes could not be lined up", text)
                    self.assertIn("ffmpeg took longer than 600 seconds", text)
                self.assertNotIn("tracks", html.data)

    def test_a_note_is_not_mistaken_for_no_change(self):
        nothing = scene_align.Alignment([], [], [], 10.5, 12.5, "the video changed shape")
        with mock.patch.object(cli, "align_videos", return_value=nothing):
            data, *_ = self.compare(self.with_sound(STORY), self.with_sound([INTRO] + STORY))
        self.assertFalse(data["scene_alignment"]["compared"])
        self.assertIn("the video changed shape", data["scene_alignment"]["summary"][0])


class Around(LengthCase):
    def test_the_same_length_does_not_need_it(self):
        old, new = self.with_sound(STORY), self.with_sound([TITLE, CHART, LABEL, END])
        with mock.patch.object(cli, "align_videos") as lined_up:
            data, comment, html, _ = self.compare(old, new)
        lined_up.assert_not_called()
        moment, = data["moments"]
        self.assertEqual((moment["at"], moment["at"], "changed"), (moment["old_at"], moment["new_at"], moment["kind"]))
        self.assertIsNone(data["scene_alignment"])
        self.assertIn("![Before and after at ", comment)
        self.assertNotIn("Not in this version", html.words)

    def test_without_pictures(self):
        data, comment, *_ = self.compare(self.with_sound(STORY), self.with_sound([INTRO, TITLE, CHART, LABEL, END]), "--no-pictures")
        self.assertEqual((2, []), (len(data["moments"]), data["pictures"]))
        self.assertIn("No problem was found automatically, so watch it once.", data["verdict"])
        self.assertIn("- Changed: ", comment)
        self.assertNotIn("![", comment)

    def test_only_the_first_part_of_a_very_long_video(self):
        with mock.patch.object(scene_align, "MAX_SECONDS", 8), mock.patch.object(cli, "MAX_SECONDS", 8):
            data, comment, html, printed = self.compare(self.with_sound(STORY), self.with_sound([INTRO] + STORY))
        self.assertEqual(["added"], [moment["kind"] for moment in data["moments"]])
        for text in (comment, html.words, printed, data["scene_alignment"]["summary"][-1]):
            self.assertIn("Only the first 0 minutes were compared", text)
        self.assertEqual((True, 8), (data["scene_alignment"]["compared"], data["scene_alignment"]["compared_seconds"]))

    @unittest.skipIf(sys.platform == "win32", "Windows has other signals")
    def test_ctrl_c_while_the_scenes_are_lined_up(self):
        # This ffmpeg does its work, except that it never finishes reading the pictures for scene_align
        tools, temp, started = self.folder / "bin", self.folder / "temp", self.folder / "started"
        tools.mkdir(), temp.mkdir(), started.touch()
        (tools / "ffmpeg").write_text(f'#!/bin/sh\ncase "$*" in *start_time=0*) echo $$ >> "{started}"; exec sleep 60;; esac\n'
                                      f'exec "{shutil.which("ffmpeg")}" "$@"\n')
        (tools / "ffmpeg").chmod(0o755)
        (tools / "ffprobe").symlink_to(shutil.which("ffprobe"))
        process = subprocess.Popen(
            [sys.executable, "-m", "video_diff", str(self.with_sound(STORY)), str(self.with_sound([INTRO] + STORY)), "--out",
             str(self.folder / "stopped")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),  # or it is ignored if the tests run in the background
            env={**os.environ, "PYTHONPATH": str(REPO), "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "TMPDIR": str(temp)})
        for _ in range(600):
            if len(started.read_text().split()) == 2:
                break
            time.sleep(0.1)
        process.send_signal(signal.SIGINT)
        output, errors = process.communicate(timeout=20)
        self.assertEqual((130, "", "Stopped before it was finished, so there is no result.\n"), (process.returncode, output, errors))
        self.assertEqual(2, len(started.read_text().split()))
        for number in map(int, started.read_text().split()):
            with self.assertRaises(ProcessLookupError):
                os.kill(number, 0)
        self.assertEqual([], list(temp.iterdir()), "temporary files were left behind")


class Pieces(unittest.TestCase):
    def test_the_box_is_scaled_to_the_picture_inside_the_panel(self):
        self.assertEqual((320, 90, 480, 180), pictures.scaled_box((0.5, 0.25, 0.75, 0.5), 16 / 9, 640, 360))
        # Wider than a panel can be, so there is an empty strip above and below the picture
        self.assertEqual((0, 48, 640, 208), pictures.scaled_box((0, 0, 1, 1), 4, 640, 256))

    def test_times_do_not_slip_to_the_frame_before(self):
        self.assertAlmostEqual(-61 / 30, page.whole_frames(-2.034, 30), places=6)
        self.assertEqual(-2.015, page.whole_frames(-2.015, 30))  # not a whole number of frames, so leave it


if __name__ == "__main__":
    unittest.main()
