"""EB-1, a fictional 27.5-inch step-through electric bike (class 2, 48 V, rear hub motor).

161 BOM lines for one build of 500 bikes, in the order an assembly plant groups them:
frame, cockpit, brakes, drivetrain, accessories, fasteners, labels and documents,
packaging, electrical, wheels, final-assembly consumables.

Part numbers are the plant's own internal numbers (EB-...), as bike factories use.
Where the description names a real supplier model, that is only to make the part
recognisable; every price, stock level and lead time here is simulated.

Each line has, for the 3D view, a shape key and one [x, y, z] position (cm) per
place it goes on the bike: x along the bike (front wheel +57, rear wheel -57),
y up from the ground, z sideways (+ is the drive side). Parts that never go on
the bike (charger, manual, carton) sit in the box beside it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .bom_groups import ELECTRICAL, FASTENERS, FINAL, LABELS, PACKAGING, WHEELS
from .bom_parts import PARTS
from .bom_places import OEM, box

BIKES = 500
LINES = 161


@dataclass(frozen=True)
class BomLine:
    line: int
    mpn: str  # the plant's internal part number
    manufacturer: str
    kind: str  # assembly group: frame, cockpit, brakes, drivetrain, ...
    package: str  # shape key for the 3D view
    designators: list[str]  # where it goes on the bike ("front wheel", "left grip", "box")
    qty_per_bike: int
    approved_price: float  # USD per unit, simulated
    ppv: float  # pre-approved price variance, 0.05 = 5 %
    description: str
    name: str = ""  # short plain name, English
    alt: bool = False  # a second approved supplier exists for this exact part
    xy: list[list[float]] = field(default_factory=list)  # one [x, y, z] per designator

    @property
    def qty(self) -> int:
        return self.qty_per_bike * BIKES

    def to_dict(self) -> dict:
        d = asdict(self)
        d["qty"] = self.qty
        return d


# The story lines (see harness.story_changes and the README).
CRASH_LINE, SHORT_LINE, PRICE_LINE = 123, 131, 140


GROUP_CODES = {
    "frame": "FRM",
    "cockpit": "CPT",
    "brakes": "BRK",
    "drivetrain": "DRV",
    "accessories": "ACC",
    "fasteners": "FST",
    "labels": "LBL",
    "packaging": "PKG",
    "electrical": "ELE",
    "wheels": "WHL",
    "final assembly": "FIN",
}


def _rows() -> list[tuple]:
    """Every line in one shape: group, shape, name, maker, quantity per bike, price, variance, second
    supplier, description, places."""
    rows: list[tuple] = list(PARTS)
    for spec, job, n, price, xyz in FASTENERS:
        rows.append(
            ("fasteners", "bolt", f"Screws for {job}", OEM, n, price, 0.05, False, f"{spec}, {job}", [(job, xyz)])
        )
    for i, (shape, name, xyz) in enumerate(LABELS):
        price, where = 0.04 if shape == "label" else 0.35, [("frame" if xyz else "box", xyz or box(8 + i))]
        rows.append(("labels", shape, name, OEM, 1, price, 0.05, False, name, where))
    for i, (shape, name, price) in enumerate(PACKAGING):
        rows.append(("packaging", shape, name, OEM, 1, price, 0.05, False, name, [("box", box(16 + i))]))
    rows += [("electrical", *row) for row in ELECTRICAL]
    rows += [("wheels", *row) for row in WHEELS]
    for shape, name, n, price, xyz in FINAL:
        where = [("box" if xyz[2] > 30 else "frame", xyz)]
        rows.append(("final assembly", shape, name, OEM, n, price, 0.05, False, name, where))
    return rows


def build_bom() -> list[BomLine]:
    return [
        BomLine(
            line=no,
            mpn=f"EB1-{GROUP_CODES[grp]}-{no:03d}",
            manufacturer=mfr,
            kind=grp,
            package=shape,
            designators=[w for w, _ in where],
            qty_per_bike=n,
            approved_price=price,
            ppv=ppv,
            description=desc,
            name=name,
            alt=alt,
            xy=[list(x) for _, x in where],
        )
        for no, (grp, shape, name, mfr, n, price, ppv, alt, desc, where) in enumerate(_rows(), start=1)
    ]


BOM = build_bom()
BY_LINE = {b.line: b for b in BOM}


def po_total(bom: list[BomLine] = BOM) -> float:
    return round(sum(b.qty * b.approved_price for b in bom), 2)


if __name__ == "__main__":
    print(len(BOM), "lines; total", po_total())
    for n in (118, 122, CRASH_LINE, SHORT_LINE, PRICE_LINE, 150):
        b = BY_LINE[n]
        print(n, b.mpn, b.name, b.qty, b.approved_price, b.ppv, b.alt)
    print(sum(b.alt for b in BOM), "lines with a second approved supplier")
