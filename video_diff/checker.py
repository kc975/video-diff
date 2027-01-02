"""Measure one video with ffmpeg: is it cut off, silent, frozen, boxed in by black bars, or glitching?

The rules and most of this code come from shorts-qa 1.2.0 (https://github.com/kc975/shorts-qa, MIT licence).
What only matters when posting to an app (safe zones, sizes, pacing, reports) was left out.
If you fix a measurement here, please fix it there too.
"""
import json
import math
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import decode
from .decode import FROM_ZERO, Frames, black_job, black_parts, copy_jobs, notes, play, temporary_folder
from .sound import BANDS_FILE, band_job, read_bands
from .tools import LOCAL_ONLY, BadFile, run, say

# All limits here are starting points that worked on real videos, not rules from any platform.
MAX_SILENCE = 0.8       # seconds of silence worth mentioning
MAX_STATIC = 4.0        # seconds without any movement worth mentioning
STILL_MIN = 1.0         # shorter still stretches recorded so compare.py can catch multi-still regressions
BLACK_MIN = 0.5         # seconds of black that measure.py wants to know about
MAX_BLACK = 1.0         # still stretches inside black this long are not reported as frozen too
TAIL_FADE_WINDOW = 0.25 # seconds over which a fading tail shows a clear brightness drop
TAIL_FLAT_MEAN = 0.4    # out of 255: brightness drift within this counts as flat black (tolerates codec noise)
TAIL_FLAT_MAX = 2       # out of 255: peak drift within this counts as flat black
SAMPLE = (270, 480)     # every video is squeezed into this size to look for bars, whatever its shape
TINY = (18, 32)         # and into this size to look for strips and flickering blocks
MIN_BAR = 0.03          # ignore dark edges thinner than 3 percent of the picture
MAX_BARS = 0.85         # if this much is black, it is a background, not bars
BLACK_LEVEL = 20        # this dark or darker counts as black (0 to 255)
BRIGHT_LEVEL = 36       # clearly brighter than black
SPECKS = 0.02           # a line can have this share of brighter dots and still count as black
HELD_SHARE = 0.3        # how often a bar's edge must be seen in the same place
EDGE_DEPTHS = (2, 8)    # how many lines inside the edge to look for picture
EDGE_FILL = 0.8         # how much of those lines must show picture
MISSING_END = 0.5       # damaged, and the picture stops this many seconds early = cut off
MAX_ERRORS = 10         # healthy files give none, and one with 1 percent of it overwritten gave 11 or more
HARMLESS = r"non.monoton|Application provided|mmco"  # complaints about times and order, not about a picture that is broken
HELD_END = 0.1          # a last picture shown for longer than this many seconds is being held
BAR_FAIL_SHARE = 0.5    # bars in over half the frames = FAIL
BAR_WARN_SHARE = 0.1    # bars in over a tenth of the frames = WARN
STRIP_DARK = 48         # an empty strip is at least this dark (0 to 255)
STRIP_FLAT = 10         # and this close to one plain colour
STRIP_STEP = 35         # the picture past its edge is at least this much brighter
STRIP_FILL = 0.8        # along at least this share of the edge
STRIP_DETAIL = 10       # and that picture varies this much, so it is not a second plain block
STRIP_BEYOND = 0.2      # the picture must stay that much brighter this far past the edge, or it is only a caption
STRIP_MIN = 0.08        # ignore strips thinner than this share of the picture
STRIP_MAX = 0.35        # a thicker one is more likely part of the scene
STRIP_SECONDS = 0.5     # a strip must hold still this long
STRIP_SHARE = 0.5       # one that is there for more of the video than this is a design choice
SLAB_BLACK = 8          # a flickering block is this close to pure black (0 to 255)
SLAB_CHANGE = 30        # a pixel this much lighter or darker has really changed
SLAB_REACH = 4          # look this many pictures to each side for the same picture without the block
SLAB_SECONDS = 0.15     # but never further away in time than this
SLAB_MIN = 0.08         # a block covers at least this share of the picture
SLAB_BOX = 0.75         # and fits in a box no bigger than this share, so it is not the whole picture
SLAB_FILL = 0.7         # that box is mostly black
SLAB_LIT = 0.05         # this share of the picture must stay lit outside it
SLAB_ELSE = 0.2         # at most this share of the rest may change
SLAB_MOVED = 0.2        # and little black may sit elsewhere in the next picture over, as a passing object would
SLAB_JOIN = 0.5         # blinks closer together than this are listed as one stretch
FREEZE_NOISE = 0.003    # differences smaller than this count as "nothing moved"
SILENCE_DB = -40        # quieter than this counts as silence
MUTE_DB = -45           # a track with a lower average is effectively mute
QUIET_LUFS = -24        # quieter than US television aims for (ATSC A/85), so very quiet next to other videos
NO_LUFS = -70           # the meter shows this when there is too little sound to measure
SOUND_TAIL = 1.0        # sound may outlast the picture by this many seconds, such as a ringing last note
CLIP_DB = -0.05         # peaks at (or rounding to) 0 dB may be distorted

MAX_LISTED = 10         # silent or still stretches to write out before only counting the rest
LONG_VIDEO = 300        # tell people to wait if there is more than this many seconds to scan
MAX_HOURS = 12          # a file that claims to be longer is most likely damaged



def number(value):
    """Return a positive finite float, or None."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def clock(value):
    """Turn an 'HH:MM:SS.sss' tag (used by MKV and WebM) into seconds."""
    try:
        hours, minutes, seconds = str(value).split(":")
        return number(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    except ValueError:
        return None


def probe(video):
    if not video.stat().st_size:
        raise BadFile(f"'{video.name}' is empty (0 bytes). Export or download it again.")
    result = run(["ffprobe", "-v", "error", *LOCAL_ONLY, "-show_format", "-show_streams",
                  "-of", "json", "-i", str(video)])
    if result.returncode != 0:
        raise BadFile(f"ffprobe could not read '{video.name}'. It may be damaged, cut off or not a video. "
                      "Try playing it, then export it again.")
    info = json.loads(result.stdout)
    kind = info.get("format", {}).get("format_name", "")
    if kind == "image2" or kind.endswith("_pipe"):  # ffprobe's names for still pictures
        raise BadFile(f"'{video.name}' is a picture, not a video.")
    return info


def frame_rate(stream):
    """Return the frames per second, or None if the file does not say."""
    try:
        frames, seconds = (float(n) for n in stream.get("avg_frame_rate", "").split("/"))
        return round(frames / seconds, 3) or None
    except (ValueError, ZeroDivisionError):
        return None


def is_cut_short(video):
    """True if an MP4 or MOV file ends before the picture and sound data it says it holds."""
    size, at = video.stat().st_size, 0
    with video.open("rb") as file:
        while at + 8 <= size:  # these files are a row of boxes, and each one starts with its length and name
            file.seek(at)
            head = file.read(16)
            length = int.from_bytes(head[:4], "big")
            if length == 1:  # too big for the short number, so the real length comes after the name
                length = int.from_bytes(head[8:], "big")
            if length < 8:  # 0 means "until the end of the file"
                return False
            at += length
            if at > size:
                return head[4:8] == b"mdat"
    return False


def packet_span(video, stream):
    """Return (packet_count, covered_seconds, last_packet_pts_from_zero) from ffprobe."""
    result = run(["ffprobe", "-v", "error", *LOCAL_ONLY, "-select_streams", str(stream["index"]),
                  "-show_entries", "packet=pts_time,duration_time", "-of", "csv=p=0", "-i", str(video)])
    starts, ends = [], []
    for line in result.stdout.splitlines():
        start, _, length = line.partition(",")
        try:
            start = float(start)
        except ValueError:  # "N/A" for the start: the picture cannot be placed, so it is not counted
            continue
        try:
            length = float(length)
        except ValueError:  # "N/A" for the length, as Chrome writes it on some frames: counted as 0
            length = 0.0
        starts.append(start)
        ends.append(start + length)
    if not ends:
        return 0, 0.0, 0.0
    first = min(starts)
    # Trimmed videos can hide earlier pictures before time 0. Viewers never see them, so don't count them.
    return len(starts), max(ends) - max(0, first), max(starts) - first


def picture_length(video, stream):
    """Return how many seconds the stored pictures really cover, counting how long the last one is shown."""
    return packet_span(video, stream)[1]


def main_video_stream(info):
    """Return the first real video stream, ignoring embedded cover art."""
    for stream in info.get("streams", []):
        is_cover = stream.get("disposition", {}).get("attached_pic")
        if stream.get("codec_type") == "video" and not is_cover:
            return stream
    raise BadFile("the file has no video in it. Check that you exported the picture as well as the sound.")


def rotation(stream):
    """Return (degrees, filter needed to turn the picture upright).

    ffmpeg obeys the usual rotation data by itself. It ignores the older text-only 'rotate'
    tag, so that one needs a filter.
    """
    def degrees(value):
        try:
            return round(float(value)) % 360
        except (TypeError, ValueError, OverflowError):
            return 0

    for item in stream.get("side_data_list", []):
        if "rotation" in item:
            return degrees(item["rotation"]), ""
    tags = {name.lower(): value for name, value in stream.get("tags", {}).items()}
    turn = degrees(tags.get("rotate"))
    return turn, {90: "transpose=clock,", 180: "hflip,vflip,", 270: "transpose=cclock,"}.get(turn, "")


def displayed_size(stream):
    """Return (width, height, aspect) as a viewer sees it.

    Phones often store a sideways picture plus a 'rotate me' note, and some
    files use non-square pixels. Both change what the viewer sees.
    """
    width, height = stream.get("width", 0), stream.get("height", 0)
    if not width or not height:
        raise BadFile("the video's width and height could not be read.")
    pixel_shape = 1.0
    try:
        across, down = (int(n) for n in stream.get("sample_aspect_ratio", "1:1").split(":"))
        if across > 0 and down > 0:
            pixel_shape = across / down
    except ValueError:
        pass
    aspect = width * pixel_shape / height

    if rotation(stream)[0] % 180 == 90:
        width, height, aspect = height, width, 1 / aspect
    return width, height, aspect


def frame_step(times, stream):
    """Return the typical duration of one picture, in seconds."""
    fps = frame_rate(stream)
    steps = sorted(later - earlier for earlier, later in zip(times, times[1:]) if later > earlier)
    step = steps[len(steps) // 2] if steps else (1.0 / fps if fps else 0.0)
    if fps and step > 1.5 / fps:  # a dropped frame in a short clip can double the median gap
        step = 1.0 / fps
    return step


def flat_black_seconds(copies, times, start, end):
    """Return how many seconds within [start, end] stay at a flat black level rather than actively fading.

    Compares each frame against a frame about TAIL_FADE_WINDOW seconds away so gradual fade-outs
    at any frame rate are not mistaken for a hard-black tail, while flat black (even if followed by
    a brief final fade) keeps its full flat duration.
    """
    if not copies or len(copies) != len(times):
        return end - start
    indices = [i for i, t in enumerate(times) if start - 1e-3 <= t <= end + 1e-3]
    if len(indices) < 2:
        return end - start
    means = [light(copies[i]) for i in indices]
    maxes = [max(copies[i]) for i in indices]
    stamps = [times[i] for i in indices]
    flat = 0.0
    for k, t0 in enumerate(stamps):
        dt = max(0.0, (stamps[k + 1] if k + 1 < len(stamps) else end) - t0)
        j = k
        while j + 1 < len(stamps) and stamps[j] - t0 < TAIL_FADE_WINDOW:
            j += 1
        if stamps[j] - t0 < TAIL_FADE_WINDOW * 0.5:  # near the end of the stretch: look backward
            j = k
            while j - 1 >= 0 and t0 - stamps[j] < TAIL_FADE_WINDOW:
                j -= 1
        if abs(means[k] - means[j]) <= TAIL_FLAT_MEAN and abs(maxes[k] - maxes[j]) <= TAIL_FLAT_MAX:
            flat += dt
    return flat


def own_stream_seconds(info, stream):
    """Return how long the picture stream itself says it lasts, or None (never counting longer audio)."""
    total = number(info.get("format", {}).get("duration"))
    s_dur = number(stream.get("duration"))
    tag_end = clock(stream.get("tags", {}).get("DURATION"))
    start_t = number(stream.get("start_time")) or 0.0
    tag_dur = number(tag_end - start_t) if tag_end else None
    if tag_dur and total and tag_dur > total + 0.01:  # ignore a corrupted tag longer than the whole file
        tag_dur = total
    # In Matroska/WebM with longer audio, ffprobe may copy container duration into stream.duration.
    if s_dur and tag_dur and total and abs(s_dur - total) < 0.01 and tag_dur < s_dur - 0.005:
        return tag_dur
    return s_dur or tag_dur


def scan_picture(video, stream, seconds, folder, own_end=None):
    """Watch the whole picture once, and measure everything that needs every picture at the same time.

    Return frozen stretches, when the last picture starts, where a cut-off file stops (or None), black stretches, tiny
    grey copies of every picture with their times, sample frames to look for bars, and a dictionary with the rest.
    The tiny copies stay in `folder`, because a long video has far too many of them to keep in memory.
    """
    def keep(name, file):  # write down only this, because ffmpeg has about 20 other numbers for every picture
        return f"metadata=print:key=lavfi.{name}:file={file}"

    index, start = f"0:{stream['index']}", f"trim=duration={seconds:.3f},{rotation(stream)[1]}{FROM_ZERO}"
    every = (f"{start},scale={SAMPLE[0]}:{SAMPLE[1]},format=yuv420p,"
             f"freezedetect=n={FREEZE_NOISE}:d={STILL_MIN},{keep('freezedetect.freeze_start', 'still.txt')},"
             f"{keep('freezedetect.freeze_end', 'moves.txt')},signalstats,{keep('signalstats.YMAX', 'levels.txt')},"
             # Renumber the tiny copies, so ffmpeg writes one for each picture. It may repeat the last one.
             f"scale={TINY[0]}:{TINY[1]},format=gray,settb=1/25,setpts=N,fps=25")
    keep_flash = seconds <= decode.COPY_UP_TO
    rate = max(8 / seconds, min(2, 40 / seconds))  # two a second, but never under 8 or over 40
    # Nor more than the video has. Asking for extra pictures can make ffmpeg 9 wait forever, such as on one picture a second.
    rate = min(rate, frame_rate(stream) or rate)
    some = f"{start},fps={rate:.4f},scale={SAMPLE[0]}:{SAMPLE[1]},format=rgb24"
    result = play(video, [(index, every, ("-r", "25", "-f", "rawvideo", "small")),
                          (index, some, ("-f", "rawvideo", "samples")),
                          *(decode.flash_job(index, start) if keep_flash else ()),
                          black_job(BLACK_MIN), *copy_jobs(seconds)], folder, seconds)
    times, brightest = [], []
    for at, _, value in notes(folder / "levels.txt"):
        times.append(at)
        brightest.append((float(value) - 16) * 255 / 219)  # video stores black as 16 and white as 235
    samples = list(Frames(folder / "samples", SAMPLE[0] * SAMPLE[1] * 3))
    if result.returncode != 0 or not times or not samples:
        raise BadFile("ffmpeg could not scan the picture. The file may be damaged.")
    at, gap = times[-1], times[-1] - times[-2] if len(times) > 1 else 0  # the last picture, and how long after the one before
    began, ended = ([float(value) for _, _, value in notes(folder / name)] for name in ("still.txt", "moves.txt"))
    all_still = [[s, e] for s, e in zip(began, [*ended, seconds])]  # it can last until the end of the video
    frozen = [pair for pair in all_still if pair[1] - pair[0] >= MAX_STATIC]
    # A held last frame can also end early, so only call it cut off if ffmpeg reported damage too.
    damaged = bool(result.stderr.strip())
    stops = round(at, 2) if damaged and seconds - at > MISSING_END + gap else None
    copies = Frames(folder / "small", TINY[0] * TINY[1], len(times))
    if len(copies) < len(times):  # some are missing, so they can't be matched to the pictures
        copies = []
    black = gaps(black_stretches(brightest, times, seconds), seconds)
    flash = decode.flash_frames(folder / "flash", times) if keep_flash else None
    step = frame_step(times, stream)
    pic_end = (own_end or (at + step)) if not damaged else at
    parts = [black_parts(folder / name, BLACK_MIN, pic_end if not damaged else None)
             for name in ("black.txt", "almost.txt")]
    tail_flat = {}
    for group in parts:
        for s, e in group:
            if e >= pic_end - 0.1:
                tail_flat[round(s, 2)] = round(flat_black_seconds(copies, times, s, e), 2)
    rest = {"flash": flash, "damaged": damaged, "errors": count_errors(result.stderr),
            "still": gaps(all_still, seconds),
            "black": parts, "picture_seconds": pic_end, "tail_flat": tail_flat, "step": step,
            "copies": {path.name: path.read_bytes() for path in (folder / name for name in ("gray", "colour", "blocks", "thumbs"))
                       if path.exists() and path.stat().st_size}}
    return gaps(frozen, seconds), at, stops, black, (copies, times), samples, rest


def vp9_decode_errors(video, stream):
    """Count decode errors using libvpx-vp9 for very short VP9 clips, where ffmpeg's native VP9 can hide tail corruption."""
    result = run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_ONLY, "-c:v", "libvpx-vp9",
                  "-i", str(video), "-map", f"0:{stream['index']}", "-f", "null", "-"])
    if "Unknown decoder" in result.stderr:
        return 0
    return count_errors(result.stderr)


def count_errors(text):
    """How many times ffmpeg said that it could not read a picture, and so had to guess or leave it out."""
    return sum(bool(line.strip()) and not re.search(HARMLESS, line) for line in text.splitlines())


def black_stretches(brightest, times, seconds):
    """Return [start, end] for every completely black stretch of at least MAX_BLACK seconds."""
    found, start = [], None
    for level, at in zip([*brightest, 255], [*times, seconds]):  # the extra bright one closes a black ending
        if level <= BLACK_LEVEL:
            start = at if start is None else start
        elif start is not None:
            fades_out = at == seconds and start > 0  # ending on black is normal, so allow twice as long
            if round(at - start, 2) >= MAX_BLACK * (2 if fades_out else 1):
                found.append([start, at])
            start = None
    return found


def outside(pairs, black):
    """Leave out still stretches that are really black scenes, so one problem is not reported twice."""
    def covered(start, end):
        return sum(max(0, min(end, b) - max(start, a)) for a, b in black) / (end - start)
    return [pair for pair in pairs if covered(*pair) < 0.9]


def light(copy):
    return sum(copy) / len(copy)


def spread(copy):
    middle = light(copy)
    return math.sqrt(sum((value - middle) ** 2 for value in copy) / len(copy))


def dark_edge(copy, side):
    """Return the lines of a tiny picture, starting at `side`, and how many of the first ones are one flat dark colour."""
    across = TINY[0]
    if side in ("top", "bottom"):
        lines = [copy[at:at + across] for at in range(0, len(copy), across)]
    else:
        lines = [copy[x::across] for x in range(across)]
    if side in ("bottom", "right"):
        lines = lines[::-1]
    level, deep = light(lines[0]), 0
    while (level <= STRIP_DARK and deep < len(lines) and max(lines[deep]) - min(lines[deep]) <= STRIP_FLAT
           and abs(light(lines[deep]) - level) <= STRIP_FLAT):
        deep += 1
    return lines, deep


def edge_strip(copy, side):
    """Return (lines deep, brightness) of a flat dark strip along one side that ends in a hard edge, or None."""
    lines, deep = dark_edge(copy, side)
    level = light(lines[0])
    if not len(lines) * STRIP_MIN <= deep <= len(lines) * STRIP_MAX:
        return None
    past = lines[deep + 1]  # skip one line, which shrinking can blend across the edge
    if sum(value - level >= STRIP_STEP for value in past) < len(past) * STRIP_FILL:
        return None
    for line in lines[deep + 1:deep + 1 + round(len(lines) * STRIP_BEYOND)]:
        if light(line) < level + STRIP_STEP:
            return None  # it is a dark background with a caption or title on it
    return (deep, level) if spread(b"".join(lines[deep + 1:])) >= STRIP_DETAIL else None


def find_strips(copies, times, seconds, side, opposite):
    """Return [start, end] stretches with an empty strip on this side only, if it is missing most of the video."""
    # To count as "there", a band only has to be dark at the very edge. It may hold a caption, or sit under a dark shot.
    there = sum(deep >= len(lines) * STRIP_MIN for lines, deep in (dark_edge(copy, side) for copy in copies))
    if there > len(copies) * STRIP_SHARE:
        return []
    found = [edge_strip(copy, side) for copy in copies]
    # Strips on both sides at once are bars, which the Black bars check judges.
    found = [strip if strip and not edge_strip(copy, opposite) else None
             for strip, copy in zip(found, copies)]
    ends = [*times[1:], seconds]
    stretches, start = [], None
    for at, strip in enumerate([*found, None]):
        if start is not None and not (strip and abs(strip[0] - found[start][0]) <= 1
                                      and abs(strip[1] - found[start][1]) <= STRIP_FLAT):
            if round(ends[at - 1] - times[start], 2) >= STRIP_SECONDS:
                stretches.append([times[start], ends[at - 1]])
            start = None
        if start is None and strip:
            start = at
    return stretches


def is_slab(before, copy, after):
    """True if a solid black block is in `copy` only, and the rest matches the pictures before and after."""
    size, across = len(copy), TINY[0]
    new = [at for at, value in enumerate(copy) if value <= SLAB_BLACK
           and before[at] - value >= SLAB_CHANGE and after[at] - value >= SLAB_CHANGE]
    if len(new) < size * SLAB_MIN:
        return False
    columns, rows = [at % across for at in new], [at // across for at in new]
    box = {y * across + x for y in range(min(rows), max(rows) + 1) for x in range(min(columns), max(columns) + 1)}
    if len(box) > size * SLAB_BOX or sum(copy[at] <= SLAB_BLACK for at in box) < len(box) * SLAB_FILL:
        return False
    rest = [at for at in range(size) if at not in box]
    if sum(copy[at] >= BRIGHT_LEVEL for at in rest) < size * SLAB_LIT:  # a blink of the whole picture
        return False
    return all(sum(abs(copy[at] - other[at]) >= SLAB_CHANGE for at in rest) <= len(rest) * SLAB_ELSE
               for other in (before, after))


def moved_black(other, copy):
    """Count the pixels that are black in `other` but clearly lit in `copy`."""
    return sum(was <= SLAB_BLACK and now - was >= SLAB_CHANGE for was, now in zip(other, copy))


def find_slabs(copies, times):
    """Return [start, end] stretches where a black block flickers on and off."""
    table = bytes(int(value <= SLAB_BLACK) for value in range(256))
    dark = [copy.translate(table).count(1) for copy in copies]
    stretches = []
    for at, copy in enumerate(copies):
        before = [i for i in range(max(0, at - SLAB_REACH), at) if times[at] - times[i] <= SLAB_SECONDS]
        after = [i for i in range(at + 1, min(len(copies), at + 1 + SLAB_REACH)) if times[i] - times[at] <= SLAB_SECONDS]
        # Only look closely when there is suddenly much more black than on both sides.
        if not before or not after:
            continue
        extra = dark[at] - max(min(dark[i] for i in side) for side in (before, after))
        if extra < len(copy) * SLAB_MIN:
            continue
        # A dark object passing by is also in the next picture over, just somewhere else.
        if any(moved_black(copies[i], copy) > extra * SLAB_MOVED for i in (at - 1, at + 1)):
            continue
        if any(is_slab(copies[b], copy, copies[a]) for b in before for a in after):
            end = times[at + 1]
            if stretches and times[at] - stretches[-1][1] <= SLAB_JOIN:
                stretches[-1][1] = end
            else:
                stretches.append([times[at], end])
    return stretches


def glitch_result(copies, times, seconds, bar_sides=""):
    """Judge picture faults: a strip left empty on one side, or a flickering black block.

    `bar_sides` names the sides Black bars already reported.
    A completely black picture can't count as either one, so black scenes are not reported twice.
    """
    if not copies:
        return "SKIP", "not checked, because the small copies did not match the video", {"stretches": [], "strips": {}, "slabs": []}
    strips = {}
    for side, opposite in (("top", "bottom"), ("bottom", "top"), ("left", "right"), ("right", "left")):
        if side not in bar_sides:
            found = gaps(find_strips(copies, times, seconds, side, opposite), seconds)
            if found:
                strips[side] = found
    slabs = gaps(find_slabs(copies, times), seconds)
    parts = [f"empty dark strip at the {side} at {describe(found)}" for side, found in strips.items()]
    if slabs:
        parts.append(f"black block flickers at {describe(slabs)}")
    data = {"stretches": sorted([*slabs, *(pair for found in strips.values() for pair in found)]),
            "strips": strips, "slabs": slabs}
    return ("WARN", "; ".join(parts), data) if parts else (
        "PASS", "no one-sided strip or flickering black block found", data)


def scan_sound(video, stream, seconds, folder):
    """Listen to the whole track once. Return (mean dB, peak dB, LUFS, silent gaps, samples in the loudest 1 dB), or None if it is empty.

    What sound.py needs to compare it with another video ends up in `folder`.
    """
    # Padding to the picture's length means a track that starts late or ends early counts as silence.
    # LUFS is how loud people hear it. Phones play a one-channel track on both speakers, so count it twice.
    # ffmpeg 4.4 (Ubuntu 22.04) stops with an error if the sound isn't put back in its usual format after ebur128.
    filters = ("volumedetect,ebur128=framelog=verbose:dualmono=true,aformat=sample_fmts=fltp,"
               f"aresample=async=1:first_pts=0,apad=whole_dur={seconds:.3f},"
               f"silencedetect=noise={SILENCE_DB}dB:d={MAX_SILENCE}")

    def listen(filters):
        return run(["ffmpeg", "-hide_banner", "-nostats", "-nostdin", *LOCAL_ONLY,
                    "-t", f"{seconds:.3f}", "-i", str(video), "-map", f"0:{stream['index']}",
                    "-af", filters, "-f", "null", "-"], folder=folder, seconds=seconds)

    result = listen(f"{filters},{band_job()}")
    if result.returncode != 0:  # such as a track with an odd number of channels, which can't be mixed into one
        (folder / BANDS_FILE).unlink(missing_ok=True)
        result = listen(filters)
    samples = re.findall(r"n_samples: (\d+)", result.stderr)  # ffmpeg can print an extra 0 while it sets up
    if result.returncode == 0 and samples and not any(map(int, samples)):
        return None  # a track with nothing in it is the same as no track
    mean = re.findall(r"mean_volume: (\S+) dB", result.stderr)
    peak = re.findall(r"max_volume: (\S+) dB", result.stderr)
    loud = re.findall(r"I:\s+(-?[\d.]+) LUFS", result.stderr)
    if result.returncode != 0 or not mean or not peak:
        raise BadFile("ffmpeg could not scan the audio track. The file may be damaged.")
    silent = []
    for kind, value in re.findall(r"silence_(start|end): (\S+)", result.stderr):
        if kind == "start":
            silent.append([float(value), seconds])  # stays open if it lasts to the end
        elif silent:
            silent[-1][1] = float(value)
    lufs = float(loud[-1]) if loud else NO_LUFS
    top = re.findall(r"histogram_0db: (\d+)", result.stderr)
    return float(mean[-1]), float(peak[-1]), lufs if lufs > NO_LUFS else None, gaps(silent, seconds), int(top[-1]) if top else 0


def gaps(pairs, seconds):
    """Tidy [start, end] pairs so they stay inside the video."""
    tidy = [[round(max(0, start), 2), round(min(end, seconds), 2)] for start, end in pairs]
    return [pair for pair in tidy if pair[1] > pair[0]]


def describe(pairs):
    """List the stretches. A long video can have dozens, so the rest are only counted (the JSON has them all)."""
    more = len(pairs) - MAX_LISTED
    return (", ".join(f"{start:.2f}s to {end:.2f}s" for start, end in pairs[:MAX_LISTED])
            + (f" and {more} more" if more > 0 else ""))


def brighter_than(frame, level):
    """Return one byte per pixel: 1 where any colour is brighter than `level`, else 0."""
    table = bytes(int(value > level) for value in range(256))
    mask = 0
    for colour in range(3):
        mask |= int.from_bytes(frame[colour::3].translate(table), "big")
    return mask.to_bytes(len(frame) // 3, "big")


def find_bars(masks, sideways):
    """Look for a dark strip on two opposite sides. Return None, or what was found.

    `masks` has, for each frame, where it is brighter than black and where it is clearly brighter.

    A real bar is flat black, holds still, and ends in a sharp straight edge that runs the
    whole way across. Dark scenes fade out, and text or objects on black don't reach the sides.
    """
    width, height = SAMPLE
    size, length = (width, height) if sideways else (height, width)

    def lines(mask):
        if sideways:
            return [mask[x::width] for x in range(width)]
        return [mask[y * width:(y + 1) * width] for y in range(height)]

    looks = []  # for each frame: thickness of both dark strips, and the bright pixels
    for some, bright in masks:
        lit = [i for i, line in enumerate(lines(some)) if line.count(1) > length * SPECKS]
        if lit:  # a fully black frame says nothing about bars
            looks.append((lit[0], size - 1 - lit[-1], lines(bright)))
    if not looks:
        return None
    thinnest = size * MIN_BAR
    spot = tuple(min(look[side] for look in looks) for side in (0, 1))  # dark in every frame
    if min(spot) < thinnest:  # not there the whole time, so use the most common position
        steady = Counter(look[:2] for look in looks if min(look[:2]) >= thinnest)
        if not steady:
            return None
        spot = steady.most_common(1)[0][0]
    barred = [look for look in looks if look[0] >= spot[0] - 1 and look[1] >= spot[1] - 1]

    def is_real_edge(side):
        held = [look[2] for look in barred if abs(look[side] - spot[side]) <= 1]
        if len(held) < len(barred) * HELD_SHARE:
            return False
        for depth in EDGE_DEPTHS:  # just inside the picture, then a little further in
            row = spot[side] + depth
            row = row if side == 0 else size - 1 - row
            if not 0 <= row < size:
                return False
            # Add up all frames, so dark footage with real bars still shows its full edge.
            seen = bytes(map(max, zip(*(rows[row] for rows in held)))) if len(held) > 1 else held[0][row]
            end = max(1, round(length * MIN_BAR))
            if sum(seen) < length * EDGE_FILL or not any(seen[:end]) or not any(seen[-end:]):
                return False
        return True

    covered = sum(spot) / size
    return {"side": "left and right" if sideways else "top and bottom",
            "share_of_frames": round(len(barred) / len(looks), 2), "covered": round(covered, 2),
            "certain": covered <= MAX_BARS and is_real_edge(0) and is_real_edge(1)}


def bars_result(frames):
    masks = [(brighter_than(frame, BLACK_LEVEL), brighter_than(frame, BRIGHT_LEVEL)) for frame in frames]
    if not any(1 in some for some, _ in masks):
        return "FAIL", "the picture is black all the way through", {"share_of_frames": 1.0, "all_black": True}
    found = [bars for bars in (find_bars(masks, sideways) for sideways in (False, True))
             if bars and bars["share_of_frames"] > BAR_WARN_SHARE]
    if not found:
        return "PASS", "no steady black bars found", {"share_of_frames": 0.0, "covered": 0.0}
    worst = max(found, key=lambda bars: (bars["certain"], bars["share_of_frames"], bars["covered"]))
    detail = (f"{worst['side']}, covering {worst['covered']:.0%} of the picture "
              f"in {worst['share_of_frames']:.0%} of frames")
    if not worst["certain"]:
        detail = f"dark areas {detail}; this looks like a dark scene or black background, not clear bars"
    fails = worst["share_of_frames"] > BAR_FAIL_SHARE and worst["certain"]
    return "FAIL" if fails else "WARN", detail, worst


def sound_results(sound):
    """Judge the audio track. `sound` is None when there is no track."""
    if sound is None:
        return [("audio_track", "Audio track", "FAIL", "no audio track", {"present": False}),
                ("loudness", "Loudness", "SKIP", "no audio to measure", {}),
                ("dead_air", "Dead air", "SKIP", "no audio to measure", {})]
    mean, peak, lufs, silent, top = sound
    levels = {"mean_db": mean, "peak_db": peak, "lufs": lufs, "samples_at_top": top}
    text = f"average {mean:.1f} dB, peak {peak:.1f} dB"
    results = [("audio_track", "Audio track", "PASS", "found", {"present": True})]
    if mean < MUTE_DB:
        return results + [("loudness", "Loudness", "FAIL", f"effectively mute, {text}", levels),
                          ("dead_air", "Dead air", "SKIP", "the whole track is effectively mute", {})]
    if lufs is not None:
        text = f"{lufs:.1f} LUFS, peak {peak:.1f} dB"
    if peak >= CLIP_DB:
        results.append(("loudness", "Loudness", "WARN", f"peaks hit 0 dB and may distort, {text}", levels))
    elif lufs is not None and lufs < QUIET_LUFS:
        results.append(("loudness", "Loudness", "WARN", f"very quiet, {text}", levels))
    else:
        results.append(("loudness", "Loudness", "PASS", text, levels))
    detail = f"silent at {describe(silent)}" if silent else f"no silent gap of {MAX_SILENCE:g}s or more"
    return results + [("dead_air", "Dead air", "WARN" if silent else "PASS", detail, {"gaps": silent})]


def missing_stills(video, stream, seconds, held_from):
    """Name the places where the file has no picture any more, out of five spread over the video.

    `held_from` is when the last picture starts, if the video holds it until the end, or None.
    """
    # The last picture can sit a little before the reported end, so step back if needed.
    places = {"start": [0], "25%": [seconds * 0.25], "50%": [seconds * 0.5], "75%": [seconds * 0.75],
              "end": [max(0, seconds - back) for back in (0.1, 0.5, 1.0)]}

    def has_picture(at):
        # ffmpeg can report success without finding a picture, so look at what comes out.
        return len(run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_ONLY, "-ss", f"{at:.3f}", "-i", str(video),
                        "-map", f"0:{stream['index']}", "-frames:v", "1", "-vf", "scale=16:16,format=gray",
                        "-f", "rawvideo", "-"], text=False).stdout) == 256

    missing = []
    for name, options in places.items():
        if held_from is not None and options[0] >= held_from:
            options = [*options, max(0, held_from - 0.01)]
        if not any(has_picture(at) for at in options):
            missing.append(name)
    return missing


def details(video):
    """Read what the file says about itself. Return (everything, the main video stream, its length, the whole length)."""
    info = probe(video)
    stream = main_video_stream(info)
    displayed_size(stream)  # stops here if there is none
    total = number(info.get("format", {}).get("duration"))
    tag_end = clock(stream.get("tags", {}).get("DURATION"))
    video_seconds = own_stream_seconds(info, stream) or total
    if not video_seconds:
        video_seconds = number(picture_length(video, stream))
    if not video_seconds:
        raise BadFile("the video's duration could not be read.")
    longest = max(video_seconds, total or 0, tag_end or 0)
    if longest > MAX_HOURS * 3600:
        raise BadFile(f"the file says it lasts {longest / 3600:,.0f} hours, and this checks up to {MAX_HOURS}. "
                      "It may be damaged.")
    return info, stream, video_seconds, total or video_seconds


def check(video):
    """Measure one video. `video` is a full path. Return its size, length and a list of checks."""
    info, stream, video_seconds, seconds = details(video)
    own_end = own_stream_seconds(info, stream)
    width, height, ratio = displayed_size(stream)
    if video_seconds > LONG_VIDEO:
        say(f"Checking {video_seconds / 60:.0f} minutes of video. This can take a few minutes.", sys.stderr)

    sounds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    # Players start with the track marked as the default, which is not always the first one.
    audio = next((s for s in sounds if s.get("disposition", {}).get("default")), sounds[0] if sounds else None)
    # How long after the start of the file the first picture comes, such as when the sound starts a little earlier.
    late = max(0.0, (number(stream.get("start_time")) or 0) - (number(info.get("format", {}).get("start_time")) or 0))
    with temporary_folder() as folder:
        with ThreadPoolExecutor(1) as pool:  # listen while the picture is being watched
            listening = pool.submit(scan_sound, video, audio, video_seconds, folder) if audio else None
            frozen, last, stops, dark, (copies, times), samples, rest = scan_picture(
                video, stream, video_seconds, folder, own_end=own_end)
            sound = listening.result() if listening else None
        bars = bars_result(samples)
        glitches = glitch_result(copies, times, video_seconds, bars[2].get("side", ""))  # reads from the folder
        heard = read_bands(folder)
    if stops is None and is_cut_short(video):
        stops = round(last, 2)
    frozen = outside(frozen, dark)
    still = outside(rest["still"], dark)

    fps, step = frame_rate(stream), rest["step"]
    decoded_end = last + step
    shortfall = video_seconds - decoded_end
    short_tol = max(0.005, step * 0.65) if video_seconds < 1.0 else max(0.1, step * 0.65)
    short_end = shortfall >= short_tol

    errors = rest["errors"]
    if errors == 0 and stops is None and stream.get("codec_name") == "vp9" and len(times) <= 10:
        errors = vp9_decode_errors(video, stream)
    # A short clip has very few frames, so even a couple of concealed decode errors corrupt a big share of it.
    error_limit = min(MAX_ERRORS, max(1, len(times) // 2))

    whole = "PASS", "pictures from start to end"
    if errors >= error_limit:
        whole = "FAIL", f"damaged: ffmpeg reported {errors} errors while it played the picture"
    elif stops is None and (errors > 0 or short_end):
        pkt_count, pkt_span, last_pkt_pts = packet_span(video, stream)
        if errors > 0:
            dropped = pkt_count - len(times)
            has_gap = bool(fps and any(b - a > 1.5 / fps for a, b in zip(times, times[1:])))
            if dropped > 0 or has_gap or shortfall >= max(0.005, step * 0.65):
                whole = "FAIL", f"damaged: ffmpeg reported {errors} errors while it played the picture"
        if whole[0] == "PASS" and short_end:
            held_tol = min(HELD_END, max(0.005, step * 0.5))
            # A held last picture is fine only when ffmpeg read cleanly, the last packet actually decoded,
            # and packet durations cover the video's length.
            held = (errors == 0 and last >= last_pkt_pts - 0.01
                    and pkt_span >= video_seconds - held_tol)
            # A file that doesn't say how long its picture is (such as FLV) only gives the length of the sound, which can be longer.
            longer_sound = (not own_end and audio is not None and errors == 0 and last >= last_pkt_pts - 0.01
                            and last >= max(video_seconds * 0.75, video_seconds - 1)
                            and packet_span(video, audio)[1] >= video_seconds - 0.1)
            if not held and not longer_sound:
                missing = missing_stills(video, stream, video_seconds, None) or ["end"]
                whole = "FAIL", f"no picture at: {', '.join(missing)}"
    alone = round(seconds - late - video_seconds, 2) if audio and stops is None else 0  # sound with no picture

    results = [
        ("size", "Size", "INFO", f"{width}x{height}", {}),
        ("duration", "Duration", "FAIL" if stops is not None else "WARN" if alone > SOUND_TAIL else "PASS",
         f"{seconds:.2f}s"
         + (f", but the file is damaged and its picture stops at {stops:.2f}s" if stops is not None else "")
         + (f", but the picture stops at {video_seconds:.2f}s and the sound goes on" if alone > SOUND_TAIL else ""),
         {"picture_stops": stops}),
        ("black_bars", "Black bars", *bars),
        *sound_results(sound),
        ("frozen_picture", "Frozen picture", "WARN" if frozen else "PASS",
         f"nothing moves at {describe(frozen)}" if frozen
         else f"no still stretch of {MAX_STATIC:g}s or more", {"stretches": frozen}),
        ("glitches", "Glitches", *glitches),
        ("whole_file", "Whole file", *whole, {}),
    ]
    # picture_seconds is not rounded: flash.py needs the exact end of the last picture.
    return {"seconds": round(seconds, 2), "video_seconds": round(video_seconds, 2),
            "picture_seconds": rest["picture_seconds"], "width": width, "height": height,
            "ratio": round(ratio, 4), "fps": fps, "black_parts": rest["black"], "black_tail_flat": rest["tail_flat"],
            "still": still, "starts": times, "late": late, "copies": rest["copies"], "sound": heard, "flash": rest["flash"],
            "colours": [stream.get(name) for name in ("pix_fmt", "color_range", "color_space")],
            "checks": [dict(zip(("id", "name", "status", "detail", "data"), result)) for result in results]}
