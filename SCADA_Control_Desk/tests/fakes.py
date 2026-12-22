"""Fake DFleet REST client and webhook with the same interface as scada.py."""
import copy

from scada import LOCATION_MAP_NAME, DFleetWebhook

GLOBAL_PARAMS = {
    "results": [
        {
            "name": LOCATION_MAP_NAME,
            "type": "lookup_int_Station",
            "default": {
                "11": {"key": 11, "value": "OCR 1", "overrides": {}},
                "21": {"key": 21, "value": "LG LIFT 2", "overrides": {}},
                "32": {"key": 32, "value": "SPM UNLOADING", "overrides": {}},
                "33": {"key": 33, "value": "STAGING PRE", "overrides": {}},
                "10011": {"key": 10011, "value": "OCR 4", "overrides": {}},
                "10021": {"key": 10021, "value": "1F LIFT 2",
                          "overrides": {}},
                "10031": {"key": 10031, "value": "1F PPM STORE",
                          "overrides": {}},
            },
        },
        {
            "name": "Zone Map",
            "type": "lookup_str_int",
            "default": {
                "SPM Reject": {"key": "SPM Reject", "value": 36,
                               "overrides": {}},
                "SPM": {"key": "SPM", "value": 32, "overrides": {}},
                "OCR 1": {"key": "OCR 1", "value": 11, "overrides": {}},
                "STAGING PRE": {"key": "STAGING PRE", "value": 33,
                                "overrides": {}},
            },
        },
        {
            "name": "STAGING Mapping",
            "type": "lookup_int_Station",
            "default": {
                "1": {"key": 1, "value": "STAGING 1", "overrides": {}},
                "2": {"key": 2, "value": "STAGING 2", "overrides": {}},
            },
        },
        {
            "name": "lookup_map",
            "type": "lookup_int_Station",
            "default": {
                "112": {"key": 112, "value": "pick-2", "overrides": {}},
                "123": {"key": 123, "value": "drop-3", "overrides": {}},
            },
        },
    ]
}


class FakeDFleetClient:
    """Stands in for scada.DFleetClient. Records calls, returns canned data."""

    def __init__(self, global_params=None, agvs=None):
        self.global_params = copy.deepcopy(
            GLOBAL_PARAMS if global_params is None else global_params)
        self.agvs = agvs or []
        self.running_tasks = []  # returned by get_running_tasks
        self.tasks = []  # other tasks get_task can return
        self.created_tasks = []
        self.registers = {}  # DFleet register name -> value
        self.register_writes = []  # (name, value) per set_register call
        self.closed = False
        self._next_task_id = 1

    def close(self):
        self.closed = True

    def get_register(self, name):
        return self.registers.get(name, 0)

    def set_register(self, name, value):
        self.registers[name] = value
        self.register_writes.append((name, value))
        return {"name": name, "value": value}

    def get_active_global_params(self):
        return copy.deepcopy(self.global_params)

    def get_all_agvs(self):
        return {"count": len(self.agvs), "next": None, "previous": None,
                "results": copy.deepcopy(self.agvs)}

    def get_agv(self, uuid):
        for agv in self.agvs:
            if agv.get("uuid") == uuid:
                return copy.deepcopy(agv)
        raise KeyError(uuid)

    def get_running_tasks(self):
        return {"count": len(self.running_tasks), "next": None,
                "previous": None,
                "results": copy.deepcopy(self.running_tasks)}

    def get_task(self, task_id):
        for task in self.running_tasks + self.tasks:
            if task.get("id") == task_id:
                return copy.deepcopy(task)
        raise KeyError(task_id)

    def create_task(self, task_template_name, params=None, name=None,
                    agv_id=None):
        task = {
            "id": self._next_task_id,
            "task_template_name": task_template_name,
            "params": params,
            "name": name,
            "agv_id": agv_id,
        }
        self._next_task_id += 1
        self.created_tasks.append(task)
        return copy.deepcopy(task)


class FakeWebhook:
    """Stands in for scada.DFleetWebhook. Use emit() to simulate an event."""

    EVENTS = DFleetWebhook.EVENTS

    def __init__(self):
        self._callbacks = {event: [] for event in self.EVENTS}
        self.enabled = False

    def register(self, event, callback):
        if event not in self._callbacks:
            raise ValueError(f"Unknown event '{event}'")
        self._callbacks[event].append(callback)

    def enable(self):
        self.enabled = True

    def disable(self):
        self.enabled = False

    def emit(self, event, payload):
        if not self.enabled:
            raise RuntimeError("Webhook is not enabled")
        for callback in self._callbacks[event]:
            callback(payload)
