"""Tests of the video-diff command, run the way a person or a coding agent would run it."""
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import video_diff  # noqa: E402
from video_diff import checker, cli, decode, measure, tools  # noqa: E402

CLIP = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]


def ffmpeg(*words):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, words)], check=True)


class CommandCase(unittest.TestCase):
    """Makes three small videos. It holds no tests itself."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.work = Path(folder.name).resolve()
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x568:r=10:d=5", "-f", "lavfi", "-i", "sine=f=300:d=5", *CLIP,
               cls.work / "old.mp4")
        for name, look in (("broken", "drawbox=color=black:t=fill:enable='between(t,2,3.9)'"),
                           ("moved", "drawbox=x=40:y=400:w=90:h=60:color=white:t=fill:enable='gt(t,3)'")):
            ffmpeg("-i", cls.work / "old.mp4", "-vf", look, *CLIP, cls.work / f"{name}.mp4")
        shutil.copy(cls.work / "old.mp4", cls.work / "same.mp4")

    def setUp(self):
        self.out = self.work / "video-diff-out"  # the default, because everything runs inside `work`
        shutil.rmtree(self.out, ignore_errors=True)

    def command(self, *words, code=0, env=None):
        environment = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONIOENCODING": "utf-8", **(env or {})}
        done = subprocess.run([sys.executable, "-m", "video_diff", *map(str, words)], cwd=self.work, capture_output=True,
                              text=True, encoding="utf-8", env=environment)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def files(self):
        return sorted(path.name for path in self.out.iterdir())


class Basics(CommandCase):
    def test_black_ending_includes_the_time_the_last_frame_is_shown(self):
        ffmpeg("-i", self.work / "old.mp4", "-vf", "drawbox=color=black:t=fill:enable='gte(t,4)'",
               "-r", "20", *CLIP, self.work / "black-ending.mp4")
        done = self.command("old.mp4", "black-ending.mp4", "--no-pictures", "--json", code=1)
        black = next(p for p in json.loads(done.stdout)["new_problems"] if p["id"] == "black")
        (start, end), = black["times"]
        # Older ffmpeg can place the pictures one step earlier, so allow one picture either way. It is still a full second.
        self.assertAlmostEqual(start, 4.0, delta=0.051)
        self.assertAlmostEqual(end, 5.0, delta=0.051)
        self.assertGreaterEqual(round(end - start, 2), 1.0)

    def test_a_complete_video_of_one_to_three_frames_is_not_damaged(self):
        for name, frames in (("three", 3), ("two", 2), ("one", 1)):
            with self.subTest(frames=frames):
                ffmpeg("-i", self.work / "old.mp4", "-map", "0:v:0", "-frames:v", frames, "-c", "copy",
                       self.work / f"{name}.mp4")
                done = self.command("--new", f"{name}.mp4", "--fail-first-run", "--no-pictures", "--json")
                result = json.loads(done.stdout)
                self.assertEqual(result["status"], "first_run")
                self.assertNotIn("cutoff", [p["id"] for p in result["new_problems"]])

        ffmpeg("-i", self.work / "one.mp4", "-vf", "drawbox=color=black:t=fill", *CLIP, self.work / "one-black.mp4")
        done = self.command("--new", "one-black.mp4", "--fail-first-run", "--no-pictures", "--json", code=1)
        result = json.loads(done.stdout)
        problems = {p["id"]: p["times"] for p in result["new_problems"]}
        self.assertEqual(problems["black"], [[0.0, 0.1]])
        self.assertNotIn("cutoff", problems)

    def test_removed_and_new_black_scenes_are_both_reported(self):
        for name, start, end in (("early", 1, 1.75), ("late", 2.4, 3.1)):
            ffmpeg("-i", self.work / "old.mp4", "-vf",
                   f"drawbox=color=black:t=fill:enable='between(t,{start},{end})'",
                   *CLIP, self.work / f"{name}.mp4")
        done = self.command("early.mp4", "late.mp4", "--no-pictures", "--json", code=1)
        result = json.loads(done.stdout)
        self.assertEqual([p["times"] for p in result["new_problems"] if p["id"] == "black"], [[[2.4, 3.2]]])
        self.assertEqual([p["times"] for p in result["fixed_problems"] if p["id"] == "black"], [[[1.0, 1.8]]])

        ffmpeg("-i", self.work / "late.mp4", "-vf", "fps=20", *CLIP, self.work / "late-faster.mp4")
        done = self.command("early.mp4", "late-faster.mp4", "--no-pictures", "--json", code=1)
        result = json.loads(done.stdout)
        self.assertIn("The frame rate changed from 10 to 20 fps.", result["verdict"])
        self.assertEqual([p["id"] for p in result["new_problems"]], ["black"])
        self.assertEqual([p["id"] for p in result["fixed_problems"]], ["black"])

    def test_size_warning_also_says_the_frame_rate_changed(self):
        ffmpeg("-i", self.work / "old.mp4", "-vf", "scale=640:1136,fps=20", *CLIP, self.work / "large.mp4")
        done = self.command("old.mp4", "large.mp4", "--no-pictures", "--json")
        result = json.loads(done.stdout)
        self.assertEqual(result["status"], "warn")
        self.assertIn("The frame rate changed from 10 to 20 fps.", result["verdict"])

    def test_two_names_are_enough(self):
        text = self.command("old.mp4", "broken.mp4", code=1).stdout
        self.assertIn("This change broke the video: the picture is black from 0:02.0 to 0:03.9.", text)
        self.assertIn("Try: Check that the scene's images", text)
        self.assertIn("Add --page to watch both videos side by side in your browser.", text)
        self.assertEqual(self.files(), [".gitignore", "before-after-1.jpg", "video-diff.json"])
        self.assertIn(str(self.out / "before-after-1.jpg"), text)

    def test_old_and_new_options_still_work(self):
        named = self.command("--old", "old.mp4", "--new", "broken.mp4", code=1).stdout
        self.assertEqual(named, self.command("old.mp4", "broken.mp4", code=1).stdout)

    def test_same_video_passes(self):
        text = self.command("old.mp4", "same.mp4").stdout
        self.assertTrue(text.startswith("\u2705 Nothing got worse.\n"), text)

    def test_page_says_exactly_where_it_is(self):
        text = self.command("old.mp4", "--page", "broken.mp4", code=1).stdout  # options may go anywhere
        page = Path(re.search(r"Side by side: +(.+)", text)[1])
        self.assertEqual(page, self.out / "before-after.html")
        html = page.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'src="([^"]+\.mp4)"', html), ["../old.mp4", "../broken.mp4"])
        self.assertNotIn(str(self.work), html)

    def test_comment_only_when_asked(self):
        self.command("old.mp4", "broken.mp4", "--comment", code=1)
        self.assertTrue((self.out / "comment.md").read_text(encoding="utf-8").startswith("<!-- video-diff -->\n### "))
        self.command("old.mp4", "same.mp4")
        self.assertEqual(self.files(), [".gitignore", "video-diff.json"], "old results were left behind")

    def test_no_pictures(self):
        text = self.command("old.mp4", "moved.mp4", "--no-pictures").stdout
        self.assertEqual(self.files(), [".gitignore", "video-diff.json"])
        self.assertRegex(text, r"The video looks different\. No problem was found automatically, so look at 0:0[345]\.")

    def test_another_folder(self):
        folder = Path("100%d done") / ("a #b" if sys.platform == "win32" else "a:b")
        self.command("old.mp4", "same.mp4", "--out", folder, "--page")
        self.assertTrue((self.work / folder / "before-after.html").is_file())
        self.command("old.mp4", "broken.mp4", "--out", folder, code=1)
        self.assertTrue((self.work / folder / "before-after-1.jpg").is_file())

    def test_a_folder_of_yours_is_left_alone(self):
        mine = self.work / "mine"
        mine.mkdir()
        (mine / "comment.md").write_text("my own notes")
        self.command("old.mp4", "same.mp4", "--out", "mine")
        self.assertEqual((mine / "comment.md").read_text(), "my own notes")
        self.assertFalse((mine / ".gitignore").exists())

    def test_name_that_starts_with_a_hyphen(self):
        shutil.copy(self.work / "same.mp4", self.work / "-new.mp4")
        self.command("old.mp4", "-new.mp4")

    def test_a_single_video_is_not_called_both(self):
        text = self.command("--new", "old.mp4").stdout
        self.assertIn("Add --page to watch the video in your browser.", text)
        self.assertNotIn("both", text)
        text = self.command("--new", "old.mp4", "--page").stdout
        self.assertEqual(Path(re.search(r"\nPage: +(.+)", text)[1]), self.out / "before-after.html")

    def test_you_are_told_if_the_page_names_your_folders(self):
        inside = self.command("old.mp4", "same.mp4", "--page")
        self.assertNotIn("Before you share", inside.stderr)
        away = self.work / "private name"
        away.mkdir(exist_ok=True)
        shutil.copy(self.work / "old.mp4", away)
        done = self.command("private name/old.mp4", "same.mp4", "--page", "--out", "some/deep/folder")
        self.assertIn("Before you share before-after.html: its links to the videos show the names of the folders", done.stderr)

    def test_version_and_help(self):
        self.assertEqual(self.command("--version").stdout, f"video-diff {video_diff.__version__}\n")
        text = self.command("--help").stdout
        for word in ("OLD NEW", "--out", "--page", "--json", "--comment", "--no-pictures", "exit codes"):
            self.assertIn(word, text)

    def test_terminal_that_cannot_show_emoji(self):
        self.assertIn("Nothing got worse", self.command("old.mp4", "same.mp4", env={"PYTHONIOENCODING": "ascii"}).stdout)


class ForPrograms(CommandCase):
    def read(self, *words, code=0):
        done = self.command(*words, "--json", code=code)
        return json.loads(done.stdout)  # fails if anything else was printed

    def test_broken_video(self):
        data = self.read("old.mp4", "broken.mp4", "--page", "--comment", code=1)
        self.assertEqual((data["status"], data["exit_code"], data["out"]), ("fail", 1, "video-diff-out"))
        problem, = data["new_problems"]
        self.assertEqual((problem["id"], problem["level"]), ("black", "FAIL"))
        self.assertAlmostEqual(problem["times"][0][0], 2, delta=0.2)
        self.assertTrue(problem["fix"])
        self.assertEqual(data["old"], {"file": "old.mp4", "seconds": 5.0, "width": 320, "height": 568, "fps": 10.0})
        for name in (*data["pictures"], data["page"], data["comment"]):
            self.assertTrue((self.out / name).is_file(), name)
        self.assertNotIn("\\u", data["verdict"])
        self.assertNotIn(str(self.work), json.dumps(data))
        saved = json.loads((self.out / "video-diff.json").read_text(encoding="utf-8"))
        self.assertEqual({**saved, "out": "video-diff-out"}, data)

    def test_every_other_status(self):
        self.assertEqual(self.read("old.mp4", "same.mp4")["status"], "ok")
        changed = self.read("old.mp4", "moved.mp4")
        self.assertEqual((changed["status"], changed["new_problems"], len(changed["moments"])), ("changed", [], 1))
        self.assertEqual(self.read("--new", "broken.mp4")["status"], "first_run")
        self.assertEqual(self.read("old.mp4", "nowhere.mp4", code=2)["status"], "error")
        ffmpeg("-i", self.work / "old.mp4", "-an", "-c", "copy", self.work / "mute.mp4")
        self.assertEqual(self.read("old.mp4", "mute.mp4", code=1)["new_problems"][0]["id"], "no_audio")
        ffmpeg("-i", self.work / "old.mp4", "-c:v", "copy", "-af", "volume=0:enable='between(t,1,3)'", "-c:a", "aac",
               self.work / "gap.mp4")
        self.assertEqual(self.read("old.mp4", "gap.mp4")["status"], "warn")


    def test_every_error_has_the_same_fields(self):
        """A script that reads data["new_problems"] must never crash because this time something else went wrong."""
        fields = list(self.read("old.mp4", "broken.mp4", code=1))
        (self.work / "junk.mp4").write_bytes(b"not a video")
        shut = self.work / "shut-for-json"
        shut.mkdir(mode=0o500)
        cases = {("old.mp4", "nowhere.mp4"): "no file found", ("old.mp4", "junk.mp4"): "could not read",
                 ("old.mp4", "same.mp4", "--out", "old.mp4"): "'old.mp4' is a file. Give --out the name of a folder.",
                 ("old.mp4",): "give two videos", ("old.mp4", "same.mp4", "--pages"): "unrecognized arguments: --pages",
                 ("", "same.mp4"): "name of a video is empty", ("old.mp4", "same.mp4", "--out", ""): "--out",
                 ("old.mp4", "same.mp4", "--out"): "expected one argument"}
        if sys.platform != "win32" and os.geteuid():
            cases["old.mp4", "same.mp4", "--out", "shut-for-json/x"] = "cannot be used (Permission denied): 'shut-for-json/x'"
        for words, says in cases.items():
            with self.subTest(words):
                data = self.read("--json", *words, code=2) if words[-1] == "--out" else self.read(*words, code=2)
                self.assertEqual(list(data), fields)
                self.assertEqual((data["status"], data["exit_code"], data["error"]), ("error", 2, data["verdict"]))
                self.assertIn(says, data["error"])
                self.assertEqual([data[name] for name in ("new_problems", "fixed_problems", "older_problems", "moments", "pictures")],
                                 [[]] * 5)
                self.assertEqual([data[name] for name in ("old", "new", "scene_alignment", "page", "comment")], [None] * 5)
        self.assertIsNone(self.read("old.mp4", "same.mp4")["error"])
        self.assertIsNone(self.read("old.mp4", code=2)["out"])
        self.assertEqual(self.read("old.mp4", "same.mp4", "--out", "old.mp4", code=2)["out"], "old.mp4")

    def test_a_bug_while_saving_does_not_look_like_a_broken_video(self):
        with mock.patch.object(cli.report, "page_text", side_effect=RuntimeError("on purpose")), \
                mock.patch("sys.stdout", io.StringIO()) as printed, mock.patch("sys.stderr", io.StringIO()):
            code = cli.main([str(self.work / "old.mp4"), str(self.work / "broken.mp4"), "--out", str(self.out), "--page", "--json"])
        self.assertEqual((code, json.loads(printed.getvalue())["status"]), (2, "error"))


class NoOldVideo(CommandCase):
    """Without an old video the check can't do its work. That must be said every time, also if the new video looks fine."""

    def read(self, *words, code=0):
        done = self.command(*words, "--json", "--comment", "--page", code=code)
        return (json.loads(done.stdout), (self.out / "comment.md").read_text(encoding="utf-8"),
                (self.out / "before-after.html").read_text(encoding="utf-8"))

    def test_an_empty_name_is_a_mistake_and_not_a_missing_video(self):
        for words in (("", "old.mp4"), ("old.mp4", ""), ("--old", "", "--new", "old.mp4"), ("--old", "old.mp4", "--new", ""),
                      ("", "old.mp4", "--old-optional"), ("--old", "", "--new", "old.mp4", "--old-optional")):
            with self.subTest(words):
                done = self.command(*words, code=2)
                self.assertIn("the name of a video is empty. Is a variable in your script not set?", done.stderr)
                self.assertEqual(done.stdout, "")

    def test_a_failed_old_render_is_always_mentioned(self):
        (self.work / "junk.mp4").write_bytes(b"not a video")
        for old, says in (("nowhere.mp4", "The old code did not produce a video, so there is nothing to compare with."),
                          ("junk.mp4", "The old video could not be read, so there is nothing to compare with.")):
            for new in ("old.mp4", "broken.mp4"):  # one that looks clean, and one that does not
                with self.subTest((old, new)):
                    data, comment, page = self.read(old, new, "--old-optional")
                    self.assertEqual((data["status"], data["note"]), ("first_run", says))
                    self.assertIn(says, comment)
                    self.assertIn(says, page)
                    self.assertIn(says, self.command(old, new, "--old-optional").stdout)

    def test_a_broken_new_video_fails_in_a_pull_request_all_the_same(self):
        data, comment, _ = self.read("nowhere.mp4", "broken.mp4", "--old-optional", "--fail-first-run", code=1)
        self.assertEqual((data["status"], data["exit_code"], data["new_problems"][0]["id"]), ("fail", 1, "black"))
        self.assertTrue(data["verdict"].startswith("The new video is broken: the picture is black from 0:02.0 to 0:03.9"), data["verdict"])
        self.assertIn("The old code did not produce a video", comment)
        # Fine, or not to everyone's taste: a video without sound can be on purpose, and there is no old one to tell
        ffmpeg("-i", self.work / "old.mp4", "-an", "-c", "copy", self.work / "no-sound.mp4")
        for new in ("old.mp4", "no-sound.mp4"):
            data, comment, _ = self.read("nowhere.mp4", new, "--old-optional", "--fail-first-run")
            self.assertEqual(data["status"], "first_run")
            self.assertIn("The old code did not produce a video", comment)

    def test_a_full_disk_is_not_blamed_on_the_old_video(self):
        def full(path):
            raise tools.CannotCheck("temporary files cannot be saved (No space left on device).")

        def damaged(path):
            raise tools.BadFile("ffprobe could not read it.")
        self.assertIn("could not be read", cli.for_old(damaged, Path("a.mp4"), True)[1])
        with self.assertRaisesRegex(tools.CannotCheck, "No space left"):
            cli.for_old(full, Path("a.mp4"), True)

    def test_an_ffmpeg_that_was_stopped_is_not_blamed_on_the_old_video(self):
        """Such as by a computer without enough memory. Then nothing was compared, and that must not pass."""
        def stopped(number):
            return lambda *words, **options: subprocess.CompletedProcess(words, -number, "", "")
        for number, reason in ((9, tools.CannotCheck), (15, tools.CannotCheck), (11, tools.BadFile)):  # 11: a damaged file made it crash
            with self.subTest(number), mock.patch.object(decode, "run", stopped(number)), self.assertRaises(tools.CannotCheck) as raised:
                checker.check(self.work / "old.mp4")
            self.assertIs(reason, type(raised.exception))


class ResultsFolder(CommandCase):
    def symlink(self, path, target):
        try:
            path.symlink_to(target)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows did not grant permission to create symbolic links")
            raise

    def refused_as_input(self, side, given, video, *words):
        """Give `given` as the old or the new video. The run must stop, and `video` must keep every byte."""
        pair = (given, "same.mp4") if side == "old" else ("same.mp4", given)
        done = self.command(*pair, "--comment", "--json", *words, code=2)
        self.assertIn("would overwrite an input video", json.loads(done.stdout)["error"])
        self.assertEqual(video.read_bytes(), (self.work / "old.mp4").read_bytes())

    def test_report_does_not_replace_a_video_input(self):
        self.out.mkdir()
        original = (self.work / "old.mp4").read_bytes()
        pictures = [f"before-after-{n}.jpg" for n in range(1, 6)]
        parts = [".video-diff.json.part", ".before-after.html.part", ".comment.md.part"]
        for side in ("old", "new"):
            for artifact in ("video-diff.json", "before-after.html", *pictures, *parts):
                with self.subTest(side=side, artifact=artifact):
                    source = self.out / artifact
                    source.write_bytes(original)
                    self.refused_as_input(side, source, source)
                    source.unlink()

    def test_nothing_is_removed_when_a_result_would_replace_an_input_video(self):
        self.out.mkdir()
        earlier = [self.out / name for name in ("video-diff.json", "before-after.html", "before-after-1.jpg")]
        for path in earlier:
            path.write_text("from an earlier run")
        source = self.out / "before-after-5.jpg"  # the last one that is looked at
        source.write_bytes((self.work / "old.mp4").read_bytes())
        self.refused_as_input("new", source, source)
        self.assertEqual([path.read_text() for path in earlier], ["from an earlier run"] * 3)

    def test_another_way_to_write_an_input_video_does_not_get_it_replaced(self):
        source = self.work / "video-diff.json"  # here the results folder is the folder the command runs in
        original = (self.work / "old.mp4").read_bytes()
        self.addCleanup(source.unlink, missing_ok=True)
        # A folder that is not there, or a file used as one, means ".." can't be followed until the path is tidied.
        for side in ("old", "new"):
            for given, out in (("video-diff.json", "nofolder/.."), ("nofolder/../video-diff.json", "."),
                               ("old.mp4/../video-diff.json", "."), ("nofolder/../video-diff.json", "nofolder/..")):
                with self.subTest(side=side, given=given, out=out):
                    source.write_bytes(original)
                    self.refused_as_input(side, given, source, "--out", out)

    def test_another_name_for_an_input_video_does_not_get_it_replaced(self):
        self.out.mkdir()
        original = (self.work / "old.mp4").read_bytes()
        result, other = self.out / "video-diff.json", self.work / "other-name.mp4"
        capitals = self.out / "Video-Diff.JSON"
        capitals.touch()
        ignores_capitals = result.exists()  # a Mac or Windows disk does, so there this is the report's own name
        capitals.unlink()
        # Every part starts without a report and takes it away again, so none depends on the one before.
        for side in ("old", "new"):
            with self.subTest(side=side, name="capitals"):
                capitals.write_bytes(original)
                if ignores_capitals:
                    self.refused_as_input(side, capitals, capitals)
                else:  # Linux keeps them apart, so the video is not in the way
                    pair = (capitals, "same.mp4") if side == "old" else ("same.mp4", capitals)
                    self.command(*pair)
                    self.assertEqual(capitals.read_bytes(), original)
                capitals.unlink()
                result.unlink(missing_ok=True)
            with self.subTest(side=side, name="hard link"):
                result.write_bytes(original)
                os.link(result, other)  # a second name for the same file
                self.refused_as_input(side, other, result)
                other.unlink()
                result.unlink()
        for side in ("old", "new"):  # last, because Windows may not allow links
            with self.subTest(side=side, name="symbolic link"):
                result.write_bytes(original)
                self.symlink(other, result)  # a link to a video that is in the results folder
                self.refused_as_input(side, other, other)
                other.unlink()
                result.unlink()

    def test_a_comment_that_is_not_ours_is_kept(self):
        self.out.mkdir()
        target = self.work / "important.txt"
        target.write_text("mine")
        comment = self.out / "comment.md"
        for kind in ("file", "link", "folder"):
            with self.subTest(kind):
                if kind == "link":
                    self.symlink(comment, target)
                elif kind == "folder":
                    comment.mkdir()
                else:
                    comment.write_text("my own notes")
                before = comment.lstat()
                done = self.command("old.mp4", "broken.mp4", "--comment", code=2)
                self.assertIn("already has a comment.md that video-diff did not make", done.stderr)
                self.assertEqual((comment.lstat().st_mtime_ns, target.read_text()), (before.st_mtime_ns, "mine"))
                self.command("old.mp4", "broken.mp4", code=1)  # it is only in the way if there has to be a new one
                self.assertTrue(os.path.lexists(comment))
                comment.rmdir() if kind == "folder" else comment.unlink()
        self.command("old.mp4", "broken.mp4", "--comment", code=1)
        self.command("old.mp4", "broken.mp4", "--comment", code=1)  # its own is replaced
        self.assertEqual([path.name for path in self.out.iterdir() if path.name.endswith(".part")], [])

    def test_other_results_are_replaced_and_not_written_through_a_link(self):
        self.out.mkdir()
        target = self.work / "elsewhere.txt"
        target.write_text("mine")
        for name in ("video-diff.json", "before-after.html", "before-after-1.jpg"):
            self.symlink(self.out / name, target)
        self.command("old.mp4", "broken.mp4", "--page", code=1)
        self.assertEqual(target.read_text(), "mine")
        self.assertFalse(any(path.is_symlink() for path in self.out.iterdir()))

    @unittest.skipIf(cli.fcntl is None, "Windows has no such lock")
    def test_two_runs_in_one_folder_do_not_mix(self):
        self.out.mkdir()
        with cli.only_run(self.out, "video-diff-out"):
            done = self.command("old.mp4", "broken.mp4", code=2)
            self.assertIn("another video-diff is still busy in 'video-diff-out'", done.stderr)
            self.assertEqual(self.files(), [])
            self.command("old.mp4", "same.mp4", "--out", "own-folder")
        self.command("old.mp4", "broken.mp4", code=1)


class CouldNotCheck(CommandCase):
    """Exit code 1 means "the video broke", so every other trouble has to be 2."""

    def refused(self, *words, says, env=None):
        done = self.command(*words, code=2, env=env)
        self.assertIn(says, done.stderr)
        self.assertEqual(done.stdout, "")

    def test_missing_or_damaged_files(self):
        (self.work / "junk.mp4").write_bytes(b"not a video")
        (self.work / "empty.mp4").touch()
        self.refused("old.mp4", "nowhere.mp4", says="new video: no file found named 'nowhere.mp4'. Did the render fail?")
        self.refused("old.mp4", "junk.mp4", says="new video: ffprobe could not read 'junk.mp4'")
        self.refused("old.mp4", "empty.mp4", says="'empty.mp4' is empty")
        # A mistyped OLD must never look like a clean result.
        self.refused("nowhere.mp4", "old.mp4", says="old video: no file found named 'nowhere.mp4'")
        self.refused("junk.mp4", "old.mp4", says="old video: ffprobe could not read 'junk.mp4'")

    def test_old_video_may_be_missing_when_you_say_so(self):
        for old in ("nowhere.mp4", "junk.mp4"):
            (self.work / "junk.mp4").write_bytes(b"not a video")
            self.assertIn("Nothing to compare with yet", self.command(old, "broken.mp4", "--old-optional").stdout)

    def test_same_file_twice(self):
        self.refused("old.mp4", self.work / "old.mp4", says="the same file")

    def test_wrong_arguments(self):
        for words, says in (((), "give two videos"), (("old.mp4",), "(1 given)"), (("a", "b", "c"), "(3 given)"),
                            (("old.mp4", "same.mp4", "--new", "x.mp4"), "not both"), (("--old", "old.mp4"), "give two videos"),
                            (("old.mp4", "same.mp4", "--pages"), "unrecognized")):
            with self.subTest(words):
                self.refused(*words, says=says)

    def test_no_ffmpeg(self):
        self.refused("old.mp4", "same.mp4", says="ffmpeg and ffprobe not found. Install ffmpeg", env={"PATH": ""})

    def test_results_folder_that_cannot_be_used(self):
        self.refused("old.mp4", "same.mp4", "--out", "old.mp4",
                     says="results folder cannot be used, because 'old.mp4' is a file. Give --out the name of a folder.")
        self.refused("old.mp4", "same.mp4", "--out", "old.mp4/inside", says="'old.mp4/inside'")

    def test_the_real_reason_is_given(self):
        (self.work / "folder.mp4").mkdir(exist_ok=True)
        for words, side in ((("old.mp4", "folder.mp4"), "new"), (("folder.mp4", "old.mp4"), "old")):
            done = self.command(*words, code=2)
            self.assertIn(f"the {side} video: expected a video file, got a directory named 'folder.mp4'.", done.stderr)
            self.assertNotIn("render fail", done.stderr)
        self.refused("old.mp4", "old.mp4/clip.mp4", says="no file found named 'clip.mp4'")
        self.assertIn("could not be read", self.command("folder.mp4", "old.mp4", "--old-optional").stdout)

    @unittest.skipIf(sys.platform == "win32" or not os.geteuid(), "needs a user who can be locked out")
    def test_no_permission_is_not_called_damage(self):
        locked, shut = self.work / "locked.mp4", self.work / "shut"
        shutil.copy(self.work / "old.mp4", locked)
        shut.mkdir()
        shutil.copy(locked, shut / "inside.mp4")
        locked.chmod(0), shut.chmod(0)
        self.addCleanup(shut.chmod, 0o700)
        for words in (("old.mp4", "locked.mp4"), ("locked.mp4", "old.mp4"), ("old.mp4", "shut/inside.mp4")):
            done = self.command(*words, code=2)
            self.assertIn("no permission to read", done.stderr)
            self.assertNotRegex(done.stderr, "damaged|no file found|itself hit an error")

    @unittest.skipIf(sys.platform == "win32" or not os.geteuid(), "needs a user who can be locked out")
    def test_nothing_is_measured_when_the_results_cannot_be_saved(self):
        shut = self.work / "read-only"
        shut.mkdir(mode=0o500)
        with mock.patch.object(cli, "measure") as measured, mock.patch("sys.stderr"):
            self.assertEqual(cli.main([str(self.work / "old.mp4"), str(self.work / "moved.mp4"), "--out", str(shut)]), 2)
        measured.assert_not_called()
        self.refused("old.mp4", "moved.mp4", "--out", "read-only", says="results folder cannot be used (Permission denied)")

    def test_nothing_is_measured_when_a_file_is_no_good(self):
        good, junk, folder = self.work / "old.mp4", self.work / "junk.mp4", self.work / "a-folder"
        junk.write_bytes(b"not a video")
        folder.mkdir(exist_ok=True)
        for bad in (junk, folder, self.work / "nowhere.mp4"):
            for words in ((bad, good), (good, bad)):
                with self.subTest(words), mock.patch.object(cli, "measure") as measured, mock.patch("sys.stderr"):
                    self.assertEqual(cli.main([*map(str, words), "--out", str(self.out)]), 2)
                    measured.assert_not_called()


class SoundAndPicture(CommandCase):
    """A problem you can only hear must not hide a changed picture, and getting sound back is not a problem."""

    def make(self, name, source, *words):
        path = self.work / name
        if not path.exists():
            ffmpeg("-i", self.work / source, *words, path)
        return name

    def read(self, *words, code=0):
        return json.loads(self.command(*words, "--json", code=code).stdout)

    def test_changed_picture_is_shown_next_to_a_sound_problem(self):
        mute = self.make("moved-mute.mp4", "moved.mp4", "-an", "-c", "copy")
        quiet = self.make("moved-quiet.mp4", "moved.mp4", "-c:v", "copy", "-af", "volume=-15dB", "-c:a", "aac")
        gap = self.make("moved-gap.mp4", "moved.mp4", "-c:v", "copy", "-af", "volume=0:enable='between(t,1,3)'", "-c:a", "aac")
        for new, status, problem, code in ((mute, "fail", "no_audio", 1), (quiet, "warn", "quiet", 0), (gap, "warn", "silence", 0)):
            with self.subTest(new):
                data = self.read("old.mp4", new, "--comment", "--page", code=code)
                self.assertEqual((data["status"], [p["id"] for p in data["new_problems"]]), (status, [problem]))
                self.assertEqual(data["pictures"], ["before-after-1.jpg"])
                self.assertTrue(3 <= data["moments"][0]["at"] <= 5, data["moments"])
                self.assertTrue(data["verdict"].endswith("The picture changed too, so check the picture."), data["verdict"])
                self.assertIn("![Before and after", (self.out / "comment.md").read_text(encoding="utf-8"))
                self.assertIn("The picture looks different here.", (self.out / "before-after.html").read_text(encoding="utf-8"))
        self.assertIn("The picture changed too, so look at 0:0", self.command("old.mp4", mute, "--no-pictures", code=1).stdout)

    def test_same_picture_stays_out_of_it(self):
        data = self.read("old.mp4", self.make("old-mute.mp4", "old.mp4", "-an", "-c", "copy"), code=1)
        self.assertEqual((data["moments"], data["pictures"]), ([], []))
        self.assertNotIn("picture", data["verdict"])

    def test_pauses_in_restored_sound_are_not_new(self):
        mute = self.make("old-mute.mp4", "old.mp4", "-an", "-c", "copy")
        silent = self.make("old-silent.mp4", "old.mp4", "-c:v", "copy", "-af", "volume=0", "-c:a", "aac")
        pause = self.make("pause.mp4", "old.mp4", "-c:v", "copy", "-af", "volume=0:enable='between(t,1,3)'", "-c:a", "aac")
        faint = self.make("faint.mp4", "old.mp4", "-c:v", "copy", "-af", "volume=-15dB", "-c:a", "aac")
        for old, new in ((mute, pause), (silent, pause), (mute, faint)):
            with self.subTest((old, new)):
                data = self.read(old, new)
                self.assertEqual((data["status"], data["new_problems"]), ("ok", []))
                self.assertEqual([p["id"] for p in data["fixed_problems"]], ["no_audio"])
                self.assertNotIn("Worth a look", data["verdict"])
        # A pause that was not there before is still pointed out, and so is new sound that is far too loud.
        self.assertEqual([p["id"] for p in self.read("old.mp4", pause)["new_problems"]], ["silence"])
        loud = self.make("loud.mp4", "old.mp4", "-c:v", "copy", "-af", "volume=40", "-c:a", "aac")
        self.assertEqual([p["id"] for p in self.read(mute, loud)["new_problems"]], ["clipping"])


@unittest.skipIf(sys.platform == "win32", "Windows has other signals and pipes")
class StoppedHalfway(CommandCase):
    def begin(self, *words, env=None, ignore=(), **more):
        def signals():  # a shell makes what it starts in the background ignore Ctrl-C, and that would be passed on
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(number, signal.SIG_IGN if number in ignore else signal.SIG_DFL)
        return subprocess.Popen([sys.executable, "-m", "video_diff", *words], cwd=self.work, stderr=subprocess.PIPE, text=True,
                                preexec_fn=signals, env={**os.environ, "PYTHONPATH": str(REPO), **(env or {})}, **more)

    def begin_and_hang(self, *videos, wanted, **more):
        """Start with an ffmpeg that never finishes, and wait until `wanted` of them run. It writes down its process number."""
        tools, self.temp, self.started = self.work / "bin", self.work / "temp", self.work / "started"
        if not tools.exists():
            tools.mkdir(), self.temp.mkdir()
            (tools / "ffmpeg").write_text(f'#!/bin/sh\necho $$ >> "{self.started}"\nexec sleep 60\n')
            (tools / "ffmpeg").chmod(0o755)
            (tools / "ffprobe").symlink_to(shutil.which("ffprobe"))
        self.started.write_text("")
        process = self.begin(*videos, stdout=subprocess.PIPE, start_new_session=True,
                             env={"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "TMPDIR": str(self.temp)}, **more)
        for _ in range(300):
            if len(self.started.read_text().split()) == wanted:
                break
            time.sleep(0.1)
        self.assertEqual(len(self.started.read_text().split()), wanted)
        return process

    def assert_all_gone(self, process, code):
        output, errors = process.communicate(timeout=20)
        self.assertEqual((process.returncode, output), (code, ""), errors)
        self.assertEqual(errors, "Stopped before it was finished, so there is no result.\n")
        for number in map(int, self.started.read_text().split()):
            with self.assertRaises(ProcessLookupError, msg="an ffmpeg was left running"):
                os.kill(number, 0)
        self.assertEqual(list(self.temp.iterdir()), [], "temporary files were left behind")

    def test_ctrl_c_stops_everything_quietly(self):
        for videos in (("old.mp4", "moved.mp4"), ("old.mp4", "same.mp4"), ("--new", "old.mp4")):
            with self.subTest(videos):
                # one ffmpeg for the picture and one for the sound of each video
                process = self.begin_and_hang(*videos, wanted=4 if videos == ("old.mp4", "moved.mp4") else 2)
                process.send_signal(signal.SIGINT)  # only to Python, so it has to stop the others itself
                self.assert_all_gone(process, 130)

    def test_a_time_limit_or_a_closed_terminal_stops_everything_too(self):
        # A coding agent or a time limit sends SIGTERM. Python alone would end at once and leave every ffmpeg running.
        for number, code in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with self.subTest(number):
                process = self.begin_and_hang("old.mp4", "moved.mp4", wanted=4)
                process.send_signal(number)
                self.assert_all_gone(process, code)

    def test_a_second_signal_does_not_interrupt_the_cleaning_up(self):
        process = self.begin_and_hang("old.mp4", "moved.mp4", wanted=4)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            process.send_signal(number)
        output, errors = process.communicate(timeout=20)
        self.assertIn(process.returncode, (143, 130, 129))  # signals that arrive together have no order
        self.assertNotIn("Traceback", errors)
        for started in map(int, self.started.read_text().split()):
            with self.assertRaises(ProcessLookupError):
                os.kill(started, 0)
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_nohup_still_works(self):
        process = self.begin_and_hang("old.mp4", "moved.mp4", wanted=4, ignore=(signal.SIGHUP,))
        process.send_signal(signal.SIGHUP)
        time.sleep(0.5)
        self.assertIsNone(process.poll(), "it should go on after the terminal was closed")
        process.send_signal(signal.SIGTERM)
        self.assert_all_gone(process, 143)

    def test_the_signals_of_a_program_that_uses_this_are_put_back(self):
        before = [signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
        with self.assertRaises(tools.Stopped) as stopped, tools.stop_cleanly():
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
        self.assertEqual(stopped.exception.number, signal.SIGTERM)
        self.assertEqual([signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)], before)

    def test_a_signal_that_another_thread_gets(self):
        """Linux does this when several come in at once. Then nothing wakes up the main thread, which has to act on it."""
        def catch():
            time.sleep(0.3)  # until the main thread is asleep
            signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
            woken.append(tools._stopping.wait(10))

        for hurry in (True, False):
            woken = []
            with self.subTest(hurry), self.assertRaises(tools.Stopped), tools.stop_cleanly(), tools.helpers(1) as pool:
                tools.results([pool.submit(catch)], hurry)
            self.assertEqual(woken, [True], "the main thread slept until the job was done")

    def test_a_reader_that_stops_early(self):
        for words, code in ((("old.mp4", "same.mp4"), 0), (("old.mp4", "broken.mp4", "--json"), 1), (("--help",), 0)):
            for buffering in ("", "1"):  # with and without Python saving up what it prints
                with self.subTest((words, buffering)):
                    reader, writer = os.pipe()
                    os.close(reader)
                    process = self.begin(*words, stdout=writer, env={"PYTHONUNBUFFERED": buffering})
                    os.close(writer)
                    self.assertEqual((process.communicate()[1], process.returncode), ("", code))


class PlayedOnce(CommandCase):
    def test_exact_copies_are_measured_once(self):
        with mock.patch.object(cli, "measure", wraps=measure.measure) as measured, mock.patch("sys.stdout"):
            self.assertEqual(cli.main([str(self.work / "old.mp4"), str(self.work / "same.mp4"), "--out", str(self.out)]), 0)
        self.assertEqual(measured.call_count, 1)
        data = json.loads((self.out / "video-diff.json").read_text(encoding="utf-8"))
        self.assertEqual((data["old"]["file"], data["new"]["file"]), ("old.mp4", "same.mp4"))


if __name__ == "__main__":
    unittest.main()
