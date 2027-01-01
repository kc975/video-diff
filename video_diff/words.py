"""Turn problems and times into plain English."""

FIXES = {
    "black": "Check that the scene's images and clips exist and load before rendering.",
    "almost_black": "Check that nothing is missing behind the text, or ignore this if it is on purpose.",
    "bars": "Make the picture fill the whole frame (crop or zoom instead of fitting).",
    "no_audio": "Check that the music or voice file exists and is added to the export.",
    "frozen": "Add movement or a cut, or ignore this if the still picture is on purpose.",
    "shape": "If you did not mean to change this, check the width and height in the export settings. If you did, ignore this.",
    "silence": "Trim the silent part or put sound under it.",
    "almost_silent": "Check the volume or audio track there, or ignore this if it is quiet on purpose.",
    "cutoff": "The render may have stopped early. Render it again, and check for free disk space.",
    "too_short": "The render may have stopped early. Check its log and the length in its settings.",
    "picture_ends": "Trim the sound, or check that no scene is missing at the end.",
    "quiet": "Check the volume settings, or ignore this if it is quiet on purpose.",
    "clipping": "Lower the volume a little so the peaks stay under 0 dB.",
    "audio_loudness": "Check the volume settings, or ignore this if you meant to change them.",
    "flicker": "Watch that moment. It is often one layer that is missing for a few frames.",
    "short_flash": "Watch that moment frame by frame. A layer, image, or transition may have blinked for a frame or two.",
    **{f"strip_{side}": "Make the picture reach that edge, or ignore this if the strip is on purpose."
       for side in ("top", "bottom", "left", "right")},
}


def clock(seconds, tenths=False):
    seconds = round(seconds, 1) if tenths else int(seconds + 0.5)
    minutes, rest = divmod(seconds, 60)
    return f"{int(minutes)}:{rest:04.1f}" if tenths else f"{int(minutes)}:{int(rest):02d}"


def clocks(*times):
    """Say these times all in the same way: with tenths if one of them needs that, or 7.5 would become "0:08"."""
    tenths = any(round(at, 1) % 1 for at in times)
    return [clock(at, tenths) for at in times]


def span(start, end, joiner=" to "):
    first, last = clocks(start, end)
    return first if first == last else f"{first}{joiner}{last}"


def when(problem):
    stretches = problem["stretches"]
    if not stretches:
        return ""
    if problem.get("id") == "short_flash":
        parts = [f"{start:.3f}s" for start, _ in stretches[:3]]
    else:
        parts = [span(*s) for s in stretches[:3]]
    more = f' and {plural(len(stretches) - 3, "more time")}' if len(stretches) > 3 else ""
    return " from " + ", ".join(parts) + more if " to " in parts[0] else " at " + ", ".join(parts) + more


def sentence(problem):
    return problem["text"] + when(problem)


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def printable(text):
    """Take out line breaks and other invisible characters, which file names can hold."""
    return "".join(c if c.isprintable() else " " for c in str(text))
