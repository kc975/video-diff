# video-diff

You changed the code that makes your video. Did the video break?

For videos you make with code, such as a product demo, a lesson or an ad. Give it the video from before your change and the one from after. It says what got worse.

```bash
video-diff old.mp4 new.mp4 --page
```

```text
❌ This change broke the video: the picture is black from 0:05.0 to 0:07.5.
   Try: Check that the scene's images and clips exist and load before rendering.
   Look at: 0:06.2 (black 0:05.0 - 0:07.5)
```

![The old video shows a heart at 6 seconds. The new one is black.](docs/example-black.jpg)

**More examples:** open [`docs/showcase.html`](docs/showcase.html) from a copy of this repository in your browser. It has four real results to click through. Every picture and message in it was made by the tool itself.

A "render" is the video file your code makes. Problems the old video already had are not reported as new. It looks for technical breakage, such as a black scene or lost sound. It does not check whether your words or facts are right. It runs on your computer with Python and ffmpeg: no AI, no account, no upload.

## Install

You need Python 3.9 or newer, and ffmpeg:

| System | Get ffmpeg with |
|---|---|
| Mac | `brew install ffmpeg` |
| Ubuntu or Debian | `sudo apt install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |

Then use one of these. `pipx` and `uv` keep the command apart from your other Python packages:

```bash
pipx install git+https://github.com/kc975/video-diff
```

```bash
uv tool install git+https://github.com/kc975/video-diff
```

```bash
pip install git+https://github.com/kc975/video-diff
```

**`error: externally-managed-environment`?** Python from Homebrew, Ubuntu or Debian does not let `pip` install into it. Use one of the first two, or `pip` inside a virtual environment.

There are no other packages to install. You can also skip all of this: clone this repository and run `python3 -m video_diff` inside it. Give it the full paths of your videos, and a folder for the results:

```bash
python3 -m video_diff /path/to/old.mp4 /path/to/new.mp4 --page --out /path/to/results
```

## Try it in a minute

The repository has a tiny video maker. One of its two scene files points at a picture that isn't there.

```bash
git clone https://github.com/kc975/video-diff
cd video-diff
python3 demo/render.py demo/scenes.json out/old.mp4
python3 demo/render.py demo/scenes-broken.json out/new.mp4
python3 -m video_diff out/old.mp4 out/new.mp4 --page
```

The last lines tell you where `before-after.html` is. Open it in a browser. It opens on the worst moment and plays both videos in step:

| Key | What it does |
|---|---|
| `Space` | Play or pause |
| `←` `→` | One frame back or forward. With `Shift`, one second |
| `1` to `9` | Jump to a flagged moment |
| `V` | Put the videos on top of each other, with a divider you can drag |
| `M` | Sound on or off |

The page is one file that loads nothing from the internet. It links to your two videos and the pictures next to it, so keep them where they are. A link can name the folders your videos are in. If it does, you are told before you share the page.

## Use it

**Keep a copy of the old video before you render again.** Otherwise there is nothing to compare with.

```bash
cp out/video.mp4 old.mp4
# change your code and render, then:
video-diff old.mp4 out/video.mp4 --page
```

| Option | What it does |
|---|---|
| `--page` | Saves `before-after.html`, which plays both videos side by side |
| `--json` | Prints the result as JSON, for scripts and coding agents. It is always saved as `video-diff.json` too |
| `--comment` | Saves `comment.md`, a summary for a pull request |
| `--no-pictures` | Skips the before/after pictures |
| `--out DIR` | Saves the results somewhere other than `video-diff-out`. Two runs at the same time each need their own folder |

`--old FILE --new FILE` works too. With no old video, `video-diff --new FILE` checks the new one on its own. `video-diff --help` lists the rest.

A new run replaces the results of the last one in the same folder. The terminal only counts older problems. Their names are in `video-diff.json`, under `older_problems`.

| Exit code | Meaning |
|---|---|
| 0 | No new failure. New warnings are shown, but do not fail |
| 1 | Something new is broken |
| 2 | Could not check, for example because a file is missing |
| 130 | You stopped it with Ctrl-C. It is 143 or 129 if another program stopped it |

### What it looks for

| Fails | Only warns |
|---|---|
| Black scenes (0.5 seconds or more, or 1 second at the very start or end) | Frozen picture (4 seconds or more, or several shorter shots that stopped moving) |
| Sound that is gone | Silence (0.8 seconds or more) |
| New black bars | Bars in less than half of the video, or an empty strip on one side |
| A changed shape, or a smaller size | A bigger size |
| A file that is cut off or damaged, or suddenly under 3 seconds long | Sound that goes on after the picture ends |
| | A black block that flickers |
| | Scenes that went almost black |
| | Sound that is very quiet, almost silent in part, or loud enough to distort |
| | Sound that is at least 6 dB louder or quieter than before |
| | A brief picture (up to about 0.2 seconds) that only the new video has |

- **A brief picture** can be one blank frame, or a logo that is missing for one frame. The message gives the time to the millisecond, and a before/after picture shows it.
- **Several shorter shots that stopped moving** means at least two still shots of 2 seconds or more, which add up to at least 6 seconds and half of the video. It is reported as a frozen picture.
- **Slides that lost their animations** are also reported as frozen. The old video moved at least 3 separate times, and the new one of the same length only jumps from one still to the next. Replacing every fade with a hard cut on purpose warns too.
- **A screen recording or slides that get stuck** are reported as frozen, even if the old video held still a lot too, when the old one changed clearly at least twice during that time and the new one not at all.
- **A fade-out** at the end is not black. A full second of flat black after it is.
- **A healthy clip of only one to three pictures** is not called damaged. It still fails if it is suddenly under 3 seconds long.

If the picture changed and nothing it can see explains why, it says so and shows you the biggest changes, because a person can spot things this can't. It does that next to a sound problem too.

It does the same for what you hear:

```text
👀 The sound changed: it comes 0.4s later than before. No problem was found automatically, so listen to it once.
```

That means other music, another voice, or the same sound at another time. Saving the same sound again as another file, such as AAC or MP3, is not a change. Neither is turning it up or down a little.

### When the length changed

A new intro moves every scene after it. So if the length changed by more than 0.25 seconds, the scenes of both videos are lined up first, and each one is compared with its own old version:

```text
👀 The video looks different: 1 added scene, 1 changed scene. No problem was found automatically, so check the pictures and watch it once. Length changed from 0:10.5 to 0:12.5.
   Added: a scene of 2.0s at 0:00.0 in the new video.
   Changed: 0:07.0 before, 0:09.0 after (1.0% of the picture).
```

- **An added or removed scene** gets a picture too. The other side says "Not in this version".
- **A scene that only moved, or lasts longer or shorter,** is not called changed. That includes a moving scene whose last frame stays on screen. If nothing else happened, it says "Timing only".
- **`before-after.html` puts each video at its own time** when you click a change, and keeps the scenes in step from there.

If the picture is broken, for example black, only that is shown, because it is what you need to see. The scenes are still lined up, so that "before" shows the scene that went black and not another one. If that does not work, the picture says "May be another scene". [Lining up has limits](#honest-limits) too.

## With a coding agent

[SKILL.md](SKILL.md) tells Claude Code, Codex, Gemini, Cursor and other agents to run this after they edit video code. For agents that load skills from a folder, clone the repository there, for example:

```bash
git clone https://github.com/kc975/video-diff ~/.claude/skills/video-diff
```

For any other agent, add a line to its instructions file: "After changing video code, follow the SKILL.md of video-diff."

`--json` gives them one field to act on:

| `status` | Meaning | Exit code |
|---|---|---|
| `ok` | No new problem and no change was found. There may still be `older_problems` | 0 |
| `changed` | The picture, the sound or the length changed. Someone should look at the `moments`, which have a time for each video, and listen if `audio` says so | 0 |
| `warn` | A new warning | 0 |
| `fail` | A new failure | 1 |
| `first_run` | There was no old video, so the new one was only checked on its own | 0 |
| `error` | Could not check | 2 |

## Check every pull request

It renders the video from the old code and from the new code, and leaves one comment with before/after pictures. No keys or secrets are needed.

Open your tool below, save the recipe in your own project as `.github/workflows/video-diff.yml`, and change the lines under `with:` to fit your video.

> **How far these are tested:** each `render` line made a real video on a Mac on December 25, 2026. None of them has run on GitHub's Linux machines yet, so try yours on one pull request before you rely on it.

<details>
<summary><b>HyperFrames</b></summary>

```yaml
name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions:
      contents: write # saves the pictures on a branch of their own
      pull-requests: write # leaves the comment
    uses: kc975/video-diff/.github/workflows/check.yml@70d729ec384566f586b4791d193c61a23142039a # 0.2.0
    with:
      render: npx --yes hyperframes@0.10.74 render . -o out/video.mp4 --quality draft --workers 1 --strict
      video: out/video.mp4
```

- **Keep `-o`.** Without it the file name contains the date and time, so the check can't find the video.
- `--strict` also fails the render on lint errors. Leave it out if you only want the comparison.
- It needs Node 22.19 or newer, which GitHub's machine has, and downloads its own Chrome on the first render.
- The starter template loads GSAP from the internet, so an outage there can break a render.
- If your project is not at the top of the repository, add `folder: path/to/project`.

</details>

<details>
<summary><b>Remotion</b></summary>

```yaml
name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions:
      contents: write # saves the pictures on a branch of their own
      pull-requests: write # leaves the comment
    uses: kc975/video-diff/.github/workflows/check.yml@70d729ec384566f586b4791d193c61a23142039a # 0.2.0
    with:
      setup: npm ci
      render: npx remotion render MyComp out/video.mp4 --concurrency=1
      video: out/video.mp4
```

- **Change `MyComp`** to the ID of your composition. `npx remotion compositions` lists them.
- `npm ci` needs a `package-lock.json` in your repository.
- Remotion downloads its own Chrome. If that will not start, install the [Linux libraries it lists](https://www.remotion.dev/docs/miscellaneous/linux-dependencies) in `setup`. That list does not cover Ubuntu 26.04 yet, which is what GitHub's machine runs.
- Check your spelling: a mistyped option such as `--concurency=1` only prints a warning.
- Remotion itself needs a [paid licence](https://www.remotion.dev/docs/license) in companies with more than three people.

</details>

<details>
<summary><b>OpenMontage</b></summary>

```yaml
name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions:
      contents: write # saves the pictures on a branch of their own
      pull-requests: write # leaves the comment
    uses: kc975/video-diff/.github/workflows/check.yml@70d729ec384566f586b4791d193c61a23142039a # 0.2.0
    with:
      folder: remotion-composer
      setup: npm ci
      render: npx remotion render src/index.tsx Explainer out/video.mp4 --props=public/demo-props/focusflow-pitch.json --codec=h264 --scale=0.5 --concurrency=2
      video: out/video.mp4
```

- **This checks the final render step only.** An AI agent drives the rest of OpenMontage, so no single command runs all of it. The script, voices and images also come out different every time, which does not suit a before/after check.
- The recipe renders a demo that comes with OpenMontage. **For your own video,** change `--props` to your saved JSON file. It needs a `cuts` list that isn't empty, and the media files it names must be in the repository.
- It needs Node 22.23.4, 24.22.1 or 26.12.1, or newer within those versions. GitHub's machine has 24.24.0.

</details>

<details>
<summary><b>Manim</b></summary>

```yaml
name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions:
      contents: write # saves the pictures on a branch of their own
      pull-requests: write # leaves the comment
    uses: kc975/video-diff/.github/workflows/check.yml@70d729ec384566f586b4791d193c61a23142039a # 0.2.0
    with:
      setup: |
        sudo apt-get update
        sudo apt-get install -y build-essential python3-dev libcairo2-dev libpango1.0-dev
        python3 -m venv .venv
        .venv/bin/pip install manim==0.22.1
      render: .venv/bin/manim -ql --progress_bar none scenes/demo.py Demo
      video: media/videos/demo/480p15/Demo.mp4
```

- **This is the least tested recipe.** The `render` line worked on a Mac where Manim was installed another way. The `setup` lines have never been run.
- **The system libraries are required.** Two parts of Manim have no ready-made Linux version, so `pip` has to build them. The list comes from [Manim's own instructions](https://docs.manim.community/en/stable/installation/uv.html).
- **Change three things together:** the script, the scene and the video path, which is `media/videos/<script name>/480p15/<scene name>.mp4`.
- `480p15` comes from `-ql`. Another quality uses another folder, such as `1080p60`.
- Scenes with `Tex` or `MathTex` also need LaTeX, which is a large extra install.

</details>

**Another tool?** Any command that saves a video works. Start from one of the recipes and change these lines:

| Line | What to put there |
|---|---|
| `render` | The command that makes your video |
| `video` | Where that command saves it |
| `setup` | What to install first. Leave the line out if there is nothing. ffmpeg is already there |
| `folder` | Only if the commands belong in a folder of your project |
| `minutes` | Only if one render takes longer than 15 minutes, setup included. The whole check stops after 60 |
| `name` | Only if a pull request checks more than one video: a short name for each one, such as `intro`, in letters, digits and dashes. Without it, the checks would stop each other |

`setup` and `render` run separately, so something like `source .venv/bin/activate` in `setup` is forgotten by the time `render` starts.

- **If the old code can't make the video,** there is nothing to compare with. The comment says so, and the new video is checked on its own. It still fails if it has a black scene or the file is cut off.
- **Cost:** two renders for each pull request. That is free in a public project, and uses your GitHub minutes in a private one. To run it less often, add `paths:` under `pull_request:`.
- **Safety:** the job that runs your code can only read. A second job, which runs no project code, saves the pictures and leaves the comment. Only that one can write.
- **Keep `on: pull_request`.** The check refuses `pull_request_target`, which can give strangers' code write access. Don't put `${{ github.event... }}` text, such as a pull request's title, in `setup` or `render` either: it would run as a command.
- **Keep the long number after `@`.** It is one exact version, so the check only changes when you decide. `@main` would run whatever is there that day, with write access to your project. To update, copy a newer number from the [list of commits](https://github.com/kc975/video-diff/commits/main).
- **Forks and Dependabot** get no comment. Read the job summary instead.
- **Pictures** go on a separate branch called `video-diff-pictures`, because a comment can't show a workflow's files.
- **A pass is not a promise about strangers' code.** The check shares a machine with the code it renders, so read the pull request too.

## Honest limits

- **It finds technical breakage, not wrong content.** A wrong caption, the wrong clip or text that runs off the screen passes. When the picture changed you get before/after pictures from up to three scenes, and you have to look at them. One changed word on a slide is usually noticed if the length stayed the same. One changed digit, or a small caption, can be missed. So "Nothing got worse" does not prove that nothing changed.
- **It hears that the sound is different, not whether it is right.** So other music never fails the check. It compares how the sound is spread from low to high, not words or tunes:
  - **False alarms:** none in 1,238 tries with 146 sounds (music, voices, ringtones and noise), each saved again in 7 to 15 ways, such as AAC, MP3, Opus and one channel. The limits were adjusted on 27 of those sounds, and the other 119 were new to it. Strong effects, such as a lot of extra bass or squeezing loud and quiet parts together, can count as other sound.
  - **Music that repeats:** the delay it names can be off by a whole repeat. In one test, sound that came 0.4s late was reported as 1.4s late.
  - **What it can miss:** a change shorter than about half a second, quiet music that is gone from under a louder voice, a steady hum or noise that only moved, and one short word that the same voice says in another way.
  - **If the length changed,** sound is compared across matched scenes when enough of them line up (and compared normally if only the container length changed while the picture kept its length). When sound cannot be compared, the summary says so explicitly.
  - **Both channels are mixed into one,** so it does not notice if only the left or right one is lost.
- **A different length does not fail,** unless the new video is suddenly under 3 seconds long.
- **Lining up scenes after a length change can go wrong.** It found all 26 known changes in 29 test pairs cut together from real renders, without a false alarm. But its limits were adjusted on those same videos, so expect mistakes on yours. Watch the video once, because:
  - Anything shorter than half a second, such as a flash, counts as part of a transition and is not reported.
  - Something cut out of a scene that is otherwise the same only counts as timing, even if a word was only visible there. The same goes for something that appears in the part that got longer, if it is small, or fades in slowly while the picture is held. Then it can say "Timing only".
  - A scene that moved to another place shows up as removed there and added here.
  - Two scenes with the same layout and other words can be mixed up. After a complete redesign, the pairs mean little.
  - A progress bar or page number that depends on the length makes every scene "changed".
  - A video that also changed shape, such as from 16:9 to 9:16, is not lined up. That fails anyway.
  - Only the first 20 minutes are compared, and videos over a minute are looked at less closely.
- **Another frame rate** can move a cut by a frame, so scenes can look changed when only their timing did. The message says when the frame rate changed.
- **If the length stayed the same, scenes are compared by time.** With a new intro and an equally long cut elsewhere, every scene looks changed.
- **A deliberate black pause** of half a second or more in the middle fails the first time it appears. So does a deliberate black ending of a full second or more.
- **The brief picture check does not always run.** It is skipped if the picture length changed by more than 0.25 seconds, if the shape changed, if there is no old video, or if a video is longer than 10 minutes.
- **It can miss a brief picture** that is very faint, that appears during fast movement in a scene you edited, or that looks like something the old video showed at about that time. The same blink happening twice is taken to be on purpose.
- **It can warn about something on purpose,** such as a large blinking cursor that moves, a layout that jumps for a moment, or a blink that repeats over heavy movement.
- **How the brief picture check did:** no false alarms on 114 before/after pairs from real renders. It found one real logo that was missing for one frame. That pair and one other shaped the rules. Of flashes we added on purpose to 20 of the other pairs, it found 66 of 70 where nothing else had changed, and 49 of 70 where the video had also been edited. These are results on test videos, not a promise about yours.
- **Animations that stopped in slides are only noticed** if the length stayed the same and nothing at all moves any more. One animation that still works hides the others.
- **Several frozen shots are not noticed** if the old video was already mostly still, apart from the case above. Still shots under 2 seconds don't count. If the length changed, it only warns when much of the old movement is gone too.
- **An FLV file whose sound runs more than a second past the picture** can be wrongly called cut off, because FLV does not say how long its picture is.
- **In `.ts` files the before/after pictures can be a moment off,** because ffmpeg can't jump to an exact time in them. MP4, MOV, MKV and WebM are exact.
- **When the length changes, problems such as silence are matched by how long they last.** A new one of the same length can be mistaken for an old one.
- **The limits were tuned on vertical videos.** Other shapes work, because the old video is the standard, but they were tested less.
- **Meant to change the shape?** Going from wide to vertical, for example, fails the check once.
- **A dark design can still get a false warning** that a scene went almost black. If the length changed too, that warning only comes if at least a quarter of the old picture was brighter than black at that time. So a dark scene that lost most of its text in a video that also got longer or shorter is only shown as a changed scene. If all of it is gone, the scene is black, and that fails.
- **How it did on camera footage and screen recordings:** 20 videos, each saved again in 8 ways (160 copies), gave 2 wrong answers: one false frozen picture, and one "looks different" on a copy with a small glitch. Of 82 edits in 8 of them, it noticed 80. It missed a small price where only two digits changed, and quiet sound that came 0.4 seconds later. Some limits were adjusted on these same videos, so expect a little worse on yours.
- **How it did on real projects** (measured before the checks for brief pictures, several frozen shots and black endings were added):
  - **Ordinary changes:** we ran it on 168 before/after pairs from real commits in public projects. In 79 of them the video really changed. It blocked one good change (a deliberate switch from wide to vertical) and gave two warnings, both right, about a bigger size. Version 0.1.0 also gave two false alarms on dark designs. The rule that stops them was written with those two in mind.
  - **Mistakes in those changes:** three of the commits had a real mistake, such as cut-off text. It did not name any of them, but its pictures show all three.
  - **Known breakages:** it named 6 of 8 that really happened in public projects. Three of the six only got a warning, which does not fail the check. Those breakages helped shape the rules, so expect less on yours.
  - **Sound:** in 34 of the 168 pairs both videos had sound you can hear. The sound was the same in all of them, and it never said otherwise. So it has only met other music and other volumes in tests we made ourselves.
- **No outside developer has used it yet.** If you do, please [say how it went](https://github.com/kc975/video-diff/issues).

## Where the checks come from

The measuring code in [`video_diff/checker.py`](video_diff/checker.py) comes from [shorts-qa](https://github.com/kc975/shorts-qa), a checker for one video before you post it. It is included here, so you don't need both.

## Help out

See [CONTRIBUTING.md](CONTRIBUTING.md). The code is shared under the [MIT License](LICENSE).
