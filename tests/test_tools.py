"""Tests of finding and running ffmpeg."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from video_diff import checker, tools  # noqa: E402


class FindProgram(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.project, self.good = self.work / "project", self.work / "good"
        for place in (self.project, self.good):
            place.mkdir()
            for name in ("ffmpeg", "ffmpeg.exe"):
                (place / name).write_text("#!/bin/sh\n")
                (place / name).chmod(0o755)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.project)  # a project from a stranger, with its own ffmpeg in it

    def find(self, *path):
        with mock.patch.dict(os.environ, PATH=os.pathsep.join(map(str, path))):
            return tools.find_program("ffmpeg")

    def test_a_program_in_the_current_folder_is_never_used(self):
        program = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        self.assertEqual(self.find(self.good), str(self.good / program))
        for path in ((), ("",), (".",), ("", "."), ("../project",)):
            self.assertIsNone(self.find(*path), path)
        self.assertEqual(self.find(".", "", self.good), str(self.good / program))
        self.assertEqual(self.find(self.project), str(self.project / program), "you put it on the PATH yourself")

    def test_windows_does_not_look_in_the_current_folder_first(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, PATHEXT=".EXE"):
            self.assertIsNone(self.find("."))
            self.assertEqual(self.find(".", self.good), str(self.good / "ffmpeg.exe"))


class TimeLimit(unittest.TestCase):
    def limit(self, seconds):
        process = mock.MagicMock(returncode=0)
        process.communicate.return_value = "", ""
        with mock.patch.object(tools.subprocess, "Popen", return_value=process):
            tools.run(["ffmpeg", "-version"], seconds=seconds)
        return process.communicate.call_args[1]["timeout"]

    def test_a_file_cannot_make_it_run_for_days(self):
        self.assertEqual([self.limit(0), self.limit(1000), self.limit(3000001)],
                         [tools.TIMEOUT_SECONDS, 1000, tools.LONGEST_TIMEOUT])

    def test_a_file_that_claims_to_last_for_days_is_refused(self):
        for stream, whole in (("300001", "300001"), ("8", "3000001")):
            info = {"streams": [{"codec_type": "video", "index": 0, "width": 64, "height": 64, "duration": stream}],
                    "format": {"duration": whole}}
            with self.subTest((stream, whole)), mock.patch.object(checker, "probe", return_value=info), \
                    self.assertRaisesRegex(tools.BadFile, r"the file says it lasts [\d,]+ hours, and this checks up to 12"):
                checker.details("a.mp4")


if __name__ == "__main__":
    unittest.main()
