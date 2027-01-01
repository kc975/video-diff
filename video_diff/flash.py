"""Look for a short, abrupt picture or localized dropout that has no counterpart in the earlier render."""
from bisect import bisect_left, bisect_right

SIDE = 24
PLANE = SIDE * SIDE
FRAME_SIZE = 3 * PLANE
MAX_LENGTH = 0.201  # six frames at 30 fps, with room for timestamp rounding
CHANNEL_CHANGE = 32
CHANGE = 22            # changed colour-channel samples for a general flash (~1.3% of the frame)
MATCH = 7              # matching context tolerance (~0.4% of the frame)
UNSHIFTED_CHANGE = 10  # samples not explained by a <=1-cell local shift
LOCAL_CHANGE = 6       # smaller localized dropout/insert (such as a logo missing for one frame)
LOCAL_UNSHIFTED = 5
LOCAL_MATCH = 2        # tight A-X-A return required for localized glitches


def difference(a, b):
    """Count colour-channel samples that moved by at least CHANNEL_CHANGE."""
    if a == b:
        return 0
    return sum(abs(x - y) >= CHANNEL_CHANGE for x, y in zip(a, b))


def unshifted_diff(a, b):
    """Count changed samples that cannot be explained by a small (<=1-cell) local shift.

    A brief layout jump or moving text shifts existing values across a thumbnail cell boundary,
    so each changed cell still falls within the 3x3 neighbourhood of the other frame. A genuine
    flash, stray box, or dropped logo introduces or erases values absent from that neighbourhood.
    """
    if a == b:
        return 0
    if len(a) != FRAME_SIZE or len(b) != FRAME_SIZE:
        return difference(a, b)
    count = 0
    for plane in (0, PLANE, 2 * PLANE):
        for r in range(SIDE):
            r0 = 0 if r == 0 else r - 1
            r1 = SIDE - 1 if r == SIDE - 1 else r + 1
            row_base = plane + r * SIDE
            for c in range(SIDE):
                idx = row_base + c
                va, vb = a[idx], b[idx]
                if abs(va - vb) < CHANNEL_CHANGE:
                    continue
                c0 = 0 if c == 0 else c - 1
                c1 = SIDE - 1 if c == SIDE - 1 else c + 1
                lo_b = hi_b = vb
                lo_a = hi_a = va
                for rr in range(r0, r1 + 1):
                    rb = plane + rr * SIDE
                    for cc in range(c0, c1 + 1):
                        xb = b[rb + cc]
                        if xb < lo_b:
                            lo_b = xb
                        elif xb > hi_b:
                            hi_b = xb
                        xa = a[rb + cc]
                        if xa < lo_a:
                            lo_a = xa
                        elif xa > hi_a:
                            hi_a = xa
                if not (lo_b - CHANNEL_CHANGE < va < hi_b + CHANNEL_CHANGE
                        and lo_a - CHANNEL_CHANGE < vb < hi_a + CHANNEL_CHANGE):
                    count += 1
    return count


def find_edges(frames):
    """Return (standard_edges, local_edges) in one pass over adjacent frame pairs."""
    standard, local = [], []
    for i in range(1, len(frames)):
        prev, cur = frames[i - 1], frames[i]
        diff = difference(prev, cur)
        if diff < LOCAL_CHANGE:
            continue
        unshifted = unshifted_diff(prev, cur)
        if unshifted >= LOCAL_UNSHIFTED:
            local.append(i)
            if diff >= CHANGE and unshifted >= UNSHIFTED_CHANGE:
                standard.append(i)
    return standard, local


def signed_change(before, after):
    """Remember which colour samples changed and in which direction, independent of their starting colours."""
    return frozenset((i, x < y) for i, (x, y) in enumerate(zip(before, after)) if abs(x - y) >= CHANNEL_CHANGE)


def similar_change(a, b):
    # The same blink can have a slightly different outline after an edit.
    return bool(a and b) and 4 * len(a & b) >= 3 * len(a | b)


def returns_to_picture(times, frames, edges, min_change, match_limit, min_unshifted):
    """Find interior A-B-A moments, with abrupt unshifted changes and no A-like frame in the inserted part."""
    for first, start in enumerate(edges):
        before = frames[start - 1]
        for last in range(first + 1, len(edges)):
            stop = edges[last]
            if times[stop] - times[start] > MAX_LENGTH:
                break
            after = frames[stop]
            if difference(before, after) > match_limit:
                continue
            if any(difference(frame, before) < min_change for frame in frames[start:stop]):
                # A longer candidate at this start would still contain this A-like frame.
                break
            if any(difference(frame, after) < min_change for frame in frames[start:stop]):
                continue
            if any(unshifted_diff(frame, before) < min_unshifted or unshifted_diff(frame, after) < min_unshifted
                   for frame in frames[start:stop]):
                continue
            yield start, stop, signed_change(before, frames[start])
            break


def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]


def repeated_returns(returns):
    """Recognize a repeated visual effect from two non-overlapping occurrences with a matching change pattern."""
    repeated = set()
    # Group exact repeats first, so a long strobe stays cheap even with thousands of pulses.
    variants = {}
    for start, stop, change in returns:
        variants.setdefault(change, []).append((start, stop))
    grouped = list(variants.items())
    for i, (change, spans) in enumerate(grouped):
        for start, stop in spans:
            if spans[0][1] <= start or stop <= spans[-1][0]:
                repeated.add((start, stop))
        for other_change, other_spans in grouped[:i]:
            if not similar_change(change, other_change):
                continue
            repeated.update(span for span in spans if span[1] <= other_spans[-1][0] or other_spans[0][1] <= span[0])
            repeated.update(span for span in other_spans if span[1] <= spans[-1][0] or spans[0][1] <= span[0])
    # A rapid two-pulse blink (A B A B A) creates an inverted middle return (B -> A -> B) for the
    # normal background frame(s) sitting directly between the two repeated pulses. Suppress it too.
    if repeated:
        repeated_starts = {start for start, _ in repeated}
        repeated_ends = {stop for _, stop in repeated}
        for start, stop, _ in returns:
            if start in repeated_ends and stop in repeated_starts:
                repeated.add((start, stop))
    return repeated


def find(old, new, near, picture_end):
    """Warn on a brief novel picture with matching old context, a return in an edited scene, or a localized dropout."""
    if not old or not new or old == new:
        return []
    old_times, old_frames = old
    times, frames = new
    if len(times) < 3 or len(old_times) < 3:
        return []

    def nearby(at):
        left = bisect_left(old_times, at - near)
        right = bisect_right(old_times, at + near)
        nearest = bisect_left(old_times, at, left, right)
        # Try the closest frame first on either side, so an unchanged picture matches quickly.
        yield from old_frames[nearest:right]
        yield from reversed(old_frames[left:nearest])

    def matches_old(index, limit):
        return any(difference(frames[index], frame) <= limit for frame in nearby(times[index]))

    inner_edges, local_edges = find_edges(frames)
    edges = [0, *inner_edges, len(frames)]
    if picture_end is None or picture_end <= times[-1]:
        picture_end = times[-1] + (times[-1] - times[-2])
    edge_times = [times[i] for i in edges[:-1]] + [picture_end]
    found = []
    for first, start in enumerate(edges[:-1]):
        latest = edge_times[first] + MAX_LENGTH
        if edge_times[first + 1] > latest:
            continue
        if not all(matches_old(i, MATCH) for i in range(max(0, start - 2), start)):
            continue
        # Join consecutive short pieces while all their pictures are absent from the old render.
        checked = start
        for last in range(first + 1, bisect_right(edge_times, latest, first + 1)):
            stop = edges[last]
            if stop - start == len(frames) or any(matches_old(i, CHANGE - 1) for i in range(checked, stop)):
                break
            checked = stop
            if all(matches_old(i, MATCH) for i in range(stop, min(stop + 2, len(frames)))):
                found.append((start, stop))
                break

    returns = list(returns_to_picture(times, frames, inner_edges, CHANGE, MATCH, UNSHIFTED_CHANGE))
    local_returns = list(returns_to_picture(times, frames, local_edges, LOCAL_CHANGE, LOCAL_MATCH, LOCAL_UNSHIFTED))
    all_returns = returns + [r for r in local_returns if not any(overlaps((r[0], r[1]), (s[0], s[1])) for s in returns)]
    repeated = repeated_returns(all_returns)
    found = [span for span in found if not any(overlaps(span, repeat) for repeat in repeated)]

    old_edges_cache = None

    def old_edge_pair():
        nonlocal old_edges_cache
        if old_edges_cache is None:
            old_edges_cache = find_edges(old_frames)
        return old_edges_cache

    old_returns, old_starts = None, []
    for start, stop, change in returns:
        span = (start, stop)
        if span in repeated or any(overlaps(span, existing) for existing in found):
            continue
        if any(matches_old(i, CHANGE - 1) for i in range(start, stop)):
            continue
        if old_returns is None:
            old_returns = list(returns_to_picture(old_times, old_frames, old_edge_pair()[0],
                                                  CHANGE, MATCH, UNSHIFTED_CHANGE))
            old_starts = [old_times[i] for i, _, _ in old_returns]
        left = bisect_left(old_starts, times[start] - near)
        right = bisect_right(old_starts, times[start] + near)
        if any(similar_change(change, previous) for _, _, previous in old_returns[left:right]):
            continue
        found.append(span)

    old_local, old_local_starts = None, []
    for start, stop, change in local_returns:
        span = (start, stop)
        if span in repeated or any(overlaps(span, existing) for existing in found):
            continue
        if any(matches_old(i, LOCAL_CHANGE - 1) for i in range(start, stop)):
            continue
        if old_local is None:
            old_local = list(returns_to_picture(old_times, old_frames, old_edge_pair()[1],
                                                LOCAL_CHANGE, LOCAL_MATCH, LOCAL_UNSHIFTED))
            old_local_starts = [old_times[i] for i, _, _ in old_local]
        left = bisect_left(old_local_starts, times[start] - near)
        right = bisect_right(old_local_starts, times[start] + near)
        if any(similar_change(change, previous) for _, _, previous in old_local[left:right]):
            continue
        found.append(span)

    return [[times[start], times[stop] if stop < len(times) else picture_end] for start, stop in sorted(found)]
