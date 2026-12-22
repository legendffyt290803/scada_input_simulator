import time

import pytest

from scada import Executor, ModbusClient
from tests.fakes import FakeDFleetClient, FakeWebhook
from tests.modbus_sim import ModbusSim

FAST_POLL = 0.05


def wait_for(condition, timeout=2.0, interval=0.02):
    """Poll condition() until it is truthy or timeout; return last value."""
    deadline = time.monotonic() + timeout
    while True:
        result = condition()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(interval)


@pytest.fixture
def modbus_sim():
    sim = ModbusSim()
    sim.start()
    yield sim
    sim.stop()


@pytest.fixture
def modbus_client(modbus_sim):
    client = ModbusClient(modbus_sim.host, modbus_sim.port)
    yield client
    client.close()


@pytest.fixture
def dfleet():
    return FakeDFleetClient()


@pytest.fixture
def webhook():
    return FakeWebhook()


@pytest.fixture
def make_executor(dfleet, modbus_client, webhook):
    """Factory building an Executor wired to the simulator and fakes."""
    executors = []

    def factory(**kwargs):
        kwargs.setdefault("dfleet", dfleet)
        kwargs.setdefault("modbus", modbus_client)
        kwargs.setdefault("webhook", webhook)
        kwargs.setdefault("command_poll_interval", FAST_POLL)
        kwargs.setdefault("task_signal_sync_interval", FAST_POLL)
        kwargs.setdefault("register_sync_interval", FAST_POLL)
        kwargs.setdefault("lookup_refresh_min_interval", 0)
        executor = Executor(**kwargs)
        executors.append(executor)
        return executor

    yield factory
    for executor in executors:
        executor.close()
