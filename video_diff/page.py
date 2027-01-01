"""The page that plays both videos in step. One file, no downloads, and it works straight from a folder.

File names and messages are untrusted. Everything goes through html.escape() or script_json(), and the browser is told
to run only the one script below, so a video called "<script>...mp4" can never do anything.
"""
import base64
import hashlib
import html
import json
import os
import re
from urllib.parse import quote

from . import scene_align, sound
from .pictures import TITLES, Moment
from .words import FIXES, clock, printable, sentence, span

BOX_NOTE = "If only a small part changed, a yellow box marks it."
PILLS = {"ok": ("PASS", "pass"), "changed": ("CHANGED", "info"), "warn": ("WARN", "warn"), "fail": ("FAIL", "fail"),
         "first_run": ("NO BASELINE", "info"), "error": ("ERROR", "fail")}
LEVELS = {"FAIL": "fail", "WARN": "warn", "INFO": "info"}
HOTKEYS = 9
LANES = 3            # markers this close together are put above each other, in up to this many rows
LANE_GAP = 2.4       # percent of the timeline
SAME_SHAPE = 0.02    # the same limit as in compare.py
FALLBACK_FPS = 30
SEEK = 0.003         # scene_align gives times just before a frame, for ffmpeg. A browser needs one just after its start

STYLE = """
:root { color-scheme: dark; --bg: #0b0d11; --panel: #13161c; --raised: #1b1f27; --line: #282d38; --text: #e8ebf0;
  --soft: #9aa3b2; --fail: #ff5f5f; --warn: #ffb52e; --info: #38d6e0; --pass: #3ddc84;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace }
* { box-sizing: border-box }
body { margin: 0; background: var(--bg); color: var(--text); font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif }
main, header { max-width: 1320px; margin: 0 auto; padding: 0 20px }
.fail { --tone: var(--fail) } .warn { --tone: var(--warn) } .info { --tone: var(--info) } .pass { --tone: var(--pass) }
button, select { font: inherit; color: inherit; background: var(--raised); border: 1px solid var(--line); border-radius: 7px }
button { cursor: pointer; padding: 5px 11px } button:hover:not(:disabled) { border-color: #4a5364 }
button:disabled { opacity: .45; cursor: not-allowed }
:focus-visible { outline: 2px solid var(--info); outline-offset: 2px }
kbd { font: 600 11px/1 var(--mono); color: var(--soft); border: 1px solid var(--line); border-bottom-width: 2px;
  border-radius: 4px; padding: 2px 5px; background: var(--bg) }

header { padding-top: 16px; padding-bottom: 12px }
.top { display: flex; align-items: center; gap: 12px; min-width: 0 }
.pill { flex: none; font: 700 12px/1 var(--mono); letter-spacing: .06em; padding: 7px 11px; border-radius: 99px; color: var(--tone);
  background: color-mix(in srgb, var(--tone) 14%, transparent); border: 1px solid color-mix(in srgb, var(--tone) 50%, transparent) }
h1 { font-size: 17px; line-height: 1.35; font-weight: 600; margin: 0; flex: 1; min-width: 0; overflow-wrap: anywhere }
.brand { flex: none; font: 600 12px var(--mono); color: var(--soft) }
.note { margin: 8px 0 0; color: var(--warn); overflow-wrap: anywhere } .note.quiet { color: var(--soft) }
.facts { display: flex; flex-wrap: wrap; gap: 6px 26px; margin: 12px 0 0; font: 12.5px/1.5 var(--mono) }
.facts div { display: flex; gap: 8px; min-width: 0 } .facts dt { color: var(--soft) }
.facts dd { margin: 0; overflow-wrap: anywhere } .facts .delta { color: var(--warn) } .facts .same { color: var(--soft) }

.player { background: var(--panel); border: 1px solid var(--line); border-radius: 12px }
.stage { --tall: clamp(240px, 100vh - 345px, 1000px); display: flex; justify-content: center; align-items: center;
  gap: 14px 18px; padding: 14px; background: #07080b; border-radius: 11px 11px 0 0 }
figure { margin: 0; position: relative; flex: 0 1 calc(var(--tall) * var(--ratio)); min-width: 0 }
figcaption { display: flex; gap: 8px; align-items: center; margin-bottom: 7px; font: 12px var(--mono); color: var(--soft) }
figcaption b { color: var(--text); letter-spacing: .06em } figcaption span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.screen { position: relative; border-radius: 6px; overflow: hidden; outline: 1px solid var(--line); cursor: pointer }
video { display: block; width: 100%; aspect-ratio: var(--ratio); background: #22262e }
.message { position: absolute; inset: 0; display: none; place-items: center; text-align: center; padding: 16px; background: #0b0d11cc }
.over .message, .broken .message { display: grid } .message.missing { display: none; background: #22262e; z-index: 1 }
.absent .message.missing { display: grid } figcaption .at { flex: none; font-style: normal; color: var(--info) }
#wipe { display: none }
.split { display: grid; grid-template-columns: minmax(0, 1fr); justify-items: center }
.split figure { grid-area: 1 / 1; touch-action: pan-y; container-type: inline-size;
  width: min(100%, calc(var(--tall) * var(--ratio))) }
.split figcaption { position: absolute; z-index: 2; top: 10px; left: 10px; margin: 0; padding: 4px 9px; border-radius: 5px;
  flex-wrap: wrap; gap: 0 8px; max-width: calc(100% - 20px);
  background: #0b0d11d9; pointer-events: none }
.split figcaption span { display: none } .split .after figcaption { top: auto; bottom: 10px; left: auto; right: 10px }
@container (min-width: 340px) { .split .after figcaption { top: 10px; bottom: auto } }  /* only if both fit in one row */
/* Each message stays in its own half, or "Not in this version" would cover the scene that only the other video has */
.split .before .message.missing { clip-path: inset(0 calc(100% - var(--cut)) 0 0) }
.split .before .message { padding-right: calc(100% - var(--cut) + 26px) } .split .after .message { padding-left: calc(var(--cut) + 26px) }
.split .screen { cursor: ew-resize } .split .after .screen { clip-path: inset(0 0 0 var(--cut)); outline: 0 }
.split #wipe { display: block; position: absolute; z-index: 3; top: 0; bottom: 0; left: var(--cut); width: 2px; margin-left: -1px;
  background: #fff; box-shadow: 0 0 0 1px #0008; cursor: ew-resize }
#wipe::after { content: "\\2039\\2009\\203A"; position: absolute; top: 50%; left: 50%; width: 34px; height: 34px; margin: -17px;
  border-radius: 50%; background: #fff; color: #0b0d11; font: 700 18px/31px system-ui, sans-serif; text-align: center;
  box-shadow: 0 2px 10px #000a }

.deck { padding: 10px 16px 12px; border-top: 1px solid var(--line) }
.pins { position: relative; height: calc(var(--lanes) * 22px + 4px) }
.pin { position: absolute; bottom: calc(var(--lane) * 22px + 4px); transform: translateX(-50%); min-width: 20px; height: 19px; padding: 0 5px;
  border: 0; border-radius: 5px; background: var(--tone); color: #0b0d11; font: 700 11px/19px var(--mono) }
.pin.small { min-width: 7px; width: 7px; padding: 0; border-radius: 3px } .pin.on { box-shadow: 0 0 0 2px var(--panel), 0 0 0 4px var(--tone) }
#bar { position: relative; height: 22px; cursor: pointer; touch-action: none; border-radius: 5px; background: var(--raised) }
#bar span { position: absolute; top: 0; bottom: 0; pointer-events: none }
#bar .band { min-width: 3px; background: color-mix(in srgb, var(--tone) 55%, transparent) }
#bar .band.whole { top: auto; height: 4px } #bar #done { left: 0; background: #ffffff14; border-radius: 5px 0 0 5px }
#bar .gone { right: 0; background: repeating-linear-gradient(135deg, #0000 0 5px, #ffffff1f 5px 7px) }
#bar #head { top: -4px; bottom: -4px; width: 3px; margin-left: -1.5px; border-radius: 2px; background: #fff; box-shadow: 0 0 0 1px #000a }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; margin-top: 11px }
.controls .push { flex: 1 } #play { min-width: 88px; font-weight: 600; background: var(--text); color: #0b0d11; border-color: var(--text) }
#time { font: 13px var(--mono); white-space: nowrap; font-variant-numeric: tabular-nums } #time small { color: var(--soft); font-size: 12px }
.group { display: inline-flex } .group button { border-radius: 0; margin-left: -1px } .group button:first-child { border-radius: 7px 0 0 7px }
.group button:last-child { border-radius: 0 7px 7px 0 } .group [aria-pressed=true] { background: #323947; border-color: #4a5364; z-index: 1 }
.group button[data-speed] { padding: 5px 8px; font: 12px/21px var(--mono) } select { padding: 5px 8px }
.keys { display: flex; flex-wrap: wrap; gap: 4px 16px; margin: 11px 0 0; font-size: 12px; color: var(--soft) }

h2 { font-size: 15px; margin: 26px 0 12px } h2 small { font-weight: 400; color: var(--soft); margin-left: 6px }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 440px), 1fr)); gap: 14px }
.card { display: flex; gap: 16px; padding: 14px; cursor: pointer; background: var(--panel); border: 1px solid var(--line);
  border-left: 3px solid var(--tone); border-radius: 10px } .card:hover, .card.on { background: var(--raised) }
.shots { flex: 0 1 auto; max-width: 46%; display: flex; gap: 8px; min-width: 0; align-items: flex-start }
.shot { flex: 0 1 auto; min-width: 0; padding: 0; overflow: hidden; line-height: 0 } .shot img { max-width: 100%; max-height: 300px }
.many { flex-direction: column } .many .shots { max-width: none }
.words { flex: 1; min-width: 0 } .words h3 { font-size: 15px; line-height: 1.4; margin: 6px 0; overflow-wrap: anywhere } .words p { margin: 0 0 8px; color: var(--soft) }
.words p b { color: var(--text) } .tag { font: 700 11px var(--mono); letter-spacing: .06em; color: var(--tone) }
.chips { display: flex; flex-wrap: wrap; gap: 6px; max-height: 150px; overflow: auto; padding: 2px }
.chip { font: 12px var(--mono); padding: 4px 8px } .chip.on { border-color: var(--tone) }
.quiet { color: var(--soft) } ul { margin: 0; padding-left: 20px; color: var(--soft) } footer { height: 40px }
@media (max-width: 720px) { .wide { --tall: 44vh } .wide:not(.split) { flex-direction: column }
  .wide:not(.split) figure { flex: none; width: min(100%, calc(var(--tall) * var(--ratio))) } .keys, .brand { display: none }
  .card { flex-direction: column } .top { align-items: flex-start } main, header { padding-left: 12px; padding-right: 12px } }
"""

SCRIPT = """
"use strict"
const id = name => document.getElementById(name), every = (query, action) => document.querySelectorAll(query).forEach(action)
const { seconds, fps, spots, overlay, start, tracks = [] } = JSON.parse(id("data").textContent)
const stage = id("stage"), bar = id("bar"), wipe = id("wipe"), videos = [...document.querySelectorAll("video")]
const box = video => video.closest("figure"), works = () => videos.filter(v => !box(v).classList.contains("broken"))
const clamp = (value, low, high) => Math.min(Math.max(value, low), high)
const clock = at => { const parts = Math.round(at * 100); return Math.floor(parts / 6000) + ":" + (parts % 6000 / 100).toFixed(2).padStart(5, "0") }
let now = start, playing = false, speed = 1, cut = 50

// The time is that of the new video. If the length changed, the old one can be `shift` seconds ahead of it.
let shift = 0, hidden = null  // `hidden` says which video does not have this scene, and from when to when
const isOld = video => box(video).classList.contains("before")
const place = video => isOld(video) ? now + shift : now
const early = video => place(video) < -0.001  // the other video has a new scene before this one starts
const shiftAt = at => { const track = tracks.find(t => at < t[0]) || tracks[tracks.length - 1]; return track ? track[1] : 0 }
function aim(at, spot) {
  now = at
  shift = spot && spot.shift !== undefined ? spot.shift : shiftAt(at)
  hidden = spot && spot.missing || null
}
if (spots.length) aim(start, spots[0])
else aim(start)

// The video that plays longest sets the time, and the other one follows it.
const end = video => (video.duration || 0) - (isOld(video) ? shift : 0)
const lead = () => works().filter(v => !early(v)).reduce((a, b) => !a || end(b) > end(a) ? b : a, undefined)
const last = Math.max(Math.round(seconds * fps) - 1, 0)
const frame = () => Math.min(Math.floor(now * fps + 0.02), last)  // the small extra stops 2.9999 from counting as frame 2

function paint() {
  const share = (seconds ? clamp(now / seconds, 0, 1) * 100 : 0) + "%"
  id("head").style.left = id("done").style.width = share
  id("now").textContent = clock(now)
  id("frame").textContent = "frame " + frame()
  bar.setAttribute("aria-valuenow", now.toFixed(2))
  bar.setAttribute("aria-valuetext", clock(now))
  id("play").textContent = playing ? "Pause" : "Play"
  videos.forEach(v => {
    const gone = hidden && hidden.side === (isOld(v) ? "before" : "after") && now >= hidden.from - 0.02 && now < hidden.to - 0.02
    box(v).classList.toggle("over", place(v) > Math.min(v.duration, +v.dataset.ends) + 0.05)
    box(v).classList.toggle("absent", !!gone || early(v))
    const at = box(v).querySelector(".at")
    if (at) at.textContent = gone || early(v) ? "" : clock(Math.min(place(v), v.duration || place(v)))
  })
  const on = new Set(spots.flatMap((s, n) => now >= s.start - 0.02 && now <= s.end + 0.02 ? [String(n)] : []))
  every("[data-spot]", e => e.classList.toggle("on", on.has(e.dataset.spot)))
  every(".card", e => e.classList.toggle("on", !!e.querySelector(".on")))
}

// A browser drops seeks that come too fast, so wait for one to finish and then go to the latest place.
function seek(video) {
  const at = clamp(place(video) + 0.0005, 0, video.duration || Infinity)  // a hair past the edge, or it can show the frame before
  if (video.seeking && video.asked !== undefined) return void (video.next = at)
  video.asked = at
  video.next = undefined
  video.currentTime = at
}
function go(at, keep = false) {
  if (!keep) pause()
  now = clamp(at, 0, seconds)
  videos.forEach(seek)
  paint()
}
function visit(spot) {
  pause()
  aim(spot.at, spot)
  videos.forEach(seek)
  paint()
}
function scrub(at) {
  aim(clamp(at, 0, seconds))
  go(now)
}
function pause() {
  const moved = playing
  playing = false
  videos.forEach(v => { v.pause(); v.playbackRate = speed })
  if (moved) { now = Math.min(frame() / fps, seconds); videos.forEach(seek) }  // stop both on exactly the same frame
  paint()
}
function play() {
  if (!works().length) return
  playing = true
  if (!lead() || now >= Math.min(seconds, end(lead()) || seconds) - Math.max(1.5 / fps, 0.05)) { aim(0); videos.forEach(seek) }
  tick()
}
function tick() {
  if (!playing) return
  const first = lead()
  if (!first) return pause()
  if (!first.seeking) now = first.currentTime - (isOld(first) ? shift : 0)
  if (first.ended && !first.seeking) return pause()
  for (const v of works()) {
    if (early(v)) { v.pause(); continue }
    if (v.paused && !v.seeking && place(v) < v.duration - 0.05) v.play().catch(() => { if (v === lead() && playing && v.paused) pause() })
    const behind = place(v) - v.currentTime
    if (v === first || v.seeking || v.ended || first.seeking) v.playbackRate = speed
    else if (Math.abs(behind) > 0.3) seek(v)
    else v.playbackRate = speed * (Math.abs(behind) > 0.02 ? 1 + clamp(behind, -0.1, 0.1) : 1)  // catch up without a jump
  }
  paint()
  requestAnimationFrame(tick)
}
const toggle = () => playing ? pause() : play()
const step = frames => go((frame() + frames) / fps)

videos.forEach(v => {
  v.addEventListener("loadedmetadata", () => { seek(v); paint() })
  v.addEventListener("seeked", () => { if (v.next !== undefined) { v.asked = undefined; seek(v) } })
  v.addEventListener("error", () => {
    const text = v.currentTime > 0.1 && v.duration ? "This file stops playing here."
      : "This browser can't play this file. It may have moved, or be in a format the browser doesn't know."
    box(v).classList.add("broken")
    box(v).querySelector(".message").textContent = text
  })
  if (v.error) v.dispatchEvent(new Event("error"))
  if (v.readyState) seek(v)
})

function setSpeed(value) {
  speed = value
  videos.forEach(v => v.playbackRate = value)
  every("[data-speed]", b => b.setAttribute("aria-pressed", +b.dataset.speed === value))
}
function setSound(on) {
  const from = id("source") ? id("source").value : "after"
  videos.forEach(v => v.muted = !(on && box(v).classList.contains(from)))
  id("mute").firstChild.textContent = on ? "Mute " : "Unmute "
}
const isOn = () => videos.some(v => !v.muted)
function setView(split) {
  if (split && !overlay) return
  stage.classList.toggle("split", split)
  every("[data-view]", b => b.setAttribute("aria-pressed", (b.dataset.view === "split") === split))
}
function setCut(value) {
  cut = clamp(value, 0, 100)
  stage.style.setProperty("--cut", cut + "%")
  if (wipe) wipe.setAttribute("aria-valuenow", Math.round(cut))
}

// Press and drag, also when the pointer leaves the element.
function drag(element, wanted, move, begin = () => {}, end = () => {}) {
  let held = false
  element.addEventListener("pointerdown", event => {
    if (event.button || !wanted()) return
    held = true
    event.preventDefault()
    element.setPointerCapture(event.pointerId)
    begin()
    move(event)
  })
  element.addEventListener("pointermove", event => { if (held) move(event) })
  for (const name of ["pointerup", "pointercancel"]) element.addEventListener(name, () => { if (held) { held = false; end() } })
}
const across = (element, event) => { const at = element.getBoundingClientRect(); return (event.clientX - at.left) / at.width }
let resume = false
drag(bar, () => true, event => scrub(across(bar, event) * seconds), () => { resume = playing }, () => { if (resume) play() })
if (overlay) {
  const top = wipe.closest("figure")
  drag(top, () => stage.classList.contains("split"), event => setCut(across(top, event) * 100))
}

document.addEventListener("click", event => {
  const hit = query => event.target.closest(query), button = hit("button")
  if (button && event.detail) button.blur()  // after a mouse click, Space should play again and not press the button again
  if (hit("#play") || hit(".screen") && !stage.classList.contains("split")) toggle()
  else if (hit("#mute")) setSound(!isOn())
  else if (hit("[data-step]")) step(+button.dataset.step)
  else if (hit("[data-speed]")) setSpeed(+button.dataset.speed)
  else if (hit("[data-view]")) setView(button.dataset.view === "split")
  else if (hit("[data-at]") && !String(getSelection())) {
    const wanted = hit("[data-at]").dataset
    visit(wanted.jump ? spots[+wanted.jump] : { at: +wanted.at })
    if (hit(".card")) id("player").scrollIntoView({ block: "nearest",
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" })
  }
})
if (id("source")) id("source").addEventListener("change", event => { setSound(isOn()); event.target.blur() })

document.addEventListener("keydown", event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest("select")) return
  const way = { ArrowLeft: -1, ArrowRight: 1 }[event.key], key = event.key.toLowerCase()
  if (way && event.target === wipe) setCut(cut + way * (event.shiftKey ? 10 : 2))
  else if (way) event.shiftKey ? go(now + way, playing) : step(way)
  else if (key === " " && !event.target.closest("button")) { if (!event.repeat) toggle() }
  else if (key === "m" && !event.repeat) setSound(!isOn())
  else if (key === "v" && !event.repeat) setView(!stage.classList.contains("split"))
  else if (/^[1-9]$/.test(key)) { const spot = spots.find(s => s.key === +key); if (spot) visit(spot) }
  else return
  event.preventDefault()
})
id("length").textContent = clock(seconds)
setCut(50)
paint()
"""

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; media-src 'self' file:; \
style-src 'unsafe-inline'; script-src 'sha256-{{HASH}}'; base-uri 'none'; form-action 'none'">
<title>{{TITLE}}</title><style>{{STYLE}}</style></head><body>
<header><div class="top"><span class="pill {{TONE}}">{{PILL}}</span><h1>{{VERDICT}}</h1><span class="brand">video-diff</span></div>
{{NOTE}}<dl class="facts">{{FACTS}}</dl></header>
<main><section class="player" id="player" aria-label="Player">
<div class="stage{{WIDE}}" id="stage">{{VIDEOS}}</div>
<div class="deck"><div class="pins" style="--lanes:{{LANES}}">{{PINS}}</div>
<div id="bar" role="slider" tabindex="0" aria-label="Time" aria-valuemin="0" aria-valuemax="{{SECONDS}}" aria-valuenow="0">\
{{BANDS}}<span id="done"></span><span id="head"></span></div>
<div class="controls"><button id="play">Play</button>
<span class="group"><button data-step="-1" aria-label="Back one frame" title="Back one frame">&#8592;</button>\
<button data-step="1" aria-label="Forward one frame" title="Forward one frame">&#8594;</button></span>
<span id="time"><span id="now"></span> <small>/ <span id="length"></span> &middot; <span id="frame">frame 0</span></small></span>
<span class="push"></span>
<span class="group" role="group" aria-label="Speed">{{SPEEDS}}</span>
<button id="mute">Unmute <kbd>M</kbd></button>{{SOURCE}}
{{VIEWS}}</div>
<p class="keys"><span><kbd>Space</kbd> play</span><span><kbd>&#8592;</kbd> <kbd>&#8594;</kbd> one frame</span>\
<span><kbd>Shift</kbd> + <kbd>&#8592;</kbd> <kbd>&#8594;</kbd> one second</span>{{KEYS}}</p>
</div></section>
{{CARDS}}{{TIMING}}{{OTHERS}}</main><footer></footer>
<script type="application/json" id="data">{{DATA}}</script>
<script>{{SCRIPT}}</script></body></html>
"""


def escape(text):
    return html.escape(printable(text))


def script_json(data):
    """JSON that is safe inside a <script> element: nothing in it can close the element or open a comment."""
    text = json.dumps(data)  # this already turns everything beyond plain ASCII into \\u codes
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def link_to(path, folder):
    """A link from a page in `folder` to this file. It is relative, so it still works if you move the two together.

    It names the folders on the way from the page to the video. See names_folders().
    """
    try:
        return quote(os.fsencode(os.path.relpath(path, folder).replace(os.sep, "/")))  # as bytes, for names that are not UTF-8
    except ValueError:  # Windows: the video is on another drive
        return path.as_uri()


def names_folders(paths, folder):
    """True if a page in `folder` shows folder names from outside the project, which can be private, such as your own name.

    A video next to the results folder, or in a folder beside it, is fine. One that is further up or somewhere else is not.
    """
    def tells(link):
        up = len(re.match(r"(\.\./)*", link)[0]) // 3
        return ":" in link or up > 1 and "/" in link[3 * up:]
    return any(tells(link_to(path, folder)) for path in paths)


# ---------------------------------------------------------------- what to point at

def sound_card(audio, seconds):
    """The card that says where the sound is different."""
    times = audio["times"] if not audio["all"] else []
    spots = [{"at": start, "start": start, "end": end, "label": f"{clock(start, True)} - {clock(end, True)}"} for start, end in times] or [
        {"at": 0.0, "start": 0.0, "end": seconds, "label": "Whole video"}]
    return {"level": "INFO", "title": f"The sound changed{sound.what_changed({**audio, 'times': []})}",
            "text": "Turn the sound on with M, and choose which of the two videos you hear.",
            "fix": "If you meant to change this, there is nothing to do.",
            "spots": [{**spot, "picture": None, "whole": not times} for spot in spots]}


def find_cards(result, new, pictures):
    """One card per new problem, then one per other moment worth a look. Each has the spots on the timeline it is about."""
    moments = [Moment(*moment) for moment in result.get("moments", [])]
    fps, scenes = new.get("fps") or FALLBACK_FPS, result.get("alignment") or result.get("matched")

    def spot(moment, start=None, end=None, label=""):
        """The moment's title and time are how its picture is found."""
        at = moment.at
        image = next(((name, text) for name, text in pictures if moment.title and text.endswith(moment.ending)), None)
        place = {"at": at, "start": at - 0.25 if start is None else start, "end": at + 0.25 if end is None else end,
                 "label": label or clock(at, True), "picture": image, "whole": False}
        if moment.title and scenes and not moment.scene and (moment.sure or scenes.guess(moment.at) is not None):
            place.update(old_place(moment, scenes, fps, place["start"], place["end"]))
        return place

    def take(title):
        """Use up the first moment with this title, or return None."""
        found = next((moment for moment in moments if moment.title == title), None)
        if found:
            moments.remove(found)
        return found

    cards = []
    for problem in result["groups"]["new"]:
        name, spots = TITLES.get(problem["id"], ""), []
        for start, end in problem["stretches"] or []:
            moment = take(f"{name} {span(start, end, ' - ')}") or Moment((start + end) / 2, "")
            spots.append(spot(moment, start, end, f"{clock(start, True)} - {clock(end, True)}"))
        while not problem["stretches"] and name:
            found = take(name)
            if not found:
                break
            spots.append(spot(found))
        if not spots:  # it is about the whole file, so there is no better place than the start
            spots = [{**spot(Moment(0.0, ""), 0.0, new["seconds"], "Whole video"), "whole": True}]
        text, new_here = sentence(problem), [bool(s.get("missing")) for s in spots]
        cards.append({"level": problem["level"], "title": text[0].upper() + text[1:],
                      "text": "The old video does not have this scene." if all(new_here) else "",
                      "fix": FIXES.get(problem["id"], ""), "spots": spots})
    if (result.get("audio") or {}).get("changed"):
        cards.append(sound_card(result["audio"], new["seconds"]))
    for moment in moments:
        text, note = "The picture looks different here.", result.get("marked")
        place = spot(moment)
        if moment.scene:
            text, note = f"{scene_align.sentence(moment.scene)}.", moment.scene.outline
            place = {**place, **two_places(moment, scenes, fps)}
        cards.append({"level": "INFO", "title": moment.title.capitalize(), "spots": [place],
                      "text": text + (f" {BOX_NOTE}" if note else ""),
                      "fix": "If you meant to change this, there is nothing to do."})
    return cards


def whole_frames(seconds, fps):
    """Times are rounded, which could be just enough to show the frame before. So round them to a whole number of frames."""
    whole = round(seconds * fps) / fps
    return round(whole if abs(whole - seconds) < SEEK else seconds, 6)


def old_place(moment, found, fps, start, end):
    """The same for a problem from `start` to `end`: where that scene was in the old video, if it had it."""
    old_at, new_at = moment.places
    if old_at is None:
        shift = next((ahead for ends, ahead in tracks_of(found, fps) if ends > end), 0.0)
        return {"shift": shift, "missing": {"side": "before", "from": start, "to": end}, "old_at": None, "new_at": new_at}
    return {"shift": whole_frames(old_at - new_at, fps), "missing": None, "old_at": old_at, "new_at": new_at}


def two_places(moment, found, fps):
    """Where to go in each video, for a moment that is not at the same time in both.

    shift (float): how many seconds ahead of the new video the old one is played from there.
    missing (dict | None): the video without this scene, and from when to when that is so.
    """
    scene = moment.scene
    old_at, new_at = moment.places
    at, missing = round(moment.at + SEEK, 3), None
    if new_at is None:
        start, end = scene.old_span
        at, shift = moment.at, round(old_at + SEEK - moment.at, 6)
        label = f"{clock(old_at, True)}, only before"
        missing = {"side": "after", "from": round(start - shift, 3), "to": round(end - shift, 3)}
    elif old_at is None:
        start, end = scene.new_span
        # Play the old video so that both are in step again once this scene is over.
        shift = next((ahead for ends, ahead in tracks_of(found, fps) if ends > end), 0.0)
        label = f"{clock(new_at, True)}, only after"
        missing = {"side": "before", "from": start, "to": end}
    else:
        shift = whole_frames(old_at - new_at, fps)
        label = f"{clock(old_at, True)} \u2192 {clock(new_at, True)}"
    return {"at": at, "label": label, "shift": shift, "missing": missing, "old_at": old_at, "new_at": new_at}


def tracks_of(found, fps):
    """[[end of the scene in the new video, how far ahead the old one is], ...], for the scenes that both have, or may have."""
    tracks = []
    for scene in found.scenes:
        middle = sum(scene.new_span) / 2 if scene.new_span else -1
        guess = found.guess(middle)
        if guess is not None:
            tracks.append([scene.new_span[1], whole_frames(guess - middle, fps)])
        elif scene.old_span and scene.new_span:
            tracks.append([scene.new_span[1], whole_frames(-scene.shift, fps)])
    return tracks


def number_spots(cards, seconds):
    """Give every spot a place on the timeline, and the worst nine a number key, counted from left to right."""
    spots = [dict(spot, level=card["level"], title=card["title"]) for card in cards for spot in card["spots"]]
    worst = sorted(range(len(spots)), key=lambda n: (list(LEVELS).index(spots[n]["level"]), n))[:HOTKEYS]
    keys = {n: key for key, n in enumerate(sorted(worst, key=lambda n: spots[n]["at"]), 1)}
    ends = [-100.0] * LANES
    for n in sorted(range(len(spots)), key=lambda n: spots[n]["at"]):
        left = percent(spots[n]["at"], seconds)
        lane = next((lane for lane, end in enumerate(ends) if left - end >= LANE_GAP), LANES - 1)
        ends[lane] = left
        spots[n].update(number=n, key=keys.get(n), left=left, lane=lane)
    return spots


def percent(at, seconds):
    return round(min(max(at / seconds, 0), 1) * 100, 2) if seconds else 0.0


# ---------------------------------------------------------------- the parts of the page

def loudness(video):
    """Return (LUFS or None, how to say it)."""
    lufs = sound.lufs(video)
    if lufs is not None:
        return lufs, f"{lufs:.1f} LUFS"
    track = next((check for check in video.get("checks", []) if check["id"] == "audio_track"), None)
    return None, "unknown" if not track else "silent" if track["data"].get("present") else "no audio"


def facts_html(old, new):
    """The strip under the verdict: each fact before and after, and how much it moved."""
    def fact(name, was, now, delta=""):
        value = f"{escape(was)} &#8594; {escape(now)}" if old and was != now else escape(now)
        if delta:
            value += f' <span class="delta">{escape(delta)}</span>'
        elif old and was == now:
            value += ' <span class="same">same</span>'
        return f"<div><dt>{name}</dt><dd>{value}</dd></div>"

    def picture(video):
        fps = video.get("fps")
        return f"{video['width']}\u00d7{video['height']}" + (f" {fps:g} fps" if fps else "")

    before = old or new
    longer = round(new["seconds"] - before["seconds"], 2)
    (was_loud, was_text), (now_loud, now_text) = loudness(before), loudness(new)
    louder = round(now_loud - was_loud, 1) if None not in (was_loud, now_loud) else 0
    files = " &#8594; ".join(escape(video["path"].name) for video in (old, new) if video)
    return (f"<div><dt>Files</dt><dd>{files}</dd></div>"
            + fact("Length", f"{before['seconds']:.2f}s", f"{new['seconds']:.2f}s", f"{longer:+.2f}s" if longer else "")
            + fact("Picture", picture(before), picture(new))
            + fact("Loudness", was_text, now_text, f"{louder:+.1f} LU" if louder else ""))


def videos_html(sides, folder, overlay, moved):
    """`moved` is True if the length changed and the scenes were lined up, so each video can be at its own time."""
    parts = []
    for name, video in sides:
        wipe = ('<div id="wipe" role="slider" tabindex="0" aria-label="Divider between before and after" aria-valuemin="0" '
                'aria-valuemax="100" aria-valuenow="50"></div>') if overlay and name == "After" else ""
        file = escape(video["path"].name)
        duration = next((check["data"] for check in video.get("checks", []) if check["id"] == "duration"), {})
        stops = duration.get("picture_stops")  # a cut-off file still claims its full length
        ends = video["seconds"] if stops is None else stops
        own_time = '<i class="at"></i>' if moved else ""
        not_here = '<div class="message missing">Not in this version</div>' if moved else ""
        parts.append(
            f'<figure class="{name.lower()}" style="--ratio:{video["ratio"]:.4f}"><figcaption><b>{name.upper()}</b>'
            f'<span title="{file}">{file}</span>{own_time}</figcaption><div class="screen"><video muted playsinline preload="auto" '
            f'data-ends="{ends:.2f}" src="{html.escape(link_to(video["path"], folder))}"></video>'
            f'<div class="message">{"Ended" if stops is None else "The picture stops"} at {clock(ends, True)}</div>{not_here}</div>'
            f'{wipe}</figure>')
    return "".join(parts)


def place_html(s):
    """Where a click on this goes. A spot at two times also says which one, so the script can look up the rest."""
    if "shift" not in s:
        return f'data-at="{s["at"]:.2f}"'
    times = "".join(f' data-{name}-at="{at:.3f}"' for name, at in (("old", s["old_at"]), ("new", s["new_at"])) if at is not None)
    return f'data-at="{s["at"]:.3f}" data-jump="{s["number"]}"{times}'


def pins_html(spots):
    return "".join(
        f'<button class="pin {LEVELS[s["level"]]}{"" if s["key"] else " small"}" tabindex="-1" data-spot="{s["number"]}" '
        f'{place_html(s)} style="left:{s["left"]:.2f}%;--lane:{s["lane"]}" '
        f'title="{escape(s["label"])}: {escape(s["title"])}">{s["key"] or ""}</button>' for s in spots)


def bands_html(spots, sides, seconds):
    bands = []
    for s in reversed(spots):  # the worst come first in the list, so they are drawn last, on top
        start, end = percent(s["start"], seconds), percent(s["end"], seconds)
        if s["level"] != "INFO":
            bands.append(f'<span class="band {LEVELS[s["level"]]}{" whole" if s["whole"] else ""}" '
                         f'style="left:{start:.2f}%;width:{end - start:.2f}%"></span>')
    shortest = min(video["seconds"] for _, video in sides)
    if seconds - shortest > 0.1:
        bands.append(f'<span class="gone" style="left:{percent(shortest, seconds):.2f}%"></span>')
    return "".join(bands)


def cards_html(cards, spots, compared=True):
    """`compared` is False if the scenes had to be lined up and that did not work. Then silence is not good news."""
    if not cards:
        text = "No moment stands out. Press Space to watch." if compared else (
            "The scenes were not compared, so nothing is marked. Press Space and watch both videos.")
        return f'<h2>Flagged moments <small>0</small></h2><p class="quiet">{text}</p>'
    parts, left = [], iter(spots)
    for card in cards:
        mine = [next(left) for _ in card["spots"]]
        shots = "".join(f'<button class="shot" {place_html(s)}><img src="{html.escape(quote(s["picture"][0]))}" '
                        f'alt="{escape(s["picture"][1])}"></button>' for s in mine if s["picture"])
        chips = "".join(f'<button class="chip" data-spot="{s["number"]}" {place_html(s)}>'
                        + (f'<kbd>{s["key"]}</kbd> ' if s["key"] else "") + f'{escape(s["label"])}</button>' for s in mine)
        fix = f'<p><b>{"Try" if card["level"] != "INFO" else "Next"}:</b> {escape(card["fix"])}</p>' if card["fix"] else ""
        parts.append(
            f'<article class="card {LEVELS[card["level"]]}{" many" if shots.count("<img") > 1 else ""}" {place_html(mine[0])}>'
            + (f'<div class="shots">{shots}</div>' if shots else "")
            + f'<div class="words"><span class="tag">{"CHANGE" if card["level"] == "INFO" else card["level"]}</span>'
              f'<h3>{escape(card["title"])}</h3>' + (f'<p>{escape(card["text"])}</p>' if card["text"] else "")
            + f'{fix}<div class="chips">{chips}</div></div></article>')
    return (f'<h2>Flagged moments <small>{len(spots)}</small></h2>'
            f'<div class="cards">{"".join(parts)}</div>')


def timing_html(found):
    lines = scene_align.timings(found) if found else []
    if not lines:
        return ""
    items = "".join(f"<li>{escape(line)}</li>" for line in lines)
    return f"<h2>Timing <small>{len(lines)}</small></h2><ul>{items}</ul>"


def others_html(groups):
    parts = []
    for title, group in (("Fixed by this change", "fixed"), ("Already there before this change", "existing")):
        if groups[group]:
            lines = "".join(f"<li>{escape(sentence(p)[0].upper() + sentence(p)[1:])}</li>" for p in groups[group])
            parts.append(f"<h2>{title} <small>{len(groups[group])}</small></h2><ul>{lines}</ul>")
    return "".join(parts)


def page_text(result, old, new, pictures, folder):
    """A page that plays both videos in step, with a marker and a card for each moment worth looking at."""
    sides = [(name, video) for name, video in (("Before", old), ("After", new)) if video]
    seconds = max(video["seconds"] for _, video in sides)
    fps = new.get("fps") or FALLBACK_FPS
    overlay = bool(old) and abs(old["ratio"] / new["ratio"] - 1) <= SAME_SHAPE
    found = result.get("alignment") or result.get("matched")  # the second one only knows where the scenes were
    cards = find_cards(result, new, pictures)
    spots = number_spots(cards, seconds)
    pill, tone = PILLS[result["status"]]
    keys = [s["key"] for s in spots if s["key"]]
    hints = ""
    if keys:
        hints = f"<span><kbd>1</kbd>{f' - <kbd>{max(keys)}</kbd>' if len(keys) > 1 else ''} jump to a flagged moment</span>"
    views = source = ""
    if old:
        why = "" if overlay else ' disabled title="The two videos have different shapes, so they do not fit on top of each other"'
        views = ('<span class="group" role="group" aria-label="View"><button data-view="side" aria-pressed="true">Side by side'
                 f'</button><button data-view="split" aria-pressed="false"{why}>Split <kbd>V</kbd></button></span>')
        source = ('<select id="source" aria-label="Which sound to play"><option value="after">After sound</option>'
                  '<option value="before">Before sound</option></select>')
    data = {  # open on the worst moment, so the first thing you see is what went wrong
        "seconds": seconds, "fps": fps, "overlay": overlay, "start": round(spots[0]["at"], 3) if spots else 0,
        "spots": [{"at": round(s["at"], 2), "start": round(s["start"], 2), "end": round(s["end"], 2), "key": s["key"],
                   "level": s["level"], "title": printable(s["title"]),
                   **{name: s[name] for name in ("at", "shift", "missing", "old_at", "new_at") if "shift" in s}} for s in spots]}
    if found:
        data["tracks"] = tracks_of(found, fps)
    parts = {
        "HASH": base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode(), "STYLE": STYLE, "SCRIPT": SCRIPT,
        "TITLE": f"{pill}: {escape(new['path'].name)}", "PILL": pill, "TONE": tone, "VERDICT": escape(result["verdict"]),
        "NOTE": "".join(f'<p class="note{tone}">{escape(text.rstrip("."))}.</p>' for tone, text in (
            *[(" quiet", result["note"])] * bool(result.get("note")), *(("", text) for text in result.get("warnings", [])))),
        "FACTS": facts_html(old, new), "WIDE": " wide" if new["ratio"] > 1 else "",
        "VIDEOS": videos_html(sides, folder, overlay, bool(found)), "LANES": str(max((s["lane"] for s in spots), default=-1) + 1),
        "PINS": pins_html(spots), "BANDS": bands_html(spots, sides, seconds), "SECONDS": f"{seconds:.2f}",
        "SOURCE": source, "VIEWS": views, "KEYS": hints,
        "SPEEDS": "".join(f'<button data-speed="{s}" aria-pressed="{str(s == 1).lower()}">{s}x</button>'
                          for s in (0.25, 0.5, 1, 1.5, 2)),
        "CARDS": cards_html(cards, spots, bool(found) or not result.get("warnings")), "TIMING": timing_html(result.get("alignment")), "OTHERS": others_html(result["groups"]),
        "DATA": script_json(data),
    }
    return re.sub(r"\{\{([A-Z]+)\}\}", lambda found: parts[found[1]], PAGE)  # one pass, so a file name is never filled in
