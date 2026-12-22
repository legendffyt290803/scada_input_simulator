"""SCADA tester (scada_tester/): register map, vim editor, Modbus server."""
import os
import struct
import sys

import pytest
from pymodbus.client import ModbusTcpClient

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scada_tester"))

from editor import (  # noqa: E402
    BUTTON, COMMAND, ESC, INSERT, NORMAL, TAB, Editor, ctrl,
)
from modbus_server import ModbusServer  # noqa: E402
from register_map import build_groups  # noqa: E402
from tui import column_count  # noqa: E402
from tests.modbus_sim import free_port  # noqa: E402

ENTER = 10


class FakeStore:
    def __init__(self):
        self.values = {}
        self.writes = []

    def read(self, address, count):
        return [self.values.get(address + i, 0) for i in range(count)]

    def write(self, address, values):
        self.writes.append(address)
        for i, value in enumerate(values):
            self.values[address + i] = value


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def store():
    return FakeStore()


@pytest.fixture
def editor(store):
    return Editor(build_groups(), store, clock=Clock())


def keys(editor, text):
    for char in text:
        editor.handle_key(ord(char))


def field_at(address):
    for group in build_groups():
        for field in group.fields:
            if field.address == address:
                return field
    raise KeyError(address)


# --- Register map ---

def test_map_covers_note_md_registers():
    addresses = [a for g in build_groups() for f in g.fields
                 for a in f.addresses]
    assert len(addresses) == len(set(addresses))
    expected = set(range(40001, 40012)) | {40051, 40052}
    for amr_id in range(1, 5):
        base = 40001 + amr_id * 100
        expected |= set(range(base, base + 23)) | {base + 50}
    assert set(addresses) == expected


def test_float_roundtrip():
    speed = field_at(40106)
    raws = speed.parse("1.0")
    assert raws == [0x3F80, 0x0000]  # big endian word order (ABCD)
    assert speed.decode(raws) == 1.0


@pytest.mark.parametrize("address, text, error", [
    (40001, "70000", "uint16 must be 0..65535"),
    (40123, "-40000", "int16 must be -32768..32767"),
    (40103, "2", "bool must be 0..1"),
    (40001, "abc", "not an integer"),
    (40106, "nan", "not a finite number"),
    (40106, "1e40", "out of float32 range"),
])
def test_parse_errors(address, text, error):
    with pytest.raises(ValueError, match=error):
        field_at(address).parse(text)


def test_int16_and_hex_parse():
    assert field_at(40123).parse("-1") == [0xFFFF]
    assert field_at(40123).value({40123: 0xFFFF}) == -1
    assert field_at(40001).parse("0x10") == [16]


@pytest.mark.parametrize("address, regs, hint", [
    (40002, {40002: 3}, "OCR station -> rack / lift / Rejected Area"),
    (40002, {40002: 7}, "unknown type (ACK 1)"),
    (40003, {40003: 10021}, "Lift 2, first floor (first floor)"),
    (40003, {40003: 99}, "not in the note.md map (ground floor)"),
    (40011, {40011: 0}, "DFleet picks the AMR"),
    (40011, {40011: 3}, "Zamma 2, first floor"),
    (40001, {40001: 5, 40051: 5}, "acknowledged"),
    (40001, {40001: 6, 40051: 5}, "waiting for ACK (40051 = 5)"),
    (40052, {40052: 4, 40051: 6}, "AMR ID not allowed (command 6)"),
    (40201, {40201: 2}, "Holding, waiting for SCADA"),
    (40204, {40204: 102}, "Emergency button pressed"),
    (40223, {40223: 0xFFFF}, "Task aborted"),
    (40222, {40222: 7, 40001: 7}, "serving command 7 (= 40001)"),
    (40251, {40223: 6, 40251: 4}, "answers progress 6"),
    (40251, {40223: 3, 40251: 0}, "AMR at progress 3 waits for 3 / 5"),
    (40251, {40223: 2, 40251: 0}, "Cleared / start"),
])
def test_hints(address, regs, hint):
    assert hint in field_at(address).describe(regs)


# --- Editor: movement ---

def test_move_with_counts_and_jumps(editor):
    keys(editor, "j")
    assert editor.field.address == 40002
    keys(editor, "3j")
    assert editor.field.address == 40005
    keys(editor, "G")
    assert editor.field.address == 40451
    keys(editor, "gg")
    assert editor.field.address == 40001
    keys(editor, "}")
    assert editor.field.address == 40051
    keys(editor, "}}")
    assert editor.field.address == 40201
    keys(editor, "{")
    assert editor.field.address == 40101
    keys(editor, "k")
    assert editor.field.address == 40052


def test_jump_to_address(editor):
    keys(editor, ":40107")
    editor.handle_key(ENTER)
    assert editor.field.address == 40106  # inside the float pair
    keys(editor, ":40999")
    editor.handle_key(ENTER)
    assert editor.message_error


def test_layout_keeps_groups_whole(editor):
    """Command block (12 rows) + ACK (3) + blank fit 37 lines with
    AMR 1 (20 rows) too; each other AMR block gets its own column."""
    editor.page_size = 37
    layout = editor.layout()
    titles = [[editor.rows[r][1].title.split(" ")[0:2] for r in column
               if r is not None and editor.rows[r][0] == "group"]
              for column in layout]
    assert titles == [
        [["Command", "block"], ["ACK", "40051-40052"], ["AMR", "1"]],
        [["AMR", "2"]],
        [["AMR", "3"]],
        [["AMR", "4"]],
    ]
    assert all(len(column) <= 37 for column in layout)
    assert layout[0][12] is None  # blank lines between groups
    assert layout[0][16] is None


def test_layout_splits_group_taller_than_column(editor):
    editor.page_size = 8
    layout = editor.layout()
    assert all(len(column) <= 8 for column in layout)
    rows = [r for column in layout for r in column if r is not None]
    assert rows == list(range(len(editor.rows)))  # every row, in order


def test_h_l_move_between_columns(editor):
    editor.page_size = 37
    editor.columns = 2
    keys(editor, "3j")  # 40004, line 4 of column 0
    keys(editor, "l")
    assert editor.position(editor.cursor) == (1, 4)
    assert editor.field.address == 40204
    keys(editor, "l")
    assert editor.field.address == 40304
    assert editor.left == 1  # scrolled so column 2 is shown
    keys(editor, "2h")
    assert editor.field.address == 40004
    assert editor.left == 0


def test_l_to_shorter_column_takes_last_field(editor):
    editor.page_size = 37
    keys(editor, ":40151")
    editor.handle_key(ENTER)  # column 0, line 36
    keys(editor, "h")  # already the first column
    assert editor.field.address == 40151
    keys(editor, "l")
    assert editor.field.address == 40251  # same line in column 1


def test_j_flows_into_next_column(editor):
    editor.page_size = 37
    editor.columns = 1
    keys(editor, ":40151")
    editor.handle_key(ENTER)
    keys(editor, "j")
    assert editor.field.address == 40201
    assert editor.left == 1


@pytest.mark.parametrize("width, columns, expected", [
    (80, 0, 1),
    (201, 0, 1),
    (202, 0, 2),
    (320, 0, 3),
    (80, 3, 3),
])
def test_column_count(width, columns, expected):
    assert column_count(width, columns, 100) == expected


# --- Editor: editing and apply ---

def test_edit_is_pending_until_applied(editor, store):
    keys(editor, "j")  # 40002
    keys(editor, "cc")
    assert editor.mode == INSERT
    keys(editor, "2")
    editor.handle_key(ESC)
    assert editor.mode == NORMAL
    field = editor.field
    assert editor.is_pending(field)
    assert editor.shown_value(field) == 2
    assert editor.live_value(field) == 0
    assert store.values.get(40002, 0) == 0

    keys(editor, ":w")
    editor.handle_key(ENTER)
    assert store.values[40002] == 2
    assert not editor.pending
    assert editor.live_value(field) == 2


def test_command_id_written_last(editor, store):
    keys(editor, "cc5")
    editor.handle_key(ENTER)  # 40001 = 5
    keys(editor, "jcc1")
    editor.handle_key(ENTER)  # 40002 = 1
    keys(editor, "jcc31")
    editor.handle_key(ENTER)  # 40003 = 31
    editor.handle_key(TAB)
    assert editor.mode == BUTTON
    editor.handle_key(ENTER)
    assert store.writes == [40002, 40003, 40001]
    assert "40001 last" in editor.message


def test_edit_starts_with_current_value(editor, store):
    store.values[40001] = 12
    editor.refresh()
    editor.handle_key(ENTER)
    assert editor.buffer == "12"
    keys(editor, "3")
    editor.handle_key(ESC)
    assert editor.shown_value(editor.field) == 123


def test_invalid_value_stays_in_insert(editor):
    keys(editor, "cc99999")
    editor.handle_key(ENTER)
    assert editor.mode == INSERT
    assert editor.message_error
    assert not editor.pending


def test_ctrl_c_cancels_edit(editor):
    keys(editor, "cc7")
    editor.handle_key(ctrl("c"))
    assert editor.mode == NORMAL
    assert not editor.pending


def test_same_as_live_is_not_pending(editor, store):
    store.values[40001] = 4
    editor.refresh()
    keys(editor, "cc4")
    editor.handle_key(ENTER)
    assert not editor.pending


def test_float_edit_sets_both_registers(editor, store):
    keys(editor, ":40106")
    editor.handle_key(ENTER)
    keys(editor, "cc1.0")
    editor.handle_key(ENTER)
    assert editor.pending == {40106: 0x3F80}  # low word already 0
    keys(editor, ":w")
    editor.handle_key(ENTER)
    assert store.read(40106, 2) == [0x3F80, 0]


def test_increment_and_decrement(editor):
    keys(editor, ":40123")
    editor.handle_key(ENTER)
    editor.handle_key(ctrl("x"))
    assert editor.shown_value(editor.field) == -1
    keys(editor, "5")
    editor.handle_key(ctrl("a"))
    assert editor.shown_value(editor.field) == 4


def test_undo(editor):
    keys(editor, "cc5")
    editor.handle_key(ENTER)
    keys(editor, "jcc1")
    editor.handle_key(ENTER)
    keys(editor, "u")
    assert list(editor.pending) == [40001]
    keys(editor, "U")
    assert not editor.pending


def test_quit_refused_with_pending_edits(editor):
    keys(editor, "cc5")
    editor.handle_key(ENTER)
    keys(editor, ":q")
    editor.handle_key(ENTER)
    assert not editor.quit
    assert "E37" in editor.message
    keys(editor, ":q!")
    editor.handle_key(ENTER)
    assert editor.quit


def test_wq_applies_and_quits(editor, store):
    keys(editor, "cc5")
    editor.handle_key(ENTER)
    keys(editor, ":wq")
    editor.handle_key(ENTER)
    assert editor.quit
    assert store.values[40001] == 5


def test_command_mode_escape(editor):
    keys(editor, ":w")
    assert editor.mode == COMMAND
    editor.handle_key(ESC)
    assert editor.mode == NORMAL


def test_client_change_flashes(editor, store):
    field = editor.field
    assert not editor.flashing(field)
    store.values[40001] = 9
    editor.refresh()
    assert editor.flashing(field)
    editor.clock.now += 2
    assert not editor.flashing(field)


# --- Modbus server ---

def test_server_serves_registers():
    server = ModbusServer("127.0.0.1", free_port())
    server.start()
    client = ModbusTcpClient("127.0.0.1", port=server.port)
    try:
        assert client.connect()
        assert not client.write_register(50, 7).isError()  # 40051
        assert server.read(40051) == [7]
        server.write(40001, [3, 1])
        assert client.read_holding_registers(0, 2).registers == [3, 1]
        server.write(40106, list(struct.unpack(">HH", struct.pack(">f", 1))))
        assert client.read_holding_registers(105, 2).registers \
            == [0x3F80, 0]
    finally:
        client.close()
        server.stop()


def test_server_port_in_use():
    first = ModbusServer("127.0.0.1", free_port())
    first.start()
    try:
        with pytest.raises(OSError):
            ModbusServer("127.0.0.1", first.port).start()
    finally:
        first.stop()
