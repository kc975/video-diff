"""Sort the problems of two videos into new, fixed and already there, and give a verdict."""
from . import sound
from .checker import STILL_MIN
from .flash import find as find_flashes
from .measure import DARK_EDGES, covered, half_second_steps, lit, nearly_still, overlap
from .scene_align import describe
from .words import clock, clocks, plural, sentence

SHIFT = 0.5          # stretches this alike in length may be the same one, moved
GREW = 1.0           # a stretch this much longer than before has got worse
WENT_DARK = 0.25     # an almost black part is worth a look if it kept less than this share of what was visible
LIT = 0.25           # a picture with less than this share visible is a dark design, not a scene that could go dark
TOO_SHORT = 3.0      # a new video under this many seconds is a stopped render, if the old one was longer
LENGTH_CHANGED = 0.25  # seconds
RATE_CHANGED = 0.01    # 30 and 29.97 frames a second look the same
MULTI_STILL_MIN = 2.0      # each newly-frozen shot in a multi-still break must last at least this long
MULTI_STILL_COUNT = 2      # at least this many newly-frozen shots (not a single end card)
MULTI_STILL_SECONDS = 6.0  # total newly-frozen time, so two brief cards in a short clip don't trigger it
MULTI_STILL_SHARE = 0.50   # newly-frozen shots cover at least half the new video
MULTI_STILL_JUMP = 0.45    # new >=2s still share exceeds old >=1s still share by at least this much
MOVE = 0.2                 # movement this long between still parts is an animation. A hard cut takes no time
MOVES = 3                  # the old video needs this many of them before losing every one is worth a warning
CLEAR_STEP = 3.0           # out of 255, per half second: a change this big is a new scene or a lot of new content
CLEAR_STEPS = 2            # the old video needs this many inside a still part, so one scene that moved in time is not enough
FLAT_STEP = 0.5            # and the new video no step as big as this, so it shows nothing new at all there
ALWAYS_BROKEN = ("black", "cutoff")  # a failure even without an old video. No sound or black bars can be on purpose
ORDER = ("black", "almost_black", "bars", "no_audio", "too_short", "cutoff", "shape", "picture_ends", "flicker",
         "short_flash", "strip_top", "strip_bottom", "strip_left", "strip_right", "frozen", "silence", "almost_silent", "quiet",
         "clipping", "audio_loudness")
SKIP_REASONS = {
    "the length changed": "length changed",
    "the sound of one of the videos could not be split into bands": "could not be split into bands",
    "the sound is too short": "too short",
}


def size_of(video):
    return f"{video['width']}x{video['height']}"


def other_length(old, new):
    return abs(old["seconds"] - new["seconds"]) > LENGTH_CHANGED


def video_seconds(video):
    return video.get("video_seconds", video["seconds"])


def other_picture_length(old, new):
    return abs(video_seconds(old) - video_seconds(new)) > LENGTH_CHANGED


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
    moved = other_picture_length(old, new)
    was_dark = before.pop("almost_black", {"stretches": []})["stretches"]
    if "almost_black" in after:  # a dark title card is fine, so only count parts where most of the picture went missing
        left = []
        for stretch in after["almost_black"]["stretches"]:
            was_lit = lit(old, stretch)
            # In a video of another length this time can be another scene, and in a dark design that one is always a bit
            # brighter or darker. So the picture must have been a bright one there.
            if lit(new, stretch) < WENT_DARK * was_lit and (was_lit >= LIT or not moved):
                left.append(stretch)
        if moved:  # the same card may just be somewhere else now
            left, _ = match_stretches(was_dark, left, moved)
        after = {**after, "almost_black": dict(after["almost_black"], stretches=left)} if left else {
            key: value for key, value in after.items() if key != "almost_black"}
    volume = sound.how_much(old, new)
    if volume and "no_audio" not in {**before, **after}:
        after["audio_loudness"] = {"id": "audio_loudness", "level": "WARN", "text": f"the sound is {volume}", "stretches": None}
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
        elif key == "no_audio" and sound.lost_quiet_track(old, new):
            groups["new"].append(dict(now, level="WARN", text="the sound is gone. It was very quiet before"))
        elif now["level"] == "FAIL" and was["level"] == "WARN":
            groups["new"].append(now)
        else:
            groups["existing"].append(now)
    if not moved:  # a part that was still all along is neither new nor fixed
        for name, other, stuck in (("new", old, new), ("fixed", new, None)):
            groups[name] = [p for p in (drop_still(p, other, stuck) for p in groups[name]) if p]
        for problem in [p for p in groups["new"] if p["id"] == "silence"]:
            left = [gap for gap in problem["stretches"] if not sound.just_as_quiet(old, new, gap)]
            groups["new"] = [dict(p, stretches=left) if p is problem else p for p in groups["new"] if p is not problem or left]
    if not moved and sound.just_as_loud(old, new):
        groups["new"] = [p for p in groups["new"] if p["id"] != "clipping"]
    if not moved and abs(old["ratio"] / new["ratio"] - 1) <= 0.02:
        flashes = find_flashes(old.get("flash"), new.get("flash"), LENGTH_CHANGED, new.get("picture_seconds"))
        covered_by = [s for p in groups["new"] if p["id"] in ("flicker", "black") for s in (p["stretches"] or ())]
        flashes = [s for s in flashes if not any(overlap(s, other) > 0 for other in covered_by)]
        if flashes:
            groups["new"].append({"id": "short_flash", "level": "WARN",
                                  "text": "a brief picture appears only in the new video", "stretches": flashes})
    if not any(p["id"] in ("black", "frozen") for p in groups["new"]):
        extra = multi_still(old, new, moved) or (None if moved else motion_gone(old, new))
        if extra:
            groups["new"].append(extra)
    one_volume(groups, volume)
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


def movements(video):
    """Return the [start, end] parts of MOVE seconds or more between the still parts. Black counts as still: nothing moves."""
    at, found = 0.0, []
    end = video.get("picture_seconds") or 0
    black = (video.get("black_parts") or [[]])[0]  # also black that is too short to be a problem
    for start, stop in [*sorted([*(video.get("still") or []), *black]), [end, end]]:
        if round(start - at, 2) >= MOVE:
            # A still part this short at the very end is not recorded, so that gap says nothing.
            if start < end or end - at > STILL_MIN + MOVE:
                found.append([round(at, 2), round(start, 2)])
        at = max(at, stop)
    return found


def motion_gone(old, new):
    """Catch animations that stopped in a video that was mostly still anyway, such as slides.

    Only for the same picture length, and only if nothing in `new` moves any more: it just jumps from still to still.
    """
    if not new.get("still") or movements(new):
        return None
    was = [s for s in movements(old) if not covered(s, old.get("black") or [])]
    if len(was) < MOVES:
        return None
    return {"id": "frozen", "level": "WARN", "stretches": was,
            "text": "the animation is gone and the picture only jumps from one still to the next. It used to move"}


def left_behind(old, new, stretch):
    """True if the old video clearly changed more than once during this still part, and the new one not at all."""
    return (sum(step >= CLEAR_STEP for step in half_second_steps(old, stretch)) >= CLEAR_STEPS
            and max(half_second_steps(new, stretch), default=FLAT_STEP) < FLAT_STEP)


def drop_still(problem, other, stuck=None):
    """Take out frozen parts that were nearly still in the other video too. None if nothing is left.

    A mostly still video, such as a screen recording, can still move on. So if `stuck`, the video with the problem, is
    given, a part also stays when it was left behind: see left_behind().
    """
    if problem["id"] != "frozen":
        return problem
    left = [s for s in problem["stretches"] if s[1] > other["seconds"] + LENGTH_CHANGED or not nearly_still(other, s)
            or stuck and left_behind(other, stuck, s)]
    return dict(problem, stretches=left) if left else None


def one_volume(groups, volume):
    """One cause is one problem. Sound that is suddenly very quiet, or so loud that it may distort, is also a change in volume.

    And turning it up because it was too quiet, or down because it was too loud, is a fix and not a problem.
    """
    if not volume:
        return
    quieter = "quieter" in volume
    for name, key, more in (("new", "quiet" if quieter else "clipping", ""), ("fixed", "clipping" if quieter else "quiet", "now ")):
        if any(problem["id"] == key for problem in groups[name]):
            groups[name] = [dict(p, text=f"{p['text']}, {more}{volume}") if p["id"] == key else p for p in groups[name]]
            groups["new"] = [p for p in groups["new"] if p["id"] != "audio_loudness"]


def compare_sound(old, new, groups, alignment=None):
    """What sound.compare() found, without the parts that a pause which came or went already explains."""
    found = (sound.compare_aligned(old, new, alignment) if alignment is not None
             else sound.compare(old, new, other_picture_length(old, new)))
    silences = [s for p in groups["new"] + groups["fixed"] if p["id"] == "silence" for s in p["stretches"]]
    drops = [d for d in sound.dropouts(old, new, found, alignment) if not covered(d, silences)]
    if drops:
        groups["new"] = [p for p in groups["new"] if p["id"] != "almost_silent"]
        groups["new"].append({"id": "almost_silent", "level": "WARN", "text": "the sound is almost silent", "stretches": drops})
        groups["new"].sort(key=lambda p: (p["level"] != "FAIL", rank(p["id"])))
    pauses = [s for p in groups["new"] + groups["fixed"] if p["id"] in ("silence", "almost_silent") for s in p["stretches"]]
    left = [part for part in found["times"] if not covered(part, pauses)]
    return {**found, "times": left, "all": found["all"] and left == found["times"], "changed": bool(left or found["later_by"])}


def rank(key):
    return ORDER.index(key) if key in ORDER else len(ORDER)


def verdict_for(groups, audio, old, new):
    """Return (status, exit_code, verdict) from the problem groups and audio comparison."""
    status, notes = "ok", extra_notes(groups, old, new)
    verdict = f"Nothing got worse.{sound_not_compared(audio)} {notes}"
    if groups["new"]:
        status = "fail" if groups["new"][0]["level"] == "FAIL" else "warn"  # failures come first
        lead = "This change broke the video" if status == "fail" else "Worth a look"
        verdict = f"{lead}: {sentence(groups['new'][0])}{and_more(groups['new'])}.{sound_note(audio)} {rate_change(old, new)}"
    elif audio["changed"]:
        status = "changed"
        verdict = f"The sound changed{sound.what_changed(audio)}. No problem was found automatically, so listen to it once. {notes}"
    elif other_length(old, new):  # scenes_compared() has more to say if the scenes can be lined up
        status = "changed"
        verdict = f"The video is a different length. No problem was found automatically, so watch it once.{sound_not_compared(audio)} {notes}"
    return status, 1 if status == "fail" else 0, verdict.strip()


def compare_aligned_sound(result, old, new, alignment):
    """Re-run sound comparison once scenes have been lined up after a picture length change."""
    groups = {name: list(items) for name, items in result["groups"].items()}
    audio = compare_sound(old, new, groups, alignment)
    status, code, verdict = verdict_for(groups, audio, old, new)
    return {**result, "status": status, "exit_code": code, "verdict": verdict, "groups": groups, "audio": audio}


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
    audio = compare_sound(old, new, groups)
    status, code, verdict = verdict_for(groups, audio, old, new)
    return {"status": status, "exit_code": code, "verdict": verdict, "note": "", "groups": groups, "audio": audio}


def sound_too(audio):
    """One more sentence for a verdict that is about something else."""
    return f" What you hear changed too{sound.what_changed(audio)}, so listen to it once." if audio and audio["changed"] else ""


def sound_not_compared(audio):
    """Say so if both videos have sound, yet what you hear could not be compared."""
    if not audio or audio["compared"]:
        return ""
    short = SKIP_REASONS.get(audio["why"])
    return f" The sound was not compared ({short}), so listen to it once." if short else ""


def sound_note(audio):
    """Either what changed in the sound, or a reminder that it could not be compared."""
    return sound_too(audio) or sound_not_compared(audio)


def and_more(problems):
    return f" (and {plural(len(problems) - 1, 'more problem')})" if len(problems) > 1 else ""


def looks_different(result, old, new, times, pictures):
    """Change the verdict when the picture changed and no problem explains it. Only a person can judge that."""
    look = f"check the {'picture' if pictures == 1 else 'pictures'}" if pictures else (
        "look at " + " and ".join(filter(None, [", ".join(clocks(*times)[:-1]), clocks(*times)[-1]])))
    if result["groups"]["new"]:  # such as lost sound, which is worse, so that stays the headline
        return {**result, "verdict": f"{result['verdict']} The picture changed too, so {look}."}
    verdict = (f"The video looks different. No problem was found automatically, so {look}.{sound_note(result.get('audio'))} "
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
    verdict = (f"{lead}. No problem was found automatically, so {look}watch it once.{sound_note(result.get('audio'))} "
               f"{extra_notes(result['groups'], old, new)}")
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
