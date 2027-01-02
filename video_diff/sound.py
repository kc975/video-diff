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
AS_QUIET = 3.0       # dB. Saving a sound again can push a faint part just under the limit for silence, but moves it less than this
AS_LOUD = 1.0        # dB. The same for how loud the whole video is
AS_OFTEN = 2         # and for how often it gets within 1 dB of the top: new distortion does that many times more often
AUDIBLE_PEAK = -40   # dB. A track with a peak above this has something to hear, even if it is practically silent on average
NEAR_SILENCE_DB = -38.0  # RMS dB below which a sudden drop counts as almost silent
DROP_DB = 18.0       # dB quieter than both the old video there and the rest of the new video
DROP_WINDOW = 10     # steps (0.5 s) to average power over when looking for near-silence drops
DROP_MIN = 0.8       # seconds: same minimum length as a silent gap
SCENE_SLACK = 4      # steps (0.2 s) either side to absorb scene_align's frame sampling step
MIN_ALIGNED_SHARE = 0.25  # at least this share of the shorter video must line up in matched scenes
MIN_LONGER_SHARE = 0.20   # and at least this share of the longer video
MIN_ALIGNED_SECONDS = 2.0 # and at least this many seconds
SCENE_GAP = 0.25     # seconds: adjacent matched scenes closer than this with the same shift join into one block
SAME_LENGTH = 0.25   # seconds: a matched scene whose own length changed more than this is skipped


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


def levels(video):
    """What was measured about the volume: "lufs", how loud people hear it, and "peak_db". Empty without a track."""
    checks = {check["id"]: check for check in video.get("checks", [])}
    return checks.get("loudness", {}).get("data", {})


def lufs(video):
    """How loud people hear this video, or None if it has no sound worth measuring."""
    return levels(video).get("lufs")


def just_as_loud(old, new):
    """True if the new sound is no louder, and the old one came within 1 dB of the top about as often."""
    was, now = lufs(old), lufs(new)
    return (None not in (was, now) and now - was < AS_LOUD
            and levels(new).get("samples_at_top", 1) <= AS_OFTEN * levels(old).get("samples_at_top", 0))


def just_as_quiet(old, new, gap):
    """True if the old sound was about as quiet in every half second of this silence. For videos of the same length."""
    first, last = math.ceil(gap[0] / STEP) + 1, int(gap[1] / STEP) - 1  # the steps at both ends hold some of the loud sound
    was, now = (step_powers(video.get("sound") or [])[first:last] for video in (old, new))
    if not was or len(was) != len(now) or max(was) <= 1e-11:
        return False  # nothing to go by, such as two channels that cancel each other out

    def level(powers):
        return 10 * math.log10(max(sum(powers) / len(powers), 1e-12))
    return all(level(was[at:at + DROP_WINDOW]) - level(now[at:at + DROP_WINDOW]) < AS_QUIET
               for at in range(max(1, len(was) - DROP_WINDOW + 1)))


def lost_quiet_track(old, new):
    """True if the new video has no sound or an empty track, and the old one had a very quiet one that could still be heard."""
    return levels(new).get("peak_db", -99) <= AUDIBLE_PEAK < levels(old).get("peak_db", -99)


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


def step_powers(rows):
    """Exact RMS power per step, from the softened per-band strengths (10^(dB/30) cubed = 10^(dB/10))."""
    steps = len(rows) // BANDS
    return [sum(value ** 3 for value in rows[step * BANDS:(step + 1) * BANDS]) for step in range(steps)]


def window_db(prefix, start):
    """RMS level in dB over DROP_WINDOW steps starting at `start`, from a prefix sum of step powers."""
    mean = (prefix[start + DROP_WINDOW] - prefix[start]) / DROP_WINDOW
    return 10 * math.log10(mean) if mean > 1e-12 else -120.0


def near_silences(old, new, shift=0, scale=None, ref_db=None, first=0, last=None):
    """Return [start, end] in seconds where the new sound suddenly drops into near-silence compared to the old one."""
    osteps, nsteps = len(old) // BANDS, len(new) // BANDS
    first, last = max(0, first), nsteps if last is None else min(nsteps, last)
    if last - first < DROP_WINDOW:
        return []
    if scale is None:
        was, now = lined_up(old, new, shift, first, last)
        scale = volume(was, now)
    if scale <= 0:
        return []
    old_pref = list(accumulate(step_powers(old), initial=0.0))
    new_pref = list(accumulate(step_powers(new), initial=0.0))
    if ref_db is None:
        all_db = [window_db(new_pref, i) for i in range(0, nsteps - DROP_WINDOW + 1)]
        if not all_db:
            return []
        ref_db = sorted(all_db)[int(len(all_db) * 0.9)]
    gain_db = 30.0 * math.log10(scale)
    flagged = []
    for i in range(first, last - DROP_WINDOW + 1):
        oi = i - shift
        if oi < 0 or oi + DROP_WINDOW > osteps:
            flagged.append(False)
            continue
        ndb = window_db(new_pref, i)
        odb = window_db(old_pref, oi) + gain_db
        flagged.append(ndb <= NEAR_SILENCE_DB and ndb <= ref_db - DROP_DB and (ndb - odb) <= -DROP_DB)
    parts, start = [], None
    for offset, ok in enumerate([*flagged, False]):
        if ok and start is None:
            start = first + offset
        elif not ok and start is not None:
            end = first + offset - 1 + DROP_WINDOW
            if (end - start) * STEP >= DROP_MIN:
                parts.append([round(start * STEP, 1), round(end * STEP, 1)])
            start = None
    return parts


def matched_blocks(alignment, old_steps, new_steps):
    """Merge contiguous matched scenes of steady length and shift into (old_start, old_end, new_start, new_end) blocks."""
    kept = []
    for scene in alignment.scenes:
        if not scene.old_span or not scene.new_span:
            continue
        os_, oe = scene.old_span
        ns, ne = scene.new_span
        if abs((oe - os_) - (ne - ns)) > SAME_LENGTH or min(oe - os_, ne - ns) < WINDOW * STEP:
            continue
        if kept:
            pos, poe, pns, pne = kept[-1]
            same_shift = abs(round((ns - os_) / STEP) - round((pns - pos) / STEP)) <= SLACK
            if same_shift and os_ - poe <= SCENE_GAP and ns - pne <= SCENE_GAP:
                kept[-1] = (pos, oe, pns, ne)
                continue
        kept.append((os_, oe, ns, ne))
    old_max, new_max = old_steps * STEP, new_steps * STEP
    return [(max(0.0, os_), min(old_max, oe), max(0.0, ns), min(new_max, ne))
            for os_, oe, ns, ne in kept if min(min(old_max, oe) - max(0.0, os_), min(new_max, ne) - max(0.0, ns)) >= WINDOW * STEP]


def refine_shift(old_scaled, new, nominal, first, last):
    """Find the shift within +-SCENE_SLACK of `nominal` where this block matches best."""
    def score(shift):
        more, most_here = difference(*lined_up(old_scaled, new, shift, first, last))
        return (more / most_here if most_here else 1.0, abs(shift - nominal))

    return min(range(nominal - SCENE_SLACK, nominal + SCENE_SLACK + 1), key=score)


def align_blocks(was, now, alignment):
    """Return (scale, [(first, last, best_shift), ...]) for the comparable matched blocks, or (1.0, [])."""
    blocks = matched_blocks(alignment, len(was) // BANDS, len(now) // BANDS)
    matched_sec = sum(min(oe - os_, ne - ns) for os_, oe, ns, ne in blocks)
    min_dur = min(len(was), len(now)) // BANDS * STEP
    max_dur = max(len(was), len(now)) // BANDS * STEP
    if matched_sec < max(MIN_ALIGNED_SECONDS, MIN_ALIGNED_SHARE * min_dur, MIN_LONGER_SHARE * max_dur):
        return 1.0, []
    all_was, all_now = array("f"), array("f")
    spans = []
    for os_, oe, ns, ne in blocks:
        na, nb = round(ns / STEP), min(round(ne / STEP), len(now) // BANDS)
        nominal = round((ns - os_) / STEP)
        part_was, part_now = lined_up(was, now, nominal, na, nb)
        if len(part_now) < WINDOW * BANDS:
            continue
        all_was.extend(part_was)
        all_now.extend(part_now)
        spans.append((na, nb, nominal))
    if not spans:
        return 1.0, []
    scale = volume(all_was, all_now)
    scaled = array("f", (value * scale for value in was))
    return scale, [(na, nb, refine_shift(scaled, now, nominal, na, nb)) for na, nb, nominal in spans]


def compare_aligned(old, new, alignment):
    """Compare what you hear when the picture length changed, using the scenes that lined up."""
    loud = {"old_lufs": lufs(old), "new_lufs": lufs(new)}
    found = {"compared": False, "why": "", "changed": False, **loud, "later_by": 0.0, "times": [], "all": False}
    was, now = old.get("sound"), new.get("sound")
    if None in loud.values() or min(loud.values()) < FAINT_LUFS:
        return {**found, "why": "one of the videos has no sound that you can hear"}
    if not was or not now:
        return {**found, "why": "the sound of one of the videos could not be split into bands"}
    if min(len(was), len(now)) < WINDOW // 2 * BANDS:
        return {**found, "why": "the sound is too short"}
    if not alignment or not alignment.scenes:
        return {**found, "why": "the length changed"}
    was, now = smooth(was), smooth(now)
    # Continuous audio anchored at t=0 (for example, trimming the end or retiming over the same music) matches directly.
    if not changed_parts(was, now, 0)[0]:
        return {**found, "compared": True}
    scale, spans = align_blocks(was, now, alignment)
    if not spans:
        return {**found, "why": "the length changed"}
    scaled = array("f", (value * scale for value in was))
    # Compute window sums per block, using one global `usual` threshold across all matched blocks.
    block_tries, all_nominal = [], []
    for na, nb, best in spans:
        length = nb - na
        width = min(WINDOW, length)
        starts = range(0, length - width + 1, HOP)
        tries = []
        for lag in range(best - SLACK, best + SLACK + 1):
            p_was, p_now = lined_up(scaled, now, lag, na, nb)
            head = (max(na, lag, 0) - na) * BANDS
            tail = length * BANDS - head - len(p_now)
            tries.append([array("d", accumulate(chain(repeat(0.0, head), numbers, repeat(0.0, tail)), initial=0.0))[::BANDS]
                          for numbers in (map(abs, map(sub, p_was, p_now)), map(max, p_was, p_now))])
        strengths = [[whole[at + width] - whole[at] for at in starts] for _, whole in tries]
        all_nominal.extend(strengths[SLACK])
        block_tries.append((na, nb, width, starts, tries, strengths))
    if not all_nominal:
        return {**found, "why": "the length changed"}
    usual = sorted(all_nominal)[int(len(all_nominal) * 0.9)]
    nsteps = len(now) // BANDS
    heard, parts = [], []
    for na, nb, width, starts, tries, strengths in block_tries:
        middle = width / 2
        for number, at in enumerate(starts):
            shares = [(apart[at + width] - apart[at]) / strength[number] for (apart, _), strength in zip(tries, strengths)
                      if strength[number] > HUSH * usual]
            share = min(shares) if len(shares) == len(tries) else None
            if share is None:
                continue
            heard.append(share)
            if share < OTHER_SOUND:
                continue
            start = (na + at + middle) * STEP
            end = start
            if parts and start - parts[-1][1] <= JOIN:
                parts[-1][1] = end
            else:
                parts.append([start, end])
    parts = [[round(max(0.0, start - HOP * STEP / 2), 1), round(min(nsteps * STEP, end + HOP * STEP / 2), 1)]
             for start, end in parts]
    diff_share = sum(share >= OTHER_SOUND for share in heard) / len(heard) if heard else 0.0
    return {**found, "compared": True, "changed": bool(parts), "times": parts, "all": diff_share >= NEARLY_ALL}


def dropouts(old, new, audio, alignment=None):
    """Return [start, end] stretches where the new sound suddenly dropped into near-silence compared to the old one."""
    if not audio or not audio["compared"] or audio["later_by"]:
        return []
    was, now = old.get("sound"), new.get("sound")
    if not was or not now:
        return []
    if alignment is None:
        drops = near_silences(was, now)
        if not drops:
            return []
        if audio["all"]:
            # A full audio swap can happen to have a quiet moment; only call it a dropout if the rest still matches.
            s_was, s_now = smooth(was), smooth(now)
            w_old, w_new = lined_up(s_was, s_now, 0, 0, len(s_now) // BANDS)
            scale = volume(w_old, w_new)
            found = windows(array("f", (v * scale for v in s_was)), s_now, 0)
            middle = min(WINDOW, len(s_now) // BANDS) / 2
            outside = [share for number, share in enumerate(found)
                       if share is not None and not any(a <= (number * HOP + middle) * STEP <= b for a, b in drops)]
            if outside and sum(share >= OTHER_SOUND for share in outside) / len(outside) >= NEARLY_ALL:
                return []
        return drops
    if audio["all"]:
        return []
    s_was, s_now = smooth(was), smooth(now)
    scale, spans = align_blocks(s_was, s_now, alignment)
    if not spans:
        return []
    new_pref = list(accumulate(step_powers(now), initial=0.0))
    nsteps = len(now) // BANDS
    all_db = [window_db(new_pref, i) for i in range(0, max(0, nsteps - DROP_WINDOW + 1))]
    if not all_db:
        return []
    ref_db = sorted(all_db)[int(len(all_db) * 0.9)]
    drops = []
    for na, nb, best in spans:
        drops.extend(near_silences(was, now, best, scale, ref_db, na, nb))
    return sorted(drops)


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
