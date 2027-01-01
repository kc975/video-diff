"""Tests of the page that plays both videos, with made-up results, so they need no ffmpeg."""
import base64
import hashlib
import json
import os
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from video_diff import checker, compare, page, pictures, report, scene_align  # noqa: E402

FOLDER = Path("/work/out").resolve()
HOSTILE = ('"><script>alert(1)</script>.mp4', "'><img src=x onerror=alert(1)>.mp4", "</title></style><svg onload=alert(1)>.mp4",
           "<!--<script>.mp4", "{{SCRIPT}} {{DATA}} \\1.mp4", "a&quot;&lt;b\u2028\n\u202e.mp4", "javascript:alert(1).mp4")


def problem(key, level="FAIL", stretches=None, text="the picture is black"):
    return {"id": key, "level": level, "text": text, "stretches": stretches}


def video(name="new.mp4", seconds=10.0, size=(1080, 1920), lufs=-16.0, fps=30.0, problems=()):
    checks = [{"id": "audio_track", "data": {"present": lufs is not None}},
              {"id": "loudness", "data": {} if lufs is None else {"lufs": lufs}}]
    return {"path": FOLDER.parent / name, "seconds": seconds, "width": size[0], "height": size[1], "ratio": size[0] / size[1],
            "fps": fps, "checks": checks, "problems": {p["id"]: p for p in problems}}


class AnyName:
    """A path whose last part may hold a slash. No real file can be called that, but the page must not depend on it."""

    def __init__(self, name):
        self.name = name

    def __fspath__(self):
        return f"{FOLDER.parent}/{self.name}"


class Page(HTMLParser):
    """The page the way a browser reads it, not the way it was written."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.text, self.tags, self.scripts, self.words, self.inside = text, [], [], "", ""
        self.feed(text)
        self.close()
        self.data = json.loads(self.scripts[0])

    def handle_starttag(self, tag, attributes):
        self.tags.append((tag, dict(attributes)))
        self.inside = tag
        if tag == "script":
            self.scripts.append("")

    def handle_endtag(self, tag):
        self.inside = ""

    def handle_data(self, text):
        if self.inside == "script":
            self.scripts[-1] += text
        elif self.inside != "style":
            self.words += text

    def having(self, word):
        """The attributes of every element with this class or id."""
        return [a for _, a in self.tags if word in (a.get("class") or "").split() or a.get("id") == word]


def make(old, new, moments=(), pictures=(), marked=False, note=""):
    result = {**compare.judge(old, new, note), "moments": list(moments), "marked": marked}
    if moments and not result["groups"]["new"]:
        result = compare.looks_different(result, old, new, [at for at, _ in moments], len(pictures))
    return Page(report.page_text(result, old, new, list(pictures), FOLDER))


def black(**more):
    return make(video("old.mp4"), video(problems=[problem("black", stretches=[[4.0, 6.0]])], **more),
                [(5.0, "BLACK 0:04 - 0:06")], [("before-after-1.jpg", "Before and after at 0:05.0: black 0:04 - 0:06")])


class Terminal(unittest.TestCase):
    def test_a_name_cannot_send_codes_to_the_terminal(self):
        """A colour, a new window title or a jump to another line could hide a failure or fake a pass."""
        for code in ("\x1b[2J\x1b[31m", "\x1b]0;title\x07", "\x9b1A", "\r", "\b\b", "\x7f", "\u202e"):
            name = f"a{code}b.mp4"
            with self.subTest(name):
                broken = video(name, problems=[problem("black", stretches=[[4.0, 6.0]], text=f"{name} is black"),
                                               problem("silence", "WARN", [[1, 2]], f"{name} is silent")])
                result = {**compare.judge(video(name), broken), "moments": [(5.0, "BLACK 0:04 - 0:06", "FAIL")], "note": f"{name} is odd.",
                          "lines": [f"{name} moved"]}
                text = report.terminal_text(result, video(name), broken, [("before-after-1.jpg", "x")], FOLDER / name, "p.html", "comment.md")
                self.assertEqual([], [c for c in text if not c.isprintable() and c != "\n"])
                self.assertEqual(10, text.count("b.mp4"), "the rest of the name is still there")
                data = report.summary(result, video(name), broken, [], None, None)
                for shown in (data["note"], data["verdict"], data["old"]["file"], data["new"]["file"]):
                    self.assertTrue(shown.isprintable(), shown)


class Results(unittest.TestCase):
    def test_clean(self):
        found = make(video("old.mp4"), video())
        self.assertEqual([pill["class"] for pill in found.having("pill")], ["pill pass"])
        self.assertIn("Nothing got worse.", found.words)
        self.assertEqual((found.having("pin"), found.having("card"), found.data["spots"]), ([], [], []))
        self.assertEqual(found.data["start"], 0)
        self.assertIn("No moment stands out", found.words)

    def test_changed(self):
        found = make(video("old.mp4"), video(), [(2.0, "CHANGE 1 OF 2"), (8.5, "CHANGE 2 OF 2")],
                     [("before-after-1.jpg", "Before and after at 0:02.0: change 1 of 2"),
                      ("before-after-2.jpg", "Before and after at 0:08.5: change 2 of 2")], marked=True)
        self.assertEqual([pill["class"] for pill in found.having("pill")], ["pill info"])
        self.assertEqual([(pin["class"], pin["data-at"], pin["style"]) for pin in found.having("pin")],
                         [("pin info", "2.00", "left:20.00%;--lane:0"), ("pin info", "8.50", "left:85.00%;--lane:0")])
        self.assertEqual([a["src"] for tag, a in found.tags if tag == "img"], ["before-after-1.jpg", "before-after-2.jpg"])
        self.assertEqual([card["data-at"] for card in found.having("card")], ["2.00", "8.50"])
        self.assertIn(page.BOX_NOTE, found.words)

    def test_warned(self):
        silence = problem("silence", "WARN", [[1.0, 3.0]], "there is silence")
        found = make(video("old.mp4"), video(problems=[silence]))
        self.assertEqual([pill["class"] for pill in found.having("pill")], ["pill warn"])
        self.assertEqual([(pin["class"], pin["data-at"]) for pin in found.having("pin")], [("pin warn", "2.00")])
        self.assertIn("There is silence from 0:01 to 0:03", found.words)
        self.assertIn("Trim the silent part", found.words)

    def test_failed(self):
        found = black()
        self.assertEqual([pill["class"] for pill in found.having("pill")], ["pill fail"])
        self.assertEqual([(band["class"], band["style"]) for band in found.having("band")],
                         [("band fail", "left:40.00%;width:20.00%")])
        self.assertEqual([shot["data-at"] for shot in found.having("shot")], ["5.00"])
        self.assertIn("Check that the scene's images and clips exist", found.words)
        self.assertEqual(found.data["spots"], [{"at": 5.0, "start": 4.0, "end": 6.0, "key": 1, "level": "FAIL",
                                                "title": "The picture is black from 0:04 to 0:06"}])
        self.assertEqual(found.data["start"], 5.0, "it should open on what broke")

    def test_without_an_old_video(self):
        found = make(None, video(), note="There is no earlier video.")
        self.assertEqual(len([tag for tag, _ in found.tags if tag == "video"]), 1)
        self.assertIn("There is no earlier video.", found.words)
        self.assertFalse(found.data["overlay"])
        self.assertEqual([a for _, a in found.tags if "data-view" in a] + found.having("source") + found.having("wipe"), [])

    def test_fixed_and_older_problems_are_listed(self):
        frozen, quiet = problem("frozen", "WARN", [[1, 6]], "the picture is frozen"), problem("quiet", "WARN", None, "it is quiet")
        still = {**video("old.mp4", problems=[quiet, problem("bars", text="there are black bars")])}
        found = make(still, video(problems=[quiet]))
        self.assertIn("Fixed by this change", found.words)
        self.assertIn("There are black bars", found.words)
        self.assertIn("Already there before this change", found.words)
        self.assertEqual(found.having("pin"), [])
        self.assertEqual(len(make(None, video(problems=[frozen, quiet])).having("card")), 2)


class Timeline(unittest.TestCase):
    def test_every_problem_has_a_marker_even_without_a_time(self):
        mute = problem("no_audio", text="there is no sound (no audio track)")
        found = make(video("old.mp4"), video(lufs=None, problems=[mute, problem("black", stretches=[[4, 6]])]))
        self.assertEqual({pin["data-at"] for pin in found.having("pin")}, {"0.00", "5.00"})
        self.assertIn("Whole video", found.words)
        self.assertEqual(len(found.having("whole")), 1)

    def test_a_new_size_uses_the_moments_that_have_pictures(self):
        found = make(video("old.mp4"), video(size=(1080, 1080)), [(1.0, "NEW SIZE"), (4.5, "NEW SIZE")],
                     [("before-after-1.jpg", "Before and after at 0:01.0: new size"),
                      ("before-after-2.jpg", "Before and after at 0:04.5: new size")])
        self.assertEqual([shot["data-at"] for shot in found.having("shot")], ["1.00", "4.50"])
        self.assertEqual(len(found.having("card")), 1)

    def test_a_missing_picture_does_not_shift_the_others(self):
        found = make(video("old.mp4"), video(), [(2.0, "CHANGE 1 OF 2"), (8.5, "CHANGE 2 OF 2")],
                     [("before-after-1.jpg", "Before and after at 0:08.5: change 2 of 2")])
        self.assertEqual([shot["data-at"] for shot in found.having("shot")], ["8.50"])

    def test_the_worst_nine_get_keys_in_order_of_time(self):
        gaps = problem("silence", "WARN", [[n, n + 0.9] for n in range(1, 13)], "there is silence")
        found = make(video("old.mp4", 20.0), video(seconds=20.0, problems=[gaps, problem("black", stretches=[[17, 19]])]))
        spots = found.data["spots"]
        keyed = sorted((spot for spot in spots if spot["key"]), key=lambda spot: spot["at"])
        self.assertEqual((len(spots), [spot["key"] for spot in keyed]), (13, list(range(1, 10))))
        self.assertEqual((keyed[-1]["level"], keyed[-1]["at"]), ("FAIL", 18.0), "the failure must keep a key")
        self.assertEqual(len(found.having("small")), 4)

    def test_markers_at_the_same_time_do_not_hide_each_other(self):
        both = [problem("black", stretches=[[4, 6]]), problem("silence", "WARN", [[4, 6]], "there is silence")]
        lanes = [pin["style"] for pin in make(video("old.mp4"), video(problems=both)).having("pin")]
        self.assertEqual(lanes, ["left:50.00%;--lane:0", "left:50.00%;--lane:1"])

    def test_markers_stay_on_the_timeline(self):
        self.assertEqual([page.percent(at, 10) for at in (-1, 5, 11)], [0, 50, 100])
        self.assertEqual(page.percent(5, 0), 0)


class Player(unittest.TestCase):
    def test_controls(self):
        found = black()
        self.assertEqual([a["data-speed"] for _, a in found.tags if "data-speed" in a], ["0.25", "0.5", "1", "1.5", "2"])
        self.assertEqual([a["data-step"] for _, a in found.tags if "data-step" in a], ["-1", "1"])
        self.assertEqual([a["data-view"] for _, a in found.tags if "data-view" in a], ["side", "split"])
        for name in ("play", "bar", "mute", "wipe", "stage", "source"):
            self.assertEqual(len(found.having(name)), 1, name)
        for key in ("ArrowLeft", "ArrowRight", '" "', '"m"', '"v"', "[1-9]"):
            self.assertIn(key, page.SCRIPT)
        self.assertIn("clip-path", page.STYLE)

    def test_every_element_the_script_asks_for_exists(self):
        found = black()
        for name in set(re.findall(r'\bid\("(\w+)"\)', page.SCRIPT)):
            self.assertEqual(len([1 for _, a in found.tags if a.get("id") == name]), 1, name)

    def test_split_view_needs_the_same_shape(self):
        def split(size):
            found = make(video("old.mp4"), video(size=size))
            return found.data["overlay"], ["disabled" in a for _, a in found.tags if a.get("data-view") == "split"]

        self.assertEqual(split((1080, 1920)), (True, [False]))
        self.assertEqual(split((540, 960)), (True, [False]))
        self.assertEqual(split((1920, 1080)), (False, [True]))

    def test_facts(self):
        words = make(video("old.mp4"), video(seconds=12.5, size=(1920, 1080), lufs=-18.4, fps=23.976)).words
        for fact in ("old.mp4 \u2192 new.mp4", "10.00s \u2192 12.50s +2.50s", "-16.0 LUFS \u2192 -18.4 LUFS -2.4 LU",
                     "1080\u00d71920 30 fps \u2192 1920\u00d71080 23.976 fps"):
            self.assertIn(fact, words)
        self.assertIn("-16.0 LUFS \u2192 no audio", make(video("old.mp4"), video(lufs=None)).words)

    def test_frame_rate(self):
        for text, rate in (("30/1", 30), ("30000/1001", 29.97), ("0/0", None), ("0/1", None), ("", None), ("x", None)):
            self.assertEqual(checker.frame_rate({"avg_frame_rate": text}), rate, text)
        self.assertIsNone(checker.frame_rate({}))
        self.assertEqual(make(video("old.mp4"), video(fps=None)).data["fps"], page.FALLBACK_FPS)

    def test_a_cut_off_file_says_where_its_picture_stops(self):
        cut = video()
        cut["checks"].append({"id": "duration", "data": {"picture_stops": 5.5}})
        found = make(video("old.mp4"), cut)
        self.assertEqual([a["data-ends"] for tag, a in found.tags if tag == "video"], ["10.00", "5.50"])
        self.assertIn("The picture stops at 0:05.5", found.words)


def lined_up(name="new.mp4"):
    """A page for a video that got a 2 second intro, a change in its second scene, and lost its last scene."""
    scenes = [scene_align.Scene(*parts) for parts in (("added", None, (0.0, 2.0)), ("changed", (0.0, 7.0), (2.0, 9.0)),
                                                      ("removed", (7.0, 10.0), None))]
    moments = [scene_align.Moment("added", None, 0.998, 1.0, None, False, None, (0.0, 2.0), 0.0),
               scene_align.Moment("changed", 4.031, 6.031, 0.01, (0.1, 0.1, 0.2, 0.2), True, (0.0, 7.0), (2.0, 9.0), 6.031),
               scene_align.Moment("removed", 8.498, None, 1.0, None, False, (7.0, 10.0), None, 9.0)]
    found = scene_align.Alignment(moments, moments, scenes, 10.0, 9.0, "")
    old, new = {**video(), "path": AnyName(name)}, {**video(seconds=9.0), "path": AnyName(name)}
    spots = pictures.scene_moments(found)
    images = [(f"before-after-{n}.jpg", spot.caption(True)) for n, spot in enumerate(spots, 1)]
    result = compare.scenes_compared({**compare.judge(old, new), "moments": spots, "marked": True}, old, new, found, 3, 1200)
    return Page(report.page_text(result, old, new, images, FOLDER))


class LengthChanged(unittest.TestCase):
    def test_each_video_goes_to_its_own_time(self):
        found = lined_up()
        for name in ("pin", "chip", "shot", "card"):
            self.assertEqual([(a.get("data-old-at"), a.get("data-new-at"), a["data-jump"]) for a in found.having(name)],
                             [(None, "0.998", "0"), ("4.031", "6.031", "1"), ("8.498", None, "2")], name)
        added, changed, removed = found.data["spots"]
        self.assertEqual([spot["missing"] and spot["missing"]["side"] for spot in (added, changed, removed)], ["before", None, "after"])
        self.assertEqual((added["shift"], changed["shift"]), (-2, -2))
        self.assertAlmostEqual(removed["at"] + removed["shift"], 8.498, delta=0.004)
        self.assertEqual(found.data["tracks"], [[9.0, -2.0]])
        self.assertEqual(found.data["start"], added["at"])
        self.assertEqual(len(found.having("missing")), 2)
        for words in ("0:04.0 \u2192 0:06.0", "0:01.0, only after", "0:08.5, only before"):
            self.assertIn(words, found.words)

    def test_the_box_is_only_explained_where_there_is_one(self):
        self.assertEqual(lined_up().words.count(page.BOX_NOTE), 1)

    def test_the_script_knows_what_the_page_gives_it(self):
        for word in ("tracks", "wanted.jump", "spot.shift", "spot.missing", "hidden.side", "hidden.from", "hidden.to"):
            self.assertIn(word, page.SCRIPT)
        self.assertNotIn("data-jump", black().text.replace(page.SCRIPT, ""))
        self.assertNotIn("tracks", black().data)


class Folders(unittest.TestCase):
    def test_links_that_name_folders_outside_the_project(self):
        out = Path("/work/project/video-diff-out")
        for path, tells in (("/work/project/old.mp4", False), ("/work/project/out/old.mp4", False), ("/work/project/video-diff-out/old.mp4", False),
                            ("/work/old.mp4", False), ("/work/private name/old.mp4", True), ("/elsewhere/old.mp4", True)):
            self.assertEqual(page.names_folders([Path(path)], out), tells, path)
        self.assertTrue(page.names_folders([Path("/work/project/old.mp4"), Path("/elsewhere/clips/new.mp4")], out))

    @unittest.skipUnless(sys.platform == "win32", "Windows drive letters")
    def test_a_video_on_another_drive_names_its_folders(self):
        out = Path("C:/project/out")
        local = Path("C:/project/old.mp4")
        away = Path("D:/private name/new #1 100%.mp4")
        self.assertEqual(page.link_to(away, out), "file:///D:/private%20name/new%20%231%20100%25.mp4")
        self.assertFalse(page.names_folders([local], out))
        self.assertTrue(page.names_folders([local, away], out))

    @unittest.skipIf(sys.platform == "win32", "Windows file names are Unicode, not arbitrary bytes")
    def test_a_name_that_is_not_utf8(self):
        name = os.fsdecode(b"/work/caf\xe9.mp4")
        self.assertEqual(page.link_to(Path(name), Path("/work/out")), "../caf%E9.mp4")


class Safety(unittest.TestCase):
    def assert_harmless(self, found, normal):
        self.assertEqual([tag for tag, _ in found.tags], [tag for tag, _ in normal.tags], "an element was added or lost")
        self.assertEqual(found.scripts[1:], [page.SCRIPT])
        for tag, attributes in found.tags:
            self.assertEqual([name for name in attributes if name.startswith("on")], [], tag)

    def test_hostile_file_names(self):
        for name in HOSTILE:
            with self.subTest(name):
                def build(name):
                    broken = video(problems=[problem("black", stretches=[[4.0, 6.0]])])
                    return make({**video(), "path": AnyName(name)}, {**broken, "path": AnyName(name)})
                found = build(name)
                self.assert_harmless(found, build("a.mp4"))
                sources = [a["src"] for tag, a in found.tags if tag == "video"]
                expected = Path(os.path.relpath(AnyName(name), FOLDER)).as_posix()
                self.assertEqual([unquote(source) for source in sources], [expected] * 2)
                self.assertIn(report.printable(name), found.words)

    def test_hostile_file_names_when_the_length_changed(self):
        for name in HOSTILE:
            with self.subTest(name):
                self.assert_harmless(lined_up(name), lined_up("a.mp4"))

    def test_hostile_messages(self):
        for text in HOSTILE:
            with self.subTest(text):
                def build(words):
                    bad = problem("black", stretches=[[4.0, 6.0]], text=words)
                    return make(video("old.mp4"), video(problems=[bad]), [(5.0, words), (7.0, words)],
                                [("before-after-1.jpg", f"Before and after at 0:05.0: {words.lower()}")], note=words)
                found = build(text)
                self.assert_harmless(found, build("plain"))
                self.assertTrue(any(report.printable(text)[1:] in spot["title"] for spot in found.data["spots"]))

    def test_json_cannot_leave_its_script(self):
        data = {"a": "</script><!--<script>&\u2028\u2029\ud800"}
        text = page.script_json(data)
        self.assertNotRegex(text, r"[<>&\u2028\u2029\ud800]")
        self.assertEqual(json.loads(text), data)

    def test_the_browser_may_run_only_our_script(self):
        found = black()
        policy = next(a["content"] for tag, a in found.tags if a.get("http-equiv") == "Content-Security-Policy")
        code = base64.b64encode(hashlib.sha256(found.scripts[1].encode()).digest()).decode()
        rules = dict(rule.split(" ", 1) for rule in policy.split("; "))
        self.assertEqual({"default-src": "'none'", "script-src": f"'sha256-{code}'", "style-src": "'unsafe-inline'", "img-src": "'self' file:",
                          "media-src": "'self' file:", "base-uri": "'none'", "form-action": "'none'"}, rules)

    def test_nothing_comes_from_the_internet_and_no_folder_leaks(self):
        text = black().text
        self.assertNotRegex(text, r"(?i)https?:|src=\"//|@import|url\(|<link")
        self.assertNotIn(str(FOLDER.parent), text)
        self.assertNotIn("{{", text)


if __name__ == "__main__":
    unittest.main()
