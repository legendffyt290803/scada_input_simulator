#!/usr/bin/env python3
import io
import json
import logging
import math
import os
import re
import struct
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum, IntEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from dotenv import load_dotenv
from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

ENV_FILE = ".env"


def load_env():
    """Load settings from .env files; real environment variables win.

    First a .env in the working directory (site override), then the .env
    next to this file, which also works inside a .pex bundle (zip).
    """
    load_dotenv(os.path.join(os.getcwd(), ENV_FILE))
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ENV_FILE)
    try:
        text = __loader__.get_data(path).decode()
    except (OSError, AttributeError):
        return
    load_dotenv(stream=io.StringIO(text))


def env_list(name, default=""):
    """Comma-separated environment variable as a tuple of strings."""
    value = os.environ.get(name, default)
    return tuple(item.strip() for item in value.split(",") if item.strip())


load_env()

# Connection settings: set in .env (see SETUP.md), defaults below.
MODBUS_HOST = os.environ.get("MODBUS_HOST", "localhost")
MODBUS_PORT = int(os.environ.get("MODBUS_PORT", "8502"))

DFLEET_HOST = os.environ.get("DFLEET_HOST", "http://localhost")
DFLEET_TOKEN = os.environ.get("DFLEET_TOKEN", "your-token-here")
DFLEET_TIMEOUT = 5.0  # seconds per REST request

WEBHOOK_HOST = os.environ.get("WEBHOOK_HOST", "0.0.0.0")
WEBHOOK_PORT = int(os.environ.get("WEBHOOK_PORT", "8080"))
# Webhook requests are only handled from these client addresses (empty:
# any address) and, if WEBHOOK_TOKEN is set, only with a matching
# X-DFleet-Token header. Others get 403.
WEBHOOK_ALLOWED_HOSTS = env_list("WEBHOOK_ALLOWED_HOSTS", "127.0.0.1,::1")
WEBHOOK_TOKEN = os.environ.get("WEBHOOK_TOKEN", "")

# Seconds to wait before exiting after a failed start, so a supervisor
# (supervisord) restarting the converter doesn't loop too fast.
EXIT_DELAY = 2.0
# Seconds between retries while the location map is invalid at start-up.
INIT_RETRY_INTERVAL = 2.0

# Register addresses use the 4xxxx numbering of the register map (note.md).
# 40001 is holding register offset 0.
HR_BASE = 40001
COMMAND_BLOCK_ADDR = 40001  # 40001-40011, written by SCADA
COMMAND_BLOCK_COUNT = 11
ACK_ADDR = 40051  # 40051 ACK Command ID, 40052 ACK result, written by DFleet
ACK_COUNT = 2

COMMAND_POLL_INTERVAL = 1.0
TASK_SIGNAL_SYNC_INTERVAL = 1.0
# FCn1 (task progress) poll for AMRs with a running task, and the AMR status
# block 40n01-40n23 write (only when changed).
REGISTER_SYNC_INTERVAL = 1.0
# LookupManager.refresh() skips the DFleet request if the last successful
# refresh was less than this many seconds ago.
LOOKUP_REFRESH_MIN_INTERVAL = 10.0

# DFleet global param that maps L values to DFleet stations (note.md 12.4).
LOCATION_MAP_NAME = os.environ.get("LOCATION_MAP_NAME", "Location Map")
LOCATION_MAP_TYPE = "lookup_int_Station"

# DFleet global param that maps location hint name prefixes to L values for
# the AMR zone 40n05 (note.md 12.5). First key the hint starts with wins.
ZONE_MAP_NAME = "Zone Map"
ZONE_MAP_TYPE = "lookup_str_int"

# AMR ID (40011, note.md section 1) -> DFleet AGV UUID.
# The AMR ID also selects the AMR's status block: AMR n uses 40n01-40n51.
AMR_UUIDS = {
    1: os.environ.get("AMR_1_UUID", "00000000-0000-0000-0001-000000000000"),
    2: os.environ.get("AMR_2_UUID", "00000000-0000-0000-0002-000000000000"),
    3: os.environ.get("AMR_3_UUID", "00000000-0000-0000-0003-000000000000"),
    4: os.environ.get("AMR_4_UUID", "00000000-0000-0000-0004-000000000000"),
}

# SCADA task signal (40n51, note.md 4.3) -> DFleet register FCn2 (note.md
# 12.3), per AMR ID. SCADA writes 40n51; the converter mirrors it to DFleet.
TASK_SIGNAL_SYNC = {
    1: (40151, "FC12"),
    2: (40251, "FC22"),
    3: (40351, "FC32"),
    4: (40451, "FC42"),
}

# AMR status block 40n01-40n23 (note.md section 4), written by the converter.
STATUS_BLOCK_COUNT = 23

# Floor reported in 40n10, per AMR ID (no floor field in the AGV object).
AMR_FLOORS = {
    1: 0,  # Zetha, ground floor
    2: 0,  # Zamma 1, ground floor
    3: 1,  # Zamma 2, first floor
    4: 1,  # Zamma 3, first floor
}


class CommandType(IntEnum):
    """Command type (40002), note.md section 2.1."""

    PICK_AND_PLACE = 1  # Type 1: pickup -> destination
    STAGING_TO_OCR = 2  # Type 2: staging -> OCR station, AMR holds there
    OCR_TO_RACK = 3  # Type 3: continue the waiting type 2 task, no new task


class AmrStatus(IntEnum):
    """AMR status (40n01), note.md section 4."""

    IDLE = 0
    WORKING = 1
    HOLDING = 2  # working and waiting at a wait point (HOLDING_PROGRESS)
    PAUSED = 3
    MANUAL = 4
    DISCONNECTED = 5


# DFleet AGV status string -> 40n01. Unknown strings are DISCONNECTED.
AGV_STATUS_MAP = {
    "Powered Off": AmrStatus.DISCONNECTED,
    "Not Ready": AmrStatus.DISCONNECTED,
    "Running App": AmrStatus.MANUAL,
    "Running App (Sync Pending)": AmrStatus.MANUAL,
    "Idle": AmrStatus.IDLE,
    "Suspended": AmrStatus.PAUSED,
    "Working": AmrStatus.WORKING,
    "Paused": AmrStatus.PAUSED,
    "Sync Pending": AmrStatus.MANUAL,
    "Syncing": AmrStatus.MANUAL,
    "Incompatible": AmrStatus.DISCONNECTED,
    "Disconnected": AmrStatus.DISCONNECTED,
}

# Task progress codes (40n23, note.md 4.2).
PROGRESS_ABORTED = -1
PROGRESS_NO_PALLET = -2
PROGRESS_AT_OCR = 9
HAND_OVER_ATTEMPTS = 3  # tries per DFleet register write in a type 3
# A WORKING AMR at one of these progress codes is HOLDING (40n01 = 2).
HOLDING_PROGRESS = (1, 3, 6, 9)
# 40n18-40n21 show the pickup while progress is one of these, otherwise the
# destination.
PICKUP_PHASE_PROGRESS = (1, 2, 3, 4, -2)
# FCn1 values a new task can already show when the converter reads FCn1 after
# the task webhook (the template sets 1, then 2 at once if FCn2 = 0). They
# are never treated as left over by the previous task.
TASK_START_PROGRESS = (0, 1, 2)
# Task progress text the task template sets when there is no pallet.
NO_PALLET_PROGRESS_TEXT = "ERR! No Pallet"

# DFleet task status values.
# DFleet task statuses: suspended, pending, cancelling, in_progress,
# aborting (still listed in /tasks/running), and completed, aborted,
# cancelled, incomplete (finished, not listed there).
TASK_STATUS_COMPLETED = "completed"
TASK_STATUS_ABORTED = "aborted"
# Finished without completing: shown as 40n23 = -1 (task aborted).
TASK_ABORTED_STATUSES = (TASK_STATUS_ABORTED, "cancelled", "incomplete")
TASK_FINISHED_STATUSES = (TASK_STATUS_COMPLETED, *TASK_ABORTED_STATUSES)


class AckResult(IntEnum):
    """ACK result (40052), note.md section 3.1."""

    ACCEPTED = 0
    UNKNOWN_COMMAND_TYPE = 1
    UNKNOWN_LOCATION = 2  # pickup or destination L not in the location map
    DIFFERENT_FLOORS = 3  # pickup and destination on different floors
    AMR_NOT_ALLOWED = 4  # AMR ID not allowed for this command type / route
    NO_AMR_AT_OCR = 5  # type 3 only: no AMR holding a pallet at that OCR


# --- Task parameter value sources ---
# Placeholders a task template param can take its value from. When a
# command is processed, each placeholder is replaced with the actual value
# from the command block (or the station looked up from its L value).
TASK_PARAM_SOURCES = (
    "command_id",  # 40001
    "src_station",  # Lookup Map[40003]
    "src_l",  # 40003
    "src_x",  # 40004
    "src_y",  # 40005
    "src_z",  # 40006
    "dst_station",  # Lookup Map[40007]
    "dst_l",  # 40007
    "dst_x",  # 40008
    "dst_y",  # 40009
    "dst_z",  # 40010
    "amr_id",  # 40011
)

# DFleet task template params as {"<DFleet param name>": "<value source>"}.
# Templates 1A, 1B, 1C, 2A and 2B take the same params (note.md section 12.1).
PICK_AND_PLACE_PARAMS = {
    "Pickup Station": "src_station",
    "Pickup L": "src_l",
    "Pickup X": "src_x",
    "Pickup Y": "src_y",
    "Pickup Z": "src_z",
    "Drop Station": "dst_station",
    "Drop L": "dst_l",
    "Drop X": "dst_x",
    "Drop Y": "dst_y",
    "Drop Z": "dst_z",
    "Command ID": "command_id",
}

# Type 1 commands whose pickup L is in this list use the 1A
# "unloading_to_staging" template; other type 1 commands use the
# ground_floor (1B) or first_floor (1C) template.
UNLOADING_TO_STAGING_SRC_L = (
    31,  # RM - Unloading Station
    32,  # SPM - Unloading Station
)

# Destination L values allowed for type 2 (Staging -> OCR station, note.md
# 2.2). Any other destination is rejected with ACK 2 (UNKNOWN_LOCATION).
STAGING_TO_OCR_DST_L = (
    11,  # OCR station 1
    12,  # OCR station 2
    13,  # OCR station 3
    10011,  # OCR station 4
    10012,  # OCR station 5
)

# DFleet task templates per command type (note.md section 12).
# "name" is the DFleet task template name, "params" maps its params to
# value sources. Type 3 creates no task, so it has no template.
TASK_TEMPLATES = {
    CommandType.PICK_AND_PLACE: {
        # 1A: Zetha, Unloading -> Staging
        "unloading_to_staging": {
            "name": "1A Unloading To Staging",
            "params": PICK_AND_PLACE_PARAMS,
        },
        # 1B: Pick and place, ground floor
        "ground_floor": {
            "name": "1B Pick And Place GF",
            "params": PICK_AND_PLACE_PARAMS,
        },
        # 1C: Pick and place, first floor
        "first_floor": {
            "name": "1C Pick And Place 1F",
            "params": PICK_AND_PLACE_PARAMS,
        },
    },
    CommandType.STAGING_TO_OCR: {
        # 2A: Staging -> OCR -> final destination, ground floor
        "ground_floor": {
            "name": "2A Staging To OCR GF",
            "params": PICK_AND_PLACE_PARAMS,
        },
        # 2B: Staging -> OCR -> final destination, first floor
        "first_floor": {
            "name": "2B Staging To OCR 1F",
            "params": PICK_AND_PLACE_PARAMS,
        },
    },
}


def hr(address):
    """Convert a 4xxxx register number to a holding register offset."""
    return address - HR_BASE


def to_int16(value):
    """Convert a raw uint16 register value to int16."""
    return value - 0x10000 if value >= 0x8000 else value


def to_uint16(value):
    """Convert an int (int16 or uint16 range) to a raw register value."""
    return int(value) & 0xFFFF


def float32_registers(value):
    """Split a float into two registers, big endian word order (ABCD)."""
    high, low = struct.unpack(">HH", struct.pack(">f", float(value)))
    return [high, low]


def status_block_addr(amr_id):
    """First register of AMR amr_id's status block (40n01)."""
    return 40001 + amr_id * 100


def fc_register(amr_id, index):
    """DFleet register FCn<index> of an AMR (note.md 12.3, 13)."""
    return f"FC{amr_id}{index}"


def task_template_type(template_name):
    """Return the CommandType of a TASK_TEMPLATES name, or None."""
    for command_type, templates in TASK_TEMPLATES.items():
        for template in templates.values():
            if template["name"] == template_name:
                return command_type
    return None


def task_name(command_id, template):
    """DFleet task name: "<Command ID> <task template name>"."""
    return f"{command_id} {template['name']}"


def parse_task_name(name):
    """Return (command_id, CommandType) from a task name, or None.

    None means the task was not created by the converter.
    """
    command_id, _, template_name = (name or "").partition(" ")
    if not command_id.isdigit():
        return None
    command_type = task_template_type(template_name)
    if command_type is None:
        return None
    return int(command_id), command_type


def task_params(task):
    """Return a task's params as a dict (DFleet sends a JSON string)."""
    params = task.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params) if params else {}
        except json.JSONDecodeError:
            log.error("Task %s: invalid params %r", task.get("id"), params)
            params = {}
    return params


def parse_timestamp(value):
    """Parse a DFleet ISO 8601 timestamp (e.g. AGV last_seen), None if
    missing or invalid. Accepts a "Z" suffix and any fraction length."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    match = re.match(r"^([^.]*)\.(\d+)(.*)$", text)
    if match:
        head, fraction, tail = match.groups()
        text = f"{head}.{fraction[:6].ljust(6, '0')}{tail}"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def is_older(value, than):
    """True if timestamp string value is older than timestamp string than.

    False if either is missing or can't be compared.
    """
    new, old = parse_timestamp(value), parse_timestamp(than)
    if new is None or old is None:
        return False
    try:
        return new < old
    except TypeError:  # one has a time zone, the other not
        return False


def results(response):
    """Return the list of a paginated DFleet response (or a plain list)."""
    if isinstance(response, dict):
        return response.get("results", [])
    return response or []


@dataclass(frozen=True)
class Command:
    """Command block 40001-40011 (note.md section 2)."""

    command_id: int
    command_type: int  # raw 40002 value, may not be a valid CommandType
    src_l: int
    src_x: int
    src_y: int
    src_z: int
    dst_l: int
    dst_x: int
    dst_y: int
    dst_z: int
    amr_id: int

    @classmethod
    def from_registers(cls, values):
        return cls(*values[:COMMAND_BLOCK_COUNT])


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger(__name__)


class ModbusClient:
    def __init__(self, host=MODBUS_HOST, port=MODBUS_PORT):
        self.host = host
        self.port = port
        self.client = ModbusTcpClient(host, port=port)
        # pymodbus' sync client is not thread-safe; timers share it.
        self._lock = threading.Lock()
        self._subscriptions = []
        self._polling = False

    def connect(self):
        with self._lock:
            return self.client.connect()

    def close(self):
        self.stop_polling()
        with self._lock:
            self.client.close()

    def read_holding_registers(self, address, count=1):
        try:
            with self._lock:
                result = self.client.read_holding_registers(address, count)
        except ModbusException as e:
            log.error("Error reading HR[%d]: %s", address, e)
            return None
        if result.isError():
            log.error("Error reading HR[%d]: %s", address, result)
            return None
        return result.registers

    def write_holding_register(self, address, value):
        try:
            with self._lock:
                result = self.client.write_register(address, value)
        except ModbusException as e:
            log.error("Error writing HR[%d]: %s", address, e)
            return False
        if result.isError():
            log.error("Error writing HR[%d]: %s", address, result)
            return False
        return True

    def write_holding_registers(self, address, values):
        try:
            with self._lock:
                result = self.client.write_registers(address, values)
        except ModbusException as e:
            log.error("Error writing HR[%d:%d]: %s",
                      address, address + len(values), e)
            return False
        if result.isError():
            log.error("Error writing HR[%d:%d]: %s",
                      address, address + len(values), result)
            return False
        return True

    def subscribe(self, address, count, callback, poll_interval=1.0):
        self._subscriptions.append({
            "address": address,
            "count": count,
            "callback": callback,
            "interval": poll_interval,
            "last_values": None,
        })

    def start_polling(self):
        if self._polling:
            return
        self._polling = True
        self._poll_thread = threading.Thread(
            target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def stop_polling(self):
        self._polling = False
        thread = getattr(self, "_poll_thread", None)
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self._poll_thread = None

    def _poll_loop(self):
        while self._polling:
            for sub in self._subscriptions:
                address = sub["address"]
                values = self.read_holding_registers(address, sub["count"])
                if values is None:
                    continue
                last = sub["last_values"]
                if last is not None and values != last:
                    changes = {}
                    for i, (old, new) in enumerate(zip(last, values)):
                        if old != new:
                            changes[address + i] = {"old": old, "new": new}
                    if changes:
                        sub["callback"](changes)
                sub["last_values"] = list(values)
            time.sleep(min(s["interval"] for s in self._subscriptions))


class DFleetClient:
    def __init__(self, host=DFLEET_HOST, token=DFLEET_TOKEN,
                 timeout=DFLEET_TIMEOUT):
        self.base_url = f"{host}/api/v3"
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Token {token}",
            "Content-Type": "application/json",
        })

    def close(self):
        self.session.close()

    def _get(self, path):
        return self.session.get(f"{self.base_url}{path}",
                                timeout=self.timeout)

    def _get_all(self, path):
        """GET a paginated list and follow "next"; return all results."""
        items = []
        url = f"{self.base_url}{path}"
        while url:
            resp = self.session.get(url, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return items + list(data or [])
            items.extend(data.get("results", []))
            url = data.get("next")
        return items

    def get_all_agvs(self):
        return self._get_all("/agvs")

    def get_agv(self, uuid):
        resp = self._get(f"/agvs/{uuid}")
        resp.raise_for_status()
        return resp.json()

    def get_running_tasks(self):
        return self._get_all("/tasks/running")

    def get_task(self, task_id):
        resp = self._get(f"/tasks/{task_id}")
        resp.raise_for_status()
        return resp.json()

    def create_task(self, task_template_name, params=None, name=None,
                    agv_id=None):
        body = {"task_template": task_template_name}
        if params is not None:
            if isinstance(params, dict):
                params = json.dumps(params)
            body["params"] = params
        if name is not None:
            body["name"] = name
        if agv_id is not None:
            body["agv_id"] = agv_id
        resp = self.session.post(f"{self.base_url}/tasks", json=body,
                                 timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def get_register(self, name):
        resp = self._get(f"/registers/{name}")
        resp.raise_for_status()
        return resp.json()["value"]

    def set_register(self, name, value):
        resp = self.session.put(f"{self.base_url}/registers/{name}",
                                json={"value": value}, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def get_active_global_params(self):
        resp = self._get("/global-params/active")
        resp.raise_for_status()
        return resp.json()


class LookupManager:
    """Caches DFleet lookup-type global params and resolves locations.

    Resolves L value -> station, location hint -> zone L, the floor of an L
    value, and the task template for a command.

    Call refresh() to (re)load from GET /api/v3/global-params/active. It is
    throttled: a refresh within refresh_min_interval seconds of the last
    successful one is skipped, unless nothing is loaded yet or force=True.
    Maps are stored by global param name, in DFleet order; keys are ints for
    lookup_int_* params and strings otherwise.
    The location map (location_map_name) must be of type
    LOCATION_MAP_TYPE; get_station() reads from it. The zone map
    (zone_map_name) must be of type ZONE_MAP_TYPE; get_zone() reads from it.
    """

    def __init__(self, dfleet, location_map_name=LOCATION_MAP_NAME,
                 zone_map_name=ZONE_MAP_NAME,
                 refresh_min_interval=LOOKUP_REFRESH_MIN_INTERVAL):
        self.dfleet = dfleet
        self.location_map_name = location_map_name
        self.zone_map_name = zone_map_name
        self.refresh_min_interval = refresh_min_interval
        self._maps = {}
        self._last_refresh = None  # monotonic time of last valid refresh

    def refresh(self, force=False):
        """Reload all lookup maps. Return True if the location map is valid.

        Skipped (returning True) if the last valid refresh was less than
        refresh_min_interval seconds ago, unless force is set.
        """
        if self._last_refresh is not None and not force:
            age = time.monotonic() - self._last_refresh
            if age < self.refresh_min_interval:
                return True
        params = self.dfleet.get_active_global_params().get("results", [])
        maps = {}
        for param in params:
            param_type = param.get("type", "")
            if not param_type.startswith("lookup_"):
                continue
            int_keys = param_type.startswith("lookup_int_")
            maps[param["name"]] = {
                (int(entry["key"]) if int_keys else entry["key"]):
                    entry["value"]
                for entry in param.get("default", {}).values()
            }
        valid = self._check_map(params, self.location_map_name,
                                LOCATION_MAP_TYPE, "Location map")
        if not valid:
            maps.pop(self.location_map_name, None)
        if not self._check_map(params, self.zone_map_name, ZONE_MAP_TYPE,
                               "Zone map"):
            maps.pop(self.zone_map_name, None)
        self._maps = maps
        self._last_refresh = time.monotonic() if valid else None
        log.info("Loaded lookup maps: %s",
                 {name: len(m) for name, m in maps.items()})
        return valid

    @staticmethod
    def _check_map(params, name, expected_type, label):
        param = next((p for p in params if p.get("name") == name), None)
        if param is None:
            log.error("%s '%s' not found in DFleet global params",
                      label, name)
            return False
        if param.get("type") != expected_type:
            log.error("%s '%s' has type '%s', expected '%s'",
                      label, name, param.get("type"), expected_type)
            return False
        return True

    def get(self, map_name, key):
        return self._maps.get(map_name, {}).get(key)

    def get_station(self, location):
        """Return the station name for location L, or None if not mapped."""
        return self.get(self.location_map_name, location)

    def get_zone(self, location_hint):
        """Return the zone L for a location hint name, or None.

        The first zone map key (in DFleet order) that the hint starts with
        wins, so "SPM Reject 1" matches the key "SPM Reject".
        """
        if not location_hint:
            return None
        zones = self._maps.get(self.zone_map_name, {})
        for prefix, location in zones.items():
            if location_hint.startswith(str(prefix)):
                return int(location)
        return None

    @staticmethod
    def is_first_floor(location):
        """First-floor locations use L >= 10000 (note.md section 12)."""
        return location >= 10000

    @staticmethod
    def get_amr_uuid(amr_id):
        """Return the DFleet AGV UUID for an AMR ID, or None if unknown."""
        return AMR_UUIDS.get(amr_id)

    @staticmethod
    def get_amr_id(uuid):
        """Return the AMR ID for a DFleet AGV UUID, or None if unknown."""
        for amr_id, amr_uuid in AMR_UUIDS.items():
            if amr_uuid == uuid:
                return amr_id
        return None

    def select_task_template(self, command_type, src_l):
        """Return the TASK_TEMPLATES entry for a command, or None if none.

        Type 1 uses unloading_to_staging when src_l is in
        UNLOADING_TO_STAGING_SRC_L. Otherwise the floor of src_l picks
        ground_floor or first_floor. Checking that pickup and destination
        are on the same floor is up to the caller.
        """
        templates = TASK_TEMPLATES.get(command_type)
        if templates is None:
            return None
        is_pick_and_place = command_type == CommandType.PICK_AND_PLACE
        if is_pick_and_place and src_l in UNLOADING_TO_STAGING_SRC_L:
            return templates["unloading_to_staging"]
        if self.is_first_floor(src_l):
            return templates["first_floor"]
        return templates["ground_floor"]


class DFleetWebhook:
    """HTTP server receiving DFleet webhook events.

    Each event is routed by URL path, so configure DFleet to POST to
    http://<this-host>:<port>/agv_update, /task_create and /task_update.
    agv_update bodies match the AGV object of GET /api/v3/agvs/{uuid};
    task_create/task_update bodies match the task object of
    GET /api/v3/tasks/{id}. /dfleet_start is posted by a DFleet management
    task on executor start (body ignored).

    Handled requests get 200 with the body "{}", the response the DFleet
    HTTP POST skill expects by default.

    Requests from a client address not in allowed_hosts (empty: any), or
    without the X-DFleet-Token header equal to token (if set), get 403.
    """

    EVENTS = ("agv_update", "task_create", "task_update", "dfleet_start")
    OK_BODY = b"{}"
    TOKEN_HEADER = "X-DFleet-Token"

    def __init__(self, host=WEBHOOK_HOST, port=WEBHOOK_PORT,
                 allowed_hosts=WEBHOOK_ALLOWED_HOSTS, token=WEBHOOK_TOKEN):
        self.host = host
        self.port = port
        self.allowed_hosts = tuple(allowed_hosts)
        self.token = token
        self._callbacks = {event: [] for event in self.EVENTS}
        self._server = None

    def register(self, event, callback):
        if event not in self._callbacks:
            raise ValueError(
                f"Unknown event '{event}', expected one of {self.EVENTS}")
        self._callbacks[event].append(callback)

    def enable(self):
        if self._server is not None:
            return
        self._server = ThreadingHTTPServer(
            (self.host, self.port), self._make_handler())
        threading.Thread(
            target=self._server.serve_forever, daemon=True).start()
        log.info("DFleet webhook listening on %s:%d", self.host, self.port)

    def disable(self):
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._server = None

    def is_allowed(self, client_host, token):
        """Return True if a request may be handled, else log why not."""
        if self.allowed_hosts and client_host not in self.allowed_hosts:
            log.warning("Webhook from %s rejected: host not allowed",
                        client_host)
            return False
        if self.token and token != self.token:
            log.warning("Webhook from %s rejected: wrong %s",
                        client_host, self.TOKEN_HEADER)
            return False
        return True

    def _dispatch(self, event, payload):
        for callback in self._callbacks[event]:
            try:
                callback(payload)
            except Exception:
                log.exception("Webhook callback for '%s' failed", event)

    def _make_handler(self):
        webhook = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                token = self.headers.get(webhook.TOKEN_HEADER)
                if not webhook.is_allowed(self.client_address[0], token):
                    self.send_response(403)
                    self.end_headers()
                    return
                event = self.path.strip("/").split("?")[0]
                if event not in webhook._callbacks:
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", 0))
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    log.error("Invalid JSON on webhook '%s'", event)
                    self.send_response(400)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(webhook.OK_BODY)))
                self.end_headers()
                self.wfile.write(webhook.OK_BODY)
                webhook._dispatch(event, payload)

            def log_message(self, format, *args):
                log.debug("Webhook %s - %s",
                          self.address_string(), format % args)

        return Handler


class RepeatingTimer:
    """Calls callback every interval seconds on its own thread.

    Runs until stop() is called.
    """

    def __init__(self, name, interval, callback):
        self.name = name
        self.interval = interval
        self.callback = callback
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name=self.name, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self._thread = None

    def _run(self):
        while not self._stop.is_set():
            try:
                self.callback()
            except Exception:
                log.exception("Timer '%s' callback failed", self.name)
            self._stop.wait(self.interval)


@dataclass
class AmrState:
    """What the converter knows about one AMR (see agv_status.md).

    task is the current (or last) task created by the converter, None if
    there was none since start. command_id / command_type are what SCADA
    sees in 40n22 / 40n17: the task's, or the type 3 command's after a type 3
    hand-over. command_id is mirrored to FCn0 and type3_dst to FCn4-FCn7.
    """

    amr_id: int
    agv: dict = None  # last AGV object, None if DFleet doesn't know it
    task: dict = None
    command_id: int = 0
    command_type: int = 0
    type3_dst: tuple = None  # (L, X, Y, Z) of the type 3 command
    progress_raw: int = None  # last FCn1 value read
    stale_progress: int = None  # FCn1 value to show as 0 (new task)
    fcn3_set: bool = False  # FCn3 = 1 written, reset when FCn1 leaves 9
    final_poll: bool = False  # read FCn1 once more after the task finished
    zone: int = 0  # last known zone L
    last_dest: tuple = (0, 0, 0, 0)  # 40n18-40n21 shown last
    last_block: list = None  # last block written to Modbus
    seen_task_id: int = None  # last DFleet task id seen for this AMR (any)
    generation: int = 0  # bumped on each new task; drops older FCn1 reads
    fcn0_pending: bool = False  # FCn0 write failed, retry
    fcn1_read_pending: bool = False  # new task: FCn1 re-read not done yet
    unknown_statuses: set = field(default_factory=set)

    @property
    def task_running(self):
        if self.task is None:
            return False
        return self.task.get("status") not in TASK_FINISHED_STATUSES

    def set_stale_progress(self, value):
        """Hide FCn1 = value (left by the previous task) as 0 until FCn1
        changes; a value a new task starts with is shown as is."""
        if value in TASK_START_PROGRESS:
            self.stale_progress = None
        else:
            self.stale_progress = value

    def progress(self):
        """Task progress for 40n23 (note.md 4.2, agv_status.md)."""
        if self.task is None:
            return 0
        if self.task.get("status") in TASK_ABORTED_STATUSES:
            return PROGRESS_ABORTED
        if self.task.get("progress") == NO_PALLET_PROGRESS_TEXT:
            return PROGRESS_NO_PALLET
        raw = self.progress_raw or 0
        if self.stale_progress is not None and raw == self.stale_progress:
            return 0
        return raw

    def status(self, progress):
        """AMR status for 40n01."""
        if self.agv is None:
            return AmrStatus.DISCONNECTED
        status = AGV_STATUS_MAP.get(self.agv.get("status"))
        if status is None:
            return AmrStatus.DISCONNECTED
        waiting = self.task is not None and progress in HOLDING_PROGRESS
        if status == AmrStatus.WORKING and waiting:
            return AmrStatus.HOLDING
        return status

    def destination(self, progress):
        """40n18-40n21: pickup or destination L/X/Y/Z of the command."""
        if self.task is None:
            return (0, 0, 0, 0)
        if progress == PROGRESS_ABORTED:
            return self.last_dest
        params = task_params(self.task)

        def point(prefix):
            return tuple(int(params.get(f"{prefix} {axis}") or 0)
                         for axis in "LXYZ")

        pickup_phase = progress in PICKUP_PHASE_PROGRESS or progress == 0
        if self.command_type == CommandType.OCR_TO_RACK:
            # Type 3 pickup is the OCR station, the type 2 task's drop.
            if pickup_phase or self.type3_dst is None:
                return point("Drop")
            return tuple(self.type3_dst)
        return point("Pickup") if pickup_phase else point("Drop")

    def build_block(self):
        """Return the 23 register values of 40n01-40n23."""
        agv = self.agv or {}
        progress = self.progress()
        pose = agv.get("pose") or {}
        velocity = agv.get("velocity") or [0.0, 0.0]
        speed = math.hypot(velocity[0], velocity[1]) if len(velocity) > 1 \
            else abs(velocity[0]) if velocity else 0.0
        battery = max(0, min(100, round(agv.get("battery") or 0)))
        dest = self.destination(progress)
        if self.task is None:
            command_type, command_id = 0, 0
        else:
            command_type, command_id = self.command_type, self.command_id
        return [
            int(self.status(progress)),  # 40n01
            battery,  # 40n02
            1 if agv.get("charging") else 0,  # 40n03
            to_uint16(agv.get("error_code") or 0),  # 40n04
            to_uint16(self.zone),  # 40n05
            *float32_registers(speed),  # 40n06-07
            *float32_registers(agv.get("mileage") or 0.0),  # 40n08-09
            AMR_FLOORS.get(self.amr_id, 0),  # 40n10
            *float32_registers(pose.get("x") or 0.0),  # 40n11-12
            *float32_registers(pose.get("y") or 0.0),  # 40n13-14
            *float32_registers(pose.get("theta") or 0.0),  # 40n15-16
            int(command_type),  # 40n17
            *(to_uint16(v) for v in dest),  # 40n18-21
            to_uint16(command_id),  # 40n22
            to_uint16(progress),  # 40n23
        ]


class ExecutorState(Enum):
    WAKE_UP = "wake_up"
    INITIALIZING = "initializing"
    INITIALIZED = "initialized"
    WORKING = "working"
    CLOSED = "closed"


class Executor:
    """Main body of the Modbus <-> DFleet protocol converter.

    State machine (see scada.md):
        WAKE_UP -> INITIALIZING -> INITIALIZED -> WORKING -> CLOSED
    __init__ runs INITIALIZING (set up sub items, read initial ACK values),
    start() enters WORKING (start timers), spin() calls start() and blocks
    until stop() or Ctrl+C, close() shuts down.

    dfleet, modbus and webhook default to the real clients; pass other
    objects with the same interface to replace them (e.g. in tests).
    """

    def __init__(self, dfleet=None, modbus=None, webhook=None,
                 command_poll_interval=COMMAND_POLL_INTERVAL,
                 task_signal_sync_interval=TASK_SIGNAL_SYNC_INTERVAL,
                 register_sync_interval=REGISTER_SYNC_INTERVAL,
                 lookup_refresh_min_interval=LOOKUP_REFRESH_MIN_INTERVAL,
                 init_retry_interval=INIT_RETRY_INTERVAL):
        self.state = ExecutorState.WAKE_UP
        log.info("Executor state: %s", self.state.value)
        self._closed = False
        self._timers = []
        self._stop_event = threading.Event()
        self.command_poll_interval = command_poll_interval
        self.task_signal_sync_interval = task_signal_sync_interval
        self.register_sync_interval = register_sync_interval
        self.lookup_refresh_min_interval = lookup_refresh_min_interval

        self.dfleet = dfleet
        self.modbus = modbus
        self.webhook = webhook

        self.init_retry_interval = init_retry_interval

        self.ack_command_id = None
        self.ack_result = None
        # Last command processed (task created / type 3 handed over), so a
        # failed ACK write doesn't process it twice.
        self._processed_command = None
        # (type 3 command, AMR ID) of a hand-over started but not confirmed.
        self._pending_type3 = None
        self._last_command = None  # last command logged
        # AMR ID -> task signal value last written to DFleet (None = not yet)
        self.task_signals = {amr_id: None for amr_id in TASK_SIGNAL_SYNC}
        # AMR ID -> AmrState, the source of the status block 40n01-40n23.
        # Webhook threads and timers share it, so hold _status_lock.
        self.amrs = {amr_id: AmrState(amr_id) for amr_id in AMR_UUIDS}
        self._status_lock = threading.RLock()

        self._set_state(ExecutorState.INITIALIZING)
        try:
            self._initialize()
        except Exception as e:
            log.error("Executor initialization failed: %s", e)
            self.close()
            raise
        self._set_state(ExecutorState.INITIALIZED)

    def __del__(self):
        self.close()

    def _set_state(self, state):
        log.info("Executor state: %s -> %s", self.state.value, state.value)
        self.state = state

    def _initialize(self):
        if self.dfleet is None:
            self.dfleet = DFleetClient()

        self.lookup = LookupManager(
            self.dfleet,
            refresh_min_interval=self.lookup_refresh_min_interval)
        # An invalid location map is retried until fixed on DFleet; a DFleet
        # error raises (the converter exits and supervisord restarts it).
        while not self.lookup.refresh(force=True):
            log.error("Location map invalid, retry in %.0f s",
                      self.init_retry_interval)
            if self._stop_event.wait(self.init_retry_interval):
                raise RuntimeError("Stopped while waiting for location map")

        if self.modbus is None:
            self.modbus = ModbusClient()
        if not self.modbus.connect():
            raise RuntimeError(
                f"Could not connect to Modbus server "
                f"{self.modbus.host}:{self.modbus.port}")
        self._read_initial_ack()
        self._read_initial_amr_status()

        if self.webhook is None:
            self.webhook = DFleetWebhook()
        self.webhook.register("agv_update", self.on_agv_update)
        self.webhook.register("task_create", self.on_task_create)
        self.webhook.register("task_update", self.on_task_update)
        self.webhook.register("dfleet_start", self.on_dfleet_start)
        self.webhook.enable()

    def _read_initial_ack(self):
        values = self.modbus.read_holding_registers(hr(ACK_ADDR), ACK_COUNT)
        if values is None:
            raise RuntimeError("Could not read initial ACK registers")
        self.ack_command_id, self.ack_result = values
        log.info("Initial ACK: command_id=%d result=%d",
                 self.ack_command_id, self.ack_result)

    def _start_timers(self):
        self._timers = [
            RepeatingTimer("command_block", self.command_poll_interval,
                           self._poll_command_block),
            RepeatingTimer("task_signal_sync", self.task_signal_sync_interval,
                           self._sync_task_signals),
            RepeatingTimer("register_sync", self.register_sync_interval,
                           self._sync_registers),
        ]
        for timer in self._timers:
            timer.start()

    def _stop_timers(self):
        for timer in self._timers:
            timer.stop()
        self._timers = []

    def start(self):
        if self.state != ExecutorState.INITIALIZED:
            raise RuntimeError(
                f"Cannot start Executor in state {self.state.value}")
        self._set_state(ExecutorState.WORKING)
        self._start_timers()

    def spin(self):
        try:
            self.start()
            while not self._stop_event.wait(1):
                pass
        except KeyboardInterrupt:
            log.info("Interrupted, shutting down")
        finally:
            self.close()

    def stop(self):
        """Make spin() return. Safe to call from another thread."""
        self._stop_event.set()

    def close(self):
        if getattr(self, "_closed", True):
            return
        self._closed = True
        self._stop_timers()
        webhook = getattr(self, "webhook", None)
        if webhook is not None:
            webhook.disable()
        modbus = getattr(self, "modbus", None)
        if modbus is not None:
            modbus.close()
        dfleet = getattr(self, "dfleet", None)
        if dfleet is not None:
            dfleet.close()
        self._set_state(ExecutorState.CLOSED)

    def _poll_command_block(self):
        values = self.modbus.read_holding_registers(
            hr(COMMAND_BLOCK_ADDR), COMMAND_BLOCK_COUNT)
        if values is None:
            return
        if values[0] == self.ack_command_id:
            return
        # note.md 6: re-read 40001 to make sure SCADA did not write a new
        # command while the block was being read; if so, retry next tick.
        again = self.modbus.read_holding_registers(hr(COMMAND_BLOCK_ADDR))
        if again is None or again[0] != values[0]:
            log.info("Command ID changed during read, retry")
            return
        self.on_command_block(values)

    def _sync_task_signals(self):
        """Mirror each AMR's SCADA task signal 40n51 to DFleet FCn2.

        A value is written to DFleet when it differs from the last value
        written (and once at startup, and again after DFleet restarts, see
        on_dfleet_start). If the write fails, it is retried on the next
        tick.
        """
        for amr_id, (address, register) in TASK_SIGNAL_SYNC.items():
            values = self.modbus.read_holding_registers(hr(address), 1)
            if values is None:
                continue
            value = to_int16(values[0])
            if value == self.task_signals.get(amr_id):
                continue
            try:
                self.dfleet.set_register(register, value)
            except Exception as e:
                log.error("AMR %d: failed to write %s = %d: %s",
                          amr_id, register, value, e)
                continue
            log.info("AMR %d: task signal %d -> %s = %d",
                     amr_id, address, register, value)
            self.task_signals[amr_id] = value

    def on_command_block(self, values):
        """Called when Command ID (40001) differs from ACK Command ID.

        Refresh the lookup maps, validate the command, create the DFleet
        task (or hand a type 3 over) if accepted, then write the ACK (40052
        then 40051), note.md 6. If a step fails, no ACK is written and the
        next timer tick retries the command, since the ACK Command ID is
        unchanged. A command already processed (the ACK write failed) is
        only ACKed again, so no second task is created.
        """
        command = Command.from_registers(values)
        if command == self._processed_command:
            log.info("Command %d: already processed, write ACK again",
                     command.command_id)
            self._write_ack(command.command_id, AckResult.ACCEPTED)
            return
        if command != self._last_command:
            log.info("New command: %s", command)
            self._last_command = command
        if self._pending_hand_over(command) is not None:
            # A hand-over was started but not confirmed: retry it on the
            # same AMR, which may have left the OCR already.
            result = AckResult.ACCEPTED
        else:
            try:
                if not self._refresh_lookup(command):
                    return
            except Exception as e:
                log.error("Command %d: could not read lookup maps, retry: "
                          "%s", command.command_id, e)
                return
            result = self.validate_command_block(command)
        if result == AckResult.ACCEPTED:
            try:
                processed = self._process_command(command)
            except Exception as e:
                log.error("Command %d: could not process, retry: %s",
                          command.command_id, e)
                return
            if not processed:
                return
            self._processed_command = command
            self._pending_type3 = None
        self._write_ack(command.command_id, result)

    def _refresh_lookup(self, command):
        """Refresh the lookup maps; False to retry the command next tick.

        While the location map is invalid the command stays queued (no ACK)
        and is retried every tick; a DFleet error raises.
        """
        if self.lookup.refresh():
            return True
        log.error("Command %d: location map '%s' invalid, retry",
                  command.command_id, self.lookup.location_map_name)
        return False

    def validate_command_block(self, command):
        """Return the AckResult for a command."""
        try:
            command_type = CommandType(command.command_type)
        except ValueError:
            log.warning("Command %d: unknown command type %d",
                        command.command_id, command.command_type)
            return AckResult.UNKNOWN_COMMAND_TYPE
        for side, location in (("pickup", command.src_l),
                               ("destination", command.dst_l)):
            if self.lookup.get_station(location) is None:
                log.warning("Command %d: unknown %s L %d",
                            command.command_id, side, location)
                return AckResult.UNKNOWN_LOCATION
        if command_type == CommandType.STAGING_TO_OCR \
                and command.dst_l not in STAGING_TO_OCR_DST_L:
            log.warning("Command %d: type 2 destination L %d is not an "
                        "OCR station", command.command_id, command.dst_l)
            return AckResult.UNKNOWN_LOCATION
        src_first_floor = self.lookup.is_first_floor(command.src_l)
        dst_first_floor = self.lookup.is_first_floor(command.dst_l)
        if src_first_floor != dst_first_floor:
            log.warning("Command %d: pickup L %d and destination L %d are "
                        "on different floors", command.command_id,
                        command.src_l, command.dst_l)
            return AckResult.DIFFERENT_FLOORS
        if command_type != CommandType.OCR_TO_RACK and command.amr_id != 0:
            if self.lookup.get_amr_uuid(command.amr_id) is None:
                log.warning("Command %d: unknown AMR ID %d",
                            command.command_id, command.amr_id)
                return AckResult.AMR_NOT_ALLOWED
            amr_first_floor = AMR_FLOORS.get(command.amr_id) == 1
            if amr_first_floor != src_first_floor:
                log.warning("Command %d: AMR %d is not on the floor of "
                            "pickup L %d", command.command_id,
                            command.amr_id, command.src_l)
                return AckResult.AMR_NOT_ALLOWED
        if command_type == CommandType.OCR_TO_RACK \
                and self._find_type3_handed_over(command) is None \
                and self._find_amr_at_ocr(command.src_l) is None:
            log.warning("Command %d: no AMR holding a pallet at OCR L %d",
                        command.command_id, command.src_l)
            return AckResult.NO_AMR_AT_OCR
        log.info("Command %d: %s accepted",
                 command.command_id, command_type.name)
        return AckResult.ACCEPTED

    def _write_ack(self, command_id, result):
        """Write ACK result (40052) first, then ACK Command ID (40051)."""
        if not self.modbus.write_holding_register(hr(ACK_ADDR + 1), result):
            return False
        if not self.modbus.write_holding_register(hr(ACK_ADDR), command_id):
            return False
        self.ack_command_id = command_id
        self.ack_result = int(result)
        log.info("ACK command_id=%d result=%d (%s)",
                 command_id, result, AckResult(result).name)
        return True

    def _process_command(self, command):
        """Create the DFleet task or hand a type 3 over; True if done."""
        if command.command_type == CommandType.OCR_TO_RACK:
            return self._hand_over_type3(command)
        template = self.lookup.select_task_template(
            command.command_type, command.src_l)
        if template is None:
            log.warning("Command %d: no task template for type %d",
                        command.command_id, command.command_type)
            return False
        name = task_name(command.command_id, template)
        # Created before a restart, but not ACKed yet: don't create again.
        for task in results(self.dfleet.get_running_tasks()):
            if task.get("name") == name:
                log.info("Command %d: task %s already exists",
                         command.command_id, task.get("id"))
                return True
        params = self._task_params(template, command)
        # AMR ID 0: DFleet picks the AMR. Type 3 ignores 40011.
        agv_id = None
        if command.amr_id != 0:
            agv_id = self.lookup.get_amr_uuid(command.amr_id)
        task = self.dfleet.create_task(
            template["name"], params=params, name=name, agv_id=agv_id)
        log.info("Command %d: created DFleet task %s '%s'",
                 command.command_id, task.get("id"), template["name"])
        return True

    def _task_params(self, template, command):
        """Replace each param's value source with the command's value."""
        sources = asdict(command)
        sources["src_station"] = self.lookup.get_station(command.src_l)
        sources["dst_station"] = self.lookup.get_station(command.dst_l)
        return {param: sources[source]
                for param, source in template["params"].items()}

    # --- Type 3: continue the type 2 task waiting at OCR ---

    def _find_amr_at_ocr(self, ocr_l):
        """Return the AmrState holding a pallet at OCR station ocr_l."""
        with self._status_lock:
            for state in self.amrs.values():
                if not state.task_running:
                    continue
                if state.command_type != CommandType.STAGING_TO_OCR:
                    continue
                if state.progress() != PROGRESS_AT_OCR:
                    continue
                drop_l = task_params(state.task).get("Drop L")
                if drop_l is not None and int(drop_l) == ocr_l:
                    return state
        return None

    def _find_type3_handed_over(self, command):
        """Return the AmrState already running this type 3 command, or
        None. True after a restart between the hand-over and the ACK (state
        recovered from FCn0 / FCn4-FCn7)."""
        dst = (command.dst_l, command.dst_x, command.dst_y, command.dst_z)
        with self._status_lock:
            for state in self.amrs.values():
                if state.command_type != CommandType.OCR_TO_RACK:
                    continue
                if state.command_id != command.command_id:
                    continue
                if state.type3_dst is not None \
                        and tuple(state.type3_dst) == dst:
                    return state
        return None

    def _pending_hand_over(self, command):
        """Return the AmrState of a started, unconfirmed hand-over of this
        command, or None. Dropped if that AMR's task finished or changed
        meanwhile (e.g. aborted by the operator)."""
        pending = self._pending_type3
        if pending is None or pending[0] != command:
            return None
        _, amr_id, task_id = pending
        state = self.amrs[amr_id]
        with self._status_lock:
            same_task = state.task_running \
                and state.task.get("id") == task_id
        if not same_task:
            log.error("Command %d: task %s of AMR %d ended before the "
                      "hand-over was confirmed", command.command_id,
                      task_id, amr_id)
            self._pending_type3 = None
            return None
        return state

    def _hand_over_type3(self, command):
        """Send the AMR waiting at OCR on to the type 3 destination.

        Writes the destination to FCn4-FCn7, the Command ID to FCn0, then
        FCn3 = 1 (note.md 12.2, 12.3). FCn3 is reset by _sync_registers.
        Return True if done; False if a write still failed after
        HAND_OVER_ATTEMPTS tries (the command is retried next tick).
        """
        if self._find_type3_handed_over(command) is not None:
            log.info("Command %d: already handed over", command.command_id)
            return True
        state = self._pending_hand_over(command)
        if state is None:
            state = self._find_amr_at_ocr(command.src_l)
        if state is None:
            log.error("Command %d: no AMR at OCR L %d any more",
                      command.command_id, command.src_l)
            return False
        amr_id = state.amr_id
        with self._status_lock:
            task_id = state.task.get("id")
        self._pending_type3 = (command, amr_id, task_id)
        dst = (command.dst_l, command.dst_x, command.dst_y, command.dst_z)
        writes = [(fc_register(amr_id, index), value)
                  for index, value in enumerate(dst, start=4)]
        writes.append((fc_register(amr_id, 0), command.command_id))
        writes.append((fc_register(amr_id, 3), 1))
        # DFleet writes outside _status_lock, so a slow DFleet doesn't block
        # webhooks and register_sync.
        for name, value in writes:
            if not self._set_register_retry(name, value):
                log.error("Command %d: hand-over to AMR %d failed, "
                          "AMR stays at OCR, retry", command.command_id,
                          amr_id)
                return False
        with self._status_lock:
            state.command_id = command.command_id
            state.command_type = CommandType.OCR_TO_RACK
            state.type3_dst = dst
            state.fcn3_set = True
            log.info("Command %d: AMR %d continues from OCR to L %d",
                     command.command_id, amr_id, command.dst_l)
            self._write_status(state)
        return True

    def _set_register_retry(self, name, value):
        """Write a DFleet register, up to HAND_OVER_ATTEMPTS times."""
        for attempt in range(1, HAND_OVER_ATTEMPTS + 1):
            try:
                self.dfleet.set_register(name, value)
                return True
            except Exception as e:
                log.error("Could not write %s = %s (attempt %d/%d): %s",
                          name, value, attempt, HAND_OVER_ATTEMPTS, e)
        return False

    # --- AMR status block 40n01-40n23 (agv_status.md) ---

    def _read_initial_amr_status(self):
        """Fill each AmrState from DFleet once, during INITIALIZING.

        Failures are logged; the webhooks and register_sync fill in later.
        """
        try:
            agvs = results(self.dfleet.get_all_agvs())
        except Exception as e:
            log.error("Could not read AGVs: %s", e)
            agvs = []
        for agv in agvs:
            amr_id = self.lookup.get_amr_id(agv.get("uuid"))
            if amr_id is not None:
                self._update_agv(self.amrs[amr_id], agv)

        try:
            tasks = results(self.dfleet.get_running_tasks())
        except Exception as e:
            log.error("Could not read running tasks: %s", e)
            tasks = []
        for task in tasks:
            amr_id = self.lookup.get_amr_id(task.get("agv_id"))
            if amr_id is None:
                continue
            state = self.amrs[amr_id]
            state.seen_task_id = task.get("id")
            parsed = parse_task_name(task.get("name"))
            if parsed is None:
                continue
            state.task = task
            state.command_id, state.command_type = parsed

        for amr_id, state in self.amrs.items():
            state.progress_raw = self._read_register(amr_id, 1)
            if state.task is not None:
                self._recover_type3(state)
            log.info("AMR %d: initial %s", amr_id, self._describe(state))

    def _recover_type3(self, state):
        """Detect a type 3 running on a type 2 task from FCn0 (restart)."""
        fcn0 = self._read_register(state.amr_id, 0)
        if fcn0 is None or fcn0 == state.command_id:
            return
        if state.command_type != CommandType.STAGING_TO_OCR:
            log.warning("AMR %d: FCn0 = %d but task Command ID is %d",
                        state.amr_id, fcn0, state.command_id)
            return
        if state.progress_raw == PROGRESS_AT_OCR \
                and self._read_register(state.amr_id, 3) == 0:
            # Still waiting at OCR, no type 3 handed over: FCn0 is stale
            # (the write for this task was missed). Fix it.
            log.warning("AMR %d: FCn0 = %d is stale, task command is %d",
                        state.amr_id, fcn0, state.command_id)
            self._write_fcn0(state)
            return
        dst = tuple(self._read_register(state.amr_id, index) or 0
                    for index in range(4, 8))
        state.command_id = fcn0
        state.command_type = CommandType.OCR_TO_RACK
        state.type3_dst = dst
        state.fcn3_set = True  # make sure FCn3 is reset once past OCR
        log.info("AMR %d: recovered type 3 command %d to L %d",
                 state.amr_id, fcn0, dst[0])

    def _read_register(self, amr_id, index):
        """Read DFleet register FCn<index> as int, None on failure."""
        name = fc_register(amr_id, index)
        try:
            return int(self.dfleet.get_register(name))
        except Exception as e:
            log.error("AMR %d: could not read %s: %s", amr_id, name, e)
            return None

    @staticmethod
    def _describe(state):
        agv = state.agv or {}
        return (f"status={agv.get('status')} task={state.command_id} "
                f"type={state.command_type} progress={state.progress_raw} "
                f"zone={state.zone}")

    def _update_agv(self, state, agv):
        status = agv.get("status")
        if status not in AGV_STATUS_MAP \
                and status not in state.unknown_statuses:
            state.unknown_statuses.add(status)
            log.warning("AMR %d: unknown AGV status %r, reporting "
                        "Disconnected", state.amr_id, status)
        previous_hint = (state.agv or {}).get("location_hint")
        state.agv = agv
        hint = agv.get("location_hint") or ""
        zone = self.lookup.get_zone(hint)
        if zone is not None:
            state.zone = zone
        elif hint and hint != previous_hint:
            log.warning("AMR %d: location hint %r not in zone map, keeping "
                        "zone %d", state.amr_id, hint, state.zone)

    def _on_task(self, task):
        """A task was created or changed: update the AMR it is assigned to.

        A newer task not created by the converter (name not
        "<Command ID> <template name>", e.g. charging) clears the command
        fields, so 40n17-40n23 show 0.
        """
        amr_id = self.lookup.get_amr_id(task.get("agv_id"))
        if amr_id is None or task.get("id") is None:
            return
        state = self.amrs[amr_id]
        if state.seen_task_id is not None \
                and task.get("id") < state.seen_task_id:
            log.debug("AMR %d: ignore late event for older task %s",
                      amr_id, task.get("id"))
            return
        state.seen_task_id = task.get("id")
        parsed = parse_task_name(task.get("name"))
        current = state.task
        if parsed is None:
            if current is not None:
                self._clear_task(state, task)
            return
        if current is None or task.get("id") != current.get("id"):
            self._assign_task(state, task, parsed)
            self._write_status(state)
            return state
        else:
            if is_older(task.get("modified"), current.get("modified")):
                # Webhooks can arrive out of order (parallel DFleet
                # workers): drop an update older than the one applied.
                log.error("AMR %d: dropped out-of-order update of task %s "
                          "(modified %s, already have %s)", amr_id,
                          task.get("id"), task.get("modified"),
                          current.get("modified"))
                return
            finished = current.get("status") in TASK_FINISHED_STATUSES
            if finished and task.get("status") not in TASK_FINISHED_STATUSES:
                log.debug("AMR %d: ignore stale running snapshot of task %s",
                          amr_id, task.get("id"))
                return
            if not finished and task.get("status") in TASK_FINISHED_STATUSES:
                state.final_poll = True
            state.task = task
        self._write_status(state)

    def _handle_task(self, task):
        """Webhook entry: update the AMR state under _status_lock, then do
        the DFleet calls of a new task assignment outside it."""
        with self._status_lock:
            assigned = self._on_task(task)
        if assigned is not None:
            self._after_assign(assigned)

    def _assign_task(self, state, task, parsed):
        """The AMR got a new task: new Command ID, 40n23 = 0 until FCn1
        moves away from the value left by the previous task (unless that
        value is one a new task starts with, TASK_START_PROGRESS).

        Called under _status_lock; _after_assign then re-reads FCn1 and
        writes FCn0 outside the lock.
        """
        state.fcn1_read_pending = True
        state.fcn0_pending = True
        state.generation += 1
        state.task = task
        state.command_id, state.command_type = parsed
        state.type3_dst = None
        state.set_stale_progress(state.progress_raw)
        state.last_dest = (0, 0, 0, 0)
        state.final_poll = task.get("status") in TASK_FINISHED_STATUSES
        log.info("AMR %d: new task %s '%s' (command %d)", state.amr_id,
                 task.get("id"), task.get("name"), state.command_id)

    def _after_assign(self, state):
        """DFleet calls after a new task: re-read FCn1 (the last polled
        value may be older than the end of the previous task, e.g. 7 while
        FCn1 is already 8), then write the Command ID to FCn0."""
        with self._status_lock:
            generation = state.generation
        fcn1 = self._read_register(state.amr_id, 1)
        with self._status_lock:
            if generation == state.generation:
                if fcn1 is not None:
                    state.progress_raw = fcn1
                    state.set_stale_progress(fcn1)
                state.fcn1_read_pending = False
                self._write_status(state)
        self._write_fcn0(state)

    def _clear_task(self, state, task):
        """The AMR got a task not created by the converter: show 0."""
        state.generation += 1
        state.task = None
        state.command_id = 0
        state.command_type = 0
        state.type3_dst = None
        state.stale_progress = None
        state.final_poll = False
        state.last_dest = (0, 0, 0, 0)
        log.info("AMR %d: task %s '%s' not from SCADA, clear command",
                 state.amr_id, task.get("id"), task.get("name"))
        self._write_status(state)

    def _write_fcn0(self, state):
        """Mirror the AMR's Command ID to FCn0; retried by register_sync.

        The DFleet write runs outside _status_lock.
        """
        with self._status_lock:
            command_id = state.command_id
        try:
            self.dfleet.set_register(fc_register(state.amr_id, 0), command_id)
        except Exception as e:
            log.error("AMR %d: could not write %s: %s", state.amr_id,
                      fc_register(state.amr_id, 0), e)
            with self._status_lock:
                state.fcn0_pending = True
            return
        with self._status_lock:
            # A newer Command ID set meanwhile is written on the next tick.
            if state.command_id == command_id:
                state.fcn0_pending = False

    def _set_progress(self, state, value):
        state.progress_raw = value
        if state.stale_progress is not None and value != state.stale_progress:
            state.stale_progress = None

    def _sync_registers(self):
        """Poll FCn1 of busy AMRs, reset FCn3 past OCR, write 40n01-40n23."""
        for state in self.amrs.values():
            try:
                self._sync_amr_registers(state)
            except Exception:
                log.exception("AMR %d: register sync failed", state.amr_id)

    def _sync_amr_registers(self, state):
        amr_id = state.amr_id
        with self._status_lock:
            poll = state.task_running or state.final_poll or state.fcn3_set
            # Wait for _after_assign's own FCn1 read of a new task.
            poll = poll and not state.fcn1_read_pending
            generation = state.generation
        if poll:
            value = self._read_register(amr_id, 1)
            with self._status_lock:
                # Drop a read that started before a new task was assigned.
                if value is not None and generation == state.generation:
                    self._set_progress(state, value)
                    state.final_poll = False
        with self._status_lock:
            retry_fcn0 = state.fcn0_pending and not state.fcn1_read_pending
            past_ocr = state.progress_raw is not None \
                and state.progress_raw != PROGRESS_AT_OCR
            reset_fcn3 = state.fcn3_set and past_ocr
        # DFleet writes outside _status_lock.
        if retry_fcn0:
            self._write_fcn0(state)
        if reset_fcn3:
            try:
                self.dfleet.set_register(fc_register(amr_id, 3), 0)
            except Exception as e:
                log.error("AMR %d: could not reset %s: %s", amr_id,
                          fc_register(amr_id, 3), e)
            else:
                with self._status_lock:
                    state.fcn3_set = False
        with self._status_lock:
            self._write_status(state)

    def _write_status(self, state):
        """Write 40n01-40n23 in one FC16 write if a value changed.

        Nothing is written before WORKING; the first register_sync tick
        writes every block.
        """
        if self.state != ExecutorState.WORKING:
            return
        block = state.build_block()
        if to_int16(block[-1]) != PROGRESS_ABORTED:
            state.last_dest = tuple(block[17:21])
        if block == state.last_block:
            return
        address = status_block_addr(state.amr_id)
        if self.modbus.write_holding_registers(hr(address), block):
            state.last_block = block

    # --- Webhooks ---

    def on_agv_update(self, agv):
        amr_id = self.lookup.get_amr_id(agv.get("uuid"))
        if amr_id is None:
            return
        state = self.amrs[amr_id]
        with self._status_lock:
            last_seen = (state.agv or {}).get("last_seen")
            if is_older(agv.get("last_seen"), last_seen):
                # DFleet sends webhooks from parallel workers, so an older
                # update can arrive after a newer one: drop it. The same
                # last_seen is accepted: DFleet keeps it unchanged while
                # the AGV is disconnected.
                log.error("AMR %d: dropped out-of-order AGV update "
                          "(last_seen %s, already have %s)", amr_id,
                          agv.get("last_seen"), last_seen)
                return
            self._update_agv(state, agv)
            task_id = agv.get("task_id")
            new_task_id = task_id is not None \
                and task_id != state.seen_task_id
        if new_task_id:
            # The task webhook may have been missed: fetch the task.
            try:
                task = self.dfleet.get_task(task_id)
            except Exception as e:
                log.error("AMR %d: could not read task %s: %s",
                          amr_id, task_id, e)
                task = None
            if task is not None:
                self._handle_task(task)
        with self._status_lock:
            self._write_status(state)

    def on_task_create(self, task):
        log.info("Task %s created: %s (%s)", task.get("id"),
                 task.get("name"), task.get("task_template"))
        self._handle_task(task)

    def on_task_update(self, task):
        log.info("Task %s '%s' -> %s %s", task.get("id"), task.get("name"),
                 task.get("status"), task.get("progress"))
        self._handle_task(task)

    def on_dfleet_start(self, _payload):
        """DFleet executor (re)started: its registers may be reset, so
        write every FCn2 again on the next task_signal_sync tick."""
        log.info("DFleet executor started, write all task signals again")
        for amr_id in self.task_signals:
            self.task_signals[amr_id] = None


def main():
    try:
        executor = Executor()
    except Exception:
        # Already logged. Wait before exiting so supervisord doesn't
        # restart the converter in a tight loop.
        time.sleep(EXIT_DELAY)
        sys.exit(1)
    executor.spin()


if __name__ == "__main__":
    main()
