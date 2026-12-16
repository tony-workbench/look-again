"""Read each line of the demo video's narration aloud once, with ElevenLabs, and keep the clips.

    python scripts/voice.py        # writes video/recovery-voice/<id>.mp3 for demo/data/recovery.json
    python scripts/voice.py check  # transcribes the finished video and compares it with the scenes' lines

Needs ELEVENLABS_API_KEY only for lines that have no clip yet: beside each clip a .txt holds the
words it says, so a changed line is read again and an unchanged one never is. The key goes to
api.elevenlabs.io and nowhere else. LA_NARRATOR picks the voice.
"""
from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "api.elevenlabs.io"
NARRATOR = os.environ.get("LA_NARRATOR", "HfuFKHErBc2VJzyaFkGb")
MODEL = "eleven_v4"
SPOKEN = [("Rulegate", "Rule gate"), ("CrewAI", "Crew A I")]   # how to say what the captions spell
SCENES = ROOT / "demo" / "data" / "recovery.json"
VIDEO = ROOT / "video" / "look-again-recovery.mp4"


def spoken(line: str) -> str:
    for written, said in SPOKEN:
        line = line.replace(written, said)
    return line


def clip(line: str, out: Path) -> Path:
    said, words = spoken(line), out.with_suffix(".txt")
    if out.exists() and words.exists() and words.read_text() == said:
        return out
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise SystemExit(f"no clip at {out} and no ELEVENLABS_API_KEY to make one")
    req = urllib.request.Request(f"https://{HOST}/v1/text-to-speech/{NARRATOR}?output_format=mp3_44100_128",
                                 data=json.dumps({"text": said, "model_id": MODEL}).encode(), method="POST",
                                 headers={"xi-api-key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as reply:
        audio = reply.read()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(audio)
    words.write_text(said)
    return out


def words(text: str) -> list[str]:
    import re
    return re.findall(r"[a-z0-9]+", text.lower().replace("rule gate", "rulegate").replace("crew a i", "crewai")
                      .replace("crew ai", "crewai").replace("pub/sub", "pub sub"))


def check() -> dict:
    """What the finished video says, heard by ElevenLabs' speech-to-text, against the scenes' lines:
    the share of their words heard in order (a word-level diff), saved to video/recovery-narration-check.json."""
    import difflib
    import subprocess
    import tempfile
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise SystemExit("needs ELEVENLABS_API_KEY")
    with tempfile.TemporaryDirectory() as d:
        audio = Path(d) / "a.mp3"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(VIDEO),
                        "-vn", "-ac", "1", str(audio)], check=True)
        bound = "lookagain" + os.urandom(8).hex()
        body = (f"--{bound}\r\nContent-Disposition: form-data; name=\"model_id\"\r\n\r\nscribe_v1\r\n"
                f"--{bound}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\n"
                "Content-Type: audio/mpeg\r\n\r\n").encode() + audio.read_bytes() + f"\r\n--{bound}--\r\n".encode()
        req = urllib.request.Request(f"https://{HOST}/v1/speech-to-text", data=body, method="POST",
                                     headers={"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={bound}"})
        with urllib.request.urlopen(req, timeout=300) as reply:
            heard = json.loads(reply.read())["text"]
    lines = json.loads(SCENES.read_text())
    want = [w for s in lines for w in words(s["say"])]
    got = words(heard)
    sm = difflib.SequenceMatcher(a=want, b=got, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    out = {"story_words": len(want), "heard_words": len(got), "matched_in_order": matched,
           "share": round(matched / len(want), 4),
           "differences": [(t, " ".join(want[i1:i2]), " ".join(got[j1:j2])) for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal"],
           "heard": heard}
    (ROOT / "video" / "recovery-narration-check.json").write_text(json.dumps(out, indent=1) + "\n")
    return out


def main() -> None:
    import sys
    if sys.argv[1:] == ["check"]:
        r = check()
        print(f"{r['matched_in_order']} of {r['story_words']} words heard in order ({r['share']:.1%})")
        for d in r["differences"]:
            print(" ", d)
        return
    for scene in json.loads(SCENES.read_text()):
        print(clip(scene["say"], ROOT / "video" / "recovery-voice" / f"{scene['id']}.mp3").relative_to(ROOT))


if __name__ == "__main__":
    main()
