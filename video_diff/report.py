"""Write the results: Markdown for a pull request, JSON for programs, text for a terminal. The page is in page.py."""
import re

from . import __version__
from .compare import rate_change
from .page import BOX_NOTE, names_folders, page_text  # noqa: F401  (cli.py uses the last two from here)
from .pictures import Moment
from .sound import lufs
from .words import FIXES, clock, printable, sentence

MARKER = "<!-- video-diff -->"  # .github/workflows/check.yml finds its own comment by this
ICON = {"FAIL": "\u274c", "WARN": "\u26a0\ufe0f"}
VERDICT_ICON = {"ok": "\u2705", "changed": "\U0001f440", "warn": ICON["WARN"], "fail": ICON["FAIL"],
                "first_run": "\u2139\ufe0f", "error": ICON["FAIL"]}


def headline(result):
    return f"{VERDICT_ICON[result['status']]} {result['verdict']}"


def told_twice(result):
    """True if the headline already names the only problem, so only its fix is worth adding."""
    return len(result["groups"]["new"]) == 1 and result["status"] != "first_run"


# ---------------------------------------------------------------- Markdown

GAP = "&#8203;"  # an invisible space. GitHub reads "&#64;name" as "@name", so writing the sign as a code is no help


def safe(text):
    """Make untrusted text (file names, error messages) harmless inside Markdown.

    check.yml takes the whole comment apart in the same way, so keep the two alike.
    """
    text = printable(text)[:1000]
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\*_()\]|!])", r"\\\1", text)
    text = re.sub(r"#(?=\d)", "#" + GAP, text)  # issues
    text = re.sub(r"(?i)(issues|pull|discussions)(\\?/)(?=\d)", rf"\1\2{GAP}", text)  # owner/project/issues/12
    text = re.sub(r"(?i)(gh)-(?=\d)", rf"\1{GAP}-", text)
    text = re.sub(r"(?i)(cve|ghsa)-(?=\w)", rf"\1{GAP}-", text)  # security advisories
    text = re.sub(r"(?i)[0-9a-f]{6}(?=[0-9a-f])", rf"\g<0>{GAP}", text)  # commits: 7 or more of these characters in a row
    text = re.sub(r"[\[`~]", lambda sign: f"&#{ord(sign[0])};", text)  # links, pictures and code
    text = re.sub(r"(?i)(www)\.", r"\1&#46;", text.replace("://", "&#58;//"))
    return text.replace("$", f"{GAP}${GAP}").replace("@", "@" + GAP)  # maths, people and mail addresses


def item(problem):
    fix = FIXES.get(problem["id"])
    text = sentence(problem)
    return f"- {ICON[problem['level']]} **{safe(text[0].upper() + text[1:])}**" + (f". {fix}" if fix else "")


def plain_list(title, problems):
    if not problems:
        return []
    return [f"**{title}**", ""] + [f"- {ICON[p['level']]} {safe(sentence(p))}" for p in problems] + [""]


def checks_table(old, new):
    before = {c["id"]: c for c in old["checks"]} if old else {}
    head = "| Check | Before | After | What was measured (after) |" if old else "| Check | Result | What was measured |"
    rows = [head, "|---" * (head.count("|") - 1) + "|"]

    def add(name, was, now, detail):
        rows.append("| " + " | ".join(map(safe, [name, *([was] if old else []), now, detail])) + " |")

    for check in new["checks"]:
        was = before.get(check["id"], check)
        if check["status"] == "INFO":  # a plain fact, so show it instead of a grade
            add(check["name"], was["detail"], check["detail"], "")
        else:
            add(check["name"], was["status"], check["status"], check["detail"])
    black = ", ".join(f"{a:.2f}s to {b:.2f}s" for a, b in new["black"][:10])
    add("Black scenes", "FAIL" if old and old["black"] else "PASS", "FAIL" if black else "PASS", black or "none")
    return ["**All checks**", "", *rows, ""]


def comment_text(result, old, new, pictures, picture_url="", linked=True):
    """The pull request comment. `linked` is False when the pictures can't be shown inside it."""
    problems = result["groups"]["new"]
    title = safe(headline(result))
    lines = [MARKER, f"### {title}" if problems or result["exit_code"] else title, ""]
    links = [f"![{label}]({picture_url + name + '?raw=true' if picture_url else name})\n" for name, label in pictures]
    if pictures and not linked:
        links = ["Before/after pictures are in this workflow run's downloadable files."]
    if pictures and result.get("marked"):
        links = [BOX_NOTE, "", *links]
    more = [f"- {safe(line)}" for line in result.get("lines", [])]  # what changed, if the scenes had to be lined up
    if result["note"]:  # such as why there was nothing to compare with. A clean new video is no reason to leave that out
        lines += [safe(result["note"]), ""]
    if not problems:  # one line, and pictures if the video looks different
        return "\n".join(lines + (more + [""] if more else []) + links).rstrip() + "\n"
    if told_twice(result):
        lines += [FIXES[p["id"]] for p in problems if p["id"] in FIXES]
    else:
        lines += [item(p) for p in problems]
    lines += ["", *more, "", *links]
    details = plain_list("Already there before this change", result["groups"]["existing"])
    details += plain_list("Fixed by this change", result["groups"]["fixed"])
    if old:
        was, now = lufs(old), lufs(new)
        details += [f"Length: {clock(old['seconds'], True)} before, {clock(new['seconds'], True)} after. "
                    + (f"Frame rate: {old['fps']:g} fps before, {new['fps']:g} after. " if rate_change(old, new) else "")
                    + (f"Loudness: {was:.1f} LUFS before, {now:.1f} LUFS after. " if None not in (was, now) else "")
                    + f"Files: {safe(old['path'].name)}, {safe(new['path'].name)}", ""]
    details += checks_table(old, new)
    lines += ["", "<details><summary>Everything else</summary>", "", *details, "</details>"]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).rstrip() + "\n"


# ---------------------------------------------------------------- JSON and plain text

def summary(result, old, new, pictures, page, comment):
    """What programs and coding agents get. Only plain file names, so it is safe to share."""
    def video(data):
        return data and {"file": printable(data["path"].name), "seconds": data["seconds"], "width": data["width"],
                         "height": data["height"], "fps": data.get("fps")}

    def problems(group):
        return [{"id": p["id"], "level": p["level"], "text": sentence(p), "fix": FIXES.get(p["id"]),
                 "times": p["stretches"] or []} for p in result["groups"][group]]

    def place(moment):
        old_at, new_at = moment.places
        known = old and old_at is not None and moment.sure
        return {"at": round(moment.at, 2), "title": moment.title.capitalize(), "kind": moment.kind,
                "old_at": round(old_at, 3) if known else None,
                "new_at": None if new_at is None else round(new_at, 3)}

    return {"video_diff": __version__, "status": result["status"], "exit_code": result["exit_code"],
            "verdict": printable(result["verdict"]), "note": printable(result["note"]),
            "error": printable(result["verdict"]) if result["status"] == "error" else None, "old": video(old), "new": video(new),
            "new_problems": problems("new"), "fixed_problems": problems("fixed"), "older_problems": problems("existing"),
            "moments": [place(Moment(*moment)) for moment in result.get("moments", [])],
            "scene_alignment": alignment(result), "audio": result.get("audio"),
            "pictures": [name for name, _ in pictures], "page": page, "comment": comment}


def alignment(result):
    """How the scenes of two videos of different lengths go together. None if there was no need to find out, or no use."""
    if "summary" not in result:
        return None
    found = result.get("alignment")
    return {"compared": bool(found), "compared_seconds": result["compared_seconds"], "summary": result["summary"],
            "changes": [{"kind": c.kind, "old_at": c.old_at, "new_at": c.new_at, "share": c.severity, "box": c.box,
                         "old_times": c.old_span, "new_times": c.new_span} for c in found.changes] if found else [],
            "scenes": [{"kind": s.kind, "old_times": s.old_span, "new_times": s.new_span, "starts_later": s.shift,
                        "lasts_longer": s.longer} for s in found.scenes] if found else []}


def plain_lines(result):
    """What to do about the new problems, without any markup."""
    if told_twice(result):
        return [f"Try: {FIXES[p['id']]}" for p in result["groups"]["new"] if p["id"] in FIXES]
    lines = []
    for problem in result["groups"]["new"]:
        text, fix = sentence(problem), FIXES.get(problem["id"])
        lines.append(f"{ICON[problem['level']]} {text[0].upper()}{text[1:]}." + (f" Try: {fix}" if fix else ""))
    return lines


def terminal_text(result, old, new, pictures, folder, page, comment):
    lines = [headline(result), *(f"   {line}" for line in plain_lines(result))]
    lines += [f"   {line}." for line in result.get("lines", [])]
    if result["note"]:
        lines.append(f"   {result['note']}")
    spots = [moment for moment in map(lambda m: Moment(*m), result["moments"]) if not moment.scene]  # the lines above have the rest
    if spots:
        lines.append("   Look at: " + ", ".join(f"{clock(spot.at, True)} ({spot.title.lower()})" for spot in spots))
    lines.append("")
    for name, video in (("Before", old), ("After", new)):
        if video:
            lines.append(f"{name + ':':<14}{video['path'].name}  ({video['width']}x{video['height']}, "
                         f"{clock(video['seconds'], True)})")
    if pictures:
        more = f" to {pictures[-1][0]}" if len(pictures) > 1 else ""
        lines.append(f"{'Pictures:':<14}{folder / pictures[0][0]}{more}")
    if comment:
        lines.append(f"{'Comment:':<14}{folder / comment}")
    if page:
        lines.append(f"{'Side by side:' if old else 'Page:':<14}{folder / page}")
    else:
        lines += ["", f"Add --page to watch {'both videos side by side' if old else 'the video'} in your browser."]
    # A file or folder name can hold codes that change what a terminal shows, such as one that wipes the line above.
    return "\n".join(map(printable, lines))
