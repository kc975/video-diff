"""Tests of comparing what two videos sound like, with made-up music and voices."""
import math
import subprocess
import sys
import unittest
from array import array
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from tests.test_length_change import LengthCase  # noqa: E402
from tests.test_scene_align import CHART, INTRO, QUOTE, TITLE, ffmpeg  # noqa: E402
from video_diff import checker, compare, measure, sound  # noqa: E402

SCENES = [TITLE, CHART, QUOTE]
SECONDS = 8.5


def tune(notes, speed, bass):
    """Music: a melody of these notes (in Hz, `speed` of them a second), with two overtones, over a bass note that changes every two seconds."""
    note = "st(0," + "+".join(f"{hz}*eq(mod(floor(t*{speed}),{len(notes)}),{n})" for n, hz in enumerate(notes)) + ")"
    fade = f"exp(-3*mod(t*{speed},1)/{speed})"
    return (f"aevalsrc='{note};{fade}*(0.3*sin(2*PI*ld(0)*t)+0.12*sin(4*PI*ld(0)*t)+0.06*sin(6*PI*ld(0)*t))"
            f"+0.12*sin(2*PI*({bass}+20*mod(floor(t/2),3))*t)':s=44100:d={SECONDS}")


SOUNDS = {
    "music": tune((440, 554, 659, 880, 659, 554), 3, 110),
    "other": tune((294, 1175, 349, 784, 1568), 2, 70),
    # Bursts of noise at changing pitches, about as uneven as somebody talking
    "voice": f"anoisesrc=d={SECONDS}:c=pink:r=44100:seed=3:a=0.6,bandpass=f=500:w=400,"
             "volume='abs(sin(5*t)*sin(1.7*t+1))+0.02':eval=frame",
}


class SoundCase(LengthCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for name, source in SOUNDS.items():
            path = cls.folder / f"{name}.wav"
            ffmpeg("-f", "lavfi", "-i", source, "-ac", 2, path)
            heard = cls.lufs(path)  # make them all equally loud
            ffmpeg("-i", path, "-af", f"volume={-20 - heard:.2f}dB", path.with_name(f"{name}-20.wav"))

    @staticmethod
    def lufs(path):
        report = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                                capture_output=True, text=True).stderr
        return float(report.rsplit("I:", 1)[1].split()[0])

    def film(self, what, *words, change="anull", scenes=SCENES, ending="mp4"):
        """The path of a video with this sound after this change, saved with these options for ffmpeg."""
        key = "film", what, words, change, repr(scenes), ending
        if key not in self.made:
            self.made[key] = self.folder / f"film-{len(self.made)}.{ending}"
            graph = change if "[" in change else f"[1:a]{change}[a]"
            ffmpeg("-i", self.video(scenes), "-i", self.folder / f"{what}-20.wav", "-filter_complex", graph, "-map", "0:v", "-map", "[a]",
                   "-c:v", "copy", *(words or ("-c:a", "aac", "-b:a", "160k")), "-t", SECONDS, self.made[key])
        return self.made[key]

    def ids(self, data, group="new_problems"):
        return [problem["id"] for problem in data[group]]


class SavedAgain(SoundCase):
    """The same sound in another file has to stay quiet, or nobody trusts the rest."""
    WAYS = {"aac 64k": ("-c:a", "aac", "-b:a", "64k"), "aac 128k": ("-c:a", "aac", "-b:a", "128k"),
            "mp3 128k": ("-c:a", "libmp3lame", "-b:a", "128k"), "mp3 64k": ("-c:a", "libmp3lame", "-b:a", "64k"),
            "one channel at 48k": ("-ac", "1", "-c:a", "aac", "-b:a", "48k"), "22 kHz": ("-ar", "22050", "-c:a", "aac", "-b:a", "64k")}

    def test_the_same_sound_saved_again_is_no_change(self):
        for what in SOUNDS:
            old = self.film(what)
            for name, words in self.WAYS.items():
                with self.subTest(f"{what} as {name}"):
                    data, comment, html, printed = self.compare(old, self.film(what, *words))
                    self.assertEqual(("ok", "Nothing got worse."), (data["status"], data["verdict"]))
                    self.assertEqual((True, False, []), tuple(data["audio"][key] for key in ("compared", "changed", "times")))
                    self.assertEqual([], html.having("card"))

    def test_saved_twice(self):
        again = self.folder / "again.mp4"
        ffmpeg("-i", self.film("music", *self.WAYS["mp3 64k"]), "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", again)
        self.assertEqual("Nothing got worse.", self.compare(self.film("music"), again)[0]["verdict"])

    def test_a_little_louder_or_quieter_is_no_change(self):
        for change in ("volume=-4dB", "volume=4dB"):
            data, *_ = self.compare(self.film("music"), self.film("music", change=change))
            self.assertEqual(("ok", False), (data["status"], data["audio"]["changed"]))
            self.assertAlmostEqual(4, abs(data["audio"]["new_lufs"] - data["audio"]["old_lufs"]), delta=0.3)

    def test_a_sound_that_is_hardly_there(self):
        """From -55 to -70 LUFS is a big change on paper, and nobody hears it."""
        faint, fainter = (self.film("music", change=f"volume={by}dB") for by in (-35, -50))
        for old, new in ((faint, fainter), (fainter, faint)):
            data, *_ = self.compare(old, new)
            self.assertEqual(([], False, False), (self.ids(data), data["audio"]["compared"], data["audio"]["changed"]))
            self.assertEqual("one of the videos has no sound that you can hear", data["audio"]["why"])


class Loudness(SoundCase):
    def test_8_db_quieter(self):
        data, comment, html, printed = self.compare(self.film("music", change="volume=5dB"), self.film("music", change="volume=-3dB"))
        self.assertEqual(("warn", ["audio_loudness"]), (data["status"], self.ids(data)))
        problem, = data["new_problems"]
        self.assertRegex(problem["text"], r"^the sound is (7\.9|8\.[01]) dB quieter than before \(-\d\d\.\d LUFS \u2192 -\d\d\.\d LUFS\)$")
        self.assertAlmostEqual(-8, data["audio"]["new_lufs"] - data["audio"]["old_lufs"], delta=0.3)
        self.assertFalse(data["audio"]["changed"], "it is the same music")
        for text in (data["verdict"], comment, printed, html.words):
            self.assertIn(problem["text"][:20], text)
            self.assertIn("LUFS \u2192", text)
        self.assertIn(f"Loudness: {data['audio']['old_lufs']:.1f} LUFS before, {data['audio']['new_lufs']:.1f} LUFS after.", comment)
        self.assertEqual(1, len(html.having("card")))

    def test_8_db_louder(self):
        data, *_ = self.compare(self.film("music", change="volume=-3dB"), self.film("music", change="volume=5dB"))
        self.assertEqual(("warn", ["audio_loudness"], False), (data["status"], self.ids(data), data["audio"]["changed"]))
        self.assertRegex(data["new_problems"][0]["text"], r"^the sound is (7\.9|8\.[01]) dB louder than before")

    def test_much_too_quiet_is_one_problem_and_not_two(self):
        data, *_ = self.compare(self.film("music"), self.film("music", change="volume=-18dB"))
        self.assertEqual(["quiet"], self.ids(data))
        self.assertRegex(data["new_problems"][0]["text"], r"dB quieter than before \(-\d\d\.\d LUFS \u2192 -\d\d\.\d LUFS\)$")

    def test_turning_up_a_sound_that_was_too_quiet_is_a_fix(self):
        data, *_ = self.compare(self.film("music", change="volume=-18dB"), self.film("music"))
        self.assertEqual(("ok", [], ["quiet"]), (data["status"], self.ids(data), self.ids(data, "fixed_problems")))
        self.assertRegex(data["verdict"], r"^Nothing got worse\. No longer a problem: the sound is very quiet, now 1[78]\.\d dB louder than before "
                                          r"\(-\d\d\.\d LUFS \u2192 -\d\d\.\d LUFS\)\.$")

    def test_a_lost_track_is_only_a_lost_track(self):
        data, *_ = self.compare(self.film("music"), self.video(SCENES), code=1)
        self.assertEqual((["no_audio"], None, False), (self.ids(data), data["audio"]["new_lufs"], data["audio"]["changed"]))


class OtherSound(SoundCase):
    def assert_changed(self, says, old, new):
        """Nothing broke, so it stays green, but every place has to say what to listen for."""
        data, comment, html, printed = self.compare(old, new)
        self.assertEqual(("changed", 0, []), (data["status"], data["exit_code"], data["new_problems"]))
        self.assertTrue(data["audio"]["changed"])
        for text in (data["verdict"], comment, printed, html.words):
            self.assertIn(says, text)
            self.assertNotIn("Nothing got worse", text)
        self.assertIn("listen to it once", data["verdict"])
        self.assertEqual(1, len(html.having("card")))
        self.assertTrue(html.having("pin"))
        return data["audio"]

    def test_other_music_that_is_just_as_loud(self):
        for old, new in (("music", "other"), ("other", "music"), ("music", "voice")):
            with self.subTest(f"{old} to {new}"):
                found = self.assert_changed("The sound changed, nearly all of it", self.film(old), self.film(new))
                self.assertLess(abs(found["old_lufs"] - found["new_lufs"]), 1)
                self.assertEqual((True, 0), (found["all"], found["later_by"]))

    def test_the_same_sound_0_4_seconds_later(self):
        for what in SOUNDS:
            with self.subTest(what):
                found = self.assert_changed("The sound changed: it comes 0.4s later than before",
                                            self.film(what), self.film(what, change="adelay=400:all=1"))
                self.assertEqual((0.4, []), (found["later_by"], found["times"]))

    def test_the_same_sound_0_4_seconds_earlier(self):
        early = self.film("music", change="atrim=start=0.4,asetpts=PTS-STARTPTS,apad=pad_dur=0.4")
        self.assertEqual(-0.4, self.assert_changed("The sound changed: it comes 0.4s earlier than before", self.film("music"), early)["later_by"])

    def test_other_music_for_two_seconds(self):
        ffmpeg("-i", self.folder / "music-20.wav", "-i", self.folder / "other-20.wav", "-filter_complex",
               "[0]volume=0:enable='between(t,3,5)'[was];[1]volume=0:enable='not(between(t,3,5))'[now];"
               "[was][now]amix=inputs=2:duration=first,volume=2", self.folder / "part-20.wav")
        found = self.assert_changed("The sound changed from 0:0", self.film("music"), self.film("part"))
        (start, end), = found["times"]
        self.assertAlmostEqual(3, start, delta=0.5)
        self.assertAlmostEqual(5, end, delta=0.5)
        self.assertFalse(found["all"])

    def test_other_music_that_is_also_much_louder(self):
        data, *_ = self.compare(self.film("music", change="volume=-3dB"), self.film("other", change="volume=5dB"))
        self.assertEqual(("warn", ["audio_loudness"], True), (data["status"], self.ids(data), data["audio"]["changed"]))
        self.assertIn("What you hear changed too, nearly all of it, so listen to it once.", data["verdict"])

    def test_other_music_and_another_picture(self):
        data, comment, html, _ = self.compare(self.film("music"), self.film("other", scenes=[TITLE, (CHART[0], CHART[1], ()), QUOTE]))
        self.assertEqual(("changed", []), (data["status"], data["new_problems"]))
        for text in (data["verdict"], comment):
            self.assertIn("The video looks different", text)
            self.assertIn("What you hear changed too, nearly all of it, so listen to it once.", text)
        self.assertEqual(2, len(html.having("card")))

    def test_a_new_pause_is_only_a_pause(self):
        data, *_ = self.compare(self.film("music"), self.film("music", change="volume=0:enable='between(t,3,6)'"))
        self.assertEqual((["silence"], False, []), (self.ids(data), data["audio"]["changed"], data["audio"]["times"]))

    def test_a_steady_sound_that_lasts_longer_did_not_move(self):
        """Its second half is the same as its first half, but that does not mean that the first half came later."""
        hum = f"[1:a]volume=0[x];sine=f=300:d={SECONDS},volume=-3dB{{}}[y];[x][y]amix=inputs=2:duration=first[a]"
        short, long = (self.film("music", change=hum.format(cut)) for cut in (",volume=0:enable='gt(t,4.2)'", ""))
        data, *_ = self.compare(short, long)
        self.assertEqual(("ok", ["silence"], False, 0), (data["status"], self.ids(data, "fixed_problems"), data["audio"]["changed"], data["audio"]["later_by"]))

    def test_late_sound_that_makes_the_file_longer_is_still_caught(self):
        """Delaying the audio without trimming pads the container duration, while the picture keeps its length."""
        delayed = self.folder / "delayed-longer.mp4"
        ffmpeg("-i", self.video(SCENES), "-i", self.folder / "music-20.wav", "-filter_complex", "[1:a]adelay=400:all=1[a]",
               "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", delayed)
        found = self.assert_changed("The sound changed: it comes 0.4s later than before", self.film("music"), delayed)
        self.assertEqual((0.4, []), (found["later_by"], found["times"]))

    def test_near_silence_drop_is_a_warning(self):
        """A sudden drop to almost silent can still have brief peaks above -40 dB, so silencedetect misses it."""
        dropped = self.film("music", change="volume=0.05:enable='between(t,2,5)'")
        data, comment, html, printed = self.compare(self.film("music"), dropped)
        self.assertEqual(("warn", ["almost_silent"], True, False), (data["status"], self.ids(data), data["audio"]["compared"], data["audio"]["changed"]))
        for text in (data["verdict"], comment, printed, html.words):
            self.assertIn("the sound is almost silent from 0:0", text)
        self.assertEqual(1, len(html.having("card")))

    def test_other_sound_after_a_length_change_is_still_caught(self):
        data, comment, html, printed = self.compare(self.film("music"), self.with_sound([INTRO] + SCENES))
        self.assertEqual((True, "", True), tuple(data["audio"][key] for key in ("compared", "why", "changed")))
        for text in (data["verdict"], comment, printed, html.words):
            self.assertIn("What you hear changed too", text)
            self.assertIn("listen to it once", text)

    def test_same_sound_after_a_length_change_is_no_audio_change(self):
        intro = self.folder / "intro-sound.mp4"
        ffmpeg("-i", self.video([INTRO]), "-f", "lavfi", "-i", "sine=f=220:r=44100:d=2", "-af", "volume=-20dB",
               "-c:v", "copy", "-c:a", "aac", "-ac", "2", "-ar", "44100", intro)
        extended = self.folder / "music-with-intro.mp4"
        ffmpeg("-i", intro, "-i", self.film("music"), "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
               "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "160k", extended)
        data, comment, *_ = self.compare(self.film("music"), extended)
        self.assertEqual((True, "", False), tuple(data["audio"][key] for key in ("compared", "why", "changed")))
        self.assertNotIn("sound changed", data["verdict"])
        self.assertNotIn("sound was not compared", comment)

    def test_uncomparable_length_change_says_sound_was_not_compared(self):
        from video_diff import cli, scene_align
        with mock.patch.object(cli, "align_videos", side_effect=scene_align.CannotAlign("ffmpeg took longer than 600 seconds")):
            data, comment, html, printed = self.compare(self.film("music"), self.with_sound([INTRO] + SCENES))
        self.assertEqual((False, "the length changed", False), tuple(data["audio"][key] for key in ("compared", "why", "changed")))
        for text in (data["verdict"], printed, html.words):
            self.assertIn("The sound was not compared (length changed), so listen to it once.", text)
        self.assertIn("The sound was not compared \\(length changed\\), so listen to it once.", comment)


class TheNumbers(unittest.TestCase):
    def rows(self, steps, start=0):
        """Made-up strengths that look different at any two moments."""
        return array("f", (abs(math.sin(0.37 * step * (band + 1)) + math.sin(1.3 * step + band * band)) + 0.1
                           for step in range(start, start + steps) for band in range(sound.BANDS)))

    def heard(self, rows, lufs=-16.0):
        return {"checks": [{"id": "loudness", "data": {} if lufs is None else {"lufs": lufs}}], "sound": rows}

    def test_every_shift_up_to_the_limit_is_found(self):
        for steps in (200, 3000):  # 10 seconds, and long enough to only try some parts
            rows = self.rows(steps + 200)
            for shift in (-80, -8, 5, 8, 100):
                with self.subTest(steps=steps, shift=shift):
                    if abs(shift) > steps / 2:
                        continue
                    old = rows[100 * sound.BANDS:(100 + steps) * sound.BANDS]
                    new = rows[(100 - shift) * sound.BANDS:(100 - shift + steps) * sound.BANDS]
                    self.assertEqual(shift, sound.find_shift(old, new))

    def test_a_change_in_volume_alone_is_no_other_sound(self):
        rows = self.rows(200)
        self.assertEqual([], sound.changed_parts(rows, array("f", (value * 0.3 for value in rows)))[0])

    def test_no_numbers_and_short_sounds_are_not_compared(self):
        rows = self.rows(200)
        for old, new, why in ((self.heard(rows), self.heard(array("f")), "could not be split"), (self.heard(rows, None), self.heard(rows), "can hear"),
                              (self.heard(rows, -60), self.heard(rows), "can hear"), (self.heard(rows[:50]), self.heard(rows[:50]), "too short"),
                              ({"checks": []}, self.heard(rows), "can hear")):
            found = sound.compare(old, new, False)
            self.assertEqual((False, False), (found["compared"], found["changed"]))
            self.assertIn(why, found["why"])

    def test_only_a_big_change_in_loudness_is_named(self):
        for was, now, says in ((-14.2, -22.5, "8.3 dB quieter than before (-14.2 LUFS \u2192 -22.5 LUFS)"), (-22, -16, "6.0 dB louder"), (-16, -21.9, ""),
                               (-44, -60, ""), (-60, -40, ""), (-60, -30, "30.0 dB louder"), (None, -16, ""), (-16, None, "")):
            text = sound.how_much(self.heard(None, was), self.heard(None, now))
            self.assertTrue(text.startswith(says) if says else not text, (was, now, text))


def rows(seconds, *parts):
    """Made-up bands with all sound in the lowest one. parts: (start, end, dB, or None for nothing), and later ones win."""
    levels = [None] * round(seconds / sound.STEP)
    for start, end, db in parts:
        levels[round(start / sound.STEP):round(end / sound.STEP)] = [db] * (round(end / sound.STEP) - round(start / sound.STEP))
    return array("f", (value for db in levels for value in [0.0 if db is None else 10 ** (db / 30)] + [0.0] * (sound.BANDS - 1)))


def measured(lufs=-16.0, peak=-3.0, mean=-20.0, silent=(), top=0, heard=None, seconds=20.0):
    """A video with these numbers for its sound."""
    found = checker.sound_results((mean, peak, lufs, [list(gap) for gap in silent], top))
    checks = [dict(zip(("id", "name", "status", "detail", "data"), result)) for result in found]
    return {"seconds": seconds, "width": 180, "height": 320, "ratio": 0.5625, "checks": checks, "sound": heard,
            "problems": measure.problems_in(checks, seconds, [])}


class AlreadyLikeThat(unittest.TestCase):
    """Saving a video again can push a number just over a limit. Only that is left out, never a real fault."""

    def new(self, old, new):
        return [problem["id"] for problem in compare.compare(old, new)["new"]]

    def test_a_peak_that_was_already_at_the_top_is_not_new(self):
        self.assertEqual(self.new(measured(-14, -0.2, top=310), measured(-14, 0.0, top=427)), [])

    def test_new_distortion_is_a_problem_at_any_loudness(self):
        for case, old, new in (("no limiter any more", measured(-14, -1.0), measured(-14, 0.0, top=9000)),
                               ("one loud moment", measured(-16, -0.8, top=4), measured(-15.6, 0.0, top=600)),
                               ("quieter as a whole", measured(-16, -0.8, top=4), measured(-21, 0.0, top=9)),
                               ("much louder", measured(-16, -0.2, top=300), measured(-12, 0.0, top=500)),
                               ("a longer video", measured(-16, -0.2, top=300), measured(-15.8, 0.0, top=500, seconds=30.0))):
            with self.subTest(case):
                self.assertEqual(self.new(old, new), ["clipping"])

    def test_a_faint_part_saved_again_is_no_new_silence(self):
        old = measured(heard=rows(20, (0, 20, -15), (5, 10, -46)))
        new = measured(heard=rows(20, (0, 20, -15), (5, 10, -47)), silent=[(5, 10)])
        self.assertEqual(self.new(old, new), [])

    def test_music_lost_between_loud_words_is_a_new_silence(self):
        def talk(db):
            heard = rows(20, (0, 20, -15), (2.05, 3.05, db))
            for step in (40, 61):  # the loud words end and start inside these steps
                heard[step * sound.BANDS] = 10 ** (-15 / 30)
            return heard
        self.assertEqual(self.new(measured(heard=talk(-35)), measured(heard=talk(-50), silent=[(2.03, 3.07)])), ["silence"])

    def test_a_short_word_lost_in_a_long_pause_is_a_new_silence(self):
        old = measured(heard=rows(30, (0, 30, -15), (5, 17, -45), (10, 10.5, -32)), seconds=30.0)
        new = measured(heard=rows(30, (0, 30, -15), (5, 17, -45)), silent=[(5, 17)], seconds=30.0)
        self.assertEqual(self.new(old, new), ["silence"])

    def test_sound_that_could_not_be_measured_is_not_called_quiet(self):
        nothing = rows(20, (0, 20, -15), (5, 10, None))
        self.assertEqual(self.new(measured(heard=nothing), measured(heard=nothing, silent=[(5, 10)])), ["silence"])

    def test_a_very_quiet_sound_that_is_gone(self):
        quiet, empty = measured(-50, -20, mean=-75), measured(None, -91.0, mean=-91.0)
        checks = [dict(zip(("id", "name", "status", "detail", "data"), result)) for result in checker.sound_results(None)]
        no_track = {**quiet, "checks": checks, "problems": measure.problems_in(checks, 20.0, [])}
        for new in (empty, no_track):
            found = compare.compare(quiet, new)["new"]
            self.assertEqual([(p["id"], p["level"], p["text"]) for p in found],
                             [("no_audio", "WARN", "the sound is gone. It was very quiet before")])
        self.assertEqual(self.new(empty, no_track), [])
        self.assertEqual(self.new(quiet, quiet), [])


class WithoutBands(SoundCase):
    def test_a_sound_that_ffmpeg_cannot_split_is_still_checked(self):
        film = self.film("music")
        whole = measure.measure(film)
        with mock.patch.object(checker, "band_job", return_value="no_such_filter"):
            checked = measure.measure(film)
        self.assertEqual(sound.lufs(whole), sound.lufs(checked))
        self.assertTrue(whole["sound"])
        self.assertFalse(checked["sound"])
        result = compare.judge(whole, checked)
        self.assertEqual("ok", result["status"])
        self.assertIn("The sound was not compared (could not be split into bands), so listen to it once.", result["verdict"])


if __name__ == "__main__":
    unittest.main()
