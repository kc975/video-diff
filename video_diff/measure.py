"""Measure one video and say what a viewer would notice."""
import re
import stat

from . import checker
from .tools import LOCAL_AND_PIPE, NUMBER, BadFile, CannotCheck, run

EDGE_BLACK = 1.0     # black this short at the very start or end is just a fade
NEARLY_STILL = 0.66  # a part was already still if at least this share of it was
STILL_STEP = 0.1     # out of 255, per half second: slower than this and the checker would call 4 seconds frozen too
DARK_EDGES = "there are large dark areas at the edges of the picture"  # what a design with a dark background gets


def find_black(parts, seconds, picture_seconds=None, tail_flat=None):
    """Return two lists of [start, end]: where the picture is black, and where it is almost black.

    "Almost" means something small still shows, such as captions over a picture that did not load, or a title card
    that is meant to look like that.
    """
    pic_end = picture_seconds if picture_seconds is not None else seconds

    def tidy(stretches):
        found = []
        for start, end in stretches:
            # Black that is short at the start, or a gradual fade-out with less than EDGE_BLACK of flat black at the end, is a fade.
            if start < 0.1 and round(end - start, 2) < EDGE_BLACK:
                continue
            if end >= pic_end - 0.1:
                flat = tail_flat.get(round(start, 2), end - start) if tail_flat is not None else end - start
                if round(flat, 2) < EDGE_BLACK:
                    continue
            found.append([round(start, 2), round(min(end, pic_end), 2)])
        return found

    black, most = map(tidy, parts)
    return black, [s for s in most if not covered(s, black)]


def from_file(video, at):
    """Turn a time counted from the first picture into one from the start of the file. The sound can start before the picture."""
    return round(at + video.get("late", 0.0), 3)


def lit(video, stretch):
    """Return the average share of the picture, from 0 to 1, that is not black during this stretch."""
    start, end = stretch
    result = run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_AND_PIPE, "-ss", str(from_file(video, start)),
                  "-i", str(video["path"]), "-map", "0:V:0", "-t", str(end - start), "-vf",
                  "scale=270:-2,format=gray,lut=y='255*gt(val,25)',signalstats,"
                  "metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-"], seconds=end - start)
    shares = [float(value) / 255 for value in re.findall(r"YAVG=" + NUMBER, result.stdout)]
    return sum(shares) / len(shares) if shares else 0


def half_second_steps(video, stretch):
    """Return how much the picture changed, out of 255, from each half second of this stretch to the next."""
    start, end = stretch
    result = run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_AND_PIPE, "-ss", str(from_file(video, start)),
                  "-i", str(video["path"]), "-map", "0:V:0", "-t", str(max(1, end - start - 0.5)), "-vf",  # not the cut after it
                  "setpts=PTS-STARTPTS,fps=2,scale=270:480,format=gray,signalstats,"
                  "metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"], seconds=end - start)
    return [float(value) for value in re.findall(r"YDIF=" + NUMBER, result.stdout)][1:]  # the first has nothing before it


def nearly_still(video, stretch):
    """True if the picture hardly moved during this stretch, apart from something short like a word appearing.

    The checker only reports 4 seconds without any movement, so one new word can hide a still part or bring it back.
    A slow zoom is different: it moves a little the whole time, so most half seconds show a change.
    """
    steps = half_second_steps(video, stretch)
    return bool(steps) and sum(step < STILL_STEP for step in steps) >= NEARLY_STILL * len(steps)


def overlap(a, b):
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def covered(stretch, others):
    """True if most of `stretch` lies inside `others`."""
    return sum(overlap(stretch, other) for other in others) > 0.5 * (stretch[1] - stretch[0])


def problems_in(checks, seconds, black, almost=()):
    """Turn a list of checks into {id: problem}, in words that say what a viewer would see."""
    found = {}

    def add(key, level, text, stretches=None):
        if key not in found or level == "FAIL" and found[key]["level"] == "WARN":
            found[key] = {"id": key, "level": level, "text": text, "stretches": stretches}

    if black:
        add("black", "FAIL", "the picture is black", black)
    if almost:
        add("almost_black", "WARN", "the picture is almost all black", list(almost))
    all_black = sum(end - start for start, end in black) > 0.95 * seconds
    for item in checks:
        key, status, detail, data = item["id"], item["status"], item["detail"], item["data"]
        if status not in ("FAIL", "WARN"):
            continue
        if key == "black_bars":
            if all_black:
                add("black", "FAIL", "the picture is black all the way through", [[0.0, seconds]])
            elif data.get("certain", True):
                where = {"top and bottom": "above and below", "left and right": "beside"}.get(data.get("side"), "around")
                add("bars", status, f"there are black bars {where} the picture")
            elif not black and not almost:
                add("bars", status, DARK_EDGES)
        elif key == "audio_track":
            add("no_audio", status, "there is no sound (no audio track)")
        elif key == "loudness":
            if status == "FAIL":
                add("no_audio", status, "the sound is practically silent")
            elif "very quiet" in detail:
                add("quiet", status, "the sound is very quiet")
            else:
                add("clipping", status, "the sound is so loud it may distort")
        elif key == "dead_air":
            add("silence", status, "there is silence", data["gaps"])
        elif key == "frozen_picture":
            still = [s for s in data["stretches"] if not covered(s, black)]  # black is reported once, as black
            if still:
                add("frozen", status, "the picture is frozen", still)
        elif key == "glitches":
            for side, stretches in data["strips"].items():
                add(f"strip_{side}", status, f"there is an empty dark strip at the {side} of the picture", stretches)
            if data["slabs"]:
                add("flicker", status, "a black block flickers over the picture", data["slabs"])
        elif key == "duration" and data["picture_stops"] is None:
            add("picture_ends", status, "the picture stops before the sound does")
        elif key in ("duration", "whole_file"):
            add("cutoff", status, "the video file is cut off or damaged")
    return found


class NoFile(BadFile):
    """There is no file with this name."""


def find_file(path):
    """Stop with the real reason if there is no readable file here."""
    try:
        kind = path.stat().st_mode
        if stat.S_ISDIR(kind):
            raise BadFile(f"expected a video file, got a directory named '{path.name}'.")
        if not stat.S_ISREG(kind):  # such as a pipe, which can't be read twice
            raise BadFile(f"'{path.name}' is not a normal file. Save the video as a file first.")
        path.open("rb").close()
    except (FileNotFoundError, NotADirectoryError):
        raise NoFile(f"no file found named '{path.name}'.")
    except PermissionError:
        raise CannotCheck(f"no permission to read '{path.name}'. The video itself may be fine, so check who may open it.")
    except OSError as problem:
        raise CannotCheck(f"'{path.name}' cannot be opened ({problem.strerror}).")


def look_at(path):
    """Stop with a clear reason if this can't be measured. It only takes a moment, so do it before anything slow."""
    find_file(path)
    checker.details(path)


def measure(path):
    """Return everything known about one video. `path` is a full path."""
    find_file(path)
    found = checker.check(path)
    pic_seconds = found.get("picture_seconds", found["seconds"])
    black, almost = find_black(found["black_parts"], found["seconds"], pic_seconds, found.get("black_tail_flat"))
    if not black and any(item["data"].get("all_black") for item in found["checks"]):  # so short that it looked like a fade
        black, almost = [[0.0, found["seconds"]]], []
    still = [s for s in found.get("still", []) if not covered(s, black)]
    return {**found, "path": path, "black": black, "still": still,
            "problems": problems_in(found["checks"], found["seconds"], black, almost)}
