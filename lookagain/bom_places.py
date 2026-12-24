"""Where things are on the bike, in cm, for the 3D view (see bom.py)."""

from __future__ import annotations

# Anchor points on the bike (cm).
F_AXLE, R_AXLE, BB = (57.0, 35.0, 0.0), (-57.0, 35.0, 0.0), (0.0, 28.0, 0.0)
BAR, SEAT, BOX = (38.0, 104.0, 0.0), (-17.0, 100.0, 0.0), (0.0, 6.0, 46.0)
OEM = "OEM (simulated)"


def at(*xyz: float) -> list[float]:
    return [float(v) for v in xyz]


def box(i: int) -> list[float]:
    """Spot i in the parts box beside the bike."""
    return at(BOX[0] - 30 + (i % 8) * 8.5, BOX[1] + (i // 8) * 4, BOX[2] + (i % 3) * 3)
