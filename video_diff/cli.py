"""The video-diff command."""
import argparse
import contextlib
import errno
import filecmp
import json
import os
import sys
import tempfile
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from . import __version__, pictures, report
from .compare import (before_is_a_guess, compare_aligned_sound, could_be_another_scene, could_not_check, could_not_line_up,
                      judge, looks_different, other_picture_length, scenes_compared)
from .measure import NoFile, from_file, look_at, measure
from .scene_align import MAX_SECONDS, CannotAlign, align_videos, match_videos
from .tools import BadFile, CannotCheck, Stopped, find_tools, helpers, results, say, stop_cleanly
from .words import printable

OUT = "video-diff-out"
RESULT, COMMENT, PAGE = "video-diff.json", "comment.md", "before-after.html"
EPILOG = """\
exit codes:
  0  no new failure (new warnings are shown, but do not fail)
  1  something new is broken
  2  could not check
  130  stopped with Ctrl-C (143 or 129 if another program stopped it)

Keep a copy of the old video before you render again, or there is nothing to compare with.
"""


class Parser(argparse.ArgumentParser):
    json = False  # whether --json is one of the words, which matters even if the others make no sense

    def _print_message(self, message, file=None):  # so `video-diff --help | head` ends quietly too
        if message:
            say(message, file or sys.stderr, end="")

    def error(self, message):
        if self.json:
            print_error(f"Could not check: {message}", None)
        super().error(printable(message))


def print_error(reason, out):
    """The JSON for something that went wrong before or after the check, with the same fields as any other result."""
    result = {**could_not_check(reason), "moments": []}
    say(json.dumps({**report.summary(result, None, None, [], None, None), "out": out}, indent=2))


def build_parser():
    parser = Parser(
        prog="video-diff", usage="%(prog)s OLD NEW [options]", allow_abbrev=False, epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Compare two renders of the same video and see what broke. Nothing leaves your computer.")
    parser.add_argument("videos", nargs="*", metavar="OLD NEW", help="the video from before your change, and the one from after it")
    parser.add_argument("--old", metavar="FILE", help="the same as OLD")
    parser.add_argument("--new", metavar="FILE", help="the same as NEW. Without an old video, it is only checked on its own")
    parser.add_argument("--out", default=OUT, metavar="DIR", help="where to save the results (default: %(default)s)")
    parser.add_argument("--page", action="store_true", help=f"save {PAGE}, which plays both videos side by side")
    parser.add_argument("--json", action="store_true", help="print the result as JSON, for scripts and coding agents")
    parser.add_argument("--comment", action="store_true", help=f"save {COMMENT}, a summary for a pull request")
    parser.add_argument("--no-pictures", action="store_true", help="do not make before/after pictures")
    parser.add_argument("--version", action="version", version=f"video-diff {__version__}")
    ci = parser.add_argument_group("for pull request checks")
    ci.add_argument("--old-optional", action="store_true",
                    help="if the old video is missing or damaged, check the new one on its own instead of stopping")
    ci.add_argument("--fail-first-run", action="store_true",
                    help="without an old video, exit with 1 if the new one has a failure, such as a black scene")
    ci.add_argument("--picture-url", default="", metavar="PREFIX",
                    help=f"web address to put before the picture names in {COMMENT}")
    ci.add_argument("--unlinked-pictures", action="store_true", help=f"make pictures, but do not show them in {COMMENT}")
    return parser


def read_arguments(words):
    parser = build_parser()
    # A file called "-clip.mp4" must not be mistaken for an option.
    options = {name for action in parser._actions for name in action.option_strings}
    words = [f"./{word}" if word.startswith("-") and word not in options and os.path.exists(word) else word for word in words]
    parser.json = "--json" in words
    args = parser.parse_intermixed_args(words)
    if "" in (*args.videos, args.old, args.new):  # must never pass for "there is no old video"
        parser.error("the name of a video is empty. Is a variable in your script not set?")
    if not args.out:
        parser.error("the name of the results folder (--out) is empty. Is a variable in your script not set?")
    if args.videos:
        if args.old is not None or args.new is not None:
            parser.error("give the videos as OLD NEW or with --old and --new, not both")
        if len(args.videos) != 2:
            parser.error(f"give two videos, OLD and NEW ({len(args.videos)} given)")
        args.old, args.new = args.videos
    if args.new is None:
        parser.error("give two videos: video-diff OLD NEW")
    return args


def make_folder(folder, name):
    """Make the results folder. `name` is what it was called on the command line."""
    if folder.exists() and not folder.is_dir():
        raise CannotCheck(f"Could not check: the results folder cannot be used, because '{name}' is a file. "
                          "Give --out the name of a folder.")
    if not folder.is_dir():
        folder.mkdir(parents=True)
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")  # results don't belong in anyone's repository


@contextlib.contextmanager
def only_run(folder, name):
    """Stop if another video-diff is busy in this folder, because the results of the two would get mixed up.

    The lock is on the folder itself, so there is no file to clean up, and it ends with the program, whatever happens.
    Windows can't do this. There, two runs at once need two folders without a warning.
    """
    if fcntl is None:
        yield
        return
    handle = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as problem:
            if problem.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise CannotCheck(f"Could not check: another video-diff is still busy in '{name}'. "
                                  "Wait for it, or give each run its own folder with --out.")
            # Some network drives have no locks. That is no reason to stop.
        yield
    finally:
        os.close(handle)


def prepare(folder, comment_wanted, inputs):
    """Clear old results, so they are never mistaken for new ones. Files of someone else stay."""
    comment = folder / COMMENT
    ours = (comment.is_file() and not comment.is_symlink()
            and comment.read_text(encoding="utf-8", errors="replace").startswith(report.MARKER))
    if comment_wanted and not ours and os.path.lexists(comment):
        raise CannotCheck(f"Could not check: the results folder already has a {COMMENT} that video-diff did not make. "
                          "Move it, or choose another folder with --out.")
    artifacts = [RESULT, PAGE, *(f"before-after-{n}.jpg" for n in range(1, pictures.MAX_PICTURES + 1))]
    written = [RESULT, PAGE, *([COMMENT] if comment_wanted else [])]
    reserved = [*artifacts, *(f".{name}.part" for name in written), *([COMMENT] if ours else [])]
    for name in reserved:  # all of them, before anything is written or removed
        for video in filter(None, inputs):
            # Look where the video will be read from: "gone/../a.mp4" is a file once it is resolved, but not before.
            # Missing or unreadable inputs are explained by the video checks. RuntimeError: links that go in a circle.
            with contextlib.suppress(OSError, RuntimeError):
                if (folder / name).samefile(Path(video).resolve()):
                    raise CannotCheck(f"Could not check: the results folder would overwrite an input video ('{name}'). "
                                      "Choose another folder with --out.")
    with tempfile.TemporaryFile(dir=folder):  # fails now, not after all the work, if nothing can be saved here
        pass
    for name in artifacts:
        (folder / name).unlink(missing_ok=True)
    if ours:
        comment.unlink()


def save(path, text):
    """Write a file in one go: nobody ever sees half of it, and a link that was put there is replaced, not followed."""
    half = path.with_name(f".{path.name}.part")
    half.unlink(missing_ok=True)
    try:
        with half.open("x", encoding="utf-8", errors="replace") as file:
            file.write(text)
        os.replace(half, path)
    finally:
        half.unlink(missing_ok=True)


def for_new(step, path):
    """Do this with the new video, and say which video it was if that does not work."""
    try:
        return step(path)
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check the new video: {problem}"
                          f"{' Did the render fail?' if isinstance(problem, NoFile) else ''}")


def for_old(step, path, optional):
    """The same for the old video. If it is optional, return the reason instead of stopping."""
    try:
        return step(path), ""
    except CannotCheck as problem:
        if not optional or not isinstance(problem, BadFile):  # a full disk says nothing about the old video
            raise CannotCheck(f"Could not check the old video: {problem}")
        return None, ("The old code did not produce a video, so there is nothing to compare with."
                      if isinstance(problem, NoFile) else
                      "The old video could not be read, so there is nothing to compare with.")


def together(*jobs, hurry=True):
    """Do these (function, words...) at the same time, and return their results in this order. See results() for `hurry`."""
    with helpers(len(jobs)) as pool:
        return results([pool.submit(*job) for job in jobs], hurry)


def measure_both(args):
    """Return (old video or None, new video, why there is no old one, whether both files are exactly the same)."""
    path = Path(args.new).resolve()
    if args.old is None:
        return None, *together((for_new, measure, path)), "There is no earlier video.", False
    old_path = Path(args.old).resolve()
    # Look at both files first, because measuring takes much longer. If neither is any good, it names the new one.
    _, (_, note) = together((for_new, look_at, path), (for_old, look_at, old_path, args.old_optional), hurry=False)
    if note:
        return None, *together((for_new, measure, path)), note, False
    if path.samefile(old_path):
        raise CannotCheck("Could not check: OLD and NEW are the same file. Keep a copy of the old video before you render again.")
    if filecmp.cmp(old_path, path, shallow=False):  # then every measurement would be the same too
        new, = together((for_new, measure, path))
        return {**new, "path": old_path}, new, "", True
    new, (old, note) = together((for_new, measure, path), (for_old, measure, old_path, args.old_optional))
    return old, new, note, False


def line_up(old, new, broken=None):
    """Find what changed between two videos of different lengths. Return (an Alignment or None, why there is none).

    With `broken`, the (start, end) of each broken part, it only finds out where each scene is in the old video.
    """
    if max(old["seconds"], new["seconds"]) > 60:
        say("The length changed, so the scenes are being lined up. This can take a minute.", sys.stderr)
    try:
        found = align_videos(old["path"], new["path"]) if broken is None else match_videos(old["path"], new["path"], broken)
    except CannotAlign as problem:
        return None, str(problem)
    return (None, found.note) if found.note else (found, "")


def compare(args, out):
    """Return (result, old, new, pictures)."""
    try:
        find_tools()
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check: {problem}")
    old, new, note, same_file = measure_both(args)
    result = judge(old, new, note, args.fail_first_run)

    moments = pictures.choose_moments(result["groups"]["new"], old, new)
    changes, frames, found, why = [], {}, None, ""
    if old and other_picture_length(old, new):
        # The same scene is at another time now, so look up where it was, or "before" would show some other scene.
        # A broken picture is worse news than an edit, so then the scenes are only matched and the edits are left out.
        if any(moment.level == "FAIL" for moment in moments):
            stretches = [[from_file(new, at) for at in part] for problem in result["groups"]["new"] for part in problem["stretches"] or []]
            matched, unknown = line_up(old, new, stretches)
            moments = pictures.placed(moments, matched, old, new)
            if not all(moment.sure for moment in moments):
                if matched and all(moment.sure or matched.guess(from_file(new, moment.at)) is not None for moment in moments):
                    result = could_be_another_scene(result)
                else:
                    result = before_is_a_guess(result, unknown or f"only the first {MAX_SECONDS // 60} minutes are read")
            result["matched"] = matched
            if matched:
                result = compare_aligned_sound(result, old, new, matched)
        else:
            found, why = line_up(old, new)
            scenes = pictures.scene_moments(found) if found else []
            moments = pictures.placed(moments, found, old, new)[:pictures.MAX_PICTURES - len(scenes)] + scenes
            if found:
                result = compare_aligned_sound(result, old, new, found)
    # A problem you can only hear must not hide a changed picture. Nor must a short flash or a frozen part, which say nothing
    # about the rest of the video.
    elif old and not same_file and all(p["id"] in pictures.ONLY_THERE for p in result["groups"]["new"] if p["id"] in pictures.TITLES):
        known = [(start - pictures.ONLY_THERE[problem["id"]], end + pictures.ONLY_THERE[problem["id"]])
                 for problem in result["groups"]["new"] if problem["id"] in pictures.ONLY_THERE for start, end in problem["stretches"]
                 # Only the first frozen parts get a picture. Something else can have changed in the others too.
                 if problem["id"] != "frozen" or any(start <= moment.at <= end for moment in moments)]
        # Keep room for at least one change, however many flashes and frozen parts there are.
        changes = pictures.biggest_changes(old, new, frames, known)[:max(1, pictures.MAX_PICTURES - len(moments))]
        moments = moments[:pictures.MAX_PICTURES - len(changes)]
        moments += [pictures.Moment(at, "BIGGEST CHANGE" if len(changes) == 1 else f"CHANGE {number} OF {len(changes)}")
                    for number, at in enumerate(changes, 1)]
    result["moments"] = moments
    saved = []
    if not args.no_pictures:
        places = [place for place in (pictures.shown_at(moment, old, new) for moment in moments) if place not in frames]
        frames.update(pictures.grab_both(old, new, places, pictures.panel_size(new)))
        with tempfile.TemporaryDirectory() as work:
            for moment in moments:
                name = f"before-after-{len(saved) + 1}.jpg"
                marked = pictures.picture(out / name, old, new, moment, frames[pictures.shown_at(moment, old, new)], Path(work))
                if marked is not None:
                    result["marked"] = result.get("marked", False) or marked
                    saved.append((name, moment.caption(bool(old))))
    if changes:
        result = looks_different(result, old, new, changes, len(saved))
    elif found:
        result = scenes_compared(result, old, new, found, len(saved), MAX_SECONDS)
    elif why:
        result = could_not_line_up(result, why)
    return result, old, new, saved


def run(args):
    out = Path(args.out).resolve()  # the terminal shows this one, so it can be opened from anywhere
    make_folder(out, args.out)
    with only_run(out, args.out):
        prepare(out, args.comment, (args.old, args.new))
        try:
            result, old, new, saved = compare(args, out)
        except Exception as problem:  # always leave a result behind, never only a traceback
            if not isinstance(problem, CannotCheck):
                say(printable(f"ERROR: {type(problem).__name__}: {problem}"), sys.stderr)
            reason = str(problem) if isinstance(problem, CannotCheck) else "Could not check: video-diff itself hit an error."
            result, old, new, saved = {**could_not_check(reason), "moments": []}, None, None, []

        page = PAGE if args.page and new else None
        if page:
            save(out / PAGE, report.page_text(result, old, new, saved, out))
        if args.comment:
            save(out / COMMENT, report.comment_text(result, old, new, saved, args.picture_url, not args.unlinked_pictures))
        summary = report.summary(result, old, new, saved, page, COMMENT if args.comment else None)
        save(out / RESULT, json.dumps(summary, indent=2) + "\n")
    if args.json:
        say(json.dumps({**summary, "out": args.out}, indent=2))
    elif result["status"] == "error":
        say(printable(report.headline(result)), sys.stderr)
    else:
        say(report.terminal_text(result, old, new, saved, out, page, summary["comment"]))
    if page and report.names_folders([video["path"] for video in (old, new) if video], out):
        say(f"Before you share {PAGE}: its links to the videos show the names of the folders they are in.", sys.stderr)
    return result["exit_code"]


def main(words=None):
    for stream in (sys.stdout, sys.stderr):  # never crash on a character this terminal can't show
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        with stop_cleanly():
            return start(read_arguments(sys.argv[1:] if words is None else words))
    except KeyboardInterrupt as stopped:  # helpers() has already stopped every ffmpeg
        with contextlib.suppress(OSError):  # the terminal itself may be gone
            say("Stopped before it was finished, so there is no result.", sys.stderr)
        return 128 + (stopped.number if isinstance(stopped, Stopped) else 2)  # what programs return: 130 after Ctrl-C


def start(args):
    """Run it, and turn everything that can go wrong into exit code 2. Code 1 would claim that the video broke."""
    try:
        return run(args)
    except CannotCheck as problem:
        reason = str(problem)
    except OSError as problem:
        reason = f"Could not check: the results folder cannot be used ({problem.strerror}): '{args.out}'."
    except Exception as problem:
        say(printable(f"ERROR: {type(problem).__name__}: {problem}"), sys.stderr)
        reason = "Could not check: video-diff itself hit an error while it saved the results."
    if args.json:
        print_error(reason, args.out)
    say(printable(report.headline(could_not_check(reason))), sys.stderr)
    return 2
