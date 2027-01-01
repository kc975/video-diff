---
name: video-diff
description: "Compares two renders of the same video and reports what broke: black scenes, lost or changed sound, black bars, frozen picture, brief flashes, cut-off files, changed size. Use after editing code that makes a video (Remotion, HyperFrames, OpenMontage, Manim, MoviePy, ffmpeg scripts), before saying the change is done, or when the user asks 'did I break the video?', 'compare these two videos' or 'what changed in this render?'. Needs a video from before the change and one from after it. Not for judging a single video or for editing videos."
license: MIT
compatibility: Requires Python 3.9+ and ffmpeg (including ffprobe) on the PATH. No network access or API keys needed.
---

# video-diff

Run this after changing code that makes a video. A render that finishes without an error can still be black, silent or cut off.

```bash
video-diff old.mp4 new.mp4 --json --page
```

It prints the result as JSON, and saves `video-diff.json`, `before-after.html` and pictures in `video-diff-out`.

## Steps

1. **Before you edit, keep the old video.** Copy the current render somewhere safe, such as `old.mp4` in a temporary folder. If there is none, render the unchanged code first. If you already edited the code, render the last commit in a separate checkout. Don't undo the user's changes to get it.
2. Make the change and render again, with the same settings.
   Two comparisons at the same time each need their own `--out` folder. On Mac and Linux the second one stops if they share one. On Windows there is no warning.
3. Compare with the command above. If the command is not installed, run it from this skill's folder with full paths to the videos, and `--out` set to a folder in the user's project:

   ```bash
   python3 -m video_diff /full/path/old.mp4 /full/path/new.mp4 --json --page --out /full/path/video-diff-out
   ```

   If there is no old video and you can't make one, check the new one on its own with `video-diff --new new.mp4 --json`.

4. Act on `status`. With `warn` and `fail`, open the files in `pictures` too: a scene can have changed at the same time as the sound:

   | `status` | Exit code | What to do |
   |---|---|---|
   | `ok` | 0 | Say that no new problem and no change was found, and mention any `older_problems`. If the change was meant to be visible, find out why it isn't |
   | `changed` | 0 | Open every file in `pictures` and look. Is each difference what the user asked for? If the length changed, check that this is intended too, and read `scene_alignment`. If `audio.changed` is true, ask the user to listen to it, unless they wanted other sound |
   | `warn` | 0 | Look at `new_problems`. Fix it, or tell the user why it is on purpose |
   | `fail` | 1 | Something in `new_problems` broke. Use its `times` and `fix`, repair the code, render and compare again |
   | `first_run` | 0 | There was no old video, so nothing was compared. Say so |
   | `error` | 2 | Nothing was checked. Read `error`. Never report this as a pass |

   Exit code 130, 143 or 129 means that it was stopped halfway. Then there is no result.

5. Tell the user the `verdict`, and the path to `before-after.html` inside `out`, which plays both videos side by side.

## Reading video-diff.json

```json
{
  "video_diff": "0.2.0",
  "status": "fail",
  "exit_code": 1,
  "verdict": "This change broke the video: the picture is black from 0:05.0 to 0:07.5.",
  "note": "",
  "error": null,
  "old": {"file": "old.mp4", "seconds": 15.0, "width": 1080, "height": 1920, "fps": 30.0},
  "new": {"file": "new.mp4", "seconds": 15.0, "width": 1080, "height": 1920, "fps": 30.0},
  "new_problems": [
    {
      "id": "black",
      "level": "FAIL",
      "text": "the picture is black from 0:05.0 to 0:07.5",
      "fix": "Check that the scene's images and clips exist and load before rendering.",
      "times": [[5.0, 7.5]]
    }
  ],
  "fixed_problems": [],
  "older_problems": [],
  "moments": [{"at": 6.25, "title": "Black 0:05.0 - 0:07.5", "kind": "problem", "old_at": 6.25, "new_at": 6.25}],
  "scene_alignment": null,
  "audio": {"compared": true, "why": "", "changed": false, "old_lufs": -16.0, "new_lufs": -16.1, "later_by": 0.0, "times": [], "all": false},
  "pictures": ["before-after-1.jpg"],
  "page": "before-after.html",
  "comment": null,
  "out": "video-diff-out"
}
```

Every result has all of these fields, also when something went wrong. Then the lists are empty, `verdict` and `error` give the reason, `note` is empty, and `old`, `new`, `audio` and the file names are `null`.

- Read `status` first, then `new_problems`. Those are the ones this change caused.
- `times` is a list of `[start, end]` in seconds, and `at` is in seconds too. Use them to find the scene in the code. `times` can be empty when a problem has no single place, such as missing sound.
- `level` is `FAIL` or `WARN`. `fix` is `null` if there is no standard advice.
- `short_flash` is a `WARN` for a picture of up to about 0.2 seconds that only the new video has, such as one blank frame or a missing logo. It is not checked if the picture length or shape changed, or in videos over 10 minutes. No `short_flash` does not prove that nothing flashed.
- `frozen` can also list several shots under 4 seconds that stopped moving. In a video that was already mostly still, such as slides, it is only noticed if the length stayed the same and every animation is gone.
- `note` is one more sentence that the user should hear, or empty. It says why there was nothing to compare with, or that the scenes could not be lined up.
- `error` is the reason if `status` is `error`, and `null` in every other case. With `error`, both `old` and `new` are `null`, also if only one video was bad.
- `fps` is the frame rate, or `null` if the file does not say. If it changed, a few cuts can land one frame later. Then `status` can be `changed` with no real edit, so look at the pictures.
- `kind` is `problem`, `changed`, `added` or `removed`. `old_at` and `new_at` are where to look in each video, and `at` is the place in the new one. `old_at` or `new_at` is `null` if that video doesn't have the scene. `old_at` is also `null` if nobody knows for sure where it was, and `note` says so. Then the old video may well have the scene.
- `audio` says what happened to the sound, and is `null` if there was no old video:
  - `old_lufs` and `new_lufs` are how loud each video is. They are `null` without any sound. A difference of 6 dB or more is also in `new_problems`, as `audio_loudness` or as part of `quiet` or `clipping`, unless it fixed a sound that was too quiet or too loud.
  - `changed` is true if it sounds different, such as other music or another voice. Then `later_by` is how many seconds later the same sound comes (negative if it is earlier), or `times` has the parts that are different. `all` is true if that is nearly all of it.
  - With `"compared": false`, only the loudness was compared, `why` says why (for example because the length changed), and when both videos have audible sound the `verdict` also says the sound was not compared. Don't report that as "the sound is the same".
- `older_problems` were there before the change. Mention them, but don't fix them unless asked.
- `pictures`, `page` and `comment` are file names inside the results folder. `page` and `comment` are `null` without `--page` and `--comment`.
- `out` is that folder, exactly as it was typed, so it can be a relative path. It is `null` if the command itself was wrong. Only the printed JSON has it, not the saved file.

### If the length changed

Then the scenes were lined up first, so a scene that only moved is not reported. `scene_alignment` says how:

```json
{
  "compared": true,
  "compared_seconds": 12.5,
  "summary": ["Added: a scene of 2.0s at 0:00.0 in the new video", "Changed: 0:07.0 before, 0:09.0 after (1.0% of the picture)"],
  "changes": [{"kind": "changed", "old_at": 6.998, "new_at": 8.998, "share": 0.0096, "box": [0.66, 0.72, 0.8, 0.79],
               "old_times": [5.5, 8.5], "new_times": [7.5, 10.5]}],
  "scenes": [{"kind": "same", "old_times": [0.0, 2.5], "new_times": [2.0, 4.5], "starts_later": 2.0, "lasts_longer": 0.0}]
}
```

- `compared_seconds` is how much of the longer video was compared, counted from its start. Only the first 20 minutes are. If that was not everything, `summary` says so, and the rest still has to be watched.
- `changes` has every change, and `moments` only the three clearest. In `changes`:
  - `share` is how much of the picture is different, from 0 to 1. It is always 1 for an added or removed scene.
  - `box` is left, top, right and bottom, as shares of the picture. It is `null` for an added or removed scene.
  - `old_times` and `new_times` are the start and end of the whole scene, in seconds. One of them is `null` if that video doesn't have it, and so is `old_at` or `new_at`.
- `scenes` has both videos from start to end. `kind` is `same`, `changed`, `added` or `removed`, with the same `null` rule for the times:
  - `starts_later` is how many seconds later the scene starts than before. It is negative if it starts earlier.
  - `lasts_longer` is how many seconds longer it is on screen. It is negative if it is shorter. Both are 0 if only one video has the scene.
- `scene_alignment` is `null` if the length is the same, or if the picture is broken. Fix that first and compare again. `old_at` in `moments` is still the right scene.
- With `"compared": false`, the scenes could not be lined up and `summary` says why. Don't report that as "nothing changed".
- "Timing only" means that no scene looks different. It can miss flashes under half a second, and words that were only visible in a part that was cut out. A scene that moved to another place is listed as removed and added.

## In a HyperFrames, Remotion, OpenMontage or Manim project

Render both videos with the same command, and only change the file name. Use the project's own render command if it has one.

| Tool | How to spot it | Render command |
|---|---|---|
| HyperFrames | `hyperframes` in `package.json`, or a `hyperframes.json` file | `npx hyperframes render . -o out/new.mp4`. Keep `-o`, or the file name changes every time |
| Remotion | `remotion` in `package.json` | `npx remotion render MyComp out/new.mp4`. `npx remotion compositions` lists the IDs |
| OpenMontage | A `remotion-composer` folder | In that folder: `npx remotion render src/index.tsx Explainer out/new.mp4 --props=FILE.json`. This covers the final render step only, so keep the script, voices and images the same |
| Manim | `from manim import` in a Python file | `manim -ql scenes/demo.py Demo`. It saves to `media/videos/demo/480p15/Demo.mp4` and overwrites the last one, so copy that first |

**Suggest the pull request check once**, after a comparison was useful and if the project is on GitHub without one: "video-diff can also check every pull request. Shall I add it?" If the user says yes, copy the recipe for their tool from "Check every pull request" in the [README](README.md) to `.github/workflows/video-diff.yml`. Tell them that:

- it renders twice for each pull request, which uses GitHub minutes in a private project
- it needs write access to save pictures on a branch and leave a comment
- the recipes worked on a Mac, but have not run on GitHub's machines yet

Don't add it without a yes. Keep `on: pull_request` and the `permissions` lines as they are.

## Rules

- **Compare with the video from before the whole task**, not with the last broken attempt.
- **Don't make a failure go away** by comparing with another file or trimming the video. If the user wanted the change, such as a new size, say that the failure is expected.
- **A pass is not proof that the video is good.** This can't notice a wrong caption, the wrong clip, or text that runs off the screen. It can say that the sound changed, but not whether that is the right music. Look at the pictures.
- The videos never leave the computer. Don't upload them anywhere unless the user asks.
