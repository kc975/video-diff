# Contributing

> **Draft.** This will change once other people start using the project.

Thanks for helping! The most useful thing right now is **a video that fooled it**: something that broke and was missed, or something fine that was reported.

## Report a wrong answer

[Open an issue](https://github.com/kc975/video-diff/issues) with:

- what you saw in the video, and what video-diff said
- the `video-diff.json` file from the results folder
- the two videos, only if they are yours to share. Otherwise, describe how to make a small one that shows the same thing

## Change the code

You need Python 3.9 or newer, and ffmpeg. There is nothing else to install.

1. For anything bigger than a typo, open an issue first so we can agree on the idea.
2. Make one change on a new branch, with a test that fails without it.
3. Run the tests. They make their own tiny videos and take a few minutes:

   ```bash
   python3 -m unittest discover -s tests
   ```

   The ones in `tests/test_in_browser.py` need Chrome and are skipped without it.

4. Changed what the tool says or draws? Run `python3 demo/showcase.py`. It makes the pictures and the page in `docs/` again.
5. Changed `check.yml` or anything in `video_diff/`? The recipes name one exact commit, so they still run the old code, and a test fails until you move them. Commit your change first. Then put that commit's number in the README and `.github/workflows/video-diff.yml`, run `python3 demo/showcase.py`, and commit that too. Merge the branch with a normal merge. Squashing or rebasing gives the first commit another number, and the old one stops existing. If `main` got other changes to the same files in the meantime, move the number once more after the merge.
6. Open a pull request. GitHub runs the same tests on three Ubuntu versions and on Windows.

| File | What is in it |
|---|---|
| `video_diff/cli.py` | The command and its options |
| `video_diff/checker.py` | Measures one video. From [shorts-qa](https://github.com/kc975/shorts-qa), so please offer fixes there too |
| `video_diff/decode.py` | Plays each video once and keeps what the other files need. Playing it again is slow, so add to this instead |
| `video_diff/measure.py` | Turns measurements into problems a viewer would notice |
| `video_diff/compare.py` | Decides what is new, fixed or already there |
| `video_diff/scene_align.py` | Lines up the scenes of two videos whose length differs |
| `video_diff/flash.py` | Finds brief pictures that only the new video has |
| `video_diff/sound.py` | Compares what the two videos sound like, and how loud they are |
| `video_diff/pictures.py` | Picks moments and draws the before/after pictures |
| `video_diff/report.py` | Writes the terminal text, JSON and comment |
| `video_diff/tools.py` | Runs ffmpeg, with time limits, and stops it cleanly |
| `video_diff/words.py` | Puts times and counts into plain words |
| `video_diff/page.py` | Writes `before-after.html`, the player |
| `.github/workflows/check.yml` | The check other projects use on their pull requests |

## Ground rules

- **Only Python's standard library and ffmpeg.** No packages to install.
- **Never loosen a limit just to make one video pass.** Explain why it is wrong, and describe the video that showed it.
- **The workflow job that runs project code stays read-only.**
- **Never commit a video or private details.** Keep names, emails, keys and home folder paths out of files and pictures.
- **Write in plain English.**
- **AI help is welcome.** Say so in your pull request, and check the result yourself first.

By contributing, you agree that your work is shared under this project's [MIT License](LICENSE).
