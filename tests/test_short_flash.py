"""Exercise the short-picture warning through ffmpeg and the command line."""
import json
import subprocess
import unittest

from video_diff import pictures
from video_diff.flash import FRAME_SIZE, PLANE, SIDE, find

from tests.test_cli import CLIP, CommandCase, ffmpeg


def grid_frame(background, patches=()):
    """Build a SIDE x SIDE yuv444p frame with optional (r0, r1, c0, c1, y, u, v) patches."""
    y0, u0, v0 = background
    data = bytearray([y0] * PLANE + [u0] * PLANE + [v0] * PLANE)
    for r0, r1, c0, c1, y, u, v in patches:
        for r in range(r0, r1):
            for c in range(c0, c1):
                idx = r * SIDE + c
                data[idx] = y
                data[PLANE + idx] = u
                data[2 * PLANE + idx] = v
    return bytes(data)


class ShortFlash(CommandCase):
    def warning(self, before, after):
        result = self.command(before, after, "--no-pictures", "--json")
        report = json.loads(result.stdout)
        return [p for p in report["new_problems"] if p["id"] == "short_flash"]

    def assert_flash(self, before, after, start, end):
        warnings = self.warning(before, after)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["level"], "WARN")
        self.assertEqual(len(warnings[0]["times"]), 1)
        observed_start, observed_end = warnings[0]["times"][0]
        self.assertAlmostEqual(observed_start, start, places=4)
        self.assertAlmostEqual(observed_end, end, places=4)
        self.assertIn(f"{start:.3f}s", warnings[0]["text"])

    def clip(self, name, rate, filters, frames=None, options=()):
        target = self.work / f"{name}-{rate}.mp4"
        seconds = frames / rate if frames is not None else 3.5
        ffmpeg("-f", "lavfi", "-i", f"color=blue:s=160x96:r={rate}:d={seconds:.8f}",
               "-vf", filters, *options, *CLIP, target)
        return target

    def test_one_to_six_frames_warn_at_native_frame_times(self):
        for rate in (30, 60):
            cut = f"drawbox=color=green:t=fill:enable='gte(n,{2 * rate})'"
            before = self.clip("cut", rate, cut)
            for name, first, count, area in (
                ("one", rate + 1, 1, ""), ("two", rate + 1, 2, ""),
                ("three", rate + 1, 3, ""),
                ("six", rate + 1, 6, ""), ("box", rate + 1, 3, "x=30:y=20:w=40:h=30:"),
                ("start", 0, 3, ""), ("end", int(3.5 * rate) - 3, 3, ""),
                ("at-cut", 2 * rate, 3, ""),
            ):
                with self.subTest(rate=rate, name=name):
                    flash = f"drawbox={area}color=magenta:t=fill:enable='between(n,{first},{first + count - 1})'"
                    after = self.clip(name, rate, f"{cut},{flash}")
                    self.assert_flash(before, after, first / rate, (first + count) / rate)

    def test_the_picture_shows_the_flash_itself(self):
        for rate in (30, 60):
            for first in (rate + 1, rate + 2, rate + 3):
                with self.subTest(rate=rate, first=first):
                    clip = self.clip(f"seen{first}", rate, f"drawbox=color=white:t=fill:enable='eq(n,{first})'")
                    video = {"path": clip, "seconds": 3.5, "starts": [number / rate for number in range(int(3.5 * rate))]}
                    flash = {"id": "short_flash", "level": "WARN", "stretches": [[first / rate, (first + 1) / rate]]}
                    moment, = pictures.choose_moments([flash], video, video)
                    picture, = pictures.grab(video, moment.at, (160, 96))
                    self.assertGreater(min(picture), 200)

    def test_a_flash_does_not_hide_another_change_or_count_as_one(self):
        before = self.clip("nothing", 30, "null")
        for name, more, titles in (("alone", "", 1), ("and-a-box", ",drawbox=color=green:t=fill:enable='gte(t,2.5)'", 2)):
            for first in (30, 37):  # 37 is a picture that the search for other changes looks at
                with self.subTest(name=name, first=first):
                    after = self.clip(f"{name}{first}", 30, f"drawbox=color=white:t=fill:enable='eq(n,{first})'{more}")
                    report = json.loads(self.command(before, after, "--json").stdout)
                    self.assertEqual(["short_flash"], [p["id"] for p in report["new_problems"]])
                    self.assertEqual(titles, len(report["moments"]), report["moments"])

    def test_a_moved_cut_or_shared_flash_does_not_warn(self):
        before = self.clip("cut", 30, "drawbox=color=green:t=fill:enable='gte(n,60)'")
        moved = self.clip("moved-cut", 30, "drawbox=color=green:t=fill:enable='gte(n,63)'")
        self.assertEqual(self.warning(before, moved), [])
        flash = "drawbox=color=white:t=fill:enable='between(n,60,62)'"
        before = self.clip("shared-flash", 30, flash)
        after = self.clip("moved-flash", 30, "drawbox=color=white:t=fill:enable='between(n,61,63)'")
        self.assertEqual(self.warning(before, after), [])

    def test_shared_flash_can_move_by_the_allowed_length_change(self):
        for rate, shift in ((30, 7), (40, 10)):
            with self.subTest(rate=rate, shift=shift):
                first = rate + 8
                before = self.clip("before-length-change", rate,
                                   f"drawbox=color=white:t=fill:enable='eq(n,{first})'", frames=4 * rate)
                after = self.clip("after-length-change", rate,
                                  f"drawbox=color=white:t=fill:enable='eq(n,{first + shift})'",
                                  frames=4 * rate + shift)
                self.assertEqual(self.warning(before, after), [])

    def test_changing_glitch_is_reported_as_one_interval(self):
        before = self.clip("ordinary", 30, "null")
        layers = (
            ("multicolour", (("", "white"), ("", "red"), ("", "white"))),
            ("animated-box", tuple((f"x={i * 40}:y=20:w=40:h=30:", "white") for i in range(3))),
        )
        for name, pictures in layers:
            with self.subTest(name=name):
                glitch = ",".join(f"drawbox={area}color={colour}:t=fill:enable='eq(n,{38 + i})'"
                                  for i, (area, colour) in enumerate(pictures))
                after = self.clip(name, 30, glitch)
                self.assert_flash(before, after, 38 / 30, 41 / 30)

    def test_eighteen_frames_at_120_fps_are_still_short(self):
        before = self.clip("ordinary", 120, "null")
        after = self.clip("short", 120, "drawbox=color=white:t=fill:enable='between(n,150,167)'")
        self.assert_flash(before, after, 150 / 120, 168 / 120)

    def test_variable_rate_last_flash_uses_the_video_end(self):
        help_text = subprocess.run(["ffmpeg", "-h", "full"], capture_output=True, text=True, check=True).stdout
        sync = "-fps_mode" if "-fps_mode" in help_text else "-vsync"
        options = (sync, "vfr", "-enc_time_base", "1:30")
        gap = "select='not(between(n,98,106))'"
        before = self.clip("vfr-before", 30, gap, frames=108, options=options)
        flash = "drawbox=color=white:t=fill:enable='eq(n,107)'"
        after = self.clip("vfr-last", 30, f"{flash},{gap}", frames=108, options=options)
        self.assert_flash(before, after, 107 / 30, 108 / 30)

    def test_flash_between_matching_pictures_in_an_edited_scene(self):
        before = self.clip("original", 30, "null")
        redesign = "drawbox=color=0x366722:t=fill"
        flash = "drawbox=color=magenta:t=fill:enable='between(n,38,40)'"
        after = self.clip("redesigned", 30, f"{redesign},{flash}")
        self.assert_flash(before, after, 38 / 30, 41 / 30)

    def test_repeated_insert_is_quiet_with_or_without_an_edited_scene(self):
        color = "drawbox=color=0x366722:t=fill"
        unedited = self.clip("plain", 30, color)
        edited = self.clip("different", 30, "null")
        blink = "drawbox=color=white:t=fill:enable='between(n,38,40)+between(n,57,59)'"
        after = self.clip("repeat", 30, f"{color},{blink}")
        for before in (unedited, edited):
            with self.subTest(before=before):
                self.assertEqual(self.warning(before, after), [])

    def test_two_pulse_rapid_blink_in_edited_scene_does_not_warn(self):
        # In A B A B A (1f or 2f pulses with <= 0.2s gap), the normal background between the
        # two repeated pulses must not trigger a false warning.
        before = self.clip("rapid-old", 30, "null")
        for name, enable in (
            ("rapid-1f", "eq(n,30)+eq(n,32)"),
            ("rapid-2f", "between(n,30,31)+between(n,34,35)"),
        ):
            with self.subTest(name=name):
                after = self.clip(
                    name, 30,
                    f"drawbox=color=0x366722:t=fill,drawbox=color=white:t=fill:enable='{enable}'",
                )
                self.assertEqual(self.warning(before, after), [])

    def test_localized_single_frame_logo_dropout_warns_in_unedited_and_edited_scenes(self):
        # A small ~2.5% logo disappears for a single frame and returns immediately.
        logo = "drawbox=x=24:y=36:w=22:h=22:color=0xd0d0d0:t=fill"
        logo_dropped = "drawbox=x=24:y=36:w=22:h=22:color=0xd0d0d0:t=fill:enable='not(eq(n,45))'"
        base_unedited = self.clip("logo-unedited", 30, f"drawbox=color=black:t=fill,{logo}")
        base_edited = self.clip("logo-edited", 30, "drawbox=color=0x203040:t=fill")
        dropped = self.clip("logo-dropped", 30, f"drawbox=color=black:t=fill,{logo_dropped}")
        for before in (base_unedited, base_edited):
            with self.subTest(before=before):
                self.assert_flash(before, dropped, 45 / 30, 46 / 30)

    def test_brief_layout_shift_does_not_warn(self):
        # A bright title bar shifts down by 3 pixels (~3% of frame height) for one frame, like a flex-wrap bounce.
        before = self.clip("layout-before", 30, "drawbox=color=0x101018:t=fill,drawbox=x=12:y=16:w=90:h=8:color=white:t=fill")
        after = self.clip(
            "layout-shift", 30,
            "drawbox=color=0x141824:t=fill,"
            "drawbox=x=12:y=16:w=90:h=8:color=white:t=fill:enable='not(eq(n,30))',"
            "drawbox=x=12:y=19:w=90:h=8:color=white:t=fill:enable='eq(n,30)'",
        )
        self.assertEqual(self.warning(before, after), [])


class SimilarMoment(unittest.TestCase):
    def test_a_nearby_old_blink_in_a_different_palette_vetoes_the_new_path(self):
        def pictures(background, foreground, start):
            a = grid_frame((background, 128, 128))
            b = grid_frame((background, 128, 128), [(4, 10, 4, 10, foreground, 128, 128)])
            return tuple(i / 30 for i in range(48)), tuple(b if i in (start, start + 1) else a for i in range(48))

        new = pictures(140, 220, 24)
        near_old = pictures(16, 80, 21)
        distant_old = pictures(16, 80, 8)
        self.assertEqual(find(near_old, new, .25, 1.6), [])
        self.assertEqual(find(distant_old, new, .25, 1.6), [[24 / 30, 26 / 30]])

    def test_the_same_insert_nearby_in_the_old_video_vetoes_the_new_path(self):
        times = tuple(i / 30 for i in range(48))
        insert = grid_frame((140, 128, 128), [(4, 10, 4, 10, 220, 128, 128)])
        old_bg = grid_frame((16, 128, 128))
        new_bg = grid_frame((140, 128, 128))
        old = tuple(insert if i == 21 else old_bg for i in range(48))
        new = tuple(insert if i in (24, 25) else new_bg for i in range(48))
        self.assertEqual(find((times, old), (times, new), .25, 1.6), [])

    def test_one_cell_shift_is_suppressed_while_localized_dropout_is_caught(self):
        times = tuple(i / 30 for i in range(48))
        old_bg = grid_frame((24, 128, 128))
        # A wide 2-row banner shifting down by 1 cell for one frame should not trigger.
        banner_up = grid_frame((24, 128, 128), [(4, 6, 2, 16, 150, 128, 128)])
        banner_down = grid_frame((24, 128, 128), [(5, 7, 2, 16, 150, 128, 128)])
        shifted = tuple(banner_down if i == 20 else banner_up for i in range(48))
        self.assertEqual(find((times, (old_bg,) * 48), (times, shifted), .25, 1.6), [])
        # A 3x3 localized icon disappearing for one frame must trigger cleanly.
        with_logo = grid_frame((24, 128, 128), [(8, 11, 4, 7, 120, 128, 128)])
        dropped = tuple(old_bg if i == 20 else with_logo for i in range(48))
        self.assertEqual(len(with_logo), FRAME_SIZE)
        self.assertEqual(find((times, (with_logo,) * 48), (times, dropped), .25, 1.6), [[20 / 30, 21 / 30]])

    def test_sandwiched_background_between_two_repeated_pulses_is_suppressed(self):
        times = tuple(i / 30 for i in range(48))
        old_bg = grid_frame((30, 128, 128))
        new_bg = grid_frame((120, 128, 128))
        pulse_b = grid_frame((220, 128, 128))
        pulse_c = grid_frame((120, 220, 40))
        # Rapid 1-frame and 2-frame A B A B A pulses stay quiet.
        ababa_1f = tuple(pulse_b if i in (20, 22) else new_bg for i in range(48))
        ababa_2f = tuple(pulse_b if i in (20, 21, 24, 25) else new_bg for i in range(48))
        self.assertEqual(find((times, (old_bg,) * 48), (times, ababa_1f), .25, 1.6), [])
        self.assertEqual(find((times, (old_bg,) * 48), (times, ababa_2f), .25, 1.6), [])
        # Two different glitches (A B A C A) are not repeats and still warn.
        abaca = tuple(pulse_b if i == 20 else pulse_c if i == 22 else new_bg for i in range(48))
        self.assertEqual(find((times, (old_bg,) * 48), (times, abaca), .25, 1.6), [[20 / 30, 21 / 30], [22 / 30, 23 / 30]])
