import pytest

import scada
from scada import (
    LOCATION_MAP_NAME,
    TASK_TEMPLATES,
    UNLOADING_TO_STAGING_SRC_L,
    CommandType,
    LookupManager,
)
from tests.fakes import FakeDFleetClient


@pytest.fixture
def lookup(dfleet):
    manager = LookupManager(dfleet)
    manager.refresh()
    return manager


@pytest.mark.parametrize("location, station", [
    (11, "OCR 1"),
    (21, "LG LIFT 2"),
    (32, "SPM UNLOADING"),
    (33, "STAGING PRE"),
])
def test_get_station(lookup, location, station):
    assert lookup.get_station(location) == station


def test_get_station_unknown_returns_none(lookup):
    assert lookup.get_station(99) is None

def test_get_station_uses_selected_lookup_table(dfleet):
    lookup = LookupManager(dfleet, location_map_name="lookup_map")
    lookup.refresh(force=True)
    assert lookup.get_station(112) == "pick-2"
    assert lookup.get_station(123) == "drop-3"


def test_get_other_map(lookup):
    assert lookup.get("STAGING Mapping", 1) == "STAGING 1"
    assert lookup.get("STAGING Mapping", 3) is None
    assert lookup.get("No Such Map", 1) is None


def test_empty_before_refresh(dfleet):
    assert LookupManager(dfleet).get_station(11) is None


def test_refresh_ignores_non_lookup_params():
    dfleet = FakeDFleetClient(global_params={"results": [
        {"name": "Speed", "type": "float", "default": 1.5},
        {"name": LOCATION_MAP_NAME, "type": "lookup_int_Station",
         "default": {"5": {"key": 5, "value": "A", "overrides": {}}}},
    ]})
    lookup = LookupManager(dfleet)
    lookup.refresh()
    assert lookup.get_station(5) == "A"
    assert lookup.get("Speed", 0) is None


def test_refresh_replaces_previous_maps(dfleet, lookup):
    dfleet.global_params = {"results": []}
    lookup.refresh(force=True)
    assert lookup.get_station(11) is None


@pytest.mark.parametrize("location, expected", [
    (0, False),
    (11, False),
    (9999, False),
    (10000, True),
    (10021, True),
    (19999, True),
    (20000, True),
    (65535, True),
])
def test_is_first_floor(location, expected):
    assert LookupManager.is_first_floor(location) is expected


# --- Location map configuration ---

def _station_param(name, type_="lookup_int_Station"):
    return {"name": name, "type": type_,
            "default": {"7": {"key": 7, "value": "S7", "overrides": {}}}}


def test_refresh_returns_true_when_location_map_valid(dfleet):
    assert LookupManager(dfleet).refresh() is True


def test_custom_location_map_name():
    dfleet = FakeDFleetClient(global_params={
        "results": [_station_param("Cipla Locations")]})
    lookup = LookupManager(dfleet, location_map_name="Cipla Locations")
    assert lookup.refresh() is True
    assert lookup.get_station(7) == "S7"


def test_location_map_not_found_logs_error(caplog):
    dfleet = FakeDFleetClient(global_params={
        "results": [_station_param("Other Map")]})
    lookup = LookupManager(dfleet, location_map_name="Missing Map")
    assert lookup.refresh() is False
    assert "Location map 'Missing Map' not found" in caplog.text
    assert lookup.get_station(7) is None
    assert lookup.get("Other Map", 7) == "S7"


def test_location_map_wrong_type_logs_error(caplog):
    dfleet = FakeDFleetClient(global_params={
        "results": [_station_param(LOCATION_MAP_NAME, "lookup_int_int")]})
    lookup = LookupManager(dfleet)
    assert lookup.refresh() is False
    assert "has type 'lookup_int_int', expected 'lookup_int_Station'" \
        in caplog.text
    assert lookup.get_station(7) is None


# --- Template selection ---

T1 = TASK_TEMPLATES[CommandType.PICK_AND_PLACE]
T2 = TASK_TEMPLATES[CommandType.STAGING_TO_OCR]


@pytest.mark.parametrize("src_l", UNLOADING_TO_STAGING_SRC_L)
def test_type_1_from_unloading_uses_unloading_to_staging(lookup, src_l):
    assert lookup.select_task_template(CommandType.PICK_AND_PLACE, src_l) \
        is T1["unloading_to_staging"]


@pytest.mark.parametrize("src_l, variant", [
    (11, "ground_floor"),
    (33, "ground_floor"),
    (10021, "first_floor"),
    (10031, "first_floor"),
])
def test_type_1_other_source_uses_floor_template(lookup, src_l, variant):
    assert src_l not in UNLOADING_TO_STAGING_SRC_L
    assert lookup.select_task_template(CommandType.PICK_AND_PLACE, src_l) \
        is T1[variant]


@pytest.mark.parametrize("src_l, variant", [
    (33, "ground_floor"),
    (31, "ground_floor"),  # unloading list only applies to type 1
    (10033, "first_floor"),
])
def test_type_2_uses_floor_template(lookup, src_l, variant):
    assert lookup.select_task_template(CommandType.STAGING_TO_OCR, src_l) \
        is T2[variant]


def test_type_3_has_no_template_to_select(lookup):
    assert lookup.select_task_template(CommandType.OCR_TO_RACK, 11) is None


def test_unloading_src_l_follows_constant(lookup, monkeypatch):
    monkeypatch.setattr(scada, "UNLOADING_TO_STAGING_SRC_L", (99,))
    assert lookup.select_task_template(CommandType.PICK_AND_PLACE, 99) \
        is T1["unloading_to_staging"]
    assert lookup.select_task_template(CommandType.PICK_AND_PLACE, 31) \
        is T1["ground_floor"]


# --- AMR ID <-> DFleet AGV UUID ---

def test_amr_uuids_cover_all_amrs():
    assert sorted(scada.AMR_UUIDS) == [1, 2, 3, 4]


def test_amr_uuids_are_unique():
    assert len(set(scada.AMR_UUIDS.values())) == len(scada.AMR_UUIDS)


@pytest.mark.parametrize("amr_id", [1, 2, 3, 4])
def test_amr_uuid_round_trip(amr_id):
    uuid = LookupManager.get_amr_uuid(amr_id)
    assert uuid == scada.AMR_UUIDS[amr_id]
    assert LookupManager.get_amr_id(uuid) == amr_id


def test_unknown_amr():
    assert LookupManager.get_amr_uuid(0) is None  # 0 = DFleet auto-assigns
    assert LookupManager.get_amr_uuid(5) is None
    assert LookupManager.get_amr_id("not-an-agv") is None


def test_amr_uuids_follow_constant(monkeypatch):
    monkeypatch.setattr(scada, "AMR_UUIDS", {1: "abc"})
    assert LookupManager.get_amr_uuid(1) == "abc"
    assert LookupManager.get_amr_id("abc") == 1


# --- Zone map (location hint prefix -> zone L) ---

@pytest.mark.parametrize("hint, zone", [
    ("SPM Reject", 36),
    ("SPM Reject 1", 36),  # "SPM Reject" comes before "SPM"
    ("SPM X", 32),
    ("SPM", 32),
    ("OCR 1", 11),
    ("OCR 1 IN", 11),
    ("STAGING PRE B", 33),
])
def test_get_zone_first_matching_prefix(lookup, hint, zone):
    assert lookup.get_zone(hint) == zone


@pytest.mark.parametrize("hint", ["", None, "Corridor", "OCR", "spm"])
def test_get_zone_unknown_returns_none(lookup, hint):
    assert lookup.get_zone(hint) is None


def test_get_zone_order_follows_dfleet_order():
    """With "SPM" first, it shadows the longer "SPM Reject" key."""
    dfleet = FakeDFleetClient(global_params={"results": [
        _station_param(LOCATION_MAP_NAME),
        {"name": "Zone Map", "type": "lookup_str_int", "default": {
            "SPM": {"key": "SPM", "value": 32, "overrides": {}},
            "SPM Reject": {"key": "SPM Reject", "value": 36,
                           "overrides": {}},
        }},
    ]})
    lookup = LookupManager(dfleet)
    lookup.refresh()
    assert lookup.get_zone("SPM Reject 1") == 32


def test_zone_map_wrong_type_is_dropped(caplog):
    dfleet = FakeDFleetClient(global_params={"results": [
        _station_param(LOCATION_MAP_NAME),
        {"name": "Zone Map", "type": "lookup_str_Station", "default": {
            "OCR 1": {"key": "OCR 1", "value": 11, "overrides": {}}}},
    ]})
    lookup = LookupManager(dfleet)
    assert lookup.refresh() is True  # only the location map decides
    assert "Zone map 'Zone Map' has type 'lookup_str_Station'" in caplog.text
    assert lookup.get_zone("OCR 1") is None
    assert lookup.get_station(7) == "S7"


def test_zone_map_missing_logs_error(caplog):
    dfleet = FakeDFleetClient(global_params={"results": [
        _station_param(LOCATION_MAP_NAME)]})
    lookup = LookupManager(dfleet)
    assert lookup.refresh() is True
    assert "Zone map 'Zone Map' not found" in caplog.text
    assert lookup.get_zone("OCR 1") is None


# --- Refresh throttle ---

def _count_refreshes(dfleet):
    calls = []
    real = dfleet.get_active_global_params

    def counting():
        calls.append(1)
        return real()

    dfleet.get_active_global_params = counting
    return calls


def test_refresh_throttled_within_interval(dfleet):
    calls = _count_refreshes(dfleet)
    lookup = LookupManager(dfleet, refresh_min_interval=60)
    assert lookup.refresh() is True
    assert lookup.refresh() is True
    assert len(calls) == 1
    assert lookup.get_station(11) == "OCR 1"  # cached maps still used


def test_refresh_force_bypasses_throttle(dfleet):
    calls = _count_refreshes(dfleet)
    lookup = LookupManager(dfleet, refresh_min_interval=60)
    lookup.refresh()
    dfleet.global_params["results"][0]["default"]["50"] = {
        "key": 50, "value": "NEW", "overrides": {}}
    assert lookup.refresh(force=True) is True
    assert len(calls) == 2
    assert lookup.get_station(50) == "NEW"


def test_refresh_after_interval(dfleet, monkeypatch):
    calls = _count_refreshes(dfleet)
    now = [1000.0]
    monkeypatch.setattr(scada.time, "monotonic", lambda: now[0])
    lookup = LookupManager(dfleet, refresh_min_interval=10)
    lookup.refresh()
    now[0] += 9.9
    lookup.refresh()
    assert len(calls) == 1
    now[0] += 0.2
    lookup.refresh()
    assert len(calls) == 2


def test_invalid_refresh_is_not_throttled():
    dfleet = FakeDFleetClient(global_params={"results": []})
    calls = _count_refreshes(dfleet)
    lookup = LookupManager(dfleet, refresh_min_interval=60)
    assert lookup.refresh() is False
    assert lookup.refresh() is False
    assert len(calls) == 2
    dfleet.global_params = {"results": [_station_param(LOCATION_MAP_NAME)]}
    assert lookup.refresh() is True
    assert lookup.refresh() is True
    assert len(calls) == 3


def test_failed_refresh_is_not_throttled(dfleet):
    real = dfleet.get_active_global_params
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("DFleet unreachable")
        return real()

    dfleet.get_active_global_params = flaky
    lookup = LookupManager(dfleet, refresh_min_interval=60)
    with pytest.raises(ConnectionError):
        lookup.refresh()
    assert lookup.refresh() is True
    assert len(calls) == 2
    assert lookup.get_station(11) == "OCR 1"
