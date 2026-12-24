# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read each line of the demo video's narration aloud once, with ElevenLabs, and keep the clips.

    python scripts/voice.py        # which lines have no clip yet, and what reading them costs; sends nothing
    python scripts/voice.py check  # the same for the check: transcribe the finished video, compare it with the lines
    python scripts/voice.py [check] --unit-price USD --max-usd USD --spend PLAN    # really send (scripts/paid.py)

The clips are video/recovery-voice/<id>.mp3 for the lines of video/narration.json. Beside each clip a .txt holds
the words it says, so a changed line is read again and an unchanged one never is. Needs ELEVENLABS_API_KEY only to
send. The key goes to api.elevenlabs.io and nowhere else. LA_NARRATOR picks the voice.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import secrets
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from scripts import paid  # noqa: E402

API = "https://api.elevenlabs.io/v1"
MODEL, HEARING = "eleven_v4", "scribe_v1"
SCENES = ROOT / "video" / "narration.json"
CLIPS = ROOT / "video" / "recovery-voice"
VIDEO = ROOT / "video" / "look-again-recovery.mp4"
CHECKED = ROOT / "video" / "recovery-narration-check.json"


def scenes() -> list[dict[str, str]]:
    return json.loads(SCENES.read_text())


def has_clip(line: str, out: Path) -> bool:
    words = out.with_suffix(".txt")
    return out.exists() and words.exists() and words.read_text() == line


def reading(scene: dict[str, str]) -> paid.Item:
    said = scene["say"]
    voice = settings.text("LA_NARRATOR")
    return paid.Item(
        id=scene["id"],
        url=f"{API}/text-to-speech/{voice}?output_format=mp3_44100_128",
        about={"model": MODEL, "voice": voice, "text": said},
        units=len(said),
        body=lambda: json.dumps({"text": said, "model_id": MODEL}).encode(),
    )


def _key() -> dict[str, str]:
    key = settings.find("ELEVENLABS_API_KEY")
    if not key:
        raise paid.PaidError("--spend needs ELEVENLABS_API_KEY")
    return {"xi-api-key": key}


def read_aloud(job: paid.Job) -> None:
    key = _key()
    for item in job.items:
        out = CLIPS / f"{item.id}.mp3"
        answer = job.send(item, key, timeout=120)
        paid.keep(out, answer.body)
        paid.keep(out.with_suffix(".txt"), str(item.about["text"]).encode())
        print(f"{out.relative_to(ROOT)}: {len(answer.body)} bytes, charged {answer.charged or 'not reported'}")


# --- the check ------------------------------------------------------------------------------------------


def words(text: str) -> list[str]:
    text = text.lower()
    for heard, one in (
        ("rule gate", "rulegate"),
        ("crew a i", "crewai"),
        ("crew ai", "crewai"),
        ("pub/sub", "pub sub"),
    ):
        text = text.replace(heard, one)
    return re.findall(r"[a-z0-9]+", text)


@contextmanager
def hearing() -> Iterator[paid.Item]:
    """The finished video's sound as one speech-to-text request."""
    with tempfile.TemporaryDirectory() as d:
        audio = Path(d) / "a.mp3"
        cut = ["ffmpeg", "-loglevel", "error", "-y", "-i", str(VIDEO), "-vn", "-ac", "1"]
        subprocess.run([*cut, "-fflags", "+bitexact", "-flags:a", "+bitexact", str(audio)], check=True)
        sound = audio.read_bytes()
    bound = "lookagain" + secrets.token_hex(8)
    head = (
        f'--{bound}\r\nContent-Disposition: form-data; name="model_id"\r\n\r\n{HEARING}\r\n'
        f'--{bound}\r\nContent-Disposition: form-data; name="file"; filename="a.mp3"\r\n'
        "Content-Type: audio/mpeg\r\n\r\n"
    )
    video = hashlib.sha256(VIDEO.read_bytes()).hexdigest()
    yield paid.Item(
        id="heard",
        url=f"{API}/speech-to-text",
        about={"model": HEARING, "video": VIDEO.name, "sha256": video},
        units=1,
        body=lambda: head.encode() + sound + f"\r\n--{bound}--\r\n".encode(),
        content_type=f"multipart/form-data; boundary={bound}",
    )


def compare(heard: str) -> dict[str, object]:
    """The share of the scenes' words heard in order (a word-level diff)."""
    want = [w for s in scenes() for w in words(s["say"])]
    got = words(heard)
    diff = difflib.SequenceMatcher(a=want, b=got, autojunk=False)
    matched = sum(b.size for b in diff.get_matching_blocks())
    return {
        "story_words": len(want),
        "heard_words": len(got),
        "matched_in_order": matched,
        "share": round(matched / len(want), 4),
        "differences": [
            (t, " ".join(want[i1:i2]), " ".join(got[j1:j2])) for t, i1, i2, j1, j2 in diff.get_opcodes() if t != "equal"
        ],
        "heard": heard,
    }


def check(job: paid.Job) -> None:
    out = compare(json.loads(job.send(job.items[0], _key(), timeout=300).body)["text"])
    out = {"sha256": job.items[0].about["sha256"], **out}
    CHECKED.write_text(json.dumps(out, indent=1) + "\n")
    print(f"{out['matched_in_order']} of {out['story_words']} words heard in order ({out['share']:.1%})")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", nargs="?", choices=["read", "check"], default="read")
    paid.add_options(ap)
    a = ap.parse_args()
    if a.what == "check":
        with hearing() as item:
            job = paid.Job("voice-check", "video", [item], a.unit_price, a.max_usd)
    else:
        todo = [s for s in scenes() if not has_clip(s["say"], CLIPS / f"{s['id']}.mp3")]
        if not todo:
            print("every line has its clip; nothing to pay for")
            return 0
        job = paid.Job("voice", "characters", [reading(s) for s in todo], a.unit_price, a.max_usd)
    if not a.spend:
        job.show()
        return 0
    job.approve(a.spend)
    if a.what == "check":
        check(job)
    else:
        read_aloud(job)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except paid.PaidError as e:
        raise SystemExit(f"voice: {e}") from None
