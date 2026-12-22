"""Create before ACK, lookup retries, start-up, webhook auth, settings."""
import json
import logging

import pytest
import requests

import scada
from scada import (
    AckResult,
    CommandType,
    DFleetClient,
    DFleetWebhook,
    ExecutorState,
    LOCATION_MAP_NAME,
    hr,
)
from tests.conftest import wait_for
from tests.modbus_sim import free_port
from tests.test_executor_commands import (
    LAST_ACK_ID,
    send_command,
    wait_for_ack,
    wait_for_tasks,
)

GF_TYPE_1 = dict(command_type=CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[33, 1, 0, 0])


@pytest.fixture
def executor(modbus_sim, make_executor):
    modbus_sim.set(40001, LAST_ACK_ID)
    modbus_sim.set(40051, [LAST_ACK_ID, 0])
    executor = make_executor()
    executor.start()
    return executor


def break_location_map(dfleet):
    dfleet.global_params["results"][0]["name"] = "Broken Map"


def fix_location_map(dfleet):
    dfleet.global_params["results"][0]["name"] = LOCATION_MAP_NAME


# --- Create the task first, ACK after (note.md 6.4) ---

def test_task_created_before_ack(modbus_sim, executor, dfleet):
    acked_tasks = []
    write = executor.modbus.write_holding_register

    def spy(address, value):
        if address == hr(40052):
            acked_tasks.append(len(dfleet.created_tasks))
        return write(address, value)

    executor.modbus.write_holding_register = spy
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert acked_tasks == [1]


def test_create_task_failure_not_acked_and_retried(
        modbus_sim, executor, dfleet):
    real = dfleet.create_task
    calls = []

    def create_task(*args, **kwargs):
        calls.append(1)
        if len(calls) <= 2:
            raise ConnectionError("DFleet unreachable")
        return real(*args, **kwargs)

    dfleet.create_task = create_task
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert len(calls) == 3
    assert len(dfleet.created_tasks) == 1


def test_no_ack_while_create_task_fails(modbus_sim, executor, dfleet):
    def create_task(*args, **kwargs):
        raise ConnectionError("DFleet unreachable")

    dfleet.create_task = create_task
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert not wait_for(lambda: modbus_sim.get(40051) == [8], timeout=0.4)
    assert executor.ack_command_id == LAST_ACK_ID


def test_ack_write_failure_does_not_create_twice(
        modbus_sim, executor, dfleet):
    write = executor.modbus.write_holding_register
    failed = []

    def flaky(address, value):
        if address == hr(40052) and not failed:
            failed.append(1)
            return False
        return write(address, value)

    executor.modbus.write_holding_register = flaky
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert failed
    assert len(dfleet.created_tasks) == 1


def test_existing_task_for_command_not_created_again(
        modbus_sim, executor, dfleet):
    """Created before a restart but never ACKed: only the ACK is written."""
    template = scada.TASK_TEMPLATES[CommandType.PICK_AND_PLACE]["ground_floor"]
    dfleet.running_tasks = [{"id": 5, "name": f"8 {template['name']}"}]
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert dfleet.created_tasks == []


def test_rejected_command_creates_no_task(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.PICK_AND_PLACE,
                 src=[21, 0, 0, 0], dst=[10031, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.DIFFERENT_FLOORS
    assert dfleet.created_tasks == []


# --- Type 2 destination must be an OCR station ---

def test_type_2_destination_not_ocr_rejected(modbus_sim, executor, dfleet):
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR,
                 src=[33, 1, 0, 0], dst=[21, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.UNKNOWN_LOCATION
    assert dfleet.created_tasks == []


def test_type_2_destination_follows_constant(
        modbus_sim, executor, dfleet, monkeypatch):
    monkeypatch.setattr(scada, "STAGING_TO_OCR_DST_L", (21,))
    send_command(modbus_sim, 8, CommandType.STAGING_TO_OCR,
                 src=[33, 1, 0, 0], dst=[21, 0, 0, 0])
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED


# --- Invalid location map while WORKING ---

def test_invalid_location_map_queues_command(modbus_sim, executor, dfleet,
                                             caplog):
    break_location_map(dfleet)
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for(lambda: caplog.text.count(
        f"location map '{LOCATION_MAP_NAME}' invalid, retry") >= 5)
    assert modbus_sim.get(40051) == [LAST_ACK_ID]
    assert dfleet.created_tasks == []


def test_location_map_fixed_during_retries(modbus_sim, executor, dfleet):
    real = dfleet.get_active_global_params
    calls = []

    def fixed_on_second_call():
        calls.append(1)
        if len(calls) == 2:
            fix_location_map(dfleet)
        return real()

    break_location_map(dfleet)
    dfleet.get_active_global_params = fixed_on_second_call
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert len(calls) == 2
    wait_for_tasks(dfleet, 1)


# --- Start-up ---

def test_invalid_location_map_retried_at_start(
        modbus_sim, dfleet, make_executor, caplog):
    real = dfleet.get_active_global_params
    calls = []

    def fixed_on_third_call():
        calls.append(1)
        if len(calls) == 3:
            fix_location_map(dfleet)
        return real()

    break_location_map(dfleet)
    dfleet.get_active_global_params = fixed_on_third_call
    executor = make_executor(init_retry_interval=0.01)
    assert executor.state == ExecutorState.INITIALIZED
    assert len(calls) == 3
    assert caplog.text.count("Location map invalid, retry") == 2
    assert executor.lookup.get_station(21) == "LG LIFT 2"


def test_dfleet_down_at_start_raises(modbus_sim, dfleet, make_executor):
    def down():
        raise ConnectionError("DFleet unreachable")

    dfleet.get_active_global_params = down
    with pytest.raises(ConnectionError):
        make_executor()


def test_main_waits_before_exit(monkeypatch):
    def failing_executor():
        raise ConnectionError("DFleet unreachable")

    sleeps = []
    monkeypatch.setattr(scada, "Executor", failing_executor)
    monkeypatch.setattr(scada.time, "sleep", sleeps.append)
    with pytest.raises(SystemExit) as exc:
        scada.main()
    assert exc.value.code == 1
    assert sleeps == [scada.EXIT_DELAY]


# --- Webhook authentication ---

@pytest.fixture
def make_webhook():
    servers = []

    def factory(**kwargs):
        webhook = DFleetWebhook(host="127.0.0.1", port=free_port(), **kwargs)
        received = []
        webhook.register("agv_update", received.append)
        webhook.enable()
        servers.append(webhook)
        return webhook, received

    yield factory
    for webhook in servers:
        webhook.disable()


def post(webhook, headers=None):
    return requests.post(
        f"http://127.0.0.1:{webhook.port}/agv_update",
        data=json.dumps({"uuid": "x"}), headers=headers or {}, timeout=2)


@pytest.mark.parametrize("allowed, status", [
    (("127.0.0.1", "::1"), 200),
    ((), 200),  # empty: any host
    (("192.168.5.5",), 403),
])
def test_webhook_allowed_hosts(make_webhook, allowed, status):
    webhook, received = make_webhook(allowed_hosts=allowed, token="")
    assert post(webhook).status_code == status
    # The response is sent before the callback runs.
    if status == 200:
        assert wait_for(lambda: len(received) == 1)
    else:
        assert received == []


@pytest.mark.parametrize("header, status", [
    ({"X-DFleet-Token": "secret"}, 200),
    ({"X-DFleet-Token": "wrong"}, 403),
    ({}, 403),
])
def test_webhook_token(make_webhook, header, status):
    webhook, received = make_webhook(allowed_hosts=(), token="secret")
    assert post(webhook, header).status_code == status
    # The response is sent before the callback runs.
    if status == 200:
        assert wait_for(lambda: len(received) == 1)
    else:
        assert received == []


def test_webhook_without_token_setting_accepts_any_header(make_webhook):
    webhook, received = make_webhook(allowed_hosts=(), token="")
    assert post(webhook, {"X-DFleet-Token": "anything"}).status_code == 200


def test_webhook_response_body_for_dfleet_http_skill(make_webhook):
    """The DFleet HTTP POST skill expects the exact body "{}" by default."""
    webhook, _ = make_webhook(allowed_hosts=(), token="")
    response = post(webhook)
    assert response.status_code == 200
    assert response.content == b"{}"


def test_webhook_dfleet_start_event(make_webhook):
    webhook, _ = make_webhook(allowed_hosts=(), token="")
    started = []
    webhook.register("dfleet_start", started.append)
    response = requests.post(
        f"http://127.0.0.1:{webhook.port}/dfleet_start", data="{}",
        timeout=2)
    assert response.status_code == 200
    assert response.content == b"{}"
    assert wait_for(lambda: started == [{}])


def test_webhook_rejection_logged(make_webhook, caplog):
    caplog.set_level(logging.WARNING)
    webhook, _ = make_webhook(allowed_hosts=(), token="secret")
    post(webhook)
    assert wait_for(lambda: "wrong X-DFleet-Token" in caplog.text)


# --- DFleet pagination ---

class FakeResponse:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def test_get_all_follows_next(monkeypatch):
    client = DFleetClient(host="http://dfleet")
    pages = {
        "http://dfleet/api/v3/agvs": {
            "count": 3, "next": "http://dfleet/api/v3/agvs?page=2",
            "results": [{"uuid": "a"}, {"uuid": "b"}]},
        "http://dfleet/api/v3/agvs?page=2": {
            "count": 3, "next": None, "results": [{"uuid": "c"}]},
    }
    urls = []

    def get(url, timeout=None):
        urls.append(url)
        return FakeResponse(pages[url])

    monkeypatch.setattr(client.session, "get", get)
    assert [a["uuid"] for a in client.get_all_agvs()] == ["a", "b", "c"]
    assert urls == list(pages)


def test_get_all_accepts_plain_list(monkeypatch):
    client = DFleetClient(host="http://dfleet")
    monkeypatch.setattr(client.session, "get",
                        lambda url, timeout=None: FakeResponse([{"id": 1}]))
    assert client.get_running_tasks() == [{"id": 1}]


# --- Settings from .env ---

def test_load_env_from_working_directory(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SCADA_TEST_SETTING=from-cwd\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SCADA_TEST_SETTING", raising=False)
    scada.load_env()
    assert scada.os.environ["SCADA_TEST_SETTING"] == "from-cwd"
    monkeypatch.delenv("SCADA_TEST_SETTING")


def test_environment_wins_over_env_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SCADA_TEST_SETTING=from-file\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SCADA_TEST_SETTING", "from-env")
    scada.load_env()
    assert scada.os.environ["SCADA_TEST_SETTING"] == "from-env"


@pytest.mark.parametrize("value, expected", [
    ("127.0.0.1,::1", ("127.0.0.1", "::1")),
    (" 127.0.0.1 , ", ("127.0.0.1",)),
    ("", ()),
])
def test_env_list(monkeypatch, value, expected):
    monkeypatch.setenv("SCADA_TEST_LIST", value)
    assert scada.env_list("SCADA_TEST_LIST") == expected


# --- DFleet unreachable: the command stays queued, no ACK ---

def test_command_queued_while_dfleet_down(modbus_sim, executor, dfleet):
    real = dfleet.get_active_global_params
    down = [True]

    def get_active_global_params():
        if down[0]:
            raise ConnectionError("DFleet unreachable")
        return real()

    dfleet.get_active_global_params = get_active_global_params
    send_command(modbus_sim, 8, **GF_TYPE_1)
    assert not wait_for(lambda: modbus_sim.get(40051) == [8], timeout=0.5)
    assert dfleet.created_tasks == []
    down[0] = False
    assert wait_for_ack(modbus_sim, 8) == AckResult.ACCEPTED
    assert len(wait_for_tasks(dfleet, 1)) == 1
