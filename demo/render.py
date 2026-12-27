#!/usr/bin/env python3
"""A very small stand-in for a real video project: scenes.json -> 1080x1920, 30 fps MP4 with sound.

Usage: python3 demo/render.py [scenes.json] [out.mp4]
All drawing and encoding is done by ffmpeg; Python only writes its small input pictures.
Like many real renderers it carries on when something is missing: a scene whose asset
is gone comes out black, and a missing music file gives a video with no sound.
"""
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

OUTPUT_SIZE = (1080, 1920)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)], check=True, timeout=600)


def rgb(text):
    return bytes.fromhex(text.lstrip("#"))


def write_pam(path, width, height, pixels):
    header = f"P7\nWIDTH {width}\nHEIGHT {height}\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n"
    path.write_bytes(header.encode() + pixels)


def sprite(source, target, color, accent, box):
    """Turn a text drawing ('#' main colour, '+' accent) into a picture about `box` pixels across."""
    rows = source.read_text().split()
    wide = max(map(len, rows))
    dot = box // max(wide, len(rows))
    paint = {"#": rgb(color) + b"\xff", "+": rgb(accent) + b"\xff"}
    lines = [b"".join(paint.get(c, b"\0\0\0\0") * dot for c in row.ljust(wide, ".")) * dot for row in rows]
    write_pam(target, wide * dot, len(rows) * dot, b"".join(lines))


def disc(target, size, color, alpha):
    middle, color = (size - 1) / 2, rgb(color)
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            edge = max(0.0, min(1.0, size / 2 - math.hypot(x - middle, y - middle)))
            pixels += color + bytes([round(alpha * edge)])
    write_pam(target, size, size, bytes(pixels))


def gradient(target, width, height, top, bottom):
    top, bottom = rgb(top), rgb(bottom)
    rows = (bytes(round(a + (b - a) * y / (height - 1)) for a, b in zip(top, bottom)) * width
            for y in range(height))
    target.write_bytes(f"P6\n{width} {height}\n255\n".encode() + b"".join(rows))


def render_scene(number, scene, settings, root, work, target):
    width, height = settings["canvas"]
    fps, seconds = settings["fps"], settings["scene_seconds"]
    fit = (f"scale={OUTPUT_SIZE[0]}:{OUTPUT_SIZE[1]}:force_original_aspect_ratio=decrease,"
           f"pad={OUTPUT_SIZE[0]}:{OUTPUT_SIZE[1]}:-1:-1:black,setsar=1,format=yuv420p")
    encode = ["-t", seconds, "-r", fps, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              "-threads", "4", target]
    asset = root / scene["asset"]
    if not asset.is_file():
        print(f"warning: missing asset {scene['asset']}, scene {number + 1} is empty", file=sys.stderr)
        ffmpeg("-f", "lavfi", "-i", f"color=black:s={width}x{height}:r={fps}", "-vf", fit, *encode)
        return

    side = min(width, height)
    gradient(work / "bg.ppm", width, height, *scene["background"])
    sprite(asset, work / "art.pam", scene["color"], scene["accent"], round(side * 0.62))
    disc(work / "big.pam", round(side * 0.7), scene["accent"], 70)
    disc(work / "small.pam", round(side * 0.3), scene["color"], 110)
    total = seconds * len(settings["scenes"])
    inputs = []
    for name in ("bg.ppm", "big.pam", "small.pam", "art.pam"):
        inputs += ["-loop", "1", "-framerate", fps, "-i", work / name]
    inputs += ["-f", "lavfi", "-i", f"color=white:s={width}x18:r={fps}"]
    way = -1 if number % 2 else 1
    dots = ",".join(
        f"drawbox=x={width // 2 - len(settings['scenes']) * 30 + i * 60 + 14}:y=ih*0.86:w=32:h=32:"
        f"color=white@{1 if i == number else 0.35}:t=fill" for i in range(len(settings["scenes"])))
    graph = (
        f"[0][1]overlay=x='(W-w)/2+{way}*W*0.35*cos(t*1.7)':y='H*0.20+90*sin(t*2.3)'[a];"
        f"[a][2]overlay=x='(W-w)/2-{way}*W*0.33*cos(t*2.1)':y='H*0.70+70*cos(t*2.9)'[b];"
        f"[b][3]overlay=x='(W-w)/2+{way}*260*exp(-5*t)':y='(H-h)/2+55*sin(t*4)'[c];"
        f"[c][4]overlay=x='-w+w*({number * seconds}+t)/{total}':y=0,{dots},{fit}"
    )
    ffmpeg(*inputs, "-filter_complex", graph, *encode)


def render(config, out):
    root = config.resolve().parent
    settings = json.loads(config.read_text())
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    total = settings["scene_seconds"] * len(settings["scenes"])
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        names = []
        for number, scene in enumerate(settings["scenes"]):
            names.append(f"scene{number}.mp4")
            render_scene(number, scene, settings, root, work, work / names[-1])
        (work / "list.txt").write_text("".join(f"file '{name}'\n" for name in names))
        video = ["-f", "concat", "-safe", "0", "-i", work / "list.txt"]
        music = root / settings["music"]
        if not music.is_file():
            print(f"warning: missing music {settings['music']}, the video has no sound", file=sys.stderr)
            ffmpeg(*video, "-c", "copy", "-movflags", "+faststart", out)
            return
        notes = [float(n) for n in music.read_text().split()]
        step = 0.3125  # eight notes per 2.5 second scene
        pitch = "+".join(f"{note:g}*eq(mod(floor(t/{step}),{len(notes)}),{i})" for i, note in enumerate(notes))
        tune = f"(0.22*sin(2*PI*t*({pitch}))*(0.35+0.65*exp(-7*mod(t,{step})))+0.08*sin(2*PI*131*t))"
        ffmpeg(*video, "-f", "lavfi", "-i", f"aevalsrc='{tune}':s=44100:d={total}",
               "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-t", total, "-movflags", "+faststart", out)


if __name__ == "__main__":
    if not shutil.which("ffmpeg"):
        sys.exit("The demo needs ffmpeg. Get it with: brew install ffmpeg (Mac), sudo apt install ffmpeg (Ubuntu or Debian) "
                 "or winget install Gyan.FFmpeg (Windows)")
    here = Path(__file__).resolve().parent
    render(Path(sys.argv[1]) if len(sys.argv) > 1 else here / "scenes.json",
           Path(sys.argv[2]) if len(sys.argv) > 2 else Path("out/video.mp4"))
