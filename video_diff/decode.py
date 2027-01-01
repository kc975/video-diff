"""Play a video through once, and keep everything the checks and the pictures need from it.

Playing a video from start to end is by far the slowest part, so do it here and nowhere else if you can.
"""
import contextlib
import tempfile
from pathlib import Path

from .flash import FRAME_SIZE, SIDE
from .tools import LOCAL_ONLY, CannotCheck, run

COPY_UP_TO = 600  # seconds: small copies of longer videos would take a lot of memory, so those are read again instead

# Small copies, two pictures a second, for comparing two videos.
FROM_ZERO = "setpts=PTS-STARTPTS"
GRAY = f"{FROM_ZERO},fps=2,scale=320:-2,format=gray"                       # clear changes
# Only the colours, all equally bright. In grey, a title that goes from cyan to pink can stay exactly the same.
COLOUR = f"{FROM_ZERO},fps=2,scale=320:-2:out_range=tv,format=yuv420p,lut=y=128"
BLOCKS = f"{FROM_ZERO},fps=2,scale=32:32:flags=area,format=yuv444p"        # soft changes over a large area
THUMBS = f"{FROM_ZERO},fps=2,scale=18:32,format=gray,trim=duration={COPY_UP_TO}"  # which moments look least alike
THUMB_SIZE = 18 * 32


@contextlib.contextmanager
def temporary_folder():
    """A folder for play() that is gone afterwards."""
    try:
        folder = tempfile.TemporaryDirectory()
    except OSError as error:
        raise CannotCheck(f"temporary files cannot be saved ({error.strerror}).")
    with folder as name:
        yield Path(name)


def play(video, jobs, folder, seconds=0, at=None):
    """Play `video` once and do every job at the same time. The files end up in `folder`. Return ffmpeg's result.

    A job is (stream, filters, where the pictures go). Each one gets its own copy of every picture, so they can't
    disturb each other, and each gives exactly what it would give on its own. `at` is where to start, in seconds.
    What is written for every single picture is too much to keep in memory if the video is long, so leave it on disk.
    """
    def start(words):
        # Two videos often play at once and share the computer, so allow twice the usual time.
        # The jobs already run next to each other, so more than 2 threads for each only gets in the way.
        return run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_threads", "2", "-filter_complex_threads", "2", *LOCAL_ONLY,
                    *(["-ss", f"{at:.3f}"] if at is not None else []), "-i", str(video), *words], folder=folder, seconds=2 * seconds)

    # All jobs share one filter graph. With a graph each, ffmpeg 9 waits forever if the picture holds still for some seconds
    # in the file itself: a job that fills the hold with copies ("fps=2") and one that doesn't end up waiting for each other.
    streams = {}
    for number, (stream, _, _) in enumerate(jobs):
        streams.setdefault(stream, []).append(f"[in{number}]")
    graph = ";".join(["sws_flags=bicubic",  # what -vf uses too, but ffmpeg 4 shrinks pictures in another way here if not told
                      *(f"[{stream}]split={len(names)}{''.join(names)}" for stream, names in streams.items()),
                      *(f"[in{number}]{filters}[out{number}]" for number, (_, filters, _) in enumerate(jobs))])
    shared = ["-filter_complex", graph, *(word for number, (_, _, to) in enumerate(jobs) for word in ("-map", f"[out{number}]", *to))]
    try:
        result = start(shared)
        if result.returncode > 0 and len(jobs) > 1 and "No space left on device" not in result.stderr:
            # A shared graph fails as a whole if one job gets no picture at all, as in a clip under a quarter of a second.
            # So do each job by itself. That is slower, but one job alone can't wait for another.
            alone = [start(["-map", stream, "-vf", filters, *to]) for stream, filters, to in jobs]
            result = next((one for one in alone if one.returncode), alone[0])
    except OSError as error:
        raise CannotCheck(f"temporary files cannot be saved ({error.strerror}).")
    if result.returncode in (-9, -15):  # someone stopped ffmpeg, such as a computer without enough memory. Nor is that
        raise CannotCheck("ffmpeg was stopped before it was finished. Is there enough free memory?")
    if result.returncode and "No space left on device" in result.stderr:  # that is not the video's fault
        raise CannotCheck("temporary files cannot be saved (No space left on device).")
    return result


class Frames:
    """Raw pictures that were saved one after the other in a file. They are read when they are needed, one at a time.

    path (Path): the file. size (int): how many bytes one picture is. most (int | None): ignore any pictures after this many.
    """

    def __init__(self, path, size, most=None):
        count = path.stat().st_size // size if path.exists() else 0
        self.path, self.size, self.count = path, size, count if most is None else min(count, most)

    def __len__(self):
        return self.count

    def __iter__(self):
        if not len(self):  # there may be no file at all, if ffmpeg crashed right away
            return
        with self.path.open("rb") as file:
            for _ in range(len(self)):
                yield file.read(self.size)

    def __getitem__(self, number):
        with self.path.open("rb") as file:
            file.seek(number * self.size)
            return file.read(self.size)


def notes(path):
    """Read a file that ffmpeg's metadata filter made, line by line: (seconds into the video, name, value) for each note."""
    at = 0.0
    if path.exists():
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if line.startswith("frame:"):
                    at = float(line.rsplit("pts_time:", 1)[1])
                else:
                    name, _, value = line.rstrip("\n").partition("=")
                    yield at, name, value


def black_job(shortest):
    """Note where the picture is black (black.txt), and where it is almost black (almost.txt)."""
    def detect(share, name):
        # Mark every picture, so the last one is in the file too. That is where a black ending stops.
        return (f"blackdetect=d={shortest}:pic_th={share}:pix_th=0.10,"
                f"metadata=add:key=seen:value=1,metadata=print:file={name}")
    # Clear the notes in between, or the second detector's file would hold those of the first one too.
    return "0:V:0", (f"{FROM_ZERO},scale=270:-2,{detect(0.998, 'black.txt')},metadata=delete,"
                     f"{detect(0.98, 'almost.txt')}"), ("-f", "null", "-")


def black_parts(path, shortest, end=None):
    """Read [start, end] for every black part of at least `shortest` seconds from the file black_job() made."""
    found, start, at = [], None, 0.0
    for at, name, value in notes(path):
        if name == "lavfi.black_start":
            start = float(value)
        elif name == "lavfi.black_end" and start is not None:
            found.append([start, float(value)])
            start = None
    if start is not None:  # black until the last picture
        found.append([start, at if end is None else max(at, end)])
    return [pair for pair in found if round(pair[1] - pair[0], 2) >= shortest]


def flash_job(index, start):
    """Save one small colour thumbnail per frame for detecting brief flashes and localized dropouts."""
    return [(index, f"{start},scale={SIDE}:{SIDE}:flags=area:out_range=tv,format=yuv444p,"
                    "settb=1/25,setpts=N,fps=25", ("-r", "25", "-f", "rawvideo", "flash"))]


def flash_frames(path, times):
    frames = tuple(Frames(path, FRAME_SIZE, len(times)))
    return (tuple(times), frames) if frames and len(times) == len(frames) else None


def copy_jobs(seconds):
    """Save the small copies, so comparing two videos does not have to play them again."""
    jobs = [("0:V:0", THUMBS, ("-f", "rawvideo", "thumbs"))]
    if seconds <= COPY_UP_TO:
        jobs += [("0:V:0", GRAY, ("-c:v", "ffv1", "-f", "nut", "gray")),
                 ("0:V:0", COLOUR, ("-c:v", "ffv1", "-f", "nut", "colour")),
                 # Not ffv1 for these: it changes the colours of a video with full range colours a little.
                 ("0:V:0", BLOCKS, ("-c:v", "rawvideo", "-f", "nut", "blocks"))]
    return jobs
