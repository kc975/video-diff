"""Pick the moments worth looking at, and draw before/after pictures of them with nothing but ffmpeg."""
from bisect import bisect_right
import math
import re
import tempfile
from pathlib import Path
from typing import NamedTuple, Optional

from .compare import other_picture_length, size_of
from .decode import BLOCKS, COLOUR, GRAY, THUMB_SIZE, THUMBS, play, temporary_folder
from .measure import from_file
from .scene_align import Moment as SceneMoment
from .tools import LOCAL_AND_PIPE, LOCAL_ONLY, NUMBER, helpers, results, run
from .words import clock, span

MAX_PICTURES = 5
CHANGED_PIXEL = 40    # out of 255: re-encoding the same picture stays well under this
CHANGED_SHARE = 0.002  # this much of the picture has to change before it is worth showing
CHANGED_COLOUR = 30    # the same two for a change of colour alone, such as cyan text turning pink. As in scene_align.py
COLOUR_SHARE = 0.004
SOFT_PIXEL = 8         # a softer change, such as a warmer colour: averaged over big blocks, re-encoding stays under this
SOFT_SHARE = 0.05      # and it has to cover this much of the picture
SMALL_SHARE = 0.0004   # a small change, such as one word: much less, if it is close together and stays for half a second
CLOSE_TOGETHER = 0.05  # only outline a small change if at least this share of the outline did change
NEAR = range(-2, 3)    # "close together": no more than this many pixels apart, on the 320 wide pictures that are compared
MAX_CHANGES = 3        # scenes to show when nothing got worse but the picture changed
MARK_UP_TO = 0.4       # only outline a change that covers less of the picture than this, or the outline says nothing
SETTLE = 2.0           # look this many seconds either side for a moment when nothing is sliding or fading in
READ_AT_ONCE = 4     # single pictures to look up at the same time
PANEL = 640          # the longer side of each picture, in pixels
TITLES = {  # problems you can see, so they are worth a picture
    "black": "BLACK", "almost_black": "ALMOST BLACK", "frozen": "FROZEN", "bars": "BLACK BARS", "shape": "NEW SIZE",
    "too_short": "TOO SHORT", "cutoff": "FILE CUT OFF", "flicker": "FLICKER", "short_flash": "FLASH",
    **{f"strip_{side}": "EMPTY STRIP" for side in ("top", "bottom", "left", "right")},
}
# Problems that only explain the part of the video they are in, and how many seconds around it still belong to them.
# A frozen part is only noticed once the last movement is over, so the scene around it can start a little earlier.
ONLY_THERE = {"short_flash": 0.01, "frozen": 0.5}
FONT = {  # 5x7 letters, so labels work even when ffmpeg was built without text support
    "A": "0E11111F111111", "B": "1E11111E11111E", "C": "0E11101010110E", "D": "1E11111111111E",
    "E": "1F10101E10101F", "F": "1F10101E101010", "G": "0E11101713110F", "H": "1111111F111111",
    "I": "0E04040404040E", "J": "0702020202120C", "K": "11121418141211", "L": "1010101010101F",
    "M": "111B1515111111", "N": "11111915131111", "O": "0E11111111110E", "P": "1E11111E101010",
    "Q": "0E11111115120D", "R": "1E11111E141211", "S": "0F10100E01011E", "T": "1F040404040404",
    "U": "1111111111110E", "V": "11111111110A04", "W": "1111111515150A", "X": "11110A040A1111",
    "Y": "11110A04040404", "Z": "1F01020408101F", "0": "0E11131519110E", "1": "040C040404040E",
    "2": "0E11010204081F", "3": "1F02040201110E", "4": "02060A121F0202", "5": "1F101E0101110E",
    "6": "0608101E11110E", "7": "1F010204080808", "8": "0E11110E11110E", "9": "0E11110F01020C",
    ":": "000C0C000C0C00", ".": "00000000000C0C", "-": "0000001F000000", " ": "00000000000000",
}


UNSURE = "MAY BE ANOTHER SCENE"
SCENE_TITLES = {"changed": "CHANGED SCENE", "added": "ADDED SCENE", "removed": "REMOVED SCENE"}


class Moment(NamedTuple):
    """One moment to look at.

    at (float): seconds into the new video. For a removed scene, that is where it is missing.
    title, level (str): what to call it, and "FAIL", "WARN" or "INFO".
    scene (scene_align.Moment | None): what changed there and where to look in each video, if the scenes were compared.
    ahead (float | None): for a moment without a scene: how many seconds later the same scene is in the old video.
        None if the old video does not have it.
    sure (bool): False if nobody knows for sure where that is in the old video, so the best guess or the same time is shown.
    """
    at: float
    title: str
    level: str = "INFO"
    scene: Optional[SceneMoment] = None
    ahead: Optional[float] = 0.0
    sure: bool = True

    @property
    def places(self):
        """Seconds into the old and the new video. None for a video that does not have this scene."""
        if self.scene:
            return self.scene.old_at, self.scene.new_at
        return None if self.ahead is None else max(self.at + self.ahead, 0), self.at

    @property
    def kind(self):
        return self.scene.kind if self.scene else "changed" if self.level == "INFO" else "problem"

    @property
    def ending(self):
        """How the caption of its picture ends."""
        old_at, new_at = self.places
        return f"at {clock(old_at if new_at is None else new_at, True)}: {self.title.lower()}"

    def caption(self, has_old):
        old_at, new_at = self.places
        if not has_old:
            return f"New video {self.ending}"
        if not self.sure:
            return f"Before may be another scene, after {self.ending}"
        if old_at == new_at:
            return f"Before and after {self.ending}"
        return f"Before at {clock(old_at, True)}, after {self.ending}" if None not in self.places else (
            f"{'Before' if new_at is None else 'After'} {self.ending}")


def scene_moments(found):
    """Turn what align_videos() picked into moments."""
    count = len(found.moments)
    return [Moment(scene.place if scene.new_at is None else scene.new_at,
                   SCENE_TITLES[scene.kind] + (f" - {number} OF {count}" if count > 1 else ""), scene=scene)
            for number, scene in enumerate(found.moments, 1)]


def placed(moments, found, old, new):
    """Work out where the moments are in the old video, whose scenes are at other times.

    `found` is an Alignment, or None if the scenes could not be lined up. It counts from the start of the file.
    """
    def place(moment):
        at = from_file(new, moment.at)
        if not found or not found.covers(at):
            return moment._replace(sure=False)
        was = found.old_time(at)
        guess = found.guess(at) if was is None else None
        if guess is not None:
            return moment._replace(ahead=guess - from_file(old, moment.at), sure=False)
        return moment._replace(ahead=None if was is None else was - from_file(old, moment.at))
    return [place(moment) for moment in moments]


class Canvas:
    def __init__(self, width, height, color):
        self.width, self.height = width, height
        self.pixels = bytearray(bytes(color) * (width * height))

    def paste(self, x, y, width, height, data):
        for row in range(height):
            start = ((y + row) * self.width + x) * 3
            self.pixels[start:start + width * 3] = data[row * width * 3:(row + 1) * width * 3]

    def fill(self, x, y, width, height, color):
        self.paste(x, y, width, height, bytes(color) * (width * height))

    def text(self, middle, y, words, scale, color=(255, 255, 255)):
        words = words.upper()
        x = middle - (len(words) * 6 - 1) * scale // 2
        for letter in words:
            glyph = bytes.fromhex(FONT.get(letter, FONT[" "]))
            for row, bits in enumerate(glyph):
                for column in range(5):
                    if bits & (16 >> column):
                        self.fill(x + column * scale, y + row * scale, scale, scale, color)
            x += 6 * scale


def panel_size(video):
    """The size to show this video at, keeping its shape."""
    ratio = min(max(video["ratio"], 0.4), 2.5)
    width, height = (PANEL, PANEL / ratio) if ratio > 1 else (PANEL * ratio, PANEL)
    return int(width) // 2 * 2, int(height) // 2 * 2


def grab(video, at, *sizes):
    """Return one frame as RGB bytes in each of these sizes. Each is None if the video has no frame there."""
    if video is None or at is None or at > video["seconds"]:
        return [None] * len(sizes)
    jobs = [("0:V:0", f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                      f"pad={width}:{height}:-1:-1:color=0x808080,format=rgb24",
             ("-frames:v", "1", "-f", "rawvideo", str(number))) for number, (width, height) in enumerate(sizes)]
    # ffmpeg starts with the first picture after this time, but a viewer still sees the one before it. That matters for a flash
    # of one picture, and for a screen recording that holds one picture for a long time. So start just before that one.
    starts = video.get("starts") or []
    number = bisect_right(starts, at + 0.001) - 1  # both count from the first picture
    early = 0.002 if at < 1000 else 0.007  # older ffmpegs write times over 1000 seconds with only 2 decimals
    shown = max(0.0, (starts[number] if number >= 0 else at) + video.get("late", 0.0) - early)
    with temporary_folder() as folder:
        play(video["path"], jobs, folder, at=shown)
        files = [folder / str(number) for number in range(len(sizes))]
        frames = [file.read_bytes() if file.exists() else b"" for file in files]
    return [frame if len(frame) == width * height * 3 else None for frame, (width, height) in zip(frames, sizes)]


def shown_at(moment, old, new):
    """Like moment.places, but always counted from the first picture, as grab() wants it. Scenes count from the start of the file."""
    if not moment.scene:
        return moment.places
    return tuple(None if at is None else max(0.0, at - from_file(video or {}, 0)) for video, at in zip((old, new), moment.places))


def grab_both(old, new, places, *sizes):
    """Return {(old time, new time): [old pictures, new pictures]}, with a picture for each size.

    `places` are those pairs of times. All pictures are read at the same time.
    """
    with helpers(READ_AT_ONCE) as pool:
        waiting = {place: [pool.submit(grab, video, at, *sizes) for video, at in zip((old, new), place)] for place in places}
        return {place: results(jobs) for place, jobs in waiting.items()}


def soft_share(before, after, width, height, block=16):
    """The share of blocks whose average colour changed a little or more. Averaging hides what saving again does to single pixels."""
    changed = total = 0
    for top in range(0, height - block + 1, block):
        for left in range(0, width - block + 1, block):
            places = [(y * width + x) * 3 for y in range(top, top + block, 4) for x in range(left, left + block, 4)]
            total += 1
            changed += any(abs(sum(before[i + c] - after[i + c] for i in places)) > SOFT_PIXEL * len(places) for c in range(3))
    return changed / total if total else 0.0


def changed_box(before, after, width, height):
    """Return (left, top, right, bottom) around what changed, or None if that is nothing or a big part of the picture."""
    spots = [(x, y) for y in range(0, height, 2) for x in range(0, width, 2)
             if any(abs(before[i] - after[i]) > CHANGED_PIXEL for i in range((y * width + x) * 3, (y * width + x) * 3 + 3))]
    marked = set(spots)  # a lone pixel far away must not stretch the box
    spots = [(x, y) for x, y in spots
             if any((x + right, y + down) in marked for right in (-2, 0, 2) for down in (-2, 0, 2) if right or down)]
    few = len(spots) < CHANGED_SHARE / 2 * width * height / 4  # such as one other number
    if few and soft_share(before, after, width, height) >= SOFT_SHARE:
        return None  # a big part changed a little too, so an outline around one detail would mislead
    if len(spots) < SMALL_SHARE / 2 * width * height / 4:
        return None
    stray = len(spots) // 200  # a few lone pixels must not stretch the box
    across, down = (sorted(values)[stray:len(spots) - stray] for values in zip(*spots))
    left, top, right, bottom = across[0], down[0], across[-1] + 2, down[-1] + 2
    if few and len(spots) < CLOSE_TOGETHER * (right - left) * (bottom - top) / 4:
        return None  # only loose pixels here and there
    return (left, top, right, bottom) if (right - left) * (bottom - top) < MARK_UP_TO * width * height else None


def scaled_box(box, ratio, width, height):
    """Turn a box in shares of the picture into (left, top, right, bottom) on a panel, where grab() centres the picture."""
    wide, high = min(width, height * ratio), min(height, width / ratio)
    left, top = (width - wide) / 2, (height - high) / 2
    return (math.floor(left + box[0] * wide), math.floor(top + box[1] * high),
            math.ceil(left + box[2] * wide), math.ceil(top + box[3] * high))


def outline(canvas, x, y, size, box):
    """Draw a yellow line with a dark edge just outside the box, so it does not hide what is inside."""
    left, top, right, bottom = box
    for space, thick, color in ((18, 6, (0, 0, 0)), (17, 4, (255, 214, 10))):
        a, b = max(left - space, 0), max(top - space, 0)
        c, d = min(right + space, size[0]), min(bottom + space, size[1])
        for part in ((a, b, c - a, thick), (a, d - thick, c - a, thick), (a, b, thick, d - b), (c - thick, b, thick, d - b)):
            canvas.fill(x + part[0], y + part[1], part[2], part[3], color)


def picture(target, old, new, moment, frames, work):
    """Save one labelled before/after JPEG (only the new side when there is nothing to compare with).

    `frames` is what grab_both() found at this moment's places.
    Returns None if that did not work, else whether the changed part is outlined.
    """
    title, scene = moment.title, moment.scene
    sides = [("AFTER" if old else "NEW", new, moment.places[1])]
    if old:
        sides.insert(0, ("BEFORE", old, moment.places[0]))
    width, height = panel_size(new)
    stacked = width > height  # wide videos go one above the other, so they stay big enough to see
    gap, top, label_height = 16, 52, 60
    across, down = (1, len(sides)) if stacked else (len(sides), 1)
    canvas = Canvas(max(across * (width + gap) + gap, 380), top + down * (label_height + height) + gap, (32, 34, 38))
    canvas.fill(0, 0, canvas.width, 52, {"FAIL": (176, 32, 32), "WARN": (150, 96, 0)}.get(moment.level, (60, 84, 120)))
    scale = max(1, min(3, (canvas.width - 16) // (len(title) * 6)))
    canvas.text(canvas.width // 2, 26 - 7 * scale // 2, title, scale)
    letters = min(4, (width - 8) // (13 * 6)) or 1
    frames = [frame for frame, in frames[-len(sides):]]
    box = None
    if scene:
        box = scaled_box(scene.box, new["ratio"], width, height) if scene.outline and scene.box else None
    elif moment.level == "INFO" and None not in frames:
        box = changed_box(*frames, width, height)
    for number, (label, video, at) in enumerate(sides):
        x = gap if stacked else (canvas.width - across * (width + gap) + gap) // 2 + number * (width + gap)
        y = top + label_height + (number * (label_height + height) if stacked else 0)
        canvas.text(x + width // 2, y - 40, label if at is None else f"{label}  {clock(at, tenths=True)}", letters)
        canvas.fill(x - 2, y - 2, width + 4, height + 4, (120, 124, 132))
        if frames[number]:
            canvas.paste(x, y, width, height, frames[number])
            if label == "BEFORE" and not moment.sure:
                size = max(1, min(2, (width - 8) // (len(UNSURE) * 6)))
                canvas.fill(x, y, width, 7 * size + 12, (32, 34, 38))
                canvas.text(x + width // 2, y + 6, UNSURE, size)
            if box:
                outline(canvas, x, y, (width, height), box)
        else:
            canvas.fill(x, y, width, height, (58, 60, 66))
            why = "NOT IN THIS VERSION" if at is None else "VIDEO HAS ENDED" if at > video["seconds"] else "NO PICTURE"
            canvas.text(x + width // 2, y + height // 2 - 10, why, max(1, min(3, letters, (width - 8) // (len(why) * 6))))
    source = work / "picture.ppm"
    source.write_bytes(f"P6\n{canvas.width} {canvas.height}\n255\n".encode() + bytes(canvas.pixels))
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), "-frames:v", "1", "-q:v", "5",
         "-update", "1", target.name], folder=target.parent)  # ffmpeg can misread a folder name such as "100%d"
    return bool(box) if target.is_file() and target.stat().st_size else None


def most_different(old, new, count):
    """Times where the two videos look least alike (spread out), or evenly spaced without an old video."""
    def samples(video):
        data = video.get("copies", {}).get("thumbs") or run(
            ["ffmpeg", "-v", "error", "-nostdin", *LOCAL_ONLY, "-i", str(video["path"]), "-map", "0:V:0", "-vf", THUMBS,
             "-f", "rawvideo", "-"], text=False).stdout
        return [data[i:i + THUMB_SIZE] for i in range(0, len(data) - THUMB_SIZE + 1, THUMB_SIZE)]

    seconds = new["seconds"]
    spread = [seconds * (i + 1) / (count + 1) for i in range(count)]
    if not old:
        return spread
    first, second = samples(old), samples(new)
    scored = sorted(((sum(abs(a - b) for a, b in zip(x, y)) / THUMB_SIZE, i / 2)
                     for i, (x, y) in enumerate(zip(first, second))), key=lambda s: (-s[0], s[1]))
    picked = []
    for score, at in scored:
        if len(picked) < count and score > 4 and all(abs(at - other) >= seconds / (count + 2) for other in picked):
            picked.append(at)
    return sorted(picked) or spread[:1]


def biggest_changes(old, new, frames=None, known=()):
    """Return up to MAX_CHANGES times, in different scenes, where the pictures differ most. Same length only.

    These are not problems. They only give a person something to look at when no check can explain the change.
    `frames` is a dictionary to keep the frames of those moments in, so they don't have to be read again. See grab_both().
    `known` are the (start, end) of parts that a problem already explains, so they are not counted again.
    """
    def explained(at):  # "fps=2" takes the last picture before a quarter of a second later
        return any(start < at + 0.25 < end for start, end in known)

    if other_picture_length(old, new) or size_of(old) != size_of(new):
        return []
    with tempfile.TemporaryDirectory() as folder, helpers(READ_AT_ONCE) as pool:
        def small(name, graph):
            """For both videos: a file, the filters it still needs, and how much there is to play. A copy is ready to use."""
            # If they store colours differently, ffmpeg has to see both videos to make them match before comparing.
            alike_stored = old.get("colours") == new.get("colours")
            for number, video in enumerate((old, new)):
                copy = alike_stored and video.get("copies", {}).get(name)
                if copy:
                    path = Path(folder, f"{name}-{number}")
                    path.write_bytes(copy)
                yield (path, "null", 0) if copy else (video["path"], graph, video["seconds"])

        gray, colour = list(small("gray", GRAY)), list(small("colour", COLOUR))
        changed, colours = results([pool.submit(clear_changes, *gray), pool.submit(colour_changes, *colour)])
        for at, share in colours.items():  # a colour counts for less, because saving a video again blurs it more
            changed[at] = max(changed.get(at, 0), share * CHANGED_SHARE / COLOUR_SHARE)
        ranking = sorted((at for at in changed if changed[at] >= CHANGED_SHARE and not explained(at)), key=lambda at: (-changed[at], at))
        if not ranking:  # nothing stands out, so look for a soft change over a large area
            changed = soft_changes(*small("blocks", BLOCKS))
            ranking = sorted((at for at in changed if changed[at] >= SOFT_SHARE and not explained(at)), key=lambda at: (-changed[at], at))
        if not ranking:  # still nothing, so look for a small change that stays put
            changed = small_changes(*gray, Path(folder, "small.y4m"), explained)
            ranking = sorted((at for at in changed if changed[at] >= SMALL_SHARE), key=lambda at: (-changed[at], at))
        if not ranking:
            return []
        moving = results([pool.submit(movement, video) for video in gray])

        def moves(at):
            return max(video.get(t, 0) for video in moving for t in (at, at + 0.5)) >= CHANGED_SHARE

        peaks, places = [], []
        for peak in ranking:
            if len(peaks) < 4 * MAX_CHANGES and all(abs(peak - other) > SETTLE for other in peaks):
                peaks.append(peak)
                near = [at for at in ranking if abs(at - peak) <= SETTLE and changed[at] >= 0.5 * changed[peak]]
                places.append(min(near, key=lambda t: (moves(t), abs(t - peak), t)))

    picked, frames = {}, {} if frames is None else frames
    while places and len(picked) < MAX_CHANGES:
        count = MAX_CHANGES - len(picked)  # at least this many are needed, so read them at the same time
        batch, places = places[:count], places[count:]
        for (at, _), (before, after) in grab_both(old, new, [(at, at) for at in batch], (64, 64), panel_size(new)).items():
            tiny = before[0], after[0]
            if None not in tiny and not any(alike(tiny, other) for other in picked.values()):
                picked[at] = tiny
                frames[at, at] = [before[1:], after[1:]]
    return sorted(picked)


def blend(graph, sources, *output):
    """Run this comparison on one or two videos, see small() above, and return what it printed. They are [a] and [b].

    `output` is where else to send the pictures, if they are wanted.
    """
    inputs = [word for path, _, _ in sources for word in (*LOCAL_AND_PIPE, "-i", str(path))]
    ready = "".join(f"[{number}:V:0]{filters}[{name}];" for number, ((_, filters, _), name) in enumerate(zip(sources, "ab")))
    return run(["ffmpeg", "-v", "error", "-nostdin", *inputs, "-filter_complex", ready + graph, *(output or ("-f", "null", "-"))],
               seconds=max(seconds for _, _, seconds in sources)).stdout


def shares(text):
    """{time: share of the picture that differs}, twice a second."""
    found = re.findall(r"pts_time:" + NUMBER + r"\s+lavfi\.signalstats\.YAVG=" + NUMBER, text)
    return {round(float(at) * 2) / 2: float(value) / 255 for at, value in found}


DIFFERENCE = "blend=all_mode=difference:shortest=1"
COUNT = f"lut=y='255*gt(val,{CHANGED_PIXEL})',signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-"


def clear_changes(old, new):
    """How much of the picture is clearly different in the other video."""
    return shares(blend(f"[a][b]{DIFFERENCE},{COUNT}", (old, new)))


def small_changes(old, new, masks, skip=lambda at: False):
    """{time: share of the picture in the biggest close group of pixels that differ then and half a second before}.

    Saving a video again can leave single pixels like that along sharp edges, but not a group of them. `masks` is a file to use.
    `skip` says which times to leave out. In a frozen part nearly every pixel can differ, and looking for groups there takes minutes.
    """
    # Renumber the pictures, so ffmpeg writes each one exactly once. The option for that has another name in older versions.
    clear = f"lut=y='255*gt(val,{CHANGED_PIXEL})',tblend=all_mode=darken,settb=1/25,setpts=N,fps=25"
    blend(f"[a][b]{DIFFERENCE},{clear}", (old, new), "-y", "-r", "25", "-f", "yuv4mpegpipe", "-pix_fmt", "gray", str(masks))
    found, at = {}, 0
    if not masks.exists():
        return found
    with masks.open("rb") as file:
        size = re.match(rb"YUV4MPEG2 W(\d+) H(\d+)", file.readline())  # nothing at all for a video under a second
        while size and file.readline():  # "FRAME", then the picture. The first one is half a second in
            width, height = map(int, size.groups())
            at, mask = at + 0.5, file.read(width * height)
            if not skip(at):
                found[at] = biggest_group(mask, width) / (width * height)
    return found


def biggest_group(mask, width):
    """The number of pixels in the largest group of marked ones that are close together."""
    left = {divmod(spot.start(), width) for spot in re.finditer(b"\xff", mask)}
    biggest = 0
    while left:
        group = [left.pop()]
        for row, column in group:  # the group grows while this walks through it
            near = left.intersection((row + down, column + across) for down in NEAR for across in NEAR)
            left -= near
            group += near
        biggest = max(biggest, len(group))
    return biggest


def movement(source):
    """How much of the picture is different from half a second before, in the same video."""
    return shares(blend(f"[a]split[now][b];[b]setpts=PTS+0.5/TB[before];[now][before]{DIFFERENCE},{COUNT}", (source,)))


def soft_changes(old, new):
    """{time: share of the picture with a slightly different colour or brightness}, twice a second."""
    return most_changed("YUV", SOFT_PIXEL, old, new)


def colour_changes(old, new):
    """{time: share of the picture with a clearly different colour, however bright it is}, twice a second."""
    return most_changed("UV", CHANGED_COLOUR, old, new)


def most_changed(planes, limit, old, new):
    """How much of the picture differs by more than the limit in the brightness (Y) or the colours (U, V), whichever is most."""
    over = f"'255*gt(val,{limit})'"
    text = blend(f"[a][b]{DIFFERENCE},lut=y={over}:u={over}:v={over},signalstats,metadata=print:file=-", (old, new))
    found = {}
    for frame in text.split("frame:")[1:]:
        at = re.search(r"pts_time:" + NUMBER, frame)
        levels = re.findall(rf"signalstats\.[{planes}]AVG=" + NUMBER, frame)
        if at and levels:
            found[round(float(at[1]) * 2) / 2] = max(map(float, levels)) / 255
    return found


def alike(some, others):
    """True if both the old and the new picture look like ones already picked."""
    return all(sum(abs(a - b) > CHANGED_PIXEL for a, b in zip(x, y)) < 0.02 * len(x) for x, y in zip(some, others))


def choose_moments(problems, old, new):
    """Pick the moments that show the problems: the middle of each bad stretch first."""
    moments = []
    visual = [p for p in problems if p["id"] in TITLES]
    for problem in visual:
        for start, end in (problem["stretches"] or [])[:3]:
            moments.append(Moment((start + end) / 2, f"{TITLES[problem['id']]} {span(start, end, ' - ')}", problem["level"]))
    whole = [p for p in visual if not p["stretches"]]
    if whole and len(moments) < MAX_PICTURES:
        for at in most_different(old, new, 2):
            moments.append(Moment(at, TITLES[whole[0]["id"]], whole[0]["level"]))
    return moments[:MAX_PICTURES]
