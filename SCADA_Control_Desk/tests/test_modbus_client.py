from scada import hr
from tests.conftest import wait_for


def test_read_holding_registers(modbus_sim, modbus_client):
    modbus_sim.set(40051, [7, 3])
    assert modbus_client.connect()
    assert modbus_client.read_holding_registers(hr(40051), 2) == [7, 3]


def test_write_holding_registers(modbus_sim, modbus_client):
    assert modbus_client.connect()
    assert modbus_client.write_holding_register(hr(40051), 9)
    assert modbus_client.write_holding_registers(hr(40101), [1, 2, 3])
    assert modbus_sim.get(40051) == [9]
    assert modbus_sim.get(40101, 3) == [1, 2, 3]


def test_read_returns_none_when_server_down(modbus_sim, modbus_client):
    assert modbus_client.connect()
    modbus_sim.stop()
    assert modbus_client.read_holding_registers(hr(40001), 1) is None


def test_subscribe_reports_changes(modbus_sim, modbus_client):
    changes = []
    assert modbus_client.connect()
    modbus_client.subscribe(hr(40001), 3, changes.append, poll_interval=0.05)
    modbus_client.start_polling()
    try:
        wait_for(lambda: modbus_client._subscriptions[0]["last_values"])
        modbus_sim.set(40002, 5)
        assert wait_for(lambda: changes)
    finally:
        modbus_client.stop_polling()
    assert changes[0] == {hr(40002): {"old": 0, "new": 5}}
