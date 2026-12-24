"""Split the demo's e-bike picture into clean part layers with Seedream 5.5 (fal.ai, layerize).

  python scripts/layer_parts.py       # the two requests and what they cost; sends nothing
  python scripts/layer_parts.py --unit-price USD --max-usd USD --spend PLAN     # really send (scripts/paid.py)
  node scripts/build_parts.js         # then turns build/parts/ (layers + layers.json) into demo/img/parts/

Two calls. The first splits demo/img/ebike.jpg into the bike's parts, each a transparent PNG with
its place in the picture. The front wheel comes back with its disc brake on it, and the demo shows
the brake as a part of its own, so the second call splits that one layer into wheel and brake;
splitting a layer of the same result keeps every part drawn the same way. The prompts and the
model are written to demo/img/parts/source.json, so the pictures can be made again.
Needs FAL_KEY (or FAL_KEY_B64) only to send. If the first call is done and the second was cut, run it again:
the layers of the first are still in build/parts/bike and it is not sent twice.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain.model import _fal_key  # noqa: E402
from scripts import paid  # noqa: E402

MODEL = "bytedance/seedream/v5.5/layerize"
OUT = ROOT / "build" / "parts"
PICTURE = ROOT / "demo" / "img" / "ebike.jpg"
PNG = b"\x89PNG\r\n\x1a\n"
BIKE = (
    "Separate this e-bike into its parts, each as its own layer: rear wheel (tire, rim, spokes, hub, cassette), "
    "front wheel (tire, rim, spokes, hub, brake disc), frame and fork, battery pack on the down tube, handlebar and "
    "stem with grips, saddle and seat post, crank with chainring, pedals and chain, rear derailleur, rear rack, front "
    "fender, rear fender, headlight, rear light. Keep the plain background as the base."
)
WHEEL = (
    "Separate this bicycle front wheel into exactly two layers: 1 the front disc brake, meaning the silver brake rotor "
    "and the black caliper; 2 the front wheel itself (tire, rim, spokes, hub) with nothing of the brake. The base is "
    "the empty background."
)


def request(name: str, prompt: str, max_images: int, image: Path, says: str) -> paid.Item:
    def body() -> bytes:
        kind = "png" if image.suffix == ".png" else "jpeg"
        data = f"data:image/{kind};base64," + base64.b64encode(image.read_bytes()).decode()
        return json.dumps(
            {"image_url": data, "prompt": prompt, "max_images": max_images, "image_size": "auto_2K"}
        ).encode()

    about: dict[str, object] = {"model": MODEL, "image": says, "prompt": prompt, "max_images": max_images}
    return paid.Item(name, f"https://fal.run/{MODEL}", about | {"image_size": "auto_2K"}, max_images, body)


def save_layers(answer: bytes, into: Path) -> list[dict]:
    """Fetch each layer of an answer, then write layers.json, which says that all of them are here."""
    layers = []
    for i, layer in enumerate(json.loads(answer)["layers"]):
        name = f"{i:02d}.png"
        got = paid.download(layer["image"]["url"], into / name, PNG)
        box = (layer.get("bounding_box") or {}).get("absolute")
        layers.append({"file": name, "name": layer.get("name"), "box": box, "z": layer.get("z_index"), "download": got})
    paid.keep(into / "layers.json", json.dumps(layers, indent=1).encode())
    return layers


def finish(name: str) -> None:
    """Fetch the layers of an answer that is here. The answer holds signed addresses, so it goes once all are saved."""
    answer = OUT / name / "answer.json"
    if answer.exists():
        for x in save_layers(answer.read_bytes(), OUT / name):
            print(name, x["file"], x["name"], x["box"])
        answer.unlink()


def front_wheel() -> Path:
    """The front wheel's picture among the layers of the first call."""
    layers = json.loads((OUT / "bike" / "layers.json").read_text())
    return OUT / "bike" / next(x["file"] for x in layers if (x["name"] or "").lower().startswith("front wheel"))


def items() -> list[paid.Item]:
    """What is still to be made: a finished call's layers.json is there already."""
    out = []
    if not (OUT / "bike" / "layers.json").exists():
        sha = hashlib.sha256(PICTURE.read_bytes()).hexdigest()
        out.append(request("bike", BIKE, 20, PICTURE, f"demo/img/ebike.jpg, sha256 {sha}"))
    if not (OUT / "front_wheel" / "layers.json").exists():
        out.append(request("front_wheel", WHEEL, 4, Path("later.png"), "the front wheel layer of the bike"))
    return out


def send(job: paid.Job) -> None:
    key = _fal_key()
    if not key:
        raise paid.PaidError("--spend needs FAL_KEY (or FAL_KEY_B64)")
    for item in job.items:
        if item.id == "front_wheel":
            item = request("front_wheel", WHEEL, 4, front_wheel(), "the front wheel layer of the bike")
        answer = job.send(item, {"Authorization": f"Key {key}"})
        paid.keep(OUT / item.id / "answer.json", answer.body)  # paid for: kept until every layer is saved
        finish(item.id)
    source = {
        "model": MODEL,
        "image": "demo/img/ebike.jpg",
        "calls": [{"prompt": BIKE}, {"layer": "front wheel", "prompt": WHEEL}],
    }
    paid.keep(ROOT / "demo/img/parts/source.json", json.dumps(source, indent=1).encode())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    paid.add_options(ap)
    a = ap.parse_args()
    for name in ("bike", "front_wheel"):  # an earlier call whose downloads were cut: already paid, so no plan needed
        finish(name)
    job = paid.Job("layer-parts", "pictures at most", items(), a.unit_price, a.max_usd)
    if not job.items:
        print("build/parts/ holds both answers; nothing to pay for")
        return 0
    if not a.spend:
        job.show()
        return 0
    job.approve(a.spend)
    send(job)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except paid.PaidError as e:
        raise SystemExit(f"layer_parts: {e}") from None
