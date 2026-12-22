"""SCADA <-> DFleet Modbus register map (cipla-planning/note.md).

Each Field knows how to decode its raw registers, parse a typed value and
give a short hint about what the current value means.
"""
import math
import struct
from dataclasses import dataclass
from typing import Callable, Optional

COMMAND_ID_ADDR = 40001
ACK_ID_ADDR = 40051

AMR_NAMES = {1: "Zetha", 2: "Zamma 1", 3: "Zamma 2", 4: "Zamma 3"}
AMR_FLOORS = {1: 0, 2: 0, 3: 1, 4: 1}
FLOORS = {0: "ground floor", 1: "first floor"}

COMMAND_TYPES = {
    1: "Pick and place",
    2: "Material Staging -> OCR station",
    3: "OCR station -> rack / lift / Rejected Area",
}

ACK_RESULTS = {
    0: "Accepted",
    1: "Rejected: unknown command type",
    2: "Rejected: unknown location",
    3: "Rejected: pickup and destination on different floors",
    4: "Rejected: AMR ID not allowed",
    5: "Rejected: no AMR holding a pallet at that OCR station",
}

AMR_STATUSES = {
    0: "Idle",
    1: "Working",
    2: "Holding, waiting for SCADA",
    3: "Paused",
    4: "Manual mode",
    5: "Disconnected",
}

PROGRESS = {
    -2: "No pallet at pickup",
    -1: "Task aborted",
    0: "No task",
    1: "Task received, waiting for 40x51 = 0 to start",
    2: "Going to pickup",
    3: "At pickup pre-station, waiting (rack: 3, lift: 5)",
    4: "Picking up",
    5: "Going to destination",
    6: "At destination pre-station, waiting (rack: 3, machine: 4, "
       "lift: 2)",
    7: "Placing",
    8: "Task completed, reply 40x51 = 0",
    9: "At OCR station, ready for OCR, send type 3",
}

SIGNALS = {
    0: "Cleared / start",
    2: "Lift ready, may load",
    3: "Mobile rack aisle open, may pick / place",
    4: "Machine ready to receive",
    5: "Pallet in lift, may unload",
}

# 40x51 values that answer a wait point (40x23), note.md 4.3.
SIGNAL_ANSWERS = {1: (0,), 3: (3, 5), 6: (2, 3, 4), 8: (0,)}

ERROR_CODES = {
    0: "Normal",
    1: "Suspended",
    4: "Paused",
    100: "Bumper blocked",
    101: "External safety trigger",
    102: "Emergency button pressed",
    103: "Charger connected",
    104: "Laser malfunction",
    105: "Line sensor error",
    106: "Drive overlimit error",
    107: "Motor fault",
    108: "Wheel slippage",
    161: "Navigation failed",
    162: "Out of line",
    163: "Obstacle blocked",
    164: "Path blocked",
    191: "System error",
    199: "Safety triggered",
    200: "Waiting traffic",
    201: "Waiting user",
    300: "DFleet disconnected",
    301: "DFleet incompatible",
    302: "DFleet syncing",
    303: "DFleet sync pending",
    310: "DFleet disconnected while charging",
    311: "DFleet incompatible while charging",
    312: "DFleet syncing while charging",
    313: "DFleet sync pending while charging",
    320: "DFleet disconnected while working",
    321: "DFleet incompatible while working",
    322: "DFleet syncing while working",
    323: "DFleet sync pending while working",
    330: "DFleet disconnected while charging and working",
    331: "DFleet incompatible while charging and working",
    332: "DFleet syncing while charging and working",
    333: "DFleet sync pending while charging and working",
}

# Proposed L values, note.md 2.2 (still to be confirmed there).
LOCATIONS = {
    1: "AMR 1 (Zetha)",
    2: "AMR 2 (Zamma 1)",
    11: "OCR station 1",
    12: "OCR station 2",
    13: "OCR station 3",
    21: "Lift 2, ground floor",
    23: "Lift 5, ground floor",
    31: "RM - Unloading Station",
    32: "SPM - Unloading Station",
    33: "RM/PPM - Material Staging Area",
    34: "SPM/PPM - Material Staging Area",
    35: "RM - Reject Area",
    36: "SPM - Reject Area",
    37: "PPM - Reject Area",
    38: "SPM Store-1",
    39: "SPM Store-2",
    40: "PPM Store",
    10003: "AMR 3 (Zamma 2)",
    10004: "AMR 4 (Zamma 3)",
    10011: "OCR station 4",
    10012: "OCR station 5",
    10021: "Lift 2, first floor",
    10022: "Lift 5, first floor",
    10031: "First Floor PPM Store-1",
    10032: "First Floor FG Store",
    10033: "First Floor SPM Store",
    10034: "First Floor SPM Store 2",
}

KIND_RANGES = {
    "uint16": (0, 0xFFFF),
    "int16": (-0x8000, 0x7FFF),
    "bool": (0, 1),
}


def to_int16(raw):
    return raw - 0x10000 if raw >= 0x8000 else raw


def floor_of(location):
    return FLOORS[1] if location >= 10000 else FLOORS[0]


def known(table, value, unknown="unknown value"):
    return table.get(value, unknown)


@dataclass(frozen=True)
class Field:
    """One register map entry: a single register, or two for float32."""

    address: int
    name: str
    kind: str = "uint16"  # uint16, int16, bool or float32
    hint: Optional[Callable] = None  # hint(value, regs) -> str

    @property
    def size(self):
        return 2 if self.kind == "float32" else 1

    @property
    def addresses(self):
        return range(self.address, self.address + self.size)

    @property
    def label(self):
        if self.size == 1:
            return str(self.address)
        return f"{self.address}-{self.address + self.size - 1}"

    def decode(self, raws):
        """Value of the field from its raw register values."""
        if self.kind == "float32":
            return struct.unpack(">f", struct.pack(">HH", *raws))[0]
        if self.kind == "int16":
            return to_int16(raws[0])
        return raws[0]

    def value(self, regs):
        """Value of the field from regs, a {address: raw} mapping."""
        return self.decode([regs.get(a, 0) for a in self.addresses])

    def format(self, value):
        if self.kind == "float32":
            return f"{value:.6g}"
        return str(value)

    def parse(self, text):
        """Raw register values for a typed value; ValueError if invalid."""
        text = text.strip()
        if not text:
            raise ValueError("empty value")
        if self.kind == "float32":
            try:
                value = float(text)
            except ValueError:
                raise ValueError(f"not a number: {text}") from None
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"not a finite number: {text}")
            try:
                return list(struct.unpack(">HH", struct.pack(">f", value)))
            except OverflowError:
                raise ValueError(f"out of float32 range: {text}") from None
        try:
            value = int(text, 0)
        except ValueError:
            raise ValueError(f"not an integer: {text}") from None
        low, high = KIND_RANGES[self.kind]
        if not low <= value <= high:
            raise ValueError(f"{self.kind} must be {low}..{high}")
        return [value & 0xFFFF]

    def describe(self, regs):
        """Hint for the field's value in regs."""
        if self.hint is None:
            return ""
        return self.hint(self.value(regs), regs)


@dataclass(frozen=True)
class Group:
    title: str
    fields: tuple


# --- Hints ---

def location_hint(value, regs):
    if value == 0:
        return "none"
    name = LOCATIONS.get(value)
    if name is None:
        return f"not in the note.md map ({floor_of(value)})"
    return f"{name} ({floor_of(value)})"


def command_id_hint(value, regs):
    ack = regs.get(ACK_ID_ADDR, 0)
    if value == ack:
        return f"acknowledged (= 40051), next command: {value + 1}"
    return f"new command, waiting for ACK (40051 = {ack})"


def command_type_hint(value, regs):
    return known(COMMAND_TYPES, value, "unknown type (ACK 1)")


def amr_id_hint(value, regs):
    if value == 0:
        return "DFleet picks the AMR"
    if value in AMR_NAMES:
        return f"{AMR_NAMES[value]}, {FLOORS[AMR_FLOORS[value]]}"
    return "unknown AMR (ACK 4)"


def ack_id_hint(value, regs):
    command = regs.get(COMMAND_ID_ADDR, 0)
    if value == command:
        return "= 40001, SCADA may send the next command"
    return f"40001 = {command} not acknowledged yet"


def ack_result_hint(value, regs):
    command = regs.get(ACK_ID_ADDR, 0)
    return f"{known(ACK_RESULTS, value)} (command {command})"


def battery_hint(value, regs):
    return f"{value} %" if value <= 100 else "invalid, must be 0-100"


def charging_hint(value, regs):
    return "charging" if value else "not charging"


def error_hint(value, regs):
    return known(ERROR_CODES, value, "unknown error code")


def zone_hint(value, regs):
    return "unknown zone" if value == 0 else location_hint(value, regs)


def floor_hint(value, regs):
    return known(FLOORS, value, "unknown floor")


def theta_hint(value, regs):
    return f"{math.degrees(value):.1f} deg if radians"


def task_type_hint(value, regs):
    return "no task" if value == 0 else command_type_hint(value, regs)


def amr_status_hint(value, regs):
    return known(AMR_STATUSES, value)


def make_amr_hints(amr_id):
    base = 40001 + amr_id * 100

    def command_hint(value, regs):
        if value == 0:
            return "idle, no command"
        if value == regs.get(COMMAND_ID_ADDR):
            return f"serving command {value} (= 40001)"
        return f"serving command {value}"

    def progress_hint(value, regs):
        return known(PROGRESS, value)

    def signal_hint(value, regs):
        meaning = known(SIGNALS, value)
        progress = to_int16(regs.get(base + 22, 0))
        answers = SIGNAL_ANSWERS.get(progress)
        if answers is None:
            return meaning
        if value in answers:
            return f"{meaning}; answers progress {progress}"
        wanted = " / ".join(str(a) for a in answers)
        return f"{meaning}; AMR at progress {progress} waits for {wanted}"

    return command_hint, progress_hint, signal_hint


def amr_group(amr_id):
    base = 40001 + amr_id * 100
    command_hint, progress_hint, signal_hint = make_amr_hints(amr_id)
    floor = FLOORS[AMR_FLOORS[amr_id]]
    fields = (
        Field(base, "AMR status", hint=amr_status_hint),
        Field(base + 1, "Battery percentage", hint=battery_hint),
        Field(base + 2, "Charging", "bool", charging_hint),
        Field(base + 3, "Error code", hint=error_hint),
        Field(base + 4, "Zone L", hint=zone_hint),
        Field(base + 5, "Speed", "float32"),
        Field(base + 7, "Mileage", "float32"),
        Field(base + 9, "Current location floor", hint=floor_hint),
        Field(base + 10, "Current location X", "float32"),
        Field(base + 12, "Current location Y", "float32"),
        Field(base + 14, "Current location theta", "float32",
              theta_hint),
        Field(base + 16, "Current task type", hint=task_type_hint),
        Field(base + 17, "Current target L", hint=location_hint),
        Field(base + 18, "Current target X"),
        Field(base + 19, "Current target Y"),
        Field(base + 20, "Current target Z"),
        Field(base + 21, "Command ID being served", hint=command_hint),
        Field(base + 22, "Task progress", "int16", progress_hint),
        Field(base + 50, "Task signal from SCADA", "int16", signal_hint),
    )
    title = (f"AMR {amr_id} ({AMR_NAMES[amr_id]}, {floor}) "
             f"status {base}-{base + 22}, signal {base + 50}")
    return Group(title, fields)


def build_groups():
    """All register groups of note.md, in address order."""
    command = Group("Command block 40001-40011 (SCADA -> DFleet)", (
        Field(40001, "Command ID", hint=command_id_hint),
        Field(40002, "Command type", hint=command_type_hint),
        Field(40003, "Pickup L", hint=location_hint),
        Field(40004, "Pickup X"),
        Field(40005, "Pickup Y"),
        Field(40006, "Pickup Z"),
        Field(40007, "Destination L", hint=location_hint),
        Field(40008, "Destination X"),
        Field(40009, "Destination Y"),
        Field(40010, "Destination Z"),
        Field(40011, "AMR ID", hint=amr_id_hint),
    ))
    ack = Group("ACK 40051-40052 (DFleet -> SCADA)", (
        Field(40051, "ACK Command ID", hint=ack_id_hint),
        Field(40052, "ACK result", hint=ack_result_hint),
    ))
    return [command, ack] + [amr_group(amr_id) for amr_id in AMR_NAMES]
