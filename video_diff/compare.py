"""Sort the problems of two videos into new, fixed and already there, and give a verdict."""
from .measure import DARK_EDGES, covered, lit, nearly_still, overlap
from .scene_align import describe
from .words import clock, clocks, plural, sentence

SHIFT = 0.5          # stretches this alike in length may be the same one, moved
GREW = 1.0           # a stretch this much longer than before has got worse
WENT_DARK = 0.25     # an almost black part is worth a look if it kept less than this share of what was visible
TOO_SHORT = 3.0      # a new video under this many seconds is a stopped render, if the old one was longer
LENGTH_CHANGED = 0.25  # seconds
RATE_CHANGED = 0.01    # 30 and 29.97 frames a second look the same
MULTI_STILL_MIN = 2.0      # each newly-frozen shot in a multi-still break must last at least this long
MULTI_STILL_COUNT = 2      # at least this many newly-frozen shots (not a single end card)
MULTI_STILL_SECONDS = 6.0  # total newly-frozen time, so two brief cards in a short clip don't trigger it
MULTI_STILL_SHARE = 0.50   # newly-frozen shots cover at least half the new video
MULTI_STILL_JUMP = 0.45    # new >=2s still share exceeds old >=1s still share by at least this much
ALWAYS_BROKEN = ("black", "cutoff")  # a failure even without an old video. No sound or black bars can be on purpose
ORDER = ("black", "almost_black", "bars", "no_audio", "too_short", "cutoff", "shape", "picture_ends", "flicker",
         "strip_top", "strip_bottom", "strip_left", "strip_right", "frozen", "silence", "quiet", "clipping")


def size_of(video):
    return f"{video['width']}x{video['height']}"


def other_length(old, new):
    return abs(old["seconds"] - new["seconds"]) > LENGTH_CHANGED


def match_stretches(old, new, moved):
    """Pair each new stretch with at most one old one. Return (new or worse, unmatched old).

    `moved` is True when the video's length changed, so the same stretch may sit at another time.
    """
    left, unpaired, worse = list(old), [], []

    def length(s):
        return s[1] - s[0]

    def pair(stretch, other):
        left.remove(other)
        if length(stretch) > length(other) + GREW:
            worse.append(stretch)

    for stretch in new:
        near = [o for o in left if overlap(stretch, o) > 0.5 * min(length(stretch), length(o))]
        if near:
            pair(stretch, max(near, key=lambda o: overlap(stretch, o)))
        else:
            unpaired.append(stretch)
    for stretch in unpaired:
        alike = [o for o in left if moved and abs(length(o) - length(stretch)) <= SHIFT]
        if alike:
            pair(stretch, min(alike, key=lambda o: abs(o[0] - stretch[0])))
        else:
            worse.append(stretch)
    return sorted(worse), left


def compare(old, new):
    """Split the problems into new, fixed and already there."""
    # The old video is the standard for shape: a wide project is not wrong for being wide, but a change of shape is.
    # Dark edges are about style. A change does not break a video by having them, so they are left out.
    before, after = ({key: value for key, value in video["problems"].items()
                      if value["text"] != DARK_EDGES} for video in (old, new))
    was_size, now_size = size_of(old), size_of(new)
    if abs(old["ratio"] / new["ratio"] - 1) > 0.02:
        how = (f"changed shape, from {was_size} to {now_size}" if was_size != now_size else
               f"is still {now_size}, but its pixels are stretched, so it is shown in another shape")
        after["shape"] = {"id": "shape", "level": "FAIL", "text": f"the video {how}", "stretches": None}
    elif was_size != now_size:
        smaller = new["width"] < old["width"]
        after["shape"] = {"id": "shape", "level": "FAIL" if smaller else "WARN", "stretches": None,
                          "text": f"the video is {'smaller' if smaller else 'bigger'} than before, {now_size} instead of {was_size}"}
    if new["seconds"] < TOO_SHORT <= old["seconds"]:
        after["too_short"] = {"id": "too_short", "level": "FAIL", "stretches": None,
                              "text": f"the video is only {new['seconds']:g}s long, it was {old['seconds']:g}s"}
    moved = other_length(old, new)
    was_dark = before.pop("almost_black", {"stretches": []})["stretches"]
    if "almost_black" in after:  # a dark title card is fine, so only count parts where most of the picture went missing
        left = [s for s in after["almost_black"]["stretches"] if lit(new, s) < WENT_DARK * lit(old, s)]
        if moved:  # the same card may just be somewhere else now
            left, _ = match_stretches(was_dark, left, moved)
        after = {**after, "almost_black": dict(after["almost_black"], stretches=left)} if left else {
            key: value for key, value in after.items() if key != "almost_black"}
    skipped = set()  # things that could not be measured in the new video, so they are never "fixed"
    if "no_audio" in after:
        skipped |= {"silence", "quiet", "clipping"}
    if "black" in after:
        skipped |= {"almost_black", "frozen", "bars", "flicker"} | {key for key in before if key.startswith("strip_")}
    groups = {"new": [], "fixed": [], "existing": []}
    for key in sorted(set(before) | set(after), key=rank):
        was, now = before.get(key), after.get(key)
        if not now:
            if key not in skipped:
                groups["fixed"].append(was)
        elif not was:
            # A video without any sound was silent there too, so a pause or a low volume is no worse.
            silent_before = key in ("silence", "quiet") and "no_audio" in before
            groups["existing" if silent_before else "new"].append(now)
        elif was["stretches"] and now["stretches"]:
            worse, gone = match_stretches(was["stretches"], now["stretches"], moved)
            if worse:
                groups["new"].append(dict(now, stretches=worse))
            if not moved:  # a part inside a new stretch is still there, such as when two parts became one
                gone = [s for s in gone if not covered(s, now["stretches"])]
            if gone and not (moved and worse):  # after a length change, a part that moved and grew looks new and gone
                groups["fixed"].append(dict(was, stretches=gone))
            if len(now["stretches"]) > len(worse):
                groups["existing"].append(dict(now, stretches=[s for s in now["stretches"] if s not in worse]))
        elif now["level"] == "FAIL" and was["level"] == "WARN":
            groups["new"].append(now)
        else:
            groups["existing"].append(now)
    if not moved:  # a part that was still all along is neither new nor fixed
        for name, other in (("new", old), ("fixed", new)):
            groups[name] = [p for p in (drop_still(p, other) for p in groups[name]) if p]
    if not any(p["id"] in ("black", "frozen") for p in groups["new"]):
        extra = multi_still(old, new, moved)
        if extra:
            groups["new"].append(extra)
    groups["new"].sort(key=lambda p: (p["level"] != "FAIL", rank(p["id"])))
    return groups


def multi_still(old, new, moved):
    """Catch a video whose motion broke across several shots under 4 s each.

    Uses hysteresis (comparing >= 2 s stretches in `new` against >= 1 s stretches in `old`) so a
    slideshow whose pauses grew slightly does not false-alarm, and checks that `old` was moving.
    """
    old_still = old.get("still") or []
    old_black = old.get("black") or []
    new_still = new.get("still") or []
    new_long = [s for s in new_still if s[1] - s[0] >= MULTI_STILL_MIN]
    old_seconds = old.get("picture_seconds") or old.get("seconds") or 0
    new_seconds = new.get("picture_seconds") or new.get("seconds") or 0
    if len(new_long) < MULTI_STILL_COUNT or not old_seconds or not new_seconds:
        return None
    # Pre-existing black in `old` was not moving footage either.
    old_static = min(old_seconds, sum(e - s for s, e in old_still) + sum(e - s for s, e in old_black))
    old_share = old_static / old_seconds
    new_share = sum(e - s for s, e in new_long) / new_seconds
    if new_share - old_share < MULTI_STILL_JUMP:
        return None
    if moved:
        # When length changed, require both genuinely added still time (not trimming to existing slides)
        # and substantial loss of prior moving footage (not merely appending static cards to intact motion).
        added_still = sum(e - s for s, e in new_long) - old_static
        old_moving = max(0.0, old_seconds - old_static)
        new_moving = max(0.0, new_seconds - sum(e - s for s, e in new_still))
        if (round(added_still, 2) < MULTI_STILL_SECONDS or added_still / new_seconds < MULTI_STILL_SHARE
                or old_moving <= 0 or new_moving > 0.5 * old_moving):
            return None
        newly = new_long
    else:
        newly = [s for s in new_long if not covered(s, old_still)
                 and (s[1] > old_seconds + LENGTH_CHANGED or not nearly_still(old, s))]
    total = sum(e - s for s, e in newly)
    if len(newly) >= MULTI_STILL_COUNT and round(total, 2) >= MULTI_STILL_SECONDS and total / new_seconds >= MULTI_STILL_SHARE:
        return {"id": "frozen", "level": "WARN", "text": "the picture is frozen", "stretches": newly}
    return None


def drop_still(problem, other):
    """Take out frozen parts that were nearly still in the other video too. None if nothing is left."""
    if problem["id"] != "frozen":
        return problem
    left = [s for s in problem["stretches"] if s[1] > other["seconds"] + LENGTH_CHANGED or not nearly_still(other, s)]
    return dict(problem, stretches=left) if left else None


def rank(key):
    return ORDER.index(key) if key in ORDER else len(ORDER)


def judge(old, new, note="", strict=False):
    """Return the result for a new video that could be checked.

    `old` is None if there is nothing to compare with, and `note` is why. A new video that is broken by any standard only
    fails then if `strict` is on: someone who checks a single video wants to hear about it, but a pull request has to stop.
    """
    if not old:
        # On its own, an almost black part is just a title card, and dark edges are just a style.
        found = [p for p in new["problems"].values() if p["id"] != "almost_black" and p["text"] != DARK_EDGES]
        broken = [p for p in found if strict and p["level"] == "FAIL" and p["id"] in ALWAYS_BROKEN]
        found.sort(key=lambda p: (p not in broken, p["level"] != "FAIL", rank(p["id"])))
        verdict = "Nothing to compare with yet, and no problem was found in the new video."
        if broken:
            verdict = f"The new video is broken: {sentence(found[0])}{and_more(found)}."
        elif found:
            verdict = f"Nothing to compare with yet. The new video has {plural(len(found), 'problem')}: {sentence(found[0])}."
        return {"status": "fail" if broken else "first_run", "exit_code": 1 if broken else 0, "verdict": verdict, "note": note,
                "groups": {"new": found, "fixed": [], "existing": []}}
    groups = compare(old, new)
    status, notes = "ok", extra_notes(groups, old, new)
    verdict = f"Nothing got worse. {notes}"
    if groups["new"]:
        status = "fail" if groups["new"][0]["level"] == "FAIL" else "warn"  # failures come first
        lead = "This change broke the video" if status == "fail" else "Worth a look"
        verdict = f"{lead}: {sentence(groups['new'][0])}{and_more(groups['new'])}. {rate_change(old, new)}"
    elif other_length(old, new):  # scenes_compared() has more to say if the scenes can be lined up
        status = "changed"
        verdict = f"The video is a different length. No problem was found automatically, so watch it once. {notes}"
    return {"status": status, "exit_code": 1 if status == "fail" else 0, "verdict": verdict.strip(), "note": "",
            "groups": groups}


def and_more(problems):
    return f" (and {plural(len(problems) - 1, 'more problem')})" if len(problems) > 1 else ""


def looks_different(result, old, new, times, pictures):
    """Change the verdict when the picture changed and no problem explains it. Only a person can judge that."""
    look = f"check the {'picture' if pictures == 1 else 'pictures'}" if pictures else (
        "look at " + " and ".join(filter(None, [", ".join(clocks(*times)[:-1]), clocks(*times)[-1]])))
    if result["groups"]["new"]:  # such as lost sound, which is worse, so that stays the headline
        return {**result, "verdict": f"{result['verdict']} The picture changed too, so {look}."}
    verdict = (f"The video looks different. No problem was found automatically, so {look}. "
               f"{extra_notes(result['groups'], old, new)}").strip()
    return {**result, "status": "changed", "verdict": verdict}


def scenes_compared(result, old, new, found, pictures, longest):
    """The same for a video whose length changed. `found` is what align_videos() found, in the first `longest` seconds."""
    seconds = max(old["seconds"], new["seconds"])
    warnings = [f"Only the first {longest // 60} minutes were compared"] if seconds > longest else []
    lines = describe(found) + warnings
    look = f"check the {'picture' if pictures == 1 else 'pictures'} and " if pictures else ""
    # "summary" keeps every line for programs. "lines" is what people still have to be told after reading the verdict.
    result = {**result, "alignment": found, "summary": list(lines), "lines": lines, "warnings": warnings,
              "compared_seconds": min(seconds, longest)}
    if result["groups"]["new"]:
        more = f" The picture changed too, so {look}watch it once." if found.changes else ""
        return {**result, "verdict": f"{result['verdict']}{more}"}
    kinds = [scene.kind for scene in found.scenes]
    counts = [plural(kinds.count(kind), f"{kind} scene") for kind in ("added", "removed", "changed") if kind in kinds]
    lead = f"The video looks different: {', '.join(counts)}" if counts else "Timing only: no scene looks different"
    if len(lines) == 1:  # then it fits in the verdict
        lead, result["lines"] = lines[0], []
    verdict = f"{lead}. No problem was found automatically, so {look}watch it once. {extra_notes(result['groups'], old, new)}"
    return {**result, "status": "changed", "verdict": verdict.strip()}


def could_not_line_up(result, why):
    """Say that the scenes were not compared, so nobody takes silence for "nothing changed"."""
    lines = [f"The length changed and the scenes could not be lined up, so there are no pictures of what changed: {why.rstrip('.')}"]
    return {**result, "summary": lines, "lines": lines, "warnings": lines, "compared_seconds": 0}


def before_is_a_guess(result, why):
    """Say that nobody knows where the broken scenes were in the old video, so its pictures can be of other ones."""
    return {**result, "note": "The length changed and the scenes could not be lined up, so the picture before may be of another "
                              f"scene: {why.rstrip('.')}."}


def could_be_another_scene(result):
    """The same if the scenes were lined up, but a new scene next to the broken one could have taken its place in the old video."""
    return {**result, "note": "There is a new scene right next to the broken one, so it is not certain which old scene broke. "
                              "The picture before may be of another scene."}


def could_not_check(reason):
    return {"status": "error", "exit_code": 2, "verdict": reason, "note": "",
            "groups": {"new": [], "fixed": [], "existing": []}}


def rate_change(old, new):
    """Say so if the frame rate changed, or "". A few cuts can then be one frame later, which looks like a changed scene."""
    was, now = old.get("fps"), new.get("fps")
    if not was or not now or abs(was / now - 1) <= RATE_CHANGED:
        return ""
    return f"The frame rate changed from {was:g} to {now:g} fps."


def extra_notes(groups, old, new):
    notes = []
    if groups["fixed"]:
        notes.append("No longer a problem: " + "; ".join(sentence(p) for p in groups["fixed"]) + ".")
    if other_length(old, new):
        notes.append(f"Length changed from {clock(old['seconds'], True)} to {clock(new['seconds'], True)}.")
    if rate_change(old, new):
        notes.append(rate_change(old, new))
    if groups["existing"]:
        notes.append(f"({plural(len(groups['existing']), 'older problem')} still there.)")
    return " ".join(notes)
