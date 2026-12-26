"""Tests of the page in a real browser without a window. They are skipped if there is no Chrome.

Set CHROME to the program to use if it is not found.
"""
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tests.test_length_change import TALL, LengthCase  # noqa: E402
from tests.test_scene_align import CHART, END, INTRO, QUOTE, STORY, TITLE, scene  # noqa: E402

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge")
CHROME = os.environ.get("CHROME") or next(filter(None, map(shutil.which, NAMES)), None) or next(
    (path for path in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",) if os.path.exists(path)), None)
LAPTOPS = ((1366, 650), (1440, 800), (1280, 665))
PHONE = (390, 700)

# Runs inside a copy of the page. It goes to each flagged moment and tells the page around it where everything is.
PROBE = """
const wait = ms => new Promise(done => setTimeout(done, ms))
const all = query => [...document.querySelectorAll(query)]
const spot = element => { const r = element.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }
// Which video you see at this share of the width, halfway down, and whether its message covers it
const seen = across => { const [left, top, right, bottom] = spot(all("figure")[1].querySelector(".screen"))
  const hit = document.elementsFromPoint(left + (right - left) * across, top + (bottom - top) * 0.3).find(e => e.closest(".screen")), figure = hit && hit.closest("figure")
  return figure && [figure.className.split(" ")[0], !!hit.closest(".message")] }
const written = element => { const range = document.createRange(); range.selectNodeContents(element); const r = range.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }
async function until(ready) { for (let n = 0; n < 100 && !ready(); n++) await wait(50) }
addEventListener("load", async () => {
  const videos = all("video"), steps = []
  await until(() => videos.every(v => v.readyState > 1 || v.error))
  document.querySelector("[data-view=split]").click()
  for (const pin of all(".pin")) {
    pin.click()
    await until(() => videos.every(v => !v.seeking))
    scrollTo(0, 0)
    steps.push({ seen: [seen(0.2), seen(0.8)], messages: all(".absent .message.missing").map(written), wipe: spot(document.getElementById("wipe")), labels: all("figcaption").map(spot), words: all("figcaption").map(c => c.innerText.replace(/\\s+/g, " ").trim()),
      figures: all("figure").map(spot), times: videos.map(v => v.currentTime), absent: all("figure").map(f => f.classList.contains("absent")) })
  }
  parent.postMessage({ size: [innerWidth, innerHeight], wide: document.documentElement.scrollWidth, split: !!document.querySelector(".split"),
    plays: videos.every(v => v.readyState > 1), steps }, "*")
})
"""
AROUND = """<!DOCTYPE html><body style="margin:0"><pre id="found"></pre><script>
addEventListener("message", event => { document.getElementById("found").textContent = JSON.stringify(event.data) })
</script><iframe src="%s" width="%d" height="%d" style="border:0"></iframe></body>"""


def browse(page, *words):
    """Open this file without a window, in a new profile. Return (the document afterwards, what was logged)."""
    with tempfile.TemporaryDirectory() as profile:
        done = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--mute-audio", "--no-sandbox",
                               f"--user-data-dir={profile}", "--window-size=1600,1100", "--enable-logging=stderr", "--v=0",
                               "--timeout=15000", "--virtual-time-budget=20000", *words, "--dump-dom", page.as_uri()],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return done.stdout, [line for line in done.stderr.splitlines() if ":CONSOLE" in line]


# Tells which pictures and videos the page could load. It may run in the page because its hash is added to the policy.
LOADED = """addEventListener("load", async () => {
  const pictures = [...document.images], videos = [...document.querySelectorAll("video")]
  for (let n = 0; n < 100 && !videos.every(v => v.readyState > 1 || v.error); n++) await new Promise(done => setTimeout(done, 50))
  document.title = JSON.stringify({ pictures: pictures.map(p => p.naturalWidth > 0), videos: videos.map(v => v.readyState > 1),
    refused: videos.map(v => v.error && v.error.message), styled: getComputedStyle(document.querySelector(".pin")).left })
})"""


def overlap(a, b):
    """How many pixels two boxes share across, if they also share some down."""
    across, down = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(0, across) if down > 0 else 0


# The same for docs/showcase.html: open every example and both of its tabs, and look for pictures that are missing and parts that overlap
SHOWCASE_PROBE = """
addEventListener("load", () => {
  const all = (query, inside = document) => [...inside.querySelectorAll(query)], steps = []
  const spot = element => { const r = element.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }
  for (const example of all(".picker button")) for (const number of [0, 1]) {
    example.click()
    const panel = all("main > section").filter(section => !section.hidden)
    all(".kinds button", panel[0])[number].click()
    if (panel[0].querySelector("details")) panel[0].querySelector("details").open = true
    const parts = all("header > *, h1, .hero p, .picker button, main h2, main section > p, .shown > *, .kinds button, .body > *, pre, .copy button, .run h2, .run h3, .run p, footer")
      .filter(element => element.offsetParent && !element.closest("[hidden]")).map(e => [e.tagName + ":" + e.textContent.slice(0, 30), spot(e)])
    steps.push({ example: example.dataset.name, panels: panel.map(p => p.id), json: !!all("pre.data", panel[0]).find(p => p.offsetParent), parts,
      broken: all("img", panel[0]).filter(i => !i.complete || !i.naturalWidth).map(i => i.src), wide: document.documentElement.scrollWidth })
  }
  parent.postMessage({ size: [innerWidth, innerHeight], steps }, "*")
})
"""


@unittest.skipUnless(CHROME, "needs Chrome")
class Showcase(unittest.TestCase):
    def test_every_example_opens_and_nothing_overlaps(self):
        page = REPO / "docs/showcase.html"
        document, logged = browse(page)  # with its own policy
        self.assertEqual([], logged)
        self.assertIn('<html lang="en" class="js">', document, "the script did not run")
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for picture in page.parent.glob("*.jpg"):
                shutil.copy(picture, folder)
            text, count = re.subn(r'<meta http-equiv="Content-Security-Policy"[^>]*>', "", page.read_text(encoding="utf-8"))
            self.assertEqual(1, count)
            (folder / "probe.html").write_text(text.replace("</body>", f"<script>{SHOWCASE_PROBE}</script></body>"), encoding="utf-8")
            for size in (*LAPTOPS, (768, 1000), PHONE, (320, 568)):
                with self.subTest(size):
                    (folder / "around.html").write_text(AROUND % ("probe.html", *size), encoding="utf-8")
                    document, logged = browse(folder / "around.html")
                    self.assertEqual([], logged)
                    found = json.loads(html.unescape(re.search(r'<pre id="found">(.*?)</pre>', document, re.S)[1]))
                    self.assertEqual(8, len(found["steps"]))
                    for number, step in enumerate(found["steps"]):
                        self.assertEqual(([f"example-{step['example']}"], bool(number % 2)), (step["panels"], step["json"]))
                        self.assertEqual([], step["broken"])
                        self.assertLessEqual(step["wide"], size[0], "the page scrolls sideways")
                        boxes = step["parts"]
                        for n, (one, a) in enumerate(boxes):
                            for other, b in boxes[n + 1:]:
                                down = min(a[3], b[3]) - max(a[1], b[1])
                                self.assertFalse(overlap(a, b) > 1 and down > 1, f"{one!r} and {other!r} overlap in {step['example']}: {a} {b}")


@unittest.skipUnless(CHROME, "needs Chrome")
class InBrowser(LengthCase):
    def measure(self, size):
        """Open a copy of the last page in a frame of exactly this size, and return what PROBE found."""
        text = (self.out / "before-after.html").read_text(encoding="utf-8")
        text, count = re.subn(r'<meta http-equiv="Content-Security-Policy"[^>]*>', "", text)  # it would stop the probe
        self.assertEqual(1, count)
        (self.out / "probe.html").write_text(text.replace("</body>", f"<script>{PROBE}</script></body>"), encoding="utf-8")
        (self.out / "around.html").write_text(AROUND % ("probe.html", *size), encoding="utf-8")
        document, _ = browse(self.out / "around.html")
        found = json.loads(html.unescape(re.search(r'<pre id="found">(.*?)</pre>', document, re.S)[1]) or "{}")
        self.assertEqual((list(size), True), (found.get("size"), found.get("split")))
        self.assertTrue(found["steps"])
        return found

    def assert_labels_fit(self, found, size):
        for step in found["steps"]:
            before, after = step["labels"]
            self.assertEqual(0, overlap(before, after), f"the labels cover each other at {size}: {step['words']}")
            for label, figure in zip(step["labels"], step["figures"]):
                self.assertTrue(figure[0] <= label[0] and figure[1] <= label[1] and label[2] <= figure[2] and label[3] <= figure[3],
                                f"a label sticks out of the video at {size}: {label} {figure}")
            self.assertTrue(step["words"][0].startswith("BEFORE") and step["words"][1].startswith("AFTER"), step["words"])
        self.assertLessEqual(found["wide"], size[0], "the page scrolls sideways")

    def test_labels_never_overlap_in_split_view(self):
        self.compare(self.with_sound(STORY, size=TALL), self.with_sound([INTRO] + STORY[:2] + [self.edited(), END], size=TALL))
        for size in (*LAPTOPS, PHONE):
            with self.subTest(size):
                found = self.measure(size)
                self.assert_labels_fit(found, size)
                self.assertTrue(any(re.search(r"\d:\d\d\.\d\d", words) for step in found["steps"] for words in step["words"]))
        self.compare(self.with_sound(STORY), self.with_sound([INTRO] + STORY))  # wide videos have room for both in one row
        found = self.measure(LAPTOPS[0])
        self.assert_labels_fit(found, LAPTOPS[0])
        before, after = found["steps"][0]["labels"]
        self.assertEqual(before[1], after[1])

    def loaded(self, change=lambda text: text):
        """Open a copy of the last page with its own policy, which only allows one more script. Return (what LOADED found, what was logged)."""
        text = change((self.out / "before-after.html").read_text(encoding="utf-8"))
        code = base64.b64encode(hashlib.sha256(LOADED.encode()).digest()).decode()
        text, count = re.subn(r"script-src '", f"script-src 'sha256-{code}' '", text)
        self.assertEqual(1, count)
        (self.out / "loaded.html").write_text(text.replace("</body>", f"<script>{LOADED}</script></body>"), encoding="utf-8")
        document, logged = browse(self.out / "loaded.html")
        return json.loads(html.unescape(re.search(r"<title>(.*?)</title>", document, re.S)[1])), logged

    def test_the_policy_allows_the_page_its_own_files_and_nothing_else(self):
        self.compare(self.with_sound(STORY), self.with_sound(STORY[:1] + [self.edited()] + STORY[2:]))
        _, logged = browse(self.out / "before-after.html")
        self.assertEqual([], logged, "the page as it is")
        found, logged = self.loaded()
        self.assertEqual([], logged)
        self.assertTrue(found["pictures"])
        self.assertTrue(all(found["pictures"]), found)
        self.assertNotEqual("0px", found["styled"], "styles do not work")
        if not all(found["videos"]):  # Chromium can come without H.264
            self.assertNotRegex(str(found["refused"]), "(?i)url safety|security policy")
        # What could get in if a file name ever escaped
        evil = ('<img src="https://evil.invalid/x.png">', '<video src="https://evil.invalid/x.mp4"></video>', "<script>document.title = 1</script>",
                '<img src="x" onerror="document.title = 1">', '<iframe src="https://evil.invalid"></iframe>',
                '<link rel="stylesheet" href="https://evil.invalid/x.css">', '<object data="https://evil.invalid/x"></object>')
        for part in evil:
            with self.subTest(part):
                _, logged = self.loaded(lambda text: text.replace("<main>", part + "<main>"))
                self.assertTrue(any("Content Security Policy" in line for line in logged), logged)

    def test_a_black_scene_after_an_intro_opens_next_to_the_scene_it_was(self):
        self.compare(self.with_sound(STORY, size=TALL), self.with_sound([INTRO, TITLE, scene("black", 3), QUOTE, END], size=TALL), code=1)
        _, logged = browse(self.out / "before-after.html")  # the page itself, with its policy
        self.assertEqual([], logged)
        found = self.measure(LAPTOPS[0])
        self.assert_labels_fit(found, LAPTOPS[0])
        if found["plays"]:  # Chromium can come without H.264
            step, = found["steps"]
            self.assertAlmostEqual(4, step["times"][0], delta=0.1, msg="CHART was from 2.5 to 5.5")
            self.assertAlmostEqual(6, step["times"][1], delta=0.1)
            self.assertEqual([False, False], step["absent"])

    def test_a_scene_that_only_one_video_has_can_be_seen_in_split_view(self):
        """Its own half shows the scene, and only the other half says that it has none."""
        short, long = self.with_sound(STORY, size=TALL), self.with_sound([INTRO] + STORY, size=TALL)
        for old, new, seen in ((short, long, [["before", True], ["after", False]]), (long, short, [["before", False], ["after", True]])):
            self.compare(old, new)
            for size in (LAPTOPS[0], PHONE):
                with self.subTest(seen=seen, size=size):
                    step, = self.measure(size)["steps"]
                    self.assertEqual(seen, step["seen"])
                    (left, top, right, bottom), = step["messages"]
                    middle = (step["wipe"][0] + step["wipe"][2]) / 2
                    self.assertTrue(right <= middle - 17 or left >= middle + 17, "the handle covers the text")

    @staticmethod
    def edited():
        return CHART[0], CHART[1], CHART[2] + ("drawbox=x=20:y=20:w=120:h=60:color=0xFF3030:t=fill",)


if __name__ == "__main__":
    unittest.main()
