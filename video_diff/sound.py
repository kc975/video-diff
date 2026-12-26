"""Compare what two videos sound like: the same sound at another volume or another time, or other music and voices.

ffmpeg cuts the sound into short steps and measures how strong it is in ten bands, from low to high. Saving the same sound again
hardly moves those numbers, and other sound does. So this knows nothing about words or tunes, only about how they are spread.
"""
import math
import statistics
from array import array
from itertools import accumulate, chain, repeat
from operator import sub

from .decode import notes
from .words import when

STEP = 0.05          # seconds. Each step gets one row of numbers
RATE = 8000          # samples a second are enough, because what tells voices and music apart is under 4000 Hz
SPLITS = (150, 250, 350, 500, 700, 1000, 1400, 2000, 2800)  # Hz, where one band ends and the next one starts
BANDS = len(SPLITS) + 1
SOFTEN = 30          # 30 dB less counts as a tenth. Saving a sound again changes its weakest parts most, and nobody hears those
BANDS_FILE = "sound.txt"

WINDOW = 20          # steps to compare at a time, which is one second
HOP = 4              # steps to the next window
SLACK = 2            # steps. Saving a sound again can move it by up to a twentieth of a second, so look this far to both sides
OTHER_SOUND = 0.22   # how different a window has to be, from 0 to 1. Saving again gave 0.16 at most, in over 1200 tries
HUSH = 0.15          # a window under this share of the usual strength is a pause, where only noise is left to compare
CLEAR = 0.07         # leave out what is weaker than this share of the strongest moment when working out the change in volume
JOIN = 1.0           # changed parts closer together than this many seconds are listed as one
NEARLY_ALL = 2 / 3   # if this share of the sound is different, all of it is
MAX_SHIFT = 5.0      # seconds to look for the same sound at another time
SEARCH = 1200        # steps to try every shift on, or a long video would take long
EXPLAINS = 0.5       # the shifted sound has to be at least this much closer than the unshifted one
FAINT_LUFS = -45     # hardly anyone hears a sound this quiet, so changes below it do not count
LOUDER = 6.0         # dB. A change in volume that everyone notices


def band_job():
    """The filters that write BANDS_FILE. The sound itself goes on to the next filter, ten channels wide."""
    parts = "".join(f"[band{number}]" for number in range(BANDS))
    return (f"aformat=sample_fmts=fltp:sample_rates={RATE}:channel_layouts=mono,"
            f"acrossover=split={' '.join(map(str, SPLITS))}:order=8th{parts};{parts}amerge=inputs={BANDS},"
            f"asetnsamples=n={round(RATE * STEP)},astats=metadata=1:reset=1:measure_perchannel=RMS_level:measure_overall=none,"
            f"ametadata=print:file={BANDS_FILE}")


def read_bands(folder):
    """Return how strong each band is in each step, one row after the other, from the file that band_job() made."""
    found = array("f")
    for _, _, value in notes(folder / BANDS_FILE):
        strength = float(value)  # in dB, and "-inf" if there is nothing
        found.append(10 ** (strength / SOFTEN) if math.isfinite(strength) else 0.0)
    return found[:len(found) // BANDS * BANDS]


def smooth(rows):
    """Blend each step with the ones next to it. The same sound can fall between two steps after it was saved again."""
    before, after = rows[:BANDS] + rows[:-BANDS], rows[BANDS:] + rows[-BANDS:]
    return array("f", ((a + 2 * b + c) / 4 for a, b, c in zip(before, rows, after)))


def lined_up(old, new, shift, first, last):
    """The rows of steps `first` to `last` of the new sound, and those of the old one `shift` steps earlier."""
    first, last = max(first, shift, 0), min(last, len(new) // BANDS, len(old) // BANDS + shift)
    if first >= last:
        return array("f"), array("f")
    return old[(first - shift) * BANDS:(last - shift) * BANDS], new[first * BANDS:last * BANDS]


def windows(old, new, shift):
    """Return how different the sound is, from 0 to 1, for each window of the new one. None where neither has a sound worth comparing."""
    steps = min(len(old), len(new)) // BANDS
    width, tries = min(WINDOW, steps), []
    for lag in range(shift - SLACK, shift + SLACK + 1):
        was, now = lined_up(old, new, lag, 0, steps)
        start = max(lag, 0) * BANDS  # there is no old sound to go with these, and none with those left at the end
        end = steps * BANDS - start - len(now)
        tries.append([array("d", accumulate(chain(repeat(0.0, start), numbers, repeat(0.0, end)), initial=0.0))[::BANDS]
                      for numbers in (map(abs, map(sub, was, now)), map(max, was, now))])  # up to and including each step
    starts = range(0, steps - width + 1, HOP)
    strengths = [[whole[at + width] - whole[at] for at in starts] for _, whole in tries]
    usual = sorted(strengths[SLACK])[int(len(starts) * 0.9)] if starts else 0
    found = []
    for number, at in enumerate(starts):
        shares = [(apart[at + width] - apart[at]) / strength[number] for (apart, _), strength in zip(tries, strengths)
                  if strength[number] > HUSH * usual]
        # A sound that starts late has nothing to compare at first. That is a pause, and not other sound.
        found.append(min(shares) if len(shares) == len(tries) else None)
    return found


def volume(old, new):
    """What to multiply the old numbers by, so that a change in volume alone makes no difference."""
    if not old or not new:
        return 1.0
    low_old, low_new = CLEAR * max(old), CLEAR * max(new)
    ratios = [now / was for was, now in zip(old, new) if was > low_old and now > low_new]
    return statistics.median(ratios) if ratios else 1.0


def difference(was, now):
    """Return how far apart these two sounds are once they are equally loud, and the most that this could be."""
    scale = sum(now) / (sum(was) or 1)
    was = [value * scale for value in was]
    return sum(map(abs, map(sub, was, now))), sum(map(max, was, now))


def find_shift(old, new):
    """Return how many steps later the same sound comes in the new video. 0 if no shift explains the difference."""
    steps = min(len(old), len(new)) // BANDS
    most = min(round(MAX_SHIFT / STEP), steps // 2)
    if steps <= SEARCH:
        parts = [(0, steps)]
    else:  # four parts, spread over the video
        parts = [(round((steps - SEARCH / 4) * n / 3), round((steps - SEARCH / 4) * n / 3) + SEARCH // 4) for n in range(4)]

    def apart(shift, of=None):
        """How different it is with this shift, or without one but in the same places as with the shift `of`."""
        total = strength = 0.0
        for first, last in parts:
            if of is not None:
                first, last = max(first, of), min(last, steps + of)
            more, most_here = difference(*lined_up(old, new, shift, first, last))
            total, strength = total + more, strength + most_here
        return total / strength if strength else 1.0

    best = min(range(-most, most + 1), key=lambda shift: (apart(shift), abs(shift)))
    if abs(best) <= SLACK or apart(best) > EXPLAINS * apart(0, best):
        return 0
    # The shift leaves out one end of the new sound. If that can be heard and is where it always was, nothing moved. Then a
    # steady sound only lasts longer than before.
    was, now = lined_up(old, new, 0, *((0, best) if best > 0 else (steps + best, steps)))
    total, strength = difference(was, now)
    if sum(now) / len(now) > HUSH * sum(new) / len(new) and total < OTHER_SOUND * strength:
        return 0
    return best


def changed_parts(old, new, shift=0):
    """Return [start, end] in seconds for each part that sounds different, and which share of what you hear that is."""
    was, now = lined_up(old, new, shift, 0, len(new) // BANDS)
    scale = volume(was, now)
    found = windows(array("f", (value * scale for value in old)), new, shift)
    steps, middle = min(len(old), len(new)) // BANDS, min(WINDOW, len(new) // BANDS) / 2
    heard = [share for share in found if share is not None]
    parts = []
    for number, share in enumerate(found):
        if share is None or share < OTHER_SOUND:
            continue
        # A window counts as soon as about a third of it changed, so its middle is close to where the change starts or ends.
        start = 0.0 if number == 0 else (number * HOP + middle) * STEP
        end = steps * STEP if number == len(found) - 1 else (number * HOP + middle) * STEP
        if parts and start - parts[-1][1] <= JOIN:
            parts[-1][1] = end
        else:
            parts.append([start, end])
    parts = [[max(0.0, start - HOP * STEP / 2), min(steps * STEP, end + HOP * STEP / 2)] for start, end in parts]
    return [[round(start, 1), round(end, 1)] for start, end in parts], (
        sum(share >= OTHER_SOUND for share in heard) / len(heard) if heard else 0.0)


def lufs(video):
    """How loud people hear this video, or None if it has no sound worth measuring."""
    checks = {check["id"]: check for check in video.get("checks", [])}
    return checks.get("loudness", {}).get("data", {}).get("lufs")


def louder_by(old, new):
    """How many dB louder the new video is, if that is a lot. Negative if it is quieter, and 0 if hardly anyone would notice."""
    was, now = lufs(old), lufs(new)
    if was is None or now is None:
        return 0
    if abs(max(now, FAINT_LUFS) - max(was, FAINT_LUFS)) < LOUDER:
        return 0
    return round(now - was, 1)


def how_much(old, new):
    """Say how much louder or quieter the new video is, with the numbers. "" if it is about the same."""
    change = louder_by(old, new)
    if not change:
        return ""
    return f"{abs(change):.1f} dB {'louder' if change > 0 else 'quieter'} than before ({lufs(old):.1f} LUFS \u2192 {lufs(new):.1f} LUFS)"


def compare(old, new, moved):
    """Compare what you hear, apart from how loud it is. `moved` is True if the length changed.

    compared (bool): whether that was possible, and `why` is the reason if not.
    changed (bool): whether it sounds different. Then either `later_by` or `times` says how.
    later_by (float): how many seconds later the same sound comes. Negative if it comes earlier.
    times (list): [start, end] of each part with other sound, in seconds. `all` is True if that is nearly all of it.
    """
    loud = {"old_lufs": lufs(old), "new_lufs": lufs(new)}
    found = {"compared": False, "why": "", "changed": False, **loud, "later_by": 0.0, "times": [], "all": False}
    was, now = old.get("sound"), new.get("sound")
    if None in loud.values() or min(loud.values()) < FAINT_LUFS:
        return {**found, "why": "one of the videos has no sound that you can hear"}
    if moved:  # then every sound after the first cut is at another time
        return {**found, "why": "the length changed"}
    if not was or not now:
        return {**found, "why": "the sound of one of the videos could not be split into bands"}
    if min(len(was), len(now)) < WINDOW // 2 * BANDS:
        return {**found, "why": "the sound is too short"}
    found["compared"] = True
    if was is now:
        return found
    was, now = smooth(was), smooth(now)
    times, share = changed_parts(was, now)
    if not times:
        return found
    shift = find_shift(was, now)
    if shift and changed_parts(was, now, shift)[1] < 1 - NEARLY_ALL:
        return {**found, "changed": True, "later_by": round(shift * STEP, 1)}
    return {**found, "changed": True, "times": times, "all": share >= NEARLY_ALL}


def what_changed(found):
    """Say how the sound changed, to go after "the sound changed". It starts with a space or a colon."""
    if found["later_by"]:
        return f": it comes {abs(found['later_by']):g}s {'later' if found['later_by'] > 0 else 'earlier'} than before"
    return ", nearly all of it" if found["all"] else when({"stretches": found["times"]})
