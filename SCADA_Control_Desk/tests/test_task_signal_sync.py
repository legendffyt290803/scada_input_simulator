"""SCADA task signal 40n51 -> DFleet register FCn2 sync (note.md 4.3, 12.3)."""
import pytest

from scada import TASK_SIGNAL_SYNC, to_int16
from tests.conftest import wait_for

ALL_REGISTERS = {register for _, register in TASK_SIGNAL_SYNC.values()}


@pytest.fixture
def executor(make_executor):
    executor = make_executor()
    executor.start()
    return executor


def writes_to(dfleet, register):
    return [value for name, value in dfleet.register_writes
            if name == register]


def test_mapping_covers_all_amrs():
    assert TASK_SIGNAL_SYNC == {
        1: (40151, "FC12"),
        2: (40251, "FC22"),
        3: (40351, "FC32"),
        4: (40451, "FC42"),
    }


def test_initial_values_synced_on_start(modbus_sim, make_executor, dfleet):
    modbus_sim.set(40251, 3)
    executor = make_executor()
    assert dfleet.register_writes == []  # nothing before WORKING
    executor.start()
    assert wait_for(lambda: ALL_REGISTERS <= set(dfleet.registers))
    assert {r: dfleet.registers[r] for r in ALL_REGISTERS} \
        == {"FC12": 0, "FC22": 3, "FC32": 0, "FC42": 0}


@pytest.mark.parametrize("amr_id", sorted(TASK_SIGNAL_SYNC))
def test_signal_change_written_to_dfleet(modbus_sim, executor, dfleet,
                                         amr_id):
    address, register = TASK_SIGNAL_SYNC[amr_id]
    assert wait_for(lambda: ALL_REGISTERS <= set(dfleet.registers))

    modbus_sim.set(address, 5)
    assert wait_for(lambda: dfleet.registers[register] == 5)
    assert wait_for(lambda: executor.task_signals[amr_id] == 5)
    others = ALL_REGISTERS - {register}
    assert all(dfleet.registers[r] == 0 for r in others)


def test_unchanged_value_not_rewritten(modbus_sim, executor, dfleet):
    assert wait_for(lambda: "FC12" in dfleet.registers)
    assert not wait_for(lambda: len(writes_to(dfleet, "FC12")) > 1,
                        timeout=0.3)

    modbus_sim.set(40151, 3)
    assert wait_for(lambda: writes_to(dfleet, "FC12") == [0, 3])
    modbus_sim.set(40151, 0)
    assert wait_for(lambda: writes_to(dfleet, "FC12") == [0, 3, 0])


def test_failed_dfleet_write_is_retried(modbus_sim, executor, dfleet):
    assert wait_for(lambda: "FC12" in dfleet.registers)
    real = dfleet.set_register
    failures = []

    def flaky(name, value):
        if name == "FC12" and not failures:
            failures.append(value)
            raise ConnectionError("DFleet unreachable")
        return real(name, value)

    dfleet.set_register = flaky
    modbus_sim.set(40151, 2)
    assert wait_for(lambda: dfleet.registers["FC12"] == 2)
    assert failures == [2]


def test_negative_signal_is_int16(modbus_sim, executor, dfleet):
    modbus_sim.set(40151, 0xFFFF)  # -1 as int16
    assert wait_for(lambda: dfleet.registers.get("FC12") == -1)


@pytest.mark.parametrize("raw, value", [
    (0, 0), (5, 5), (0x7FFF, 32767), (0x8000, -32768), (0xFFFF, -1),
])
def test_to_int16(raw, value):
    assert to_int16(raw) == value


def test_sync_stops_on_close(modbus_sim, executor, dfleet):
    assert wait_for(lambda: "FC12" in dfleet.registers)
    executor.close()
    writes = len(dfleet.register_writes)
    modbus_sim.set(40151, 4)
    assert not wait_for(lambda: len(dfleet.register_writes) > writes,
                        timeout=0.3)


def test_dfleet_start_rewrites_all_signals(modbus_sim, executor, dfleet,
                                           webhook):
    """DFleet restarted (registers may be reset): every FCn2 is written
    again although 40n51 did not change."""
    assert wait_for(lambda: ALL_REGISTERS <= set(dfleet.registers))
    modbus_sim.set(40251, 3)
    assert wait_for(lambda: writes_to(dfleet, "FC22") == [0, 3])
    for register in ALL_REGISTERS:
        dfleet.registers[register] = 0  # reset by the DFleet restart

    webhook.emit("dfleet_start", {})
    assert wait_for(lambda: writes_to(dfleet, "FC22") == [0, 3, 3])
    assert wait_for(lambda: all(len(writes_to(dfleet, r)) == 2
                                for r in ALL_REGISTERS - {"FC22"}))
    assert dfleet.registers["FC22"] == 3
