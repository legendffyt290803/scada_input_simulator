"""Executor functionality tests: SCADA command block -> ACK -> DFleet task.

Milestone 1 end goal: test_type_1_command and test_type_1_command_invalid.
"""
import pytest

from scada import (
    PICK_AND_PLACE_PARAMS,
    TASK_TEMPLATES,
    AMR_UUIDS,
    AckResult,
    CommandType,
    hr,
)
from tests.conftest import wait_for

T1 = TASK_TEMPLATES[CommandType.PICK_AND_PLACE]
T2 = TASK_TEMPLATES[CommandType.STAGING_TO_OCR]
LAST_ACK_ID = 7


@pytest.fixture
def executor(modbus_sim, make_executor):
    """Working executor with ACK 7/0 and Command ID 7 (nothing pending)."""
    modbus_sim.set(40001, LAST_ACK_ID)
    modbus_sim.set(40051, [LAST_ACK_ID, 0])
    executor = make_executor()
    executor.start()
    return executor


def send_command(sim, command_id, command_type, src, dst, amr_id=0):
    """Write a command like SCADA does: 40002-40011 first, 40001 last."""
    sim.set(40002, [command_type, *src, *dst, amr_id])
    sim.set(40001, command_id)


def expected_params(command_id, src, dst, src_station, dst_station):
    return {
        "Pickup Station": src_station,
        "Pickup L": src[0], "Pickup X": src[1],
        "Pickup Y": src[2], "Pickup Z": src[3],
        "Drop Station": dst_station,
        "Drop L": dst[0], "Drop X": dst[1],
        "Drop Y": dst[2], "Drop Z": dst[3],
        "Command ID": command_id,
    }


def wait_for_tasks(dfleet, count):
    assert wait_for(lambda: len(dfleet.created_tasks) >= count), \
        f"expected {count} task(s), got {dfleet.created_tasks}"
    return dfleet.created_tasks


def wait_for_ack(sim, command_id):
    assert wait_for(lambda: sim.get(40051) == [command_id]), \
        f"no ACK for command {command_id}, 40051 = {sim.get(40051)}"
    return sim.get(40052)[0]


# --- Milestone 1 ---

def test_type_1_command(modbus_sim, executor, dfleet):
    """Type 1, pickup and destination on the same floor."""
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 1, 0, 0])

    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: dfleet.created_tasks)
    assert len(dfleet.created_tasks) == 1
    task = dfleet.created_tasks[0]
    assert task["task_template_name"] == T1["ground_floor"]["name"]
    assert task["params"] == {
        "Pickup Station": "LG LIFT 2",
        "Pickup L": 21, "Pickup X": 0, "Pickup Y": 0, "Pickup Z": 0,
        "Drop Station": "STAGING PRE",
        "Drop L": 33, "Drop X": 1, "Drop Y": 0, "Drop Z": 0,
        "Command ID": 8,
    }
    assert executor.ack_command_id == 8
    assert executor.ack_result == AckResult.ACCEPTED


def test_type_1_command_invalid(modbus_sim, executor, dfleet):
    """Type 1, pickup and destination on different floors."""
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[10031, 0, 0, 0])

    assert wait_for_ack(modbus_sim, 8) == AckResult.DIFFERENT_FLOORS
    assert dfleet.created_tasks == []
    assert executor.ack_result == AckResult.DIFFERENT_FLOORS


# --- Type 2: Material Staging -> OCR station ---

def test_type_2_command(modbus_sim, executor, dfleet):
    """Type 2 on the ground floor creates the 2A task."""
    src, dst = [33, 1, 0, 0], [11, 0, 0, 0]
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR, src, dst)

    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    tasks = wait_for_tasks(dfleet, 1)
    assert len(tasks) == 1
    assert tasks[0]["task_template_name"] == T2["ground_floor"]["name"]
    assert tasks[0]["name"] == f"8 {T2['ground_floor']['name']}"
    assert tasks[0]["params"] == expected_params(
        8, src, dst, "STAGING PRE", "OCR 1")


def test_type_2_first_floor_command(modbus_sim, executor, dfleet):
    """Type 2 on the first floor creates the 2B task."""
    src, dst = [10031, 1, 0, 0], [10011, 0, 0, 0]
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR, src, dst)

    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    tasks = wait_for_tasks(dfleet, 1)
    assert tasks[0]["task_template_name"] == T2["first_floor"]["name"]
    assert tasks[0]["params"] == expected_params(
        8, src, dst, "1F PPM STORE", "OCR 4")


def test_type_2_command_invalid(modbus_sim, executor, dfleet):
    """Type 2 from a ground-floor staging to a first-floor OCR is rejected."""
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR,
                 src=[33, 1, 0, 0], dst=[10011, 0, 0, 0])

    assert wait_for_ack(modbus_sim, 8) == AckResult.DIFFERENT_FLOORS
    assert dfleet.created_tasks == []


# --- Type 1 then type 2 (note.md 5.1 then 5.2) ---

def test_type_1_then_type_2_creates_both_tasks(modbus_sim, executor, dfleet):
    """Unloading -> Staging (type 1), then Staging -> OCR (type 2)."""
    unloading, staging, ocr = [32, 0, 0, 0], [33, 1, 0, 0], [11, 0, 0, 0]

    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=unloading, dst=staging)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    wait_for_tasks(dfleet, 1)

    send_command(modbus_sim, 9, CommandType.STAGING_TO_OCR,
                 src=staging, dst=ocr)
    assert wait_for_ack(modbus_sim, 9) == AckResult.ACCEPTED
    tasks = wait_for_tasks(dfleet, 2)

    assert len(tasks) == 2
    first, second = tasks
    assert first["task_template_name"] == T1["unloading_to_staging"]["name"]
    assert first["name"] == f"8 {T1['unloading_to_staging']['name']}"
    assert first["params"] == expected_params(
        8, unloading, staging, "SPM UNLOADING", "STAGING PRE")
    assert second["task_template_name"] == T2["ground_floor"]["name"]
    assert second["name"] == f"9 {T2['ground_floor']['name']}"
    assert second["params"] == expected_params(
        9, staging, ocr, "STAGING PRE", "OCR 1")
    assert executor.ack_command_id == 9


# --- Template selection through the executor ---

def test_type_1_from_unloading_uses_unloading_to_staging(
        modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[32, 0, 0, 0], dst=[33, 1, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: dfleet.created_tasks)
    assert dfleet.created_tasks[0]["task_template_name"] \
        == T1["unloading_to_staging"]["name"]


def test_type_1_first_floor_uses_first_floor_template(
        modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[10021, 0, 0, 0], dst=[10031, 1, 2, 3])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert wait_for(lambda: dfleet.created_tasks)
    assert dfleet.created_tasks[0]["task_template_name"] \
        == T1["first_floor"]["name"]


def test_task_params_cover_template_params(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 1, 0, 0])
    assert wait_for(lambda: dfleet.created_tasks)
    assert set(dfleet.created_tasks[0]["params"]) \
        == set(PICK_AND_PLACE_PARAMS)


# --- Validation results ---

def test_unknown_command_type(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, 9, src=[21, 0, 0, 0], dst=[33, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.UNKNOWN_COMMAND_TYPE
    assert dfleet.created_tasks == []


@pytest.mark.parametrize("src_l, dst_l", [(99, 33), (21, 99)])
def test_unknown_location(modbus_sim, executor, dfleet, src_l, dst_l):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[src_l, 0, 0, 0], dst=[dst_l, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.UNKNOWN_LOCATION
    assert dfleet.created_tasks == []


def test_lookup_refreshed_before_validation(modbus_sim, executor, dfleet):
    """A station added to the DFleet map is used without a restart."""
    dfleet.global_params["results"][0]["default"]["50"] = {
        "key": 50, "value": "NEW STATION", "overrides": {}}
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[50, 0, 0, 0], dst=[33, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED


def test_type_3_without_amr_at_ocr_is_rejected(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.NO_AMR_AT_OCR
    assert dfleet.created_tasks == []


# --- ACK handling ---

def test_ack_result_written_before_ack_id(modbus_sim, executor):
    writes = []
    write = executor.modbus.write_holding_register

    def spy(address, value):
        writes.append(address)
        return write(address, value)

    executor.modbus.write_holding_register = spy
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 0, 0, 0])
    wait_for_ack(modbus_sim, 8)
    assert writes[:2] == [hr(40052), hr(40051)]


def test_each_command_processed_once(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 0, 0, 0])
    wait_for_ack(modbus_sim, 8)
    assert not wait_for(lambda: len(dfleet.created_tasks) > 1, timeout=0.3)

    send_command(modbus_sim, 9, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 0, 0, 0])
    wait_for_ack(modbus_sim, 9)
    assert wait_for(lambda: len(dfleet.created_tasks) == 2)


def test_dfleet_down_writes_no_ack_and_retries(modbus_sim, executor, dfleet):
    real = dfleet.get_active_global_params
    calls = []

    def failing():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("DFleet unreachable")
        return real()

    dfleet.get_active_global_params = failing
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert len(calls) >= 2
    assert len(dfleet.created_tasks) == 1


# --- AMR ID (40011) ---

@pytest.mark.parametrize("amr_id, src, dst", [
    (1, [21, 0, 0, 0], [33, 1, 0, 0]),  # ground-floor AMR, ground floor
    (3, [10021, 0, 0, 0], [10031, 1, 2, 3]),  # first-floor AMR, first
])
def test_amr_id_passed_to_dfleet(modbus_sim, executor, dfleet, amr_id, src,
                                 dst):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE, src, dst,
                 amr_id=amr_id)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    tasks = wait_for_tasks(dfleet, 1)
    assert tasks[0]["agv_id"] == AMR_UUIDS[amr_id]


def test_amr_id_0_lets_dfleet_choose(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 1, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert wait_for_tasks(dfleet, 1)[0]["agv_id"] is None


@pytest.mark.parametrize("amr_id, src, dst", [
    (3, [21, 0, 0, 0], [33, 1, 0, 0]),  # first-floor AMR, ground floor
    (1, [10021, 0, 0, 0], [10031, 1, 2, 3]),  # ground-floor AMR, first
    (9, [21, 0, 0, 0], [33, 1, 0, 0]),  # unknown AMR ID
])
def test_amr_on_other_floor_not_allowed(modbus_sim, executor, dfleet,
                                        amr_id, src, dst):
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR
                 if src[0] == 33 else CommandType.PICK_AND_PLACE, src, dst,
                 amr_id=amr_id)
    assert wait_for_ack(modbus_sim, 8) == AckResult.AMR_NOT_ALLOWED
    assert dfleet.created_tasks == []


def test_different_floors_checked_before_amr(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[10031, 0, 0, 0], amr_id=3)
    assert wait_for_ack(modbus_sim, 8) == AckResult.DIFFERENT_FLOORS


def test_type_3_ignores_amr_id(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.OCR_TO_RACK,
                 src=[11, 0, 0, 0], dst=[33, 0, 0, 0], amr_id=3)
    assert wait_for_ack(modbus_sim, 8) == AckResult.NO_AMR_AT_OCR


# --- Re-read 40001 (note.md 6, accepting step 2) ---

def test_command_id_changed_during_read_is_retried(
        modbus_sim, executor, dfleet):
    """SCADA writes command 9 between the block read and the re-read."""
    read = executor.modbus.read_holding_registers
    changed = []

    def spy(address, count=1):
        values = read(address, count)
        if count == 11 and values[0] == 8 and not changed:
            changed.append(1)
            send_command(modbus_sim, 9, CommandType.PICK_AND_PLACE,
                         src=[21, 0, 0, 0], dst=[33, 1, 0, 0])
        return values

    modbus_sim.set(40002, [CommandType.PICK_AND_PLACE, 21, 0, 0, 0,
                           10031, 0, 0, 0, 0])
    acks = []
    write = executor.modbus.write_holding_register

    def write_spy(address, value):
        if address == hr(40051):
            acks.append(value)
        return write(address, value)

    executor.modbus.read_holding_registers = spy
    executor.modbus.write_holding_register = write_spy
    modbus_sim.set(40001, 8)
    assert wait_for_ack(modbus_sim, 9) == AckResult.ACCEPTED
    assert changed
    assert acks == [9]  # the half-read command 8 was never ACKed
    assert executor.ack_command_id == 9
    tasks = wait_for_tasks(dfleet, 1)
    assert tasks[0]["name"].startswith("9 ")
