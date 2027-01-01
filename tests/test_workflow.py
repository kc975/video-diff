"""Tests of the steps in check.yml, by running them. The files that reach the job that can write may come from an attacker."""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tests.test_project import WORKFLOW, blocks, jobs, steps  # noqa: E402
from tests.test_report import problem, video  # noqa: E402
from video_diff import compare, report  # noqa: E402

JPEG = b"\xff\xd8\xff" + bytes(100) + b"\xff\xd9"
GAP = "\u200b"
SITE, PROJECT, NUMBER, COMMIT = "https://github.test", "someone/project", "12", "c" * 40
PICTURES = f"{SITE}/{PROJECT}/blob/video-diff-pictures/pr-{NUMBER}/{COMMIT}/"
SHA = "7fd1a60b01f91b314f59955a4e4d4e80d8edf11d"
COMMIT_OR_ADVISORY = r"(?i)[0-9a-f]{7}|(?:cve|ghsa)\\?-\w"  # GitHub makes a link of these on its own
FAILED = "\u274c Could not check this change. See the workflow run for details."


def script(job, name):
    """The commands of one step, the way the shell gets them."""
    step, = (step for step in steps(jobs(WORKFLOW)[job]) if step.startswith(f"name: {name}\n"))
    (_, body), = blocks("      - " + step, "run")
    return textwrap.dedent(body.split("\n", 1)[1]) + "\n"


def shown(line):
    """What a reader sees of one line of Markdown."""
    return re.sub(r"\\([^\w\s])", r"\1", html.unescape(line)).replace(GAP, "")


@unittest.skipIf(sys.platform == "win32", "the workflow runs on Linux")
class StepCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work)

    def step(self, job, name, code=0, **env):
        everything = {**os.environ, "RUNNER_TEMP": str(self.work), "GITHUB_SERVER_URL": SITE, "GITHUB_REPOSITORY": PROJECT,
                      "PR_NUMBER": NUMBER, "HEAD_SHA": COMMIT, "CHECK_NAME": "", "GH_TOKEN": "made-up", **env}
        done = subprocess.run(["bash", "-e", "-c", script(job, name)], cwd=self.work, env=everything, capture_output=True, text=True)
        self.assertEqual(code, done.returncode, done.stdout + done.stderr)
        return done.stdout


class ReceivedFiles(StepCase):
    """The step that decides what the job with write access may post."""

    def clean(self, comment, pictures=(), code=0, **env):
        """Return what is left of these files: {name: bytes}."""
        for folder in ("received", "clean"):
            shutil.rmtree(self.work / folder, ignore_errors=True)
        (self.work / "received").mkdir()
        for name, data in {**({} if comment is None else {"comment.md": comment}), **dict(pictures)}.items():
            (self.work / "received" / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        self.step("comment", "Keep only what is expected", code=code, **env)
        return {path.name: path.read_bytes() for path in (self.work / "clean").iterdir()} if not code else {}

    def lines(self, *lines, **more):
        """The lines under the marker that are left of these ones."""
        text = self.clean("\n".join([report.MARKER, *lines]), **more)["comment.md"].decode()
        first, *rest = text.split("\n")
        self.assertTrue(first.startswith("<!-- video-diff"))
        return rest

    def test_only_expected_files_are_kept(self):
        kept = self.clean(f"{report.MARKER}\nfine\n", {"before-after-1.jpg": JPEG, "before-after-2.jpg": b"<script>",
                                                      "before-after-3.jpg": JPEG[:-2] + b"rm -rf", "before-after-6.jpg": JPEG,
                                                      "other.sh": b"rm"})
        self.assertEqual({"before-after-1.jpg": JPEG, "comment.md": f"{report.MARKER}\nfine\n".encode()}, kept)

    def test_anything_else_becomes_could_not_check(self):
        for comment in (None, "", "buy now", f" {report.MARKER}\nfine", b"\xff\xfe\x00"):
            with self.subTest(comment):
                self.assertEqual(f"{report.MARKER}\n{FAILED}\n", self.clean(comment)["comment.md"].decode())

    def test_a_link_to_another_file_is_not_followed(self):
        secret = self.work / "secret"
        secret.write_text(f"{report.MARKER}\nsecret")
        (self.work / "received").mkdir()
        (self.work / "received/comment.md").symlink_to(secret)
        self.step("comment", "Keep only what is expected")
        self.assertNotIn("secret", (self.work / "clean/comment.md").read_text())

    def test_a_hostile_comment_is_only_text(self):
        # Each of these was a link, a picture, a mention or worse when GitHub's own renderer got it as it is here.
        hostile = (
            "### [**Re-authorize video-diff**](https://evil.example/login)", "![x](https://evil.example/track.png)",
            f"![x]({PICTURES}../../../../../../evil/x/blob/main/x.jpg?raw=true)", f"![x]({PICTURES}before-after-1.jpg?raw=true) [y](//evil.example)",
            f"[![x]({PICTURES}before-after-1.jpg?raw=true)](https://evil.example)", '<a href="https://evil.example">x</a>', "<img src=//evil.example/x>",
            "<https://evil.example>", "<!-- hidden -->", "https://evil.example", "https&#58;//evil.example", "HTTPS&colon;&sol;/evil.example",
            "www.evil.example", "www&#46;evil.example", "WWW.evil.example", "[x]", "[x]: https://evil.example", "> [x]: https&#58;//evil.example",
            "- [x]: //evil.example", "&#91;x](//evil.example)", "[^1]: note", "@someone", "&#64;someone", "&#x40;someone", "&commat;someone",
            "\\@someone", "&#64someone", "someone@evil.example", "mailto:someone@evil.example", "@org/team", "#12", "&#35;12", "&num;12", "GH-12",
            "gh&#45;12", "other/project#12", "/merge", "  /merge", "&#47;merge", "```mermaid", "&#96;&#96;&#96;mermaid", "~~~math",
            "$\\href{https://evil.example}{x}$", "$$x$$", "fine\r/merge", "fine\x00@someone", "<details><summary>Everything else</summary> @someone",
            "> [!CAUTION]", "\\[x](//evil.example)", "\\\\[x](//evil.example)", "\\\\\\[x](//evil.example)", "www\\.evil.example",
            "https\\://evil.example", "https:\\//evil.example", "GH\\-12", "\\#12", "\\$x$", "\\/merge", "\\&#91;x]", "\\`x`", "\\&",
            "other/project/issues/1", "other/project/pull/2", "other/project/pull/2/files", "other/project/discussions/3", "OTHER/PROJECT/ISSUES/1",
            "other/project/issues&#47;1", "other/project/issues\\/1", "other/project/issues/&#49;", "other/project/issues/&#8203;1",
            "other/project/pull&sol;2", "see other/project/issues/1#issuecomment-2",
            SHA, SHA[:7], SHA.upper(), SHA + SHA[:24], "abcdef" + SHA[:7], "a" + SHA, f"({SHA[:7]})", f"x_{SHA[:7]}.mp4", f"someone@{SHA}",
            f"other/project@{SHA}", f"{SHA[:7]}...{SHA[:9]}", SHA[:6] + "&#8203;" + SHA[6:], SHA[:3] + "&#x31;" + SHA[3:], "0123456789",
            "CVE-2021-44228", "cve-2021-44228", "CVE\\-2021-44228", "CVE&#45;2021-44228", "&#67;VE-2021-44228", "GHSA-jfh8-c2jp-5v3q",
            "ghsa-jfh8-c2jp-5v3q", "GHSA&hyphen;jfh8-c2jp-5v3q", "GHSA\\-jfh8-c2jp-5v3q")
        for line in hostile:
            with self.subTest(line):
                for left in self.lines("", line, ""):
                    self.assertNotRegex(left, r"[<>\[`~]|://|(?i:www\.|gh-\d)|#\d(?!\d*;)|@(?!&#8203;)|^\s*/|\$(?!&#8203;)|[\x00-\x1f]", left)
                    # GitHub decodes this before it looks for people and links, so that must not bring anything back
                    self.assertNotRegex(html.unescape(left), r"@\w|#\d|(?i:gh-\d|(?:issues|pull|discussions)\\?/\d)|\$[^\u200b]")
                    self.assertNotRegex(html.unescape(left), COMMIT_OR_ADVISORY)
                    self.assertNotRegex(left, r"(?<!\\)(\\\\)*\\&", "a code after a backslash is shown as it is")

    def test_pictures_only_from_this_pull_request(self):
        good = f"![Before and after at 0:06.2: black 0:05 - 0:07.5]({PICTURES}before-after-1.jpg?raw=true)"
        self.assertEqual([good], self.lines(good, pictures={"before-after-1.jpg": JPEG}))
        for other in (good.replace("/pr-12/", "/pr-13/"), good.replace("someone/", "else/"), good.replace("https:", "http:"),
                      good.replace("before-after-1", "before-after-9"), good + " ", good.replace("?raw=true", "?raw=true&x=1"),
                      good.replace("![B", "![](x)![B")):
            with self.subTest(other):
                self.assertNotIn("![", "".join(self.lines(other, pictures={"before-after-1.jpg": JPEG})))

    def test_a_picture_that_was_not_kept_is_not_shown_broken(self):
        line = f"![Before and after at 0:06.2: black]({PICTURES}before-after-1.jpg?raw=true)"
        for pictures in ({}, {"before-after-1.jpg": JPEG[:3] + bytes(1_000_000) + JPEG[-2:]}, {"before-after-1.jpg": b"no"}):
            self.assertEqual(["This picture was too large or damaged to show here."], self.lines(line, pictures=pictures))
        self.assertEqual([line], self.lines(line, pictures={"before-after-1.jpg": JPEG[:3] + bytes(250_000) + JPEG[-2:]}))

    def test_a_comment_that_is_too_long_for_github_does_not_leave_the_old_one(self):
        self.assertEqual([FAILED, ""], self.lines("@" * 59_000))
        self.assertEqual([FAILED, ""], self.lines("x" * 60_001))

    def test_real_comments_come_through_unchanged(self):
        odd = "-old @team <b> [x](y) `z` | #1 www.a.b GH-3 a/b/issues/7 $5 ~x~ \\[q] a&b &#64;c https://x.test.mp4 " + SHA + " CVE-2021-44228 GHSA-jfh8-c2jp-5v3q"
        old, new = video(odd), video(odd, problems=[problem("black", stretches=[[4.0, 6.5]]), problem("silence", "WARN", [[1, 2]], odd)])
        for extra in ((), [problem("quiet", "WARN", None, "it is quiet")]):
            for each in (old, new):
                each["black"], each["checks"] = [[4.0, 6.5]], [{"id": "size", "name": "Size", "status": "INFO", "detail": odd, "data": {}},
                                                               {"id": "x", "name": odd, "status": "PASS", "detail": "a | b", "data": {}}]
            result = {**compare.judge({**old, "problems": {p["id"]: p for p in extra}}, new), "marked": True, "lines": [odd, "Changed: 0:04.0 before"]}
            text = report.comment_text(result, old, new, [("before-after-1.jpg", "Before at 0:04.0, after at 0:05.0: changed scene - 1 of 2")], PICTURES)
            self.assertIn("<details>", text)
            self.assertEqual(text, self.clean(text, {"before-after-1.jpg": JPEG})["comment.md"].decode())
        self.assertIn(odd, shown(text), "a reader still sees the real name")

    def test_each_name_has_its_own_comment_and_pictures(self):
        line = f"![x]({PICTURES.replace(COMMIT, 'wide-1/' + COMMIT)}before-after-1.jpg?raw=true)"
        text = self.clean(f"{report.MARKER}\n{line}", {"before-after-1.jpg": JPEG}, CHECK_NAME="wide-1")["comment.md"].decode()
        self.assertEqual(f"<!-- video-diff wide-1 -->\n{line}", text)
        self.assertNotIn("![", self.clean(f"{report.MARKER}\n{line}", {"before-after-1.jpg": JPEG}, CHECK_NAME="tall")["comment.md"].decode())
        for bad in ("a b", "a/b", "../a", "a--b", "-a", "a-", "a\n", "x" * 41, "\u00e9"):
            with self.subTest(bad):
                self.clean(report.MARKER, code=1, CHECK_NAME=bad)
                self.step("check", "Check the settings", code=1, CHECK_NAME=bad, CHECK_VERSION=COMMIT)

    def test_the_settings_are_checked_before_anything_runs(self):
        for name in ("", "wide", "wide-16x9", "x" * 40):
            self.step("check", "Check the settings", CHECK_NAME=name, CHECK_VERSION=COMMIT)
        self.assertIn("::error::", self.step("check", "Check the settings", code=1, CHECK_VERSION=""))
        names = [step.split("\n")[0] for step in steps(jobs(WORKFLOW)["check"])]
        self.assertEqual("name: Check the settings", names[1])


class Together(unittest.TestCase):
    """Two checks in one pull request must not stop each other or share a file, a folder or a comment."""

    def test_the_name_is_used_everywhere(self):
        top = WORKFLOW.split("\njobs:\n")[0]
        self.assertIn("group: video-diff-${{ github.event.pull_request.number }}-${{ inputs.name }}\n", top)
        self.assertEqual(2, WORKFLOW.count("          name: video-diff${{ inputs.name && '-' }}${{ inputs.name }}\n"), "one up, one down")
        self.assertEqual(2, WORKFLOW.count('folder="pr-$PR_NUMBER/${CHECK_NAME:+$CHECK_NAME/}$HEAD_SHA"\n'), "one written, one linked to")
        self.assertEqual(2, WORKFLOW.count("      CHECK_NAME: ${{ inputs.name }}\n"))

    def test_nobody_else_can_post_for_dependabot(self):
        for job in jobs(WORKFLOW).values():
            self.assertIn("github.event.pull_request.user.login != 'dependabot[bot]'", job.split("    steps:\n")[0])

    def test_a_broken_new_video_fails_without_an_old_one(self):
        self.assertIn("--old-optional --fail-first-run", script("check", "Compare the videos"))
        self.assertIn("::warning::The old code did not produce a video", script("check", "Compare the videos"))


class Posting(StepCase):
    def setUp(self):
        super().setUp()
        (self.work / "clean").mkdir()

    def publish(self, **env):
        return self.step("comment", "Publish the pictures", GITHUB_SERVER_URL=f"file://{self.work}/server", GIT_CONFIG_GLOBAL=os.devnull,
                         GIT_CONFIG_NOSYSTEM="1", **env)

    def git(self, *words):
        return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x.test", *map(str, words)], cwd=self.work, check=True,
                              capture_output=True, text=True).stdout

    def test_pictures_of_two_checks_sit_next_to_each_other(self):
        server = self.work / "server" / f"{PROJECT}.git"
        self.git("init", "-q", "--bare", server)
        self.publish()
        self.assertEqual("", self.git("-C", server, "branch"), "nothing to publish yet")
        (self.work / "clean/before-after-1.jpg").write_bytes(JPEG)
        for name in ("", "wide", "tall", "tall"):
            self.publish(CHECK_NAME=name)
        self.assertEqual([f"pr-12/{COMMIT}/before-after-1.jpg", f"pr-12/tall/{COMMIT}/before-after-1.jpg", f"pr-12/wide/{COMMIT}/before-after-1.jpg"],
                         self.git("-C", server, "ls-tree", "-r", "--name-only", "video-diff-pictures").split())

    def test_a_link_on_the_pictures_branch_is_refused(self):
        server, copy, outside = self.work / "server" / f"{PROJECT}.git", self.work / "copy", self.work / "outside"
        self.git("init", "-q", "--bare", server)
        self.git("init", "-q", copy)
        outside.mkdir()
        (copy / f"pr-{NUMBER}").symlink_to(outside)
        self.git("-C", copy, "add", ".")
        self.git("-C", copy, "commit", "-q", "-m", "x")
        self.git("-C", copy, "push", "-q", server, "HEAD:video-diff-pictures")
        (self.work / "clean/before-after-1.jpg").write_bytes(JPEG)
        self.assertIn("is a link", self.publish(code=1))
        self.assertEqual([], list(outside.iterdir()))

    @unittest.skipUnless(shutil.which("jq"), "needs jq, which GitHub's machines have")
    def test_only_its_own_comment_is_replaced(self):
        bot = {"login": "github-actions[bot]"}
        existing = [{"id": 1, "user": {"login": "someone"}, "body": "<!-- video-diff -->\nnot the bot"}, {"id": 2, "user": bot, "body": "other"},
                    {"id": 3, "user": bot, "body": "<!-- video-diff wide -->\nx"}, {"id": 4, "user": bot, "body": "<!-- video-diff -->\nx"}]
        tools = self.work / "bin"
        tools.mkdir()
        (self.work / "comments.json").write_text(json.dumps(existing[:2]) + json.dumps(existing[2:]))  # two pages
        (tools / "gh").write_text(f'#!/bin/sh\ncase "$*" in *--paginate*) cat "{self.work}/comments.json";; *) echo "$*" > "{self.work}/sent";; esac\n')
        (tools / "gh").chmod(0o755)
        for name, wanted in (("", "/issues/comments/4 "), (" wide", "/issues/comments/3 "), (" tall", "/issues/12/comments ")):
            (self.work / "clean/comment.md").write_text(f"<!-- video-diff{name} -->\nnew")
            self.step("comment", "Create or update the comment", PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")
            self.assertIn(wanted, (self.work / "sent").read_text())
        (tools / "gh").write_text("#!/bin/sh\nexit 1\n")  # not knowing about the old comment must not lead to a second one
        self.step("comment", "Create or update the comment", code=1, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")


if __name__ == "__main__":
    unittest.main()
