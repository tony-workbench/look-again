"""Split the demo's e-bike picture into clean part layers with Seedream 5.5 (fal.ai, layerize).

  FAL_KEY=... python scripts/layer_parts.py       # writes build/parts/ (layers + layers.json)
  node scripts/build_parts.js                     # then turns them into demo/img/parts/

Two calls. The first splits demo/img/ebike.jpg into the bike's parts, each a transparent PNG with
its place in the picture. The front wheel comes back with its disc brake on it, and the demo shows
the brake as a part of its own, so the second call splits that one layer into wheel and brake;
splitting a layer of the same result keeps every part drawn the same way. The prompts and the
model are written to demo/img/parts/source.json, so the pictures can be made again.
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain.model import _fal_key  # noqa: E402

MODEL = "bytedance/seedream/v5.5/layerize"
OUT = ROOT / "build" / "parts"
BIKE = ("Separate this e-bike into its parts, each as its own layer: rear wheel (tire, rim, spokes, hub, cassette), "
        "front wheel (tire, rim, spokes, hub, brake disc), frame and fork, battery pack on the down tube, handlebar and "
        "stem with grips, saddle and seat post, crank with chainring, pedals and chain, rear derailleur, rear rack, front "
        "fender, rear fender, headlight, rear light. Keep the plain background as the base.")
WHEEL = ("Separate this bicycle front wheel into exactly two layers: 1 the front disc brake, meaning the silver brake rotor "
         "and the black caliper; 2 the front wheel itself (tire, rim, spokes, hub) with nothing of the brake. The base is "
         "the empty background.")


def layerize(image: Path, prompt: str, max_images: int, into: Path) -> list[dict]:
    kind = "png" if image.suffix == ".png" else "jpeg"
    body = {"image_url": f"data:image/{kind};base64," + base64.b64encode(image.read_bytes()).decode(),
            "prompt": prompt, "max_images": max_images, "image_size": "auto_2K"}
    r = httpx.post(f"https://fal.run/{MODEL}", json=body, timeout=600,
                   headers={"Authorization": f"Key {_fal_key()}"})
    r.raise_for_status()
    into.mkdir(parents=True, exist_ok=True)
    layers = []
    for i, l in enumerate(r.json()["layers"]):
        f = into / f"{i:02d}.png"
        f.write_bytes(httpx.get(l["image"]["url"], timeout=120).content)
        layers.append({"file": f.name, "name": l.get("name"), "box": (l.get("bounding_box") or {}).get("absolute"),
                       "z": l.get("z_index")})
    (into / "layers.json").write_text(json.dumps(layers, indent=1))
    return layers


def main() -> None:
    if not _fal_key():
        sys.exit("set FAL_KEY (or FAL_KEY_B64)")
    bike = layerize(ROOT / "demo/img/ebike.jpg", BIKE, 20, OUT / "bike")
    front = next(i for i, l in enumerate(bike) if (l["name"] or "").lower().startswith("front wheel"))
    layerize(OUT / "bike" / bike[front]["file"], WHEEL, 4, OUT / "front_wheel")
    (ROOT / "demo/img/parts/source.json").write_text(json.dumps(
        {"model": MODEL, "image": "demo/img/ebike.jpg", "calls": [{"prompt": BIKE}, {"layer": "front wheel", "prompt": WHEEL}]},
        indent=1))
    for l in bike:
        print(l["file"], l["name"], l["box"])


if __name__ == "__main__":
    main()
