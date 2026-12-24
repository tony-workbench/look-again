"""Look at the finished film the way a viewer does, and keep what was found beside it.

    python scripts/check_film.py       # about a minute; needs ffmpeg, tesseract and Pillow; pays nothing

For fixed moments of every line it takes the frame out of the MP4, reads it (OCR) and compares it with what the page
showed when it was recorded (video/film.json) and with the caption that has to stand in the band under the page. It
decodes the whole file, checks sound, chapters, black and frozen stretches, and that the amounts on screen are those
of the recorded run. Writes video/film-check.json, video/frames.jpg (the labelled frames) and video/notes.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIDEO = ROOT / "video"
FILM = VIDEO / "look-again-recovery.mp4"
PICTURE_H = 960  # the page; the band with the caption is below it
CAPTION_READ, PAGE_READ = 0.85, 0.7  # the least share of the words that has to be read back
MOST_FROZEN_S = 7.0
LISTED_FROZEN_S = 4.0  # shorter stills are not listed
KEY_FRAMES = 250  # x264 draws the whole picture anew after this many frames, also when nothing has changed
JOIN_S = 0.1
ROUNDED_S = 0.001  # ffmpeg 6 writes a moment with six digits, 8.33333 or 105.833, and ffprobe 8.333333


def run(*cmd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=True)


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9$][a-z0-9$.,']*[a-z0-9]|[a-z0-9]", text.lower().replace("’", "'"))


def share(want: str, got: str) -> float:
    have, need = set(words(got)), words(want)
    return round(sum(w in have for w in need) / max(1, len(need)), 2)


def read(picture: Path) -> str:
    return run("tesseract", str(picture), "-", "--psm", "11").stdout


def recorded_numbers() -> list[str]:
    """The amounts of the recorded run that the film has to show."""
    board = json.loads((ROOT / "demo/data/board__s0-look_again.json").read_text())
    line = next(x for x in board["lines"] if x["line"] == 123)
    total = sum(x["qty"] * x["approved_price"] for x in board["lines"])
    return [f"${line['qty'] * line['approved_price']:,.0f}", f"${total:,.0f}"]


def look_at_frames(facts: dict, folder: Path) -> list[dict]:
    rows = []
    for scene in facts["scenes"]:
        for shown in scene["shown"]:
            name = f"{len(rows):02d}"
            page, band = folder / f"{name}.png", folder / f"{name}-band.png"
            at = ["ffmpeg", "-y", "-v", "error", "-ss", str(shown["at"]), "-i", str(FILM), "-frames:v", "1", "-vf"]
            run(*at, f"crop=1920:{PICTURE_H}:0:0", str(page))
            run(*at, f"crop=1920:{1080 - PICTURE_H}:0:{PICTURE_H}", str(band))
            seen = read(page)
            want = " ".join(shown["words"])
            rows.append(
                {
                    "at": shown["at"],
                    "line": scene["id"],
                    "page_words": shown["words"],
                    "page_read": share(want, seen),
                    "caption_read": share(scene["say"], read(band)),
                    "caption_over_the_page": share(scene["say"], seen) > CAPTION_READ,
                    "numbers": [n for n in recorded_numbers() if n in seen],
                }
            )
    return rows


def quiet_stretches(facts: dict) -> list[float]:
    ends = [s["at"] + s["voice"] for s in facts["scenes"]]
    return [round(b["at"] - a, 2) for a, b in zip(ends, facts["scenes"][1:], strict=False)]


def redrawn(film: Path) -> list[float]:
    """When x264 drew the picture anew only because it was time to. A key frame that comes earlier is a real change."""
    at = ["-select_streams", "v", "-skip_frame", "nokey", "-show_entries", "frame=pts_time", "-of", "csv=p=0"]
    keys = [float(x) for x in re.findall(r"[\d.]+", run("ffprobe", "-v", "error", *at, str(film)).stdout)]
    rate = run("ffprobe", "-v", "error", *at[:2], "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", str(film))
    frames, per = map(int, re.findall(r"\d+", rate.stdout)[:2])
    turn = KEY_FRAMES * per / frames
    return [b for a, b in zip(keys, keys[1:], strict=False) if abs(b - a - turn) < per / frames / 2]


def stills(said: str, redrawn: list[float], seconds: float) -> list[list[float]]:
    """From when to when the picture stood still, out of what ffmpeg's freezedetect wrote. A redrawn picture ends a
    still for freezedetect though nothing moved, so the stills on both sides of it are one."""
    joined: list[list[float]] = []
    for kind, at in re.findall(r"freeze_(start|end): ([\d.]+)", said):
        at = float(at)
        if kind == "end":
            joined[-1][1] = at
        elif not (
            joined and at - joined[-1][1] < JOIN_S and any(joined[-1][1] - JOIN_S < k < at + ROUNDED_S for k in redrawn)
        ):
            joined.append([at, seconds])  # until its end is read; a still at the end of the film has none
    return [[round(start, 2), round(end, 2)] for start, end in joined if end - start >= LISTED_FROZEN_S]


def look_for_stills(film: Path) -> str:
    """Only the page, without the band of captions, and so fine that a moving pointer counts as movement."""
    looks = f"blackdetect=d=0.5:pic_th=0.9,crop=iw:min(ih\\,{PICTURE_H}):0:0,freezedetect=n=0.00025:d=0.2"
    sound = ["-af", "loudnorm=print_format=json"]
    return run("ffmpeg", "-v", "info", "-i", str(film), "-vf", looks, *sound, "-f", "null", "-").stderr


def whole_file() -> dict:
    probe = json.loads(
        run(
            "ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters", "-of", "json", str(FILM)
        ).stdout
    )
    said = look_for_stills(FILM)
    sound = json.loads(said[said.rindex("{") : said.rindex("}") + 1])
    picture = next(s for s in probe["streams"] if s["codec_type"] == "video")
    return {
        "seconds": round(float(probe["format"]["duration"]), 2),
        "size": f"{picture['width']} x {picture['height']}",
        "bytes": FILM.stat().st_size,
        "comment": probe["format"].get("tags", {}).get("comment", ""),
        "chapters": [[round(float(c["start_time"]), 1), c["tags"]["title"]] for c in probe["chapters"]],
        "loudness_lufs": float(sound["input_i"]),
        "true_peak_db": float(sound["input_tp"]),
        "black_s": [float(x) for x in re.findall(r"black_duration:([\d.]+)", said)],
        "stills": (found := stills(said, redrawn(FILM), float(probe["format"]["duration"]))),
        "frozen_s": [round(end - start, 2) for start, end in found],
    }


def problems(rows: list[dict], film: dict, facts: dict) -> list[str]:
    out = [f"{r['at']} s: caption read {r['caption_read']:.0%}" for r in rows if r["caption_read"] < CAPTION_READ]
    out += [f"{r['at']} s: page read {r['page_read']:.0%}" for r in rows if r["page_read"] < PAGE_READ]
    out += [f"{r['at']} s: the caption lies over the page" for r in rows if r["caption_over_the_page"]]
    shown = {n for r in rows for n in r["numbers"]}
    out += [f"{n} of the recorded run is not on screen" for n in recorded_numbers() if n not in shown]
    out += [f"nothing moves for {s} s" for s in film["frozen_s"] if s > MOST_FROZEN_S]
    if film["seconds"] >= 180:
        out.append("three minutes or longer")
    if len(film["black_s"]) > 2:  # the power cut, and no other black stretch than its fade
        out.append(f"black stretches: {film['black_s']}")
    if [t for _, t in film["chapters"]] != [c["title"] for c in facts["chapters"]]:
        out.append("the chapters in the file are not those of the recording")
    if not -18 <= film["loudness_lufs"] <= -14 or film["true_peak_db"] > -0.9:
        out.append(f"sound: {film['loudness_lufs']} LUFS, peak {film['true_peak_db']} dB")
    if max(quiet_stretches(facts)) > 3:
        out.append("more than three seconds without a voice")
    return out


def frames_sheet(rows: list[dict], folder: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    (w, h), label, across = (480, 270), 26, 5
    down = -(-len(rows) // across)
    sheet = Image.new("RGB", (across * (w + 8), down * (h + label + 8)), "white")
    pen, letters = ImageDraw.Draw(sheet), ImageFont.load_default(17)
    for i, r in enumerate(rows):
        x, y = (i % across) * (w + 8), (i // across) * (h + label + 8)
        frame = Image.new("RGB", (1920, 1080))
        frame.paste(Image.open(folder / f"{i:02d}.png"), (0, 0))
        frame.paste(Image.open(folder / f"{i:02d}-band.png"), (0, PICTURE_H))
        sheet.paste(frame.resize((w, h)), (x, y + label))
        pen.text((x + 4, y + 3), f"{int(r['at'] // 60)}:{r['at'] % 60:04.1f}  {r['line']}", "black", letters)
    sheet.save(VIDEO / "frames.jpg", quality=80)


def notes(facts: dict, film: dict, rows: list[dict], found: list[str], heard: dict) -> str:
    clock = lambda s: f"{int(s // 60)}:{s % 60:04.1f}"  # noqa: E731
    shots = "\n".join(
        f"| {clock(s['at'])} | {s['chapter']} | {s['say']} | {(s['shown'] or [{'words': ['']}])[-1]['words'][0]} |"
        for s in facts["scenes"]
    )
    frozen = f"{max(film['frozen_s'], default=0):.2f}"
    share_heard = f"{heard['matched_in_order']} of {heard['story_words']} words" if heard else "not run"
    return f"""# Notes on the film

Checked on {date.today()}. Page version `{facts["page_version"]}`, commit `{facts["commit"]}`, data `{facts["data_sha256"][:16]}`, film `{facts["film_sha256"][:16]}`.

One visit to `demo/`, recorded in one browser tab without a cut (`scripts/make_recovery_video.js`). The script presses what a visitor presses. The power is cut while line 123 is on its way, as in the recorded run, so the amount is the same $9,000. Until a new page has something to show, the page before it stays, as in a browser window. For that, {facts["blank_pictures_left_out"]} blank pictures were left out while recording. Added to the picture: a drawn mouse pointer and the captions below the page. No generated pictures, no music. The voice is a computer's (`scripts/voice.py`).

## Shots

| Starts | Chapter | Voice and caption | Page title at the end of the line |
|---|---|---|---|
{shots}

## Play check

| What | Result |
|---|---|
| Length, size | {film["seconds"]} s, {film["size"]}, {film["bytes"] / 1e6:.1f} MB |
| The whole file decodes, chapters | yes, {len(film["chapters"])} chapters |
| Sound | {film["loudness_lufs"]} LUFS, highest peak {film["true_peak_db"]} dB |
| Longest pause between two lines | {max(quiet_stretches(facts))} s |
| Longest stretch in which nothing moves, not even the pointer | {frozen} s |
| Voice against the captions, by speech to text | {share_heard} |
| {len(rows)} frames read back by OCR: captions, page | at least {min(r["caption_read"] for r in rows):.0%}, at least {min(r["page_read"] for r in rows):.0%} of the words |
| Amounts of the recorded run on screen | {", ".join(recorded_numbers())} |
| Left to fix | {"; ".join(found) or "nothing"} |

The frames: [frames.jpg](frames.jpg). Every value: [film-check.json](film-check.json). The short copies without sound, [power-cut.mp4](power-cut.mp4) and [power-cut.gif](power-cut.gif), are cut from the same file.
"""


def main() -> int:
    facts = json.loads((VIDEO / "film.json").read_text())
    if hashlib.sha256(FILM.read_bytes()).hexdigest() != facts["film_sha256"]:
        raise SystemExit("video/film.json describes another film: run node scripts/make_recovery_video.js")
    with tempfile.TemporaryDirectory() as d:
        rows = look_at_frames(facts, Path(d))
        frames_sheet(rows, Path(d))
    film = whole_file()
    found = problems(rows, film, facts)
    result = {"film_sha256": facts["film_sha256"], "problems": found, "film": film, "frames": rows}
    (VIDEO / "film-check.json").write_text(json.dumps(result, indent=1) + "\n")
    heard_file = VIDEO / "recovery-narration-check.json"
    heard = json.loads(heard_file.read_text()) if heard_file.exists() else {}
    if heard.get("sha256") != facts["film_sha256"]:
        heard = {}  # it listened to another film
    (VIDEO / "notes.md").write_text(notes(facts, film, rows, found, heard))
    print("\n".join(found) or f"{len(rows)} frames, {film['seconds']} s: nothing to fix")
    return bool(found)


if __name__ == "__main__":
    raise SystemExit(main())
