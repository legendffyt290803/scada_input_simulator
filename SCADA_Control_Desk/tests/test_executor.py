import threading

import pytest

from scada import Executor, ExecutorState, ModbusClient
from tests.conftest import wait_for
from tests.modbus_sim import free_port


# --- Initialization ---

def test_init_reaches_initialized(make_executor):
    executor = make_executor()
    assert executor.state == ExecutorState.INITIALIZED


def test_init_reads_initial_ack(modbus_sim, make_executor):
    modbus_sim.set(40051, [42, 3])
    executor = make_executor()
    assert executor.ack_command_id == 42
    assert executor.ack_result == 3


def test_init_loads_lookup_map(make_executor):
    executor = make_executor()
    assert executor.lookup.get_station(11) == "OCR 1"


def test_init_registers_and_enables_webhook(make_executor, webhook):
    make_executor()
    assert webhook.enabled
    for event in webhook.EVENTS:
        assert webhook._callbacks[event]


def test_init_fails_without_modbus_server(dfleet, webhook):
    modbus = ModbusClient("127.0.0.1", free_port())
    with pytest.raises(RuntimeError, match="Could not connect"):
        Executor(dfleet=dfleet, modbus=modbus, webhook=webhook)
    assert dfleet.closed
    assert not webhook.enabled


def test_init_fails_when_dfleet_fails(modbus_client, webhook):
    class BrokenDFleet:
        closed = False

        def get_active_global_params(self):
            raise ConnectionError("DFleet unreachable")

        def close(self):
            self.closed = True

    dfleet = BrokenDFleet()
    with pytest.raises(ConnectionError):
        Executor(dfleet=dfleet, modbus=modbus_client, webhook=webhook)
    assert dfleet.closed


# --- Working ---

def test_start_enters_working(make_executor):
    executor = make_executor()
    executor.start()
    assert executor.state == ExecutorState.WORKING


def test_start_twice_raises(make_executor):
    executor = make_executor()
    executor.start()
    with pytest.raises(RuntimeError):
        executor.start()


def test_no_command_when_id_matches_ack(modbus_sim, make_executor):
    modbus_sim.set(40001, 7)
    modbus_sim.set(40051, [7, 0])
    executor = make_executor()
    calls = []
    executor.on_command_block = calls.append
    executor.start()
    assert not wait_for(lambda: calls, timeout=0.3)


def test_on_command_block_when_id_differs(modbus_sim, make_executor):
    modbus_sim.set(40001, 7)
    modbus_sim.set(40051, [7, 0])
    executor = make_executor()
    calls = []
    executor.on_command_block = calls.append
    executor.start()
    assert not wait_for(lambda: calls, timeout=0.2)

    command = [8, 2, 33, 1, 0, 0, 11, 0, 0, 0, 0]
    modbus_sim.set(40001, command)
    assert wait_for(lambda: calls)
    assert calls[0] == command


def test_command_block_stops_after_ack(modbus_sim, make_executor):
    executor = make_executor()
    calls = []
    executor.on_command_block = calls.append
    executor.start()

    modbus_sim.set(40001, 5)
    assert wait_for(lambda: calls)
    executor.ack_command_id = 5
    seen = len(calls)
    assert not wait_for(lambda: len(calls) > seen + 1, timeout=0.3)


def test_webhook_events_reach_executor(make_executor, webhook):
    make_executor()
    webhook.emit("agv_update", {"name": "Zetha", "status": "IDLE",
                                "location": "OCR 1", "battery": 80})
    webhook.emit("task_create", {"id": 1, "name": "t",
                                 "task_template": "pick"})
    webhook.emit("task_update", {"id": 1, "name": "t",
                                 "status": "RUNNING", "progress": "x"})


# --- Shutdown ---

def test_close_shuts_everything_down(make_executor, dfleet, webhook):
    executor = make_executor()
    executor.start()
    executor.close()
    assert executor.state == ExecutorState.CLOSED
    assert executor._timers == []
    assert not webhook.enabled
    assert dfleet.closed


def test_close_is_idempotent(make_executor):
    executor = make_executor()
    executor.close()
    executor.close()
    assert executor.state == ExecutorState.CLOSED


def test_spin_returns_on_stop(make_executor):
    executor = make_executor()
    thread = threading.Thread(target=executor.spin)
    thread.start()
    assert wait_for(lambda: executor.state == ExecutorState.WORKING)
    executor.stop()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert executor.state == ExecutorState.CLOSED
