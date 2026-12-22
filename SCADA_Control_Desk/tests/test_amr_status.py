"""AMR status block 40n01-40n23 (agv_status.md): builder and executor sync."""
import json
import logging
import struct
import threading
from datetime import datetime, timezone

import pytest

from scada import (
    HAND_OVER_ATTEMPTS,
    AGV_STATUS_MAP,
    AMR_FLOORS,
    AMR_UUIDS,
    TASK_TEMPLATES,
    AckResult,
    AmrState,
    AmrStatus,
    CommandType,
    ExecutorState,
    fc_register,
    float32_registers,
    hr,
    is_older,
    parse_task_name,
    parse_timestamp,
    status_block_addr,
    task_name,
    task_params,
    task_template_type,
)
from tests.conftest import wait_for
from tests.test_executor_commands import send_command, wait_for_ack

T1 = TASK_TEMPLATES[CommandType.PICK_AND_PLACE]["ground_floor"]
T2 = TASK_TEMPLATES[CommandType.STAGING_TO_OCR]["ground_floor"]
LAST_ACK_ID = 7

# Register offsets inside the 23 register block (40n01 = 0).
STATUS, BATTERY, CHARGING, ERROR, ZONE = 0, 1, 2, 3, 4
SPEED, MILEAGE, FLOOR, X, Y, THETA = 5, 7, 9, 10, 12, 14
TYPE, DEST, COMMAND_ID, PROGRESS = 16, slice(17, 21), 21, 22


def make_agv(amr_id=1, **fields):
    agv = {
        "uuid": AMR_UUIDS[amr_id],
        "status": "Idle",
        "task_id": None,
        "location_hint": "",
        "pose": {"theta": 1.5, "x": 32.0, "y": 112.0},
        "velocity": [0.0, 0.0, 0.0],
        "error_code": 0,
        "charging": True,
        "battery": 88.0,
        "mileage": 1716.7,
    }
    agv.update(fields)
    return agv


def make_task(task_id, command_id, template=T1, amr_id=1,
              pickup=(33, 1, 0, 0), drop=(11, 0, 0, 0), status="running",
              progress="", name=None):
    params = {"Pickup Station": "P", "Drop Station": "D",
              "Command ID": command_id}
    for axis, p, d in zip("LXYZ", pickup, drop):
        params[f"Pickup {axis}"] = p
        params[f"Drop {axis}"] = d
    return {
        "id": task_id,
        "name": task_name(command_id, template) if name is None else name,
        "task_template": template["name"],
        "params": json.dumps(params),
        "agv_id": AMR_UUIDS[amr_id],
        "status": status,
        "progress": progress,
        "progress_history": "",
    }


def amr_state(amr_id=1, task=None, progress=None, agv=None, **kwargs):
    state = AmrState(amr_id, agv=make_agv(amr_id) if agv is None else agv,
                     progress_raw=progress, **kwargs)
    if task is not None:
        state.task = task
        state.command_id, state.command_type = parse_task_name(task["name"])
    return state


def int16(value):
    return value - 0x10000 if value >= 0x8000 else value


def as_float(registers):
    return struct.unpack(">f", struct.pack(">HH", *registers))[0]


# --- Helpers ---

@pytest.mark.parametrize("value, registers", [
    (0.0, [0, 0]),
    (1.0, [0x3F80, 0]),
    (-2.0, [0xC000, 0]),
    (1716.5, [0x44D6, 0x9000]),
])
def test_float32_registers_abcd(value, registers):
    assert float32_registers(value) == registers


@pytest.mark.parametrize("amr_id, address", [
    (1, 40101), (2, 40201), (3, 40301), (4, 40401)])
def test_status_block_addr(amr_id, address):
    assert status_block_addr(amr_id) == address


def test_fc_register():
    assert fc_register(1, 0) == "FC10"
    assert fc_register(4, 7) == "FC47"


@pytest.mark.parametrize("command_type, templates", TASK_TEMPLATES.items())
def test_task_name_round_trip(command_type, templates):
    for template in templates.values():
        name = task_name(123, template)
        assert name == f"123 {template['name']}"
        assert parse_task_name(name) == (123, command_type)
        assert task_template_type(template["name"]) == command_type


@pytest.mark.parametrize("name", [
    "AGV Idle Task",
    "8 Unknown Template",
    "SCADA 8",
    "8",
    "",
    None,
    "-8 1B Pick And Place GF",
    "x8 1B Pick And Place GF",
])
def test_parse_non_scada_task_name(name):
    assert parse_task_name(name) is None


def test_task_params_json_string_and_dict():
    assert task_params({"params": '{"Drop L": 11}'}) == {"Drop L": 11}
    assert task_params({"params": {"Drop L": 11}}) == {"Drop L": 11}
    assert task_params({"params": ""}) == {}
    assert task_params({}) == {}
    assert task_params({"id": 1, "params": "not json"}) == {}


# --- AmrState.build_block: 40n01 status ---

@pytest.mark.parametrize("status, code", AGV_STATUS_MAP.items())
def test_status_mapping(status, code):
    block = amr_state(agv=make_agv(status=status)).build_block()
    assert block[STATUS] == code


@pytest.mark.parametrize("progress", [1, 3, 6, 9])
def test_working_at_wait_point_is_holding(progress):
    state = amr_state(agv=make_agv(status="Working"),
                      task=make_task(5, 8), progress=progress)
    assert state.build_block()[STATUS] == AmrStatus.HOLDING


@pytest.mark.parametrize("progress", [0, 2, 4, 5, 7, 8])
def test_working_not_at_wait_point(progress):
    state = amr_state(agv=make_agv(status="Working"),
                      task=make_task(5, 8), progress=progress)
    assert state.build_block()[STATUS] == AmrStatus.WORKING


@pytest.mark.parametrize("status", ["Paused", "Suspended"])
def test_paused_at_wait_point_stays_paused(status):
    state = amr_state(agv=make_agv(status=status),
                      task=make_task(5, 8), progress=9)
    assert state.build_block()[STATUS] == AmrStatus.PAUSED


def test_working_without_task_is_working():
    """Going back to the charger: Working, no task, stale FCn1."""
    state = amr_state(agv=make_agv(status="Working"), progress=9)
    assert state.build_block()[STATUS] == AmrStatus.WORKING


def test_unknown_status_is_disconnected():
    block = amr_state(agv=make_agv(status="Flying")).build_block()
    assert block[STATUS] == AmrStatus.DISCONNECTED


def test_no_agv_is_disconnected_and_zero():
    block = AmrState(2).build_block()
    assert block[STATUS] == AmrStatus.DISCONNECTED
    assert block[1:] == [0] * 22


# --- 40n02-40n16 AGV fields ---

@pytest.mark.parametrize("battery, value", [
    (88.0, 88), (87.6, 88), (87.4, 87), (0.2, 0), (-3.0, 0),
    (100.0, 100), (104.0, 100), (None, 0)])
def test_battery(battery, value):
    block = amr_state(agv=make_agv(battery=battery)).build_block()
    assert block[BATTERY] == value


@pytest.mark.parametrize("charging, value", [
    (True, 1), (False, 0), (None, 0)])
def test_charging(charging, value):
    block = amr_state(agv=make_agv(charging=charging)).build_block()
    assert block[CHARGING] == value


def test_error_code():
    assert amr_state(agv=make_agv(error_code=1234)).build_block()[ERROR] \
        == 1234


def test_zone():
    assert amr_state(zone=33).build_block()[ZONE] == 33


@pytest.mark.parametrize("velocity, speed", [
    ([0.0, 0.0, 0.0], 0.0),
    ([3.0, 4.0, 0.5], 5.0),
    ([-3.0, -4.0, 0.0], 5.0),  # reversing is still a positive speed
    ([-1.0, 0.0, 0.0], 1.0),
])
def test_speed(velocity, speed):
    block = amr_state(agv=make_agv(velocity=velocity)).build_block()
    assert block[SPEED:SPEED + 2] == float32_registers(speed)


def test_float_fields_abcd():
    agv = make_agv(mileage=1.0, pose={"x": -2.0, "y": 0.5, "theta": 3.0})
    block = amr_state(agv=agv).build_block()
    assert block[MILEAGE:MILEAGE + 2] == [0x3F80, 0]
    assert block[X:X + 2] == [0xC000, 0]
    assert block[Y:Y + 2] == [0x3F00, 0]
    assert as_float(block[THETA:THETA + 2]) == 3.0


def test_real_agv_values():
    block = amr_state().build_block()
    assert block[STATUS] == AmrStatus.IDLE
    assert block[BATTERY] == 88
    assert block[CHARGING] == 1
    assert as_float(block[MILEAGE:MILEAGE + 2]) == pytest.approx(1716.7)
    assert as_float(block[X:X + 2]) == 32.0
    assert as_float(block[Y:Y + 2]) == 112.0
    assert as_float(block[THETA:THETA + 2]) == 1.5
    assert len(block) == 23


@pytest.mark.parametrize("amr_id, floor", [(1, 0), (2, 0), (3, 1), (4, 1)])
def test_floor(amr_id, floor):
    assert amr_state(amr_id).build_block()[FLOOR] == floor


# --- 40n17-40n23 task fields ---

def test_no_task_task_fields_zero():
    block = amr_state(progress=8, command_id=5).build_block()
    assert block[TYPE:] == [0] * 7


@pytest.mark.parametrize("progress", [1, 2, 3, 4])
def test_pickup_phase_destination(progress):
    state = amr_state(task=make_task(5, 8, pickup=(33, 1, 2, 3)),
                      progress=progress)
    block = state.build_block()
    assert block[DEST] == [33, 1, 2, 3]
    assert block[TYPE] == CommandType.PICK_AND_PLACE
    assert block[COMMAND_ID] == 8
    assert block[PROGRESS] == progress


@pytest.mark.parametrize("progress", [5, 6, 7, 8, 9])
def test_destination_phase_destination(progress):
    state = amr_state(task=make_task(5, 8, drop=(11, 4, 5, 6)),
                      progress=progress)
    assert state.build_block()[DEST] == [11, 4, 5, 6]


def test_aborted_progress_and_keeps_last_dest():
    task = make_task(5, 8, status="aborted")
    state = amr_state(task=task, progress=5, last_dest=(21, 1, 1, 1))
    block = state.build_block()
    assert block[PROGRESS] == 0xFFFF
    assert int16(block[PROGRESS]) == -1
    assert block[DEST] == [21, 1, 1, 1]
    assert block[COMMAND_ID] == 8


def test_no_pallet_progress():
    task = make_task(5, 8, progress="ERR! No Pallet", pickup=(33, 1, 0, 0))
    block = amr_state(task=task, progress=3).build_block()
    assert block[PROGRESS] == 0xFFFE
    assert block[DEST] == [33, 1, 0, 0]  # still before the pickup


def test_stale_progress_shown_as_zero():
    state = amr_state(task=make_task(5, 8, pickup=(33, 1, 0, 0)),
                      progress=8, stale_progress=8)
    block = state.build_block()
    assert block[PROGRESS] == 0
    assert block[DEST] == [33, 1, 0, 0]  # 0: not picked yet
    state.progress_raw = 1
    assert state.build_block()[PROGRESS] == 1


def test_type_3_destination():
    task = make_task(5, 201, template=T2, drop=(11, 0, 1, 0))
    state = amr_state(task=task)
    state.command_id = 202
    state.command_type = CommandType.OCR_TO_RACK
    state.type3_dst = (33, 1, 2, 3)

    state.progress_raw = 1
    block = state.build_block()
    assert block[TYPE] == 3
    assert block[COMMAND_ID] == 202
    assert block[DEST] == [11, 0, 1, 0]  # type 3 pickup = the OCR

    state.progress_raw = 5
    assert state.build_block()[DEST] == [33, 1, 2, 3]


# --- Executor integration ---

def block(sim, amr_id):
    return sim.get(status_block_addr(amr_id), 23)


def wait_for_block(sim, amr_id, check, timeout=2.0):
    assert wait_for(lambda: check(block(sim, amr_id)), timeout), \
        f"AMR {amr_id} block = {block(sim, amr_id)}"
    return block(sim, amr_id)


def spy_register_reads(dfleet):
    reads = []
    real = dfleet.get_register

    def spy(name):
        reads.append(name)
        return real(name)

    dfleet.get_register = spy
    return reads


@pytest.fixture
def sim(modbus_sim):
    modbus_sim.set(40001, LAST_ACK_ID)
    modbus_sim.set(40051, [LAST_ACK_ID, 0])
    return modbus_sim


@pytest.fixture
def working(sim, make_executor):
    def factory(**kwargs):
        executor = make_executor(**kwargs)
        executor.start()
        return executor
    return factory


def test_initial_values_written_when_working(sim, make_executor, dfleet):
    dfleet.agvs = [
        make_agv(1, status="Working", location_hint="STAGING PRE A",
                 battery=55.4, charging=False),
        make_agv(3, status="Idle", location_hint="Corridor"),
    ]
    dfleet.running_tasks = [make_task(5, 8, pickup=(33, 1, 0, 0))]
    dfleet.registers.update({"FC10": 8, "FC11": 4, "FC31": 8})

    executor = make_executor()
    assert block(sim, 1) == [0] * 23  # nothing before WORKING
    executor.start()

    amr1 = wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.WORKING)
    assert amr1[BATTERY] == 55
    assert amr1[CHARGING] == 0
    assert amr1[ZONE] == 33
    assert amr1[TYPE] == CommandType.PICK_AND_PLACE
    assert amr1[DEST] == [33, 1, 0, 0]
    assert amr1[COMMAND_ID] == 8
    assert amr1[PROGRESS] == 4

    amr3 = wait_for_block(sim, 3, lambda b: b[FLOOR] == 1)
    assert amr3[STATUS] == AmrStatus.IDLE
    assert amr3[ZONE] == 0  # unknown hint
    assert amr3[TYPE:] == [0] * 7  # no task, FC31 = 8 is not shown

    for amr_id in (2, 4):  # not returned by DFleet
        missing = wait_for_block(
            sim, amr_id, lambda b: b[STATUS] == AmrStatus.DISCONNECTED)
        assert missing[1:] == [0] * 8 + [AMR_FLOORS[amr_id]] + [0] * 13


def test_initial_read_failures_are_not_fatal(sim, make_executor, dfleet):
    def fail(*args):
        raise ConnectionError("DFleet unreachable")

    dfleet.get_all_agvs = fail
    dfleet.get_running_tasks = fail
    dfleet.get_register = fail
    executor = make_executor()
    assert executor.state == ExecutorState.INITIALIZED
    executor.start()
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.DISCONNECTED)


def test_initial_non_scada_task_ignored(sim, working, dfleet):
    dfleet.agvs = [make_agv(1, status="Working", task_id=5)]
    dfleet.running_tasks = [make_task(5, 8, name="AGV Idle Task")]
    dfleet.registers["FC11"] = 3
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.WORKING)
    assert amr1[TYPE:] == [0] * 7


def test_agv_update_webhook(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1)]
    working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)

    webhook.emit("agv_update", make_agv(
        1, status="Paused", battery=42.0, charging=False, error_code=7,
        velocity=[0.0, -0.5, 0.1], pose={"x": 1.0, "y": 2.0, "theta": 0.0}))
    amr1 = block(sim, 1)
    assert amr1[STATUS] == AmrStatus.PAUSED
    assert amr1[BATTERY] == 42
    assert amr1[CHARGING] == 0
    assert amr1[ERROR] == 7
    assert amr1[SPEED:SPEED + 2] == float32_registers(0.5)
    assert amr1[X:X + 2] == float32_registers(1.0)
    assert amr1[Y:Y + 2] == float32_registers(2.0)


SEEN_1 = "2026-11-11T14:44:50.673823+08:00"
SEEN_2 = "2026-11-11T14:44:51.120000+08:00"


def test_agv_update_older_last_seen_dropped(sim, working, webhook, caplog):
    """DFleet webhooks can arrive out of order: an AGV update with an older
    last_seen than the one applied is dropped and logged as an error."""
    working()
    webhook.emit("agv_update", make_agv(1, status="Idle", last_seen=SEEN_2))
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.IDLE)
    caplog.set_level(logging.ERROR)

    webhook.emit("agv_update", make_agv(1, status="Working", last_seen=SEEN_1))
    assert block(sim, 1)[STATUS] == AmrStatus.IDLE
    assert "out-of-order AGV update" in caplog.text


def test_agv_update_same_last_seen_while_disconnected(
        sim, working, webhook):
    """DFleet keeps last_seen unchanged while the AGV is disconnected, so
    updates with the same last_seen are applied."""
    working()
    webhook.emit("agv_update", make_agv(1, status="Working",
                                        last_seen=SEEN_1))
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.WORKING)
    webhook.emit("agv_update", make_agv(1, status="Disconnected",
                                        last_seen=SEEN_1, battery=50.0))
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.DISCONNECTED)
    webhook.emit("agv_update", make_agv(1, status="Disconnected",
                                        last_seen=SEEN_1, battery=40.0))
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 40)


@pytest.mark.parametrize("first, second", [
    (SEEN_1, SEEN_2),  # newer
    (SEEN_1, SEEN_1),  # same time
    (None, SEEN_1),  # no last_seen before
    (SEEN_1, None),  # no last_seen now
    (SEEN_1, "garbage"),
])
def test_agv_update_not_dropped(sim, working, webhook, first, second):
    working()
    webhook.emit("agv_update", make_agv(1, status="Idle", last_seen=first))
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.IDLE)
    webhook.emit("agv_update", make_agv(1, status="Paused", last_seen=second))
    wait_for_block(sim, 1, lambda b: b[STATUS] == AmrStatus.PAUSED)


@pytest.mark.parametrize("value, expected", [
    ("2026-11-11T14:44:50.673823+08:00",
     datetime(2026, 11, 11, 6, 44, 50, 673823, tzinfo=timezone.utc)),
    ("2026-11-11T06:44:50Z",
     datetime(2026, 11, 11, 6, 44, 50, tzinfo=timezone.utc)),
    ("2026-11-11T06:44:50.123456789Z",
     datetime(2026, 11, 11, 6, 44, 50, 123456, tzinfo=timezone.utc)),
    ("2026-11-11T06:44:50.5+00:00",
     datetime(2026, 11, 11, 6, 44, 50, 500000, tzinfo=timezone.utc)),
    ("", None),
    (None, None),
    ("not a time", None),
])
def test_parse_timestamp(value, expected):
    assert parse_timestamp(value) == expected


def test_is_older():
    assert is_older(SEEN_1, SEEN_2)
    assert not is_older(SEEN_2, SEEN_1)
    assert not is_older(SEEN_1, SEEN_1)
    assert not is_older(SEEN_1, None)
    assert not is_older("2026-11-11T06:44:50", SEEN_2)  # naive vs aware


def test_agv_update_unknown_uuid_ignored(sim, working, webhook):
    working()
    for amr_id in AMR_UUIDS:
        wait_for_block(sim, amr_id,
                       lambda b: b[STATUS] == AmrStatus.DISCONNECTED)
    webhook.emit("agv_update", {"uuid": "other", "status": "Idle"})
    assert all(block(sim, n)[STATUS] == AmrStatus.DISCONNECTED
               for n in AMR_UUIDS)


def test_zone_keeps_last_known_value(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1)]
    working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)
    assert block(sim, 1)[ZONE] == 0

    for hint, zone in [("OCR 1 IN", 11), ("", 11), ("Corridor", 11),
                       ("STAGING PRE B", 33), ("SPM Reject 2", 36),
                       ("SPM UNLOADING", 32)]:
        webhook.emit("agv_update", make_agv(1, location_hint=hint))
        assert block(sim, 1)[ZONE] == zone, hint


def test_block_written_only_on_change(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1)]
    executor = working()
    assert wait_for(lambda: all(state.last_block is not None
                                for state in executor.amrs.values()))
    writes = []
    real = executor.modbus.write_holding_registers

    def spy(address, values):
        writes.append(address)
        return real(address, values)

    executor.modbus.write_holding_registers = spy
    webhook.emit("agv_update", make_agv(1))
    assert not wait_for(lambda: writes, timeout=0.3)
    webhook.emit("agv_update", make_agv(1, battery=50.0))
    assert writes == [hr(40101)]


def test_task_create_shows_zero_until_fcn1_changes(sim, working, dfleet,
                                                   webhook):
    """FCn1 is left at 8 by the previous task (agv_status.md 40n23)."""
    dfleet.agvs = [make_agv(1)]
    dfleet.registers.update({"FC10": 7, "FC11": 8})
    working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)

    webhook.emit("agv_update", make_agv(1, status="Working"))
    webhook.emit("task_create", make_task(5, 8, pickup=(33, 1, 0, 0)))
    amr1 = block(sim, 1)
    assert amr1[TYPE] == CommandType.PICK_AND_PLACE
    assert amr1[COMMAND_ID] == 8
    assert amr1[PROGRESS] == 0
    assert amr1[DEST] == [33, 1, 0, 0]
    assert amr1[STATUS] == AmrStatus.WORKING  # not Holding on stale 8
    assert dfleet.registers["FC10"] == 8
    assert ("FC11", 0) not in dfleet.register_writes  # template owns FCn1

    # Still the stale 8 after some polls.
    assert not wait_for(lambda: block(sim, 1)[PROGRESS] != 0, timeout=0.3)

    dfleet.registers["FC11"] = 1
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 1)
    assert block(sim, 1)[STATUS] == AmrStatus.HOLDING
    dfleet.registers["FC11"] = 5
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 5)
    assert amr1[DEST] == [11, 0, 0, 0]
    dfleet.registers["FC11"] = 8
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 8)


def test_task_update_completed_keeps_values(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(5, 8)]
    dfleet.registers.update({"FC10": 8, "FC11": 7})
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 7)

    dfleet.registers["FC11"] = 8
    webhook.emit("task_update", make_task(5, 8, status="completed"))
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 8)
    assert amr1[COMMAND_ID] == 8
    assert amr1[DEST] == [11, 0, 0, 0]


def test_task_update_aborted(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(5, 8, drop=(11, 2, 3, 4))]
    dfleet.registers.update({"FC10": 8, "FC11": 5})
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 5)

    webhook.emit("task_update", make_task(5, 8, drop=(11, 2, 3, 4),
                                          status="aborted"))
    amr1 = block(sim, 1)
    assert int16(amr1[PROGRESS]) == -1
    assert amr1[DEST] == [11, 2, 3, 4]
    assert amr1[COMMAND_ID] == 8


def test_task_update_no_pallet(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(5, 8)]
    dfleet.registers.update({"FC10": 8, "FC11": 3})
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 3)

    webhook.emit("task_update", make_task(5, 8, progress="ERR! No Pallet"))
    assert int16(block(sim, 1)[PROGRESS]) == -2


def task_at(modified, **kwargs):
    task = make_task(5, 8, **kwargs)
    if modified is not None:
        task["modified"] = modified
    return task


def test_task_update_older_modified_dropped(sim, working, dfleet, webhook,
                                            caplog):
    """An out-of-order task update (older modified) is dropped and logged,
    e.g. the "ERR! No Pallet" update arriving after the retry."""
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [task_at(SEEN_1)]
    dfleet.registers.update({"FC10": 8, "FC11": 3})
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 3)
    webhook.emit("task_update", task_at(SEEN_2, progress="retrying"))
    caplog.set_level(logging.ERROR)

    webhook.emit("task_update", task_at(SEEN_1, progress="ERR! No Pallet"))
    assert block(sim, 1)[PROGRESS] == 3
    assert "out-of-order update of task 5" in caplog.text


@pytest.mark.parametrize("first, second", [
    (SEEN_1, SEEN_2),  # newer
    (SEEN_1, SEEN_1),  # same time
    (None, SEEN_1),  # no modified before (DFleet without the field)
    (SEEN_1, None),
])
def test_task_update_not_dropped(sim, working, dfleet, webhook, first,
                                 second):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [task_at(first)]
    dfleet.registers.update({"FC10": 8, "FC11": 3})
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 3)
    webhook.emit("task_update", task_at(second, progress="ERR! No Pallet"))
    assert int16(block(sim, 1)[PROGRESS]) == -2


def test_fcn1_polled_only_while_task_runs(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(n) for n in AMR_UUIDS]
    reads = spy_register_reads(dfleet)
    executor = working()
    wait_for_block(sim, 4, lambda b: b[BATTERY] == 88)
    start = len(reads)
    assert not wait_for(lambda: len(reads) > start, timeout=0.3)

    webhook.emit("task_create", make_task(5, 8, amr_id=2))
    start = len(reads)
    assert wait_for(lambda: reads[start:].count("FC21") >= 3)
    assert set(reads[start:]) == {"FC21"}

    # One more read after the task finished, then none.
    webhook.emit("task_update", make_task(5, 8, amr_id=2,
                                          status="completed"))
    assert wait_for(lambda: not executor.amrs[2].final_poll)
    start = len(reads)
    assert not wait_for(lambda: len(reads) > start, timeout=0.3)


def test_agv_update_with_new_task_id_fetches_task(sim, working, dfleet,
                                                  webhook):
    dfleet.agvs = [make_agv(1)]
    dfleet.tasks = [make_task(5, 8)]
    dfleet.registers["FC11"] = 0
    working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)

    webhook.emit("agv_update", make_agv(1, status="Working", task_id=5))
    amr1 = block(sim, 1)
    assert amr1[TYPE] == CommandType.PICK_AND_PLACE
    assert amr1[COMMAND_ID] == 8
    assert dfleet.registers["FC10"] == 8


def test_agv_update_same_task_id_does_not_refetch(sim, working, dfleet,
                                                  webhook):
    dfleet.agvs = [make_agv(1)]
    dfleet.tasks = [make_task(5, 8)]
    fetched = []
    real = dfleet.get_task

    def spy(task_id):
        fetched.append(task_id)
        return real(task_id)

    dfleet.get_task = spy
    working()
    webhook.emit("task_create", make_task(5, 8))
    webhook.emit("agv_update", make_agv(1, status="Working", task_id=5))
    webhook.emit("agv_update", make_agv(1, status="Working", task_id=5))
    assert fetched == []


def test_non_scada_task_ignored(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1)]
    dfleet.tasks = [make_task(6, 9, name="AGV Idle Task")]
    working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)

    webhook.emit("task_create", make_task(5, 8, name="8 Unknown Template"))
    webhook.emit("agv_update", make_agv(1, status="Working", task_id=6))
    amr1 = block(sim, 1)
    assert amr1[STATUS] == AmrStatus.WORKING
    assert amr1[TYPE:] == [0] * 7
    assert "FC10" not in dfleet.registers


def test_non_scada_task_after_scada_task_clears_command(
        sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1, status="Working", task_id=5)]
    dfleet.running_tasks = [make_task(5, 8)]
    dfleet.registers["FC11"] = 5
    working()
    wait_for_block(sim, 1, lambda b: b[COMMAND_ID] == 8)

    webhook.emit("task_create", make_task(6, 9, name="AGV Charging Task"))
    amr1 = wait_for_block(sim, 1, lambda b: b[COMMAND_ID] == 0)
    assert amr1[STATUS] == AmrStatus.WORKING
    assert amr1[TYPE:] == [0] * 7

    # A late event for the older SCADA task does not bring it back.
    webhook.emit("task_update", make_task(5, 8, status="completed"))
    assert block(sim, 1)[TYPE:] == [0] * 7


def test_created_task_name(sim, working, dfleet):
    working()
    send_command(sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 1, 0, 0])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: dfleet.created_tasks)
    name = dfleet.created_tasks[0]["name"]
    assert name == f"8 {T1['name']}"
    assert parse_task_name(name) == (8, CommandType.PICK_AND_PLACE)


# --- Type 3 ---

OCR_TASK_ID = 30


def at_ocr(dfleet, amr_id=1, command_id=300, drop_l=11):
    dfleet.agvs = [make_agv(amr_id, status="Working")]
    dfleet.running_tasks = [make_task(
        OCR_TASK_ID, command_id, template=T2, amr_id=amr_id,
        drop=(drop_l, 0, 0, 0))]
    dfleet.registers.update({fc_register(amr_id, 0): command_id,
                             fc_register(amr_id, 1): 9})


def test_type_3_hand_over(sim, working, dfleet):
    at_ocr(dfleet)
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    assert amr1[STATUS] == AmrStatus.HOLDING
    assert amr1[TYPE] == CommandType.STAGING_TO_OCR
    assert amr1[DEST] == [11, 0, 0, 0]
    dfleet.register_writes.clear()

    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: ("FC13", 1) in dfleet.register_writes)
    fc1 = [w for w in dfleet.register_writes
           if w[0].startswith("FC1") and w[0] != "FC12"]
    assert fc1 == [("FC14", 33), ("FC15", 1), ("FC16", 2), ("FC17", 3),
                   ("FC10", 8), ("FC13", 1)]
    assert dfleet.created_tasks == []

    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 8

    # The template continues: progress starts again from 1, FCn3 reset.
    dfleet.registers["FC11"] = 1
    assert wait_for(lambda: dfleet.registers["FC13"] == 0)
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 1)
    assert amr1[TYPE] == 3
    assert amr1[DEST] == [11, 0, 0, 0]  # type 3 pickup = the OCR
    dfleet.registers["FC11"] = 5
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 5)
    assert amr1[DEST] == [33, 1, 2, 3]
    assert amr1[COMMAND_ID] == 8
    assert dfleet.registers["FC13"] == 0


def flaky_set_register(dfleet, failures):
    """Make the first `failures` writes of each register raise."""
    real = dfleet.set_register
    attempts = {}

    def set_register(name, value):
        attempts[name] = attempts.get(name, 0) + 1
        if attempts[name] <= failures:
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = set_register
    return attempts


def test_type_3_hand_over_retried(sim, working, dfleet):
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    attempts = flaky_set_register(dfleet, HAND_OVER_ATTEMPTS - 1)

    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: dfleet.registers.get("FC13") == 1)
    assert attempts["FC14"] == HAND_OVER_ATTEMPTS
    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 8


def test_type_3_hand_over_failure_not_acked(sim, working, dfleet, caplog):
    """A failed hand-over writes no ACK and is retried until it works."""
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    real = dfleet.set_register
    down = [True]

    def set_register(name, value):
        if down[0]:
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = set_register
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for(lambda: caplog.text.count(
        "hand-over to AMR 1 failed") >= 2)
    assert sim.get(40051) == [LAST_ACK_ID]
    assert "FC13" not in dfleet.registers
    amr1 = block(sim, 1)
    assert amr1[TYPE] == CommandType.STAGING_TO_OCR
    assert amr1[PROGRESS] == 9

    down[0] = False
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    assert dfleet.registers["FC13"] == 1
    assert wait_for_block(sim, 1, lambda b: b[TYPE] == 3)[COMMAND_ID] == 8


@pytest.mark.parametrize("failing", ["FC15", "FC17", "FC10"])
def test_type_3_signal_not_set_when_earlier_write_fails(
        sim, working, dfleet, failing):
    """A write failing part-way (after some L/X/Y/Z went through) stops the
    hand-over before FCn3 = 1; once it works, all writes are redone in
    order and FCn3 = 1 comes last."""
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    dfleet.register_writes.clear()
    real = dfleet.set_register
    down = [True]
    attempts = []

    def set_register(name, value):
        if name == failing and down[0]:
            attempts.append(name)
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = set_register
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for(lambda: len(attempts) >= 2 * HAND_OVER_ATTEMPTS)
    assert "FC13" not in dfleet.registers
    assert sim.get(40051) == [LAST_ACK_ID]
    assert block(sim, 1)[TYPE] == CommandType.STAGING_TO_OCR

    down[0] = False
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    fc1 = [w for w in dfleet.register_writes
           if w[0].startswith("FC1") and w[0] != "FC12"]
    assert fc1[-6:] == [("FC14", 33), ("FC15", 1), ("FC16", 2),
                        ("FC17", 3), ("FC10", 8), ("FC13", 1)]
    assert [w for w in fc1 if w[0] == "FC13"] == [("FC13", 1)]


def test_type_3_lost_reply_retried_on_same_amr(sim, working, dfleet):
    """FCn3 = 1 reached DFleet but the reply was lost, and the AMR left the
    OCR before the retry: the retry goes to the same AMR, ACK 0, not 5."""
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    real = dfleet.set_register
    lost = []

    def set_register(name, value):
        result = real(name, value)
        if name == "FC13" and value == 1 and len(lost) < HAND_OVER_ATTEMPTS:
            lost.append(1)
            dfleet.registers["FC11"] = 1  # the template moved on
            raise ConnectionError("reply lost")
        return result

    dfleet.set_register = set_register
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    assert len(lost) == HAND_OVER_ATTEMPTS
    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 8
    assert wait_for(lambda: dfleet.registers["FC13"] == 0)


def test_type_3_twice_to_same_ocr_rejected(sim, working, dfleet):
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    send_command(sim, 9, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 9) == AckResult.NO_AMR_AT_OCR


@pytest.mark.parametrize("case", ["other_ocr", "not_at_ocr", "type_1"])
def test_type_3_without_waiting_amr_rejected(sim, working, dfleet, case):
    at_ocr(dfleet, drop_l=10011 if case == "other_ocr" else 11)
    if case == "not_at_ocr":
        dfleet.registers["FC11"] = 5
    if case == "type_1":
        dfleet.running_tasks = [make_task(OCR_TASK_ID, 300, template=T1)]
    working()
    wait_for_block(sim, 1, lambda b: b[COMMAND_ID] == 300)
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.NO_AMR_AT_OCR
    assert not [w for w in dfleet.register_writes if w[0] == "FC13"]


def test_type_3_recovered_after_restart(sim, working, dfleet):
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC10": 202, "FC11": 1, "FC13": 1,
                             "FC14": 33, "FC15": 1, "FC16": 2, "FC17": 3})
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 202
    assert amr1[PROGRESS] == 1
    assert amr1[DEST] == [11, 0, 0, 0]  # pickup phase: the OCR
    assert wait_for(lambda: dfleet.registers["FC13"] == 0)

    dfleet.registers["FC11"] = 5
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 5)
    assert amr1[DEST] == [33, 1, 2, 3]
    assert amr1[COMMAND_ID] == 202
    assert amr1[TYPE] == 3


def test_no_type_3_recovery_when_fcn0_matches(sim, working, dfleet):
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC14": 33, "FC15": 1})
    reads = spy_register_reads(dfleet)
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    assert amr1[TYPE] == CommandType.STAGING_TO_OCR
    assert amr1[COMMAND_ID] == 201
    assert "FC14" not in reads  # FCn4-FCn7 only read for a type 3


def test_type_3_not_recovered_while_still_waiting(sim, working, dfleet):
    """FC11 = 9 and FC13 = 0: no type 3 handed over, FC10 is just stale."""
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC10": 202, "FC13": 0, "FC14": 33})
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    assert amr1[TYPE] == CommandType.STAGING_TO_OCR
    assert amr1[COMMAND_ID] == 201
    assert amr1[DEST] == [11, 0, 0, 0]
    assert dfleet.registers["FC10"] == 201  # rewritten

    # Still a waiting type 2: a type 3 command can be handed to it.
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    wait_for_block(sim, 1, lambda b: b[TYPE] == 3 and b[COMMAND_ID] == 8)


def test_type_3_recovered_at_ocr_after_hand_over(sim, working, dfleet):
    """FC11 still 9 but FC13 = 1: the type 3 was handed over."""
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC10": 202, "FC13": 1,
                             "FC14": 33, "FC15": 1, "FC16": 2, "FC17": 3})
    working()
    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 202
    assert dfleet.registers["FC10"] == 202
    assert dfleet.registers["FC13"] == 1  # not reset while still at OCR
    dfleet.registers["FC11"] = 1
    assert wait_for(lambda: dfleet.registers["FC13"] == 0)


# --- Late and out-of-order task events ---

def test_event_for_older_task_ignored(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(6, 9, pickup=(21, 0, 0, 0))]
    dfleet.registers.update({"FC10": 9, "FC11": 2})
    executor = working()
    wait_for_block(sim, 1, lambda b: b[COMMAND_ID] == 9)

    for event in ("task_update", "task_create"):
        webhook.emit(event, make_task(5, 8, status="completed"))
        amr1 = block(sim, 1)
        assert amr1[COMMAND_ID] == 9
        assert amr1[PROGRESS] == 2
        assert amr1[DEST] == [21, 0, 0, 0]
        assert executor.amrs[1].task["id"] == 6
    assert dfleet.registers["FC10"] == 9


def test_running_snapshot_after_finished_ignored(sim, working, dfleet,
                                                 webhook):
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(5, 8)]
    dfleet.registers.update({"FC10": 8, "FC11": 8})
    reads = spy_register_reads(dfleet)
    executor = working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 8)

    webhook.emit("task_update", make_task(5, 8, status="aborted"))
    assert int16(block(sim, 1)[PROGRESS]) == -1
    webhook.emit("task_update", make_task(5, 8, status="running"))
    assert int16(block(sim, 1)[PROGRESS]) == -1
    assert executor.amrs[1].task["status"] == "aborted"

    # Not polled again once the final read is done.
    assert wait_for(lambda: not executor.amrs[1].final_poll)
    start = len(reads)
    assert not wait_for(lambda: len(reads) > start, timeout=0.3)


def test_stale_guard_uses_fresh_fcn1(sim, working, dfleet, webhook):
    """Last poll saw 7, FC11 is 8 when the next task arrives: hide the 8."""
    dfleet.agvs = [make_agv(1, status="Working")]
    dfleet.running_tasks = [make_task(5, 8)]
    dfleet.registers.update({"FC10": 8, "FC11": 7})
    executor = working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 7)

    with executor._status_lock:  # no poll result lands in between
        dfleet.registers["FC11"] = 8
        executor.amrs[1].progress_raw = 7
        webhook.emit("task_update", make_task(5, 8, status="completed"))
        webhook.emit("task_create", make_task(6, 9, pickup=(21, 0, 0, 0)))
        amr1 = block(sim, 1)
    assert amr1[COMMAND_ID] == 9
    assert amr1[PROGRESS] == 0
    assert amr1[DEST] == [21, 0, 0, 0]
    assert not wait_for(lambda: block(sim, 1)[PROGRESS] != 0, timeout=0.3)

    dfleet.registers["FC11"] = 1
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 1)


@pytest.mark.parametrize("start", [1, 2])
def test_new_task_already_started_is_not_stale(sim, working, dfleet, webhook,
                                               start):
    """The previous task left FC11 = 8. FC12 is 0, so the template sets 1
    and then 2 before the task webhook arrives: show it, don't hide it."""
    dfleet.agvs = [make_agv(1)]
    dfleet.registers.update({"FC10": 7, "FC11": 8})
    executor = working()
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 88)

    dfleet.registers["FC11"] = start
    webhook.emit("agv_update", make_agv(1, status="Working"))
    webhook.emit("task_create", make_task(5, 8, pickup=(33, 1, 0, 0)))
    amr1 = wait_for_block(sim, 1, lambda b: b[PROGRESS] == start)
    assert amr1[COMMAND_ID] == 8
    assert executor.amrs[1].stale_progress is None


def test_fcn0_write_retried(sim, working, dfleet, webhook):
    dfleet.agvs = [make_agv(1)]
    real = dfleet.set_register
    failures = []

    def flaky(name, value):
        if name == "FC10" and not failures:
            failures.append(1)
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = flaky
    executor = working()
    webhook.emit("task_create", make_task(5, 8))
    assert failures
    assert block(sim, 1)[COMMAND_ID] == 8  # memory, not FCn0
    assert wait_for(lambda: dfleet.registers.get("FC10") == 8)
    assert wait_for(lambda: not executor.amrs[1].fcn0_pending)


# --- Task statuses (DFleet: suspended ... incomplete) ---

@pytest.mark.parametrize("status, running, progress", [
    ("suspended", True, 5),
    ("pending", True, 5),
    ("in_progress", True, 5),
    ("cancelling", True, 5),
    ("aborting", True, 5),
    ("completed", False, 5),
    ("aborted", False, -1),
    ("cancelled", False, -1),
    ("incomplete", False, -1),
])
def test_task_statuses(status, running, progress):
    state = amr_state(task=make_task(5, 8, status=status), progress=5)
    assert state.task_running is running
    assert state.progress() == progress


# --- DFleet calls are made outside _status_lock ---

def test_hand_over_does_not_block_webhooks(sim, working, dfleet, webhook):
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    release = threading.Event()
    real = dfleet.set_register
    started = threading.Event()

    def slow_set_register(name, value):
        if name == "FC14":
            started.set()
            assert release.wait(5)
        return real(name, value)

    dfleet.set_register = slow_set_register
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert started.wait(2)
    # The hand-over is stuck in a DFleet write; a webhook still gets through.
    done = threading.Event()
    threading.Thread(target=lambda: (webhook.emit("agv_update", make_agv(
        1, status="Working", battery=42.0)), done.set()), daemon=True).start()
    assert done.wait(1), "webhook blocked by the hand-over"
    wait_for_block(sim, 1, lambda b: b[BATTERY] == 42)
    release.set()
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED


def test_new_task_fcn1_read_does_not_block_webhooks(sim, working, dfleet,
                                                    webhook):
    dfleet.agvs = [make_agv(1), make_agv(2)]
    dfleet.registers["FC11"] = 8
    working()
    wait_for_block(sim, 2, lambda b: b[BATTERY] == 88)
    release = threading.Event()
    started = threading.Event()
    real = dfleet.get_register

    def slow_get_register(name):
        if name == "FC11":
            started.set()
            assert release.wait(5)
        return real(name)

    dfleet.get_register = slow_get_register
    threading.Thread(target=webhook.emit, daemon=True, args=(
        "task_create", make_task(5, 8))).start()
    assert started.wait(2)
    done = threading.Event()
    threading.Thread(target=lambda: (webhook.emit("agv_update", make_agv(
        2, battery=42.0)), done.set()), daemon=True).start()
    assert done.wait(1), "webhook blocked by the FCn1 read"
    wait_for_block(sim, 2, lambda b: b[BATTERY] == 42)
    # Until the read returns, the new task shows progress 0.
    amr1 = wait_for_block(sim, 1, lambda b: b[COMMAND_ID] == 8)
    assert amr1[PROGRESS] == 0
    release.set()
    assert wait_for(lambda: dfleet.registers.get("FC10") == 8)
    dfleet.registers["FC11"] = 1
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 1)


# --- Restart between the type 3 hand-over and the ACK ---

def test_type_3_handed_over_before_restart_acked(sim, working, dfleet):
    """FCn3 = 1 was written, then the converter restarted before the ACK:
    the AMR is recovered as running the type 3, so ACK 0, no new writes."""
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC10": 8, "FC11": 1, "FC13": 1, "FC14": 33,
                             "FC15": 1, "FC16": 2, "FC17": 3})
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    working()
    assert wait_for_ack(sim, 8) == AckResult.ACCEPTED
    hand_over = ("FC13", "FC14", "FC15", "FC16", "FC17")
    assert [w for w in dfleet.register_writes if w[0] in hand_over] \
        in ([], [("FC13", 0)])  # only the FCn3 reset past OCR
    amr1 = wait_for_block(sim, 1, lambda b: b[TYPE] == 3)
    assert amr1[COMMAND_ID] == 8


def test_type_3_other_destination_not_taken_as_handed_over(
        sim, working, dfleet):
    """Same Command ID but another destination: not this command."""
    at_ocr(dfleet, command_id=201)
    dfleet.registers.update({"FC10": 8, "FC11": 1, "FC13": 1, "FC14": 40})
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    working()
    assert wait_for_ack(sim, 8) == AckResult.NO_AMR_AT_OCR


# --- Pending hand-over dropped when the task ends ---

def test_pending_hand_over_dropped_when_task_aborted(sim, working, dfleet,
                                                     webhook, caplog):
    at_ocr(dfleet)
    working()
    wait_for_block(sim, 1, lambda b: b[PROGRESS] == 9)
    real = dfleet.set_register
    down = [True]

    def set_register(name, value):
        if name == "FC13" and down[0]:
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = set_register
    send_command(sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 1, 2, 3])
    assert wait_for(lambda: "hand-over to AMR 1 failed" in caplog.text)
    webhook.emit("task_update", make_task(
        OCR_TASK_ID, 300, template=T2, drop=(11, 0, 0, 0),
        status="aborted"))
    down[0] = False
    assert wait_for_ack(sim, 8) == AckResult.NO_AMR_AT_OCR
    assert "ended before the hand-over was confirmed" in caplog.text
    assert ("FC13", 1) not in dfleet.register_writes
