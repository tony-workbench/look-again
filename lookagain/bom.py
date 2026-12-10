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

from dataclasses import dataclass, field, asdict

BIKES = 500
LINES = 161

# Anchor points on the bike (cm).
F_AXLE, R_AXLE, BB = (57.0, 35.0, 0.0), (-57.0, 35.0, 0.0), (0.0, 28.0, 0.0)
BAR, SEAT, BOX = (38.0, 104.0, 0.0), (-17.0, 100.0, 0.0), (0.0, 6.0, 46.0)


@dataclass
class BomLine:
    line: int
    mpn: str              # the plant's internal part number
    manufacturer: str
    kind: str             # assembly group: frame, cockpit, brakes, drivetrain, ...
    package: str          # shape key for the 3D view
    designators: list[str]  # where it goes on the bike ("front wheel", "left grip", "box")
    qty_per_bike: int
    approved_price: float   # USD per unit, simulated
    ppv: float              # pre-approved price variance, 0.05 = 5 %
    description: str
    name: str = ""          # short plain name, English
    alt: bool = False       # a second approved supplier exists for this exact part
    xy: list[list[float]] = field(default_factory=list)  # one [x, y, z] per designator

    @property
    def qty(self) -> int:
        return self.qty_per_bike * BIKES

    def to_dict(self) -> dict:
        d = asdict(self)
        d["qty"] = self.qty
        return d


def _p(*xyz) -> list[float]:
    return [float(v) for v in xyz]


def _box(i: int) -> list[float]:
    """Spot i in the parts box beside the bike."""
    return _p(BOX[0] - 30 + (i % 8) * 8.5, BOX[1] + (i // 8) * 4, BOX[2] + (i % 3) * 3)


# (group, shape, name, manufacturer, qty per bike, USD, ppv, alt, description, [(where, xyz), ...])
# Groups are numbered in BOM order; the lines are numbered 1..161 in this order.
_C = "OEM (simulated)"
PARTS = [
    # --- frame and fork (1-10) ---
    ("frame", "frame", "Frame", "Frame maker (simulated)", 1, 95.00, 0, False,
     "Frame, 6061 aluminium, step-through, size M, battery rail bosses", [("frame", _p(0, 0, 0))]),
    ("frame", "fork", "Suspension fork", _C, 1, 38.00, 0, True,
     "Suspension fork 27.5 in, 80 mm travel, 1-1/8 in steerer, post mount", [("front", _p(*F_AXLE))]),
    ("frame", "headset", "Headset", _C, 1, 4.20, 0, False,
     "Headset, semi-integrated 1-1/8 in, sealed bearings", [("head tube", _p(46, 83, 0))]),
    ("frame", "ring", "Fork crown race", _C, 1, 0.35, 0.05, False,
     "Crown race 30.0 mm", [("fork crown", _p(48, 73, 0))]),
    ("frame", "spacer", "Headset spacers", _C, 1, 0.40, 0.05, False,
     "Headset spacer set 5/10/15 mm, alloy", [("steerer", _p(44, 94, 0))]),
    ("frame", "cap", "Top cap and bolt", _C, 1, 0.55, 0.05, False,
     "Top cap with M6 bolt", [("steerer top", _p(43, 98, 0))]),
    ("frame", "hanger", "Derailleur hanger", "Frame maker (simulated)", 1, 1.80, 0, False,
     "Replaceable derailleur hanger, frame-specific", [("rear dropout", _p(-57, 30, 7))]),
    ("frame", "film", "Chainstay protector", _C, 1, 0.30, 0.05, False,
     "Chainstay protector film, 250 mm", [("chainstay", _p(-28, 33, 6))]),
    ("frame", "guide", "Cable guides", _C, 1, 0.25, 0.05, False,
     "Down-tube cable guide set", [("down tube", _p(20, 46, -3))]),
    ("frame", "grommet", "Cable grommets", _C, 2, 0.12, 0.05, False,
     "Rubber grommets for internal routing", [("head tube", _p(40, 72, 3)), ("bottom bracket", _p(4, 30, 3))]),
    # --- cockpit and seat (11-19) ---
    ("cockpit", "stem", "Stem", _C, 1, 6.50, 0, False,
     "Stem, alloy, adjustable angle, 31.8 mm clamp", [("steerer", _p(42, 101, 0))]),
    ("cockpit", "bar", "Handlebar", _C, 1, 5.80, 0, False,
     "Handlebar, riser, 680 mm, 31.8 mm", [("cockpit", _p(*BAR))]),
    ("cockpit", "grip", "Grips", _C, 2, 1.20, 0.05, False,
     "Ergonomic lock-on grip", [("left grip", _p(38, 104, -30)), ("right grip", _p(38, 104, 30))]),
    ("cockpit", "plug", "Bar end plugs", _C, 2, 0.08, 0.05, False,
     "Bar end plug", [("left end", _p(38, 104, -34.5)), ("right end", _p(38, 104, 34.5))]),
    ("cockpit", "bell", "Bell", _C, 1, 0.90, 0, False,
     "Bell, 22.2 mm clamp", [("left bar", _p(38, 106, -20))]),
    ("cockpit", "saddle", "Saddle", "Velo", 1, 7.80, 0, False,
     "Comfort saddle with handle (Velo-type, simulated part number)", [("seat", _p(*SEAT))]),
    ("cockpit", "seatpost", "Seatpost", _C, 1, 4.60, 0, False,
     "Seatpost, alloy, 31.6 x 350 mm", [("seat tube", _p(-15, 90, 0))]),
    ("cockpit", "clamp", "Seatpost clamp", _C, 1, 1.10, 0, False,
     "Seatpost clamp, quick release, 34.9 mm", [("seat tube top", _p(-14, 82, 0))]),
    ("cockpit", "clip", "Bar cable clips", _C, 2, 0.10, 0.05, False,
     "Cable clip for handlebar", [("left bar", _p(37, 103, -10)), ("right bar", _p(37, 103, 10))]),
    # --- brakes (20-30) ---
    ("brakes", "caliper", "Front brake", "Shimano", 1, 16.50, 0, True,
     "Hydraulic disc brake, lever + hose + caliper, front (Shimano BR-MT200 / BL-MT200 type)",
     [("front", _p(52, 41, -8))]),
    ("brakes", "caliper", "Rear brake", "Shimano", 1, 17.20, 0, True,
     "Hydraulic disc brake, lever + hose + caliper, rear (Shimano BR-MT200 / BL-MT200 type)",
     [("rear", _p(-51, 41, -8))]),
    ("brakes", "sensor", "Brake cut-off sensors", _C, 2, 0.80, 0, False,
     "Magnetic brake sensor that cuts motor power", [("left lever", _p(37, 105, -25)), ("right lever", _p(37, 105, 25))]),
    ("brakes", "rotor", "Front disc rotor", _C, 1, 3.40, 0, False,
     "Disc rotor 180 mm, 6-bolt", [("front", _p(57, 35, -7))]),
    ("brakes", "rotor", "Rear disc rotor", _C, 1, 3.40, 0, False,
     "Disc rotor 180 mm, 6-bolt", [("rear", _p(-57, 35, -7))]),
    ("brakes", "bolt", "Rotor bolts", _C, 12, 0.04, 0.05, False,
     "Rotor bolt T25, M5 x 10", [("front", _p(57, 38, -7.5)), ("rear", _p(-57, 38, -7.5))]),
    ("brakes", "adapter", "Front caliper adapter", _C, 1, 0.90, 0, False,
     "Post mount adapter 160 to 180 mm", [("front", _p(51, 43, -7))]),
    ("brakes", "adapter", "Rear caliper adapter", _C, 1, 0.90, 0, False,
     "Post mount adapter 160 to 180 mm", [("rear", _p(-50, 43, -7))]),
    ("brakes", "bolt", "Caliper bolts", _C, 4, 0.06, 0.05, False,
     "Caliper mounting bolt M6 x 18", [("front", _p(52, 44, -9)), ("rear", _p(-51, 44, -9))]),
    ("brakes", "clip", "Brake hose clips", _C, 6, 0.03, 0.05, False,
     "Hose clip, frame", [("down tube", _p(26, 56, -3)), ("chainstay", _p(-30, 32, -6))]),
    ("brakes", "guide", "Fork hose guide", _C, 1, 0.15, 0.05, False,
     "Brake hose guide on fork leg", [("fork", _p(54, 56, -6))]),
    # --- drivetrain (31-45) ---
    ("drivetrain", "crank", "Crankset", _C, 1, 14.00, 0, True,
     "Crankset 170 mm, 44T, with chain guard ring", [("bottom bracket", _p(*BB))]),
    ("drivetrain", "bb", "Bottom bracket", _C, 1, 3.80, 0, False,
     "Bottom bracket, square taper, 68 x 122 mm", [("bottom bracket", _p(0, 28, 0))]),
    ("drivetrain", "chain", "Chain", "KMC", 1, 6.20, 0, True,
     "Chain, 9-speed, e-bike rated (KMC e9 type)", [("drive side", _p(0, 0, 0))]),
    ("drivetrain", "cassette", "Cassette", _C, 1, 9.80, 0, False,
     "Cassette 9-speed 11-36T", [("rear", _p(-57, 35, 6))]),
    ("drivetrain", "derailleur", "Rear derailleur", _C, 1, 12.50, 0, True,
     "Rear derailleur 9-speed, long cage", [("rear", _p(-58, 25, 8))]),
    ("drivetrain", "shifter", "Shifter", _C, 1, 6.40, 0, False,
     "Trigger shifter 9-speed, right", [("right bar", _p(37, 103, 23))]),
    ("drivetrain", "cable", "Shift cable", _C, 1, 0.45, 0.05, False,
     "Shift cable, stainless, 2100 mm", [("frame", _p(0, 0, 0))]),
    ("drivetrain", "housing", "Shift housing", _C, 1, 0.60, 0.05, False,
     "Shift housing 4 mm, 1.6 m", [("frame", _p(0, 0, 0))]),
    ("drivetrain", "cap", "Housing end caps", _C, 6, 0.02, 0.05, False,
     "Housing end cap 4 mm", [("shifter", _p(36, 102, 22)), ("derailleur", _p(-56, 31, 8))]),
    ("drivetrain", "pedal", "Pedals", "Wellgo", 1, 4.90, 0, False,
     "Platform pedals, pair, with reflectors (Wellgo type)", [("right", _p(14, 20, 13)), ("left", _p(-14, 36, -13))]),
    ("drivetrain", "guard", "Chain guard", _C, 1, 1.40, 0, False,
     "Chain guard, half cover", [("drive side", _p(-20, 32, 9))]),
    ("drivetrain", "bolt", "Crank bolts", _C, 2, 0.08, 0.05, False,
     "Crank bolt M8 x 16", [("right", _p(0, 28, 9)), ("left", _p(0, 28, -9))]),
    ("drivetrain", "guard", "Derailleur guard", _C, 1, 1.10, 0, False,
     "Derailleur guard, steel", [("rear", _p(-60, 22, 12))]),
    ("drivetrain", "crimp", "Cable end crimps", _C, 2, 0.01, 0.05, False,
     "Cable end crimp", [("derailleur", _p(-56, 24, 9))]),
    ("drivetrain", "guide", "BB cable guide", _C, 1, 0.20, 0.05, False,
     "Cable guide under bottom bracket", [("bottom bracket", _p(0, 24, 0))]),
    # --- accessories and lights (46-59) ---
    ("accessories", "fender_front", "Front fender", _C, 1, 3.20, 0, False,
     "Front fender 60 mm, aluminium", [("front", _p(*F_AXLE))]),
    ("accessories", "fender_rear", "Rear fender", _C, 1, 3.60, 0, False,
     "Rear fender 60 mm, aluminium", [("rear", _p(*R_AXLE))]),
    ("accessories", "stay", "Front fender stays", _C, 1, 0.70, 0.05, False,
     "Fender stay pair, front", [("front", _p(*F_AXLE))]),
    ("accessories", "stay", "Rear fender stays", _C, 1, 0.80, 0.05, False,
     "Fender stay pair, rear", [("rear", _p(*R_AXLE))]),
    ("accessories", "rack", "Rear rack", _C, 1, 9.40, 0, False,
     "Rear rack, 25 kg, with light mount", [("rear", _p(-42, 76, 0))]),
    ("accessories", "kickstand", "Kickstand", _C, 1, 4.20, 0, False,
     "Kickstand, adjustable, rear mount", [("rear", _p(-36, 25, 9))]),
    ("accessories", "light_front", "Headlight", "Spanninga", 1, 7.90, 0, False,
     "Headlight 70 lux, 6-60 V e-bike input (Spanninga Kendo XE type)", [("front", _p(50, 83, 0))]),
    ("accessories", "light_rear", "Tail light", _C, 1, 4.80, 0, False,
     "Tail light for rack, 6-60 V", [("rack", _p(-63, 74, 0))]),
    ("accessories", "reflector", "Front reflector", _C, 1, 0.35, 0, False,
     "Front reflector, white", [("handlebar", _p(41, 97, 0))]),
    ("accessories", "reflector", "Rear reflector", _C, 1, 0.35, 0, False,
     "Rear reflector, red", [("rear", _p(-65, 69, 0))]),
    ("accessories", "reflector", "Spoke reflectors", _C, 2, 0.20, 0.05, False,
     "Spoke reflector, amber", [("front wheel", _p(57, 52, 0)), ("rear wheel", _p(-57, 52, 0))]),
    ("accessories", "mudflap", "Mudflap", _C, 1, 0.40, 0.05, False,
     "Front mudflap", [("front fender", _p(70, 18, 0))]),
    ("accessories", "bracket", "Headlight bracket", _C, 1, 0.60, 0, False,
     "Headlight bracket, fork crown", [("front", _p(50, 79, 0))]),
    ("accessories", "lock", "Frame lock", _C, 1, 6.50, 0, False,
     "Ring lock on seatstays, keyed", [("rear", _p(-50, 58, 0))]),
]

# Fasteners (60-91): one line per size and job, as a plant BOM lists them.
FASTENERS = [
    ("M5 x 18 socket cap, black", "stem steerer clamp", 2, 0.05, _p(42, 101, 3)),
    ("M5 x 16 socket cap, black", "stem faceplate", 4, 0.05, _p(40, 104, 3)),
    ("M5 x 10 button head, stainless", "bottle bosses", 2, 0.04, _p(16, 49, 0)),
    ("M5 x 12 button head, stainless", "rack to seatstays", 2, 0.04, _p(-40, 72, 5)),
    ("M6 x 16 socket cap, stainless", "rack to dropouts", 2, 0.06, _p(-56, 42, 6)),
    ("M5 flat washer DIN 125, stainless", "rack", 8, 0.01, _p(-48, 60, 6)),
    ("M5 nyloc nut DIN 985, stainless", "rack", 4, 0.02, _p(-48, 64, 6)),
    ("M5 x 10 button head, stainless", "rear fender bridge", 1, 0.04, _p(-38, 70, 0)),
    ("M5 x 12 button head, stainless", "front fender to crown", 1, 0.04, _p(52, 72, 0)),
    ("M5 x 16 button head, stainless", "fender stays to dropouts", 4, 0.04, _p(56, 38, 5)),
    ("M5 flat washer DIN 125, black", "fender stays", 4, 0.01, _p(-56, 38, 5)),
    ("M6 x 20 socket cap, stainless", "kickstand", 2, 0.06, _p(-36, 30, 6)),
    ("M6 flat washer DIN 125, stainless", "kickstand", 2, 0.01, _p(-34, 30, 6)),
    ("M5 x 10 countersunk, stainless", "battery rail to down tube", 3, 0.04, _p(22, 49, 0)),
    ("M4 x 8 pan head, stainless", "controller to bracket", 4, 0.03, _p(6, 34, 3)),
    ("M4 x 10 pan head, black", "controller cover", 4, 0.03, _p(6, 38, 3)),
    ("M3 x 8 pan head, black", "display mount", 2, 0.02, _p(38, 106, 3)),
    ("M4 x 12 pan head, stainless", "headlight to bracket", 1, 0.03, _p(50, 81, 3)),
    ("M5 x 25 socket cap, stainless", "headlight bracket to crown", 1, 0.05, _p(49, 77, 0)),
    ("M5 x 20 button head, stainless", "tail light to rack", 2, 0.04, _p(-62, 76, 3)),
    ("M4 nyloc nut DIN 985, stainless", "tail light", 2, 0.02, _p(-62, 72, 3)),
    ("M5 x 14 button head, stainless", "rear reflector", 1, 0.04, _p(-64, 71, 0)),
    ("M4 x 14 pan head, stainless", "front reflector clamp", 1, 0.03, _p(41, 99, 0)),
    ("M3 x 10 pan head, stainless", "bell clamp", 1, 0.02, _p(38, 108, -20)),
    ("M4 x 16 pan head, stainless", "frame lock", 2, 0.03, _p(-50, 61, 3)),
    ("M5 x 8 button head, black", "cable guides", 3, 0.04, _p(20, 47, -4)),
    ("M5 x 10 button head, black", "chain guard", 3, 0.04, _p(-20, 34, 10)),
    ("M4 x 6 pan head, black", "speed sensor", 1, 0.03, _p(-54, 40, -8)),
    ("M3 x 6 pan head, black", "pedal sensor", 2, 0.02, _p(0, 30, -6)),
    ("4 x 8 mm blind rivet, aluminium", "front mudflap", 2, 0.01, _p(69, 20, 0)),
    ("M5 x 12 socket cap, black", "derailleur hanger", 1, 0.05, _p(-57, 32, 8)),
    ("M6 x 12 socket cap, black", "torque arm to frame", 1, 0.06, _p(-55, 40, 6)),
]

LABELS = [  # labels and documents (92-101)
    ("label", "Frame serial number label", _p(-2, 40, 4)),
    ("label", "UL 2849 system certification label", _p(-8, 70, 3)),
    ("label", "Class 2 e-bike label (motor W, top assisted speed)", _p(-11, 76, 3)),
    ("label", "Battery warning label", _p(22, 60, 4)),
    ("label", "Brake and assist warning label", _p(30, 62, 4)),
    ("doc", "Owner's manual, English and Spanish", None),
    ("doc", "Quick start guide", None),
    ("doc", "Battery safety and charging leaflet", None),
    ("doc", "Warranty card", None),
    ("label", "Final inspection tag", _p(38, 101, -14)),
]

PACKAGING = [  # packaging (102-117), all in the box beside the bike
    ("carton", "Shipping carton 1530 x 230 x 780 mm", 2.80),
    ("carton", "Carton inner divider", 0.45),
    ("foam", "Frame foam tube set (3 pieces)", 0.55),
    ("protector", "Fork dropout spacer", 0.08),
    ("protector", "Rear axle protectors (pair)", 0.06),
    ("protector", "Front axle protector", 0.03),
    ("protector", "Disc rotor guard cards (2)", 0.04),
    ("protector", "Derailleur protector cover", 0.12),
    ("foam", "Handlebar foam wrap", 0.18),
    ("protector", "Chainring cover", 0.10),
    ("bag", "Pedal and small-parts bag", 0.05),
    ("foam", "Fender wrap sheet", 0.07),
    ("bag", "Saddle cover bag", 0.06),
    ("film", "Display protective film", 0.02),
    ("tape", "Carton tape and staples (per carton)", 0.09),
    ("label", "Carton label (barcode, model, serial)", 0.03),
]

ELECTRICAL = [  # electrical (118-135)
    ("harness", "Main wiring harness", "Bafang", 1, 6.80, 0, False,
     "Main wiring harness 1-to-4, waterproof plugs", [("frame", _p(0, 0, 0))]),
    ("cable", "Motor extension cable", "Bafang", 1, 2.40, 0, False,
     "Motor extension cable 1.2 m", [("chainstay", _p(0, 0, 0))]),
    ("pas", "Pedal sensor", "Bafang", 1, 2.10, 0, False,
     "Pedal assist cadence sensor, 12 magnets", [("bottom bracket", _p(0, 28, -5))]),
    ("disc", "Pedal sensor magnet ring", "Bafang", 1, 0.60, 0, False,
     "Magnet ring for cadence sensor", [("bottom bracket", _p(0, 28, -6.5))]),
    ("throttle", "Thumb throttle", "Bafang", 1, 3.20, 0, False,
     "Thumb throttle, left, class 2", [("left bar", _p(38, 104, -26))]),
    ("display", "Display", "Bafang", 1, 18.00, 0, True,
     "Display, LCD, 5 assist levels, USB charge port", [("handlebar centre", _p(38, 108, 0))]),
    ("mount", "Display remote", "Bafang", 1, 2.40, 0, False,
     "Remote button pad for display", [("left bar", _p(37, 104, -14))]),
    ("controller", "Motor controller", "Bafang", 1, 24.00, 0, True,
     "Controller 48 V 22 A, sine wave", [("under down tube", _p(8, 36, 0))]),
    ("cover", "Controller cover", _C, 1, 1.20, 0, False,
     "Controller cover, ABS", [("under down tube", _p(8, 36, 0))]),
    ("cable", "Headlight cable", _C, 1, 0.55, 0.05, False,
     "Light cable 900 mm, front", [("fork", _p(0, 0, 0))]),
    ("cable", "Tail light cable", _C, 1, 0.70, 0.05, False,
     "Light cable 1500 mm, rear", [("rack", _p(0, 0, 0))]),
    ("sensor", "Speed sensor", "Bafang", 1, 1.30, 0, False,
     "Speed sensor with spoke magnet", [("rear", _p(-54, 41, -8))]),
    ("rail", "Battery rail and lock", _C, 1, 5.80, 0, False,
     "Battery rail with keyed lock and 2 keys", [("down tube", _p(22, 50, 0))]),
    ("battery", "Battery pack", "Battery maker (simulated)", 1, 178.00, 0, True,
     "Battery pack 48 V 14 Ah down-tube, UL 2271 certified pack (simulated part)", [("down tube", _p(22, 54, 0))]),
    ("cap", "Charge port cover", _C, 1, 0.25, 0.05, False,
     "Rubber charge port cover", [("battery", _p(14, 50, -5))]),
    ("charger", "Charger", "Battery maker (simulated)", 1, 21.50, 0, True,
     "Charger 54.6 V 3 A, UL listed, matched to the pack", [("box", _box(1))]),
    ("cord", "Charger mains cord", _C, 1, 1.10, 0.05, False,
     "AC cord, US plug, 1.5 m", [("box", _box(2))]),
    ("mount", "Battery bottom mount", _C, 1, 0.90, 0, False,
     "Battery cradle foot, bottom mount", [("down tube", _p(9, 38, 0))]),
]

WHEELS = [  # wheels and motor (136-155)
    ("rim", "Front rim", _C, 1, 12.00, 0, False,
     "Rim 27.5 in, double wall, 36 holes", [("front wheel", _p(*F_AXLE))]),
    ("rim", "Rear rim", _C, 1, 12.50, 0, False,
     "Rim 27.5 in, double wall, 36 holes, eyeletted", [("rear wheel", _p(*R_AXLE))]),
    ("hub", "Front hub", _C, 1, 6.80, 0, False,
     "Front hub, 36 holes, 6-bolt disc, quick release", [("front wheel", _p(*F_AXLE))]),
    ("motor", "Rear hub motor", "Bafang", 1, 118.00, 0, True,
     "Rear hub motor 48 V 500 W, geared, cassette type (Bafang type, simulated part number)",
     [("rear wheel", _p(*R_AXLE))]),
    ("tire", "Tires", "Kenda", 2, 9.50, 0.05, True,
     "Tire 27.5 x 2.4 in, reflective strip, e-bike rated (Kenda type)",
     [("front wheel", _p(*F_AXLE)), ("rear wheel", _p(*R_AXLE))]),
    ("tube", "Inner tubes", "Kenda", 2, 1.60, 0.05, False,
     "Inner tube 27.5 x 2.1-2.5, Schrader", [("front wheel", _p(*F_AXLE)), ("rear wheel", _p(*R_AXLE))]),
    ("tape", "Rim tape", _C, 2, 0.30, 0.05, False,
     "Rim tape 27.5 in, 22 mm", [("front wheel", _p(*F_AXLE)), ("rear wheel", _p(*R_AXLE))]),
    ("spokes", "Front spokes", _C, 36, 0.09, 0.05, False,
     "Spoke 2.0 mm stainless, 270 mm", [("front wheel", _p(*F_AXLE))]),
    ("spokes", "Rear spokes, left", _C, 18, 0.12, 0.05, False,
     "Spoke 13G stainless, 190 mm", [("rear wheel left", _p(-57, 35, -1))]),
    ("spokes", "Rear spokes, right", _C, 18, 0.12, 0.05, False,
     "Spoke 13G stainless, 192 mm", [("rear wheel right", _p(-57, 35, 1))]),
    ("nipples", "Front nipples", _C, 36, 0.03, 0.05, False,
     "Nipple brass 14G, 12 mm", [("front wheel", _p(*F_AXLE))]),
    ("nipples", "Rear nipples", _C, 36, 0.04, 0.05, False,
     "Nipple brass 13G, 12 mm", [("rear wheel", _p(*R_AXLE))]),
    ("valve", "Valve caps", _C, 2, 0.02, 0.05, False,
     "Schrader valve cap", [("front wheel", _p(57, 4, 0)), ("rear wheel", _p(-57, 4, 0))]),
    ("skewer", "Front quick release", _C, 1, 1.40, 0, False,
     "Quick release skewer, 100 mm", [("front wheel", _p(57, 35, 6))]),
    ("nut", "Rear axle nuts", _C, 2, 0.18, 0.05, False,
     "Axle nut M14 with flange", [("left", _p(-57, 35, -9)), ("right", _p(-57, 35, 9))]),
    ("torque_arm", "Torque arm", _C, 1, 1.90, 0, False,
     "Motor torque arm, steel", [("rear dropout", _p(-55, 38, 7))]),
    ("washer", "Axle anti-rotation washers", _C, 2, 0.15, 0.05, False,
     "Anti-rotation washer, motor axle", [("left", _p(-57, 35, -8)), ("right", _p(-57, 35, 8))]),
    ("cover", "Motor cable guard", _C, 1, 0.45, 0, False,
     "Strain relief and cable cover at motor axle", [("rear dropout", _p(-56, 33, 9))]),
    ("spacer", "Cassette spacer", _C, 1, 0.05, 0.05, False,
     "Cassette spacer 4 mm", [("rear", _p(-57, 35, 4))]),
    ("guard", "Spoke protector", _C, 1, 0.35, 0, False,
     "Spoke protector disc", [("rear", _p(-57, 35, 3))]),
]

FINAL = [  # final-assembly consumables (156-161)
    ("tube_grease", "Assembly grease", 1, 0.06, _box(4)),
    ("tube_grease", "Threadlocker, medium", 1, 0.05, _box(5)),
    ("tie", "Cable ties 200 mm", 14, 0.01, _p(22, 50, -4)),
    ("tie", "Cable ties 100 mm", 6, 0.01, _p(-30, 34, -6)),
    ("sleeve", "Heat-shrink sleeves", 4, 0.02, _p(12, 40, -4)),
    ("label", "Torque check marker dots", 1, 0.01, _p(42, 101, -3)),
]

# The story lines (see harness.story_changes and the README).
CRASH_LINE, SHORT_LINE, PRICE_LINE = 123, 131, 140


def build_bom() -> list[BomLine]:
    rows: list[tuple] = list(PARTS)
    for i, (spec, job, n, price, xyz) in enumerate(FASTENERS):
        rows.append(("fasteners", "bolt", f"Screws for {job}", _C, n, price, 0.05, False,
                     f"{spec}, {job}", [(job, xyz)]))
    for i, (shape, name, xyz) in enumerate(LABELS):
        rows.append(("labels", shape, name, _C, 1, 0.04 if shape == "label" else 0.35, 0.05, False,
                     name, [("frame" if xyz else "box", xyz or _box(8 + i))]))
    for i, (shape, name, price) in enumerate(PACKAGING):
        rows.append(("packaging", shape, name, _C, 1, price, 0.05, False, name, [("box", _box(16 + i))]))
    for shape, name, mfr, n, price, ppv, alt, desc, where in ELECTRICAL:
        rows.append(("electrical", shape, name, mfr, n, price, ppv, alt, desc, where))
    for shape, name, mfr, n, price, ppv, alt, desc, where in WHEELS:
        rows.append(("wheels", shape, name, mfr, n, price, ppv, alt, desc, where))
    for shape, name, n, price, xyz in FINAL:
        rows.append(("final assembly", shape, name, _C, n, price, 0.05, False, name,
                     [("box" if xyz[2] > 30 else "frame", xyz)]))

    codes = {"frame": "FRM", "cockpit": "CPT", "brakes": "BRK", "drivetrain": "DRV", "accessories": "ACC",
             "fasteners": "FST", "labels": "LBL", "packaging": "PKG", "electrical": "ELE", "wheels": "WHL",
             "final assembly": "FIN"}
    lines = []
    for no, (grp, shape, name, mfr, n, price, ppv, alt, desc, where) in enumerate(rows, start=1):
        lines.append(BomLine(no, f"EB1-{codes[grp]}-{no:03d}", mfr, grp, shape, [w for w, _ in where], n,
                             price, ppv, desc, name, alt, [list(x) for _, x in where]))
    return lines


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
