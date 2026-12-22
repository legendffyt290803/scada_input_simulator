# AMR status block: what to fill and where it comes from

Plan for syncing the AMR status block `40n01-40n23` (DFleet -> SCADA,
note.md section 4). `n` is the AMR ID (1-4, see `AMR_UUIDS` in `scada.py`).
The task signal `40n51` (SCADA -> DFleet) is already synced, see `scada.md`
"Register sync".

## Data sources

| Source | What it gives | How |
| --- | --- | --- |
| AGV object | status, battery, charging, error code, pose, velocity, mileage, location hint, current task id | `agv_update` webhook (push) or `GET /api/v3/agvs/{uuid}` |
| Task object | task name (`<Command ID> <template name>`), params (Command ID, Pickup / Drop L/X/Y/Z), status, progress text | `GET /api/v3/tasks/{id}` (id from `agv.task_id`), or `task_create` / `task_update` webhooks |
| DFleet registers | `FCn0` Command ID (written by the converter, read back only to recover after a restart), `FCn1` task progress (set by the task template) | `GET` / `PUT /api/v3/registers/FCn0`, `GET /FCn1` |
| Zone map | location hint zone name -> `L` (string -> int global param) | `LookupManager` |
| Converter config | floor per AMR, command type per template | `scada.py` constants |

AGV object from the test server (`SIM 01`), fields used below:

```json
{
  "uuid": "00000000-0000-0000-0001-000000000000",
  "status": "Idle",
  "task_id": null,
  "location_hint": "",
  "location": [4, 90.0],
  "pose": {"theta": 1.5707963267948966, "x": 32.0, "y": 112.0},
  "velocity": [0.0, 0.0, 0.0],
  "error_code": 0,
  "charging": true,
  "battery": 88.0,
  "mileage": 1716.7,
  "out_of_sync": false,
  "last_seen": "2026-11-04T11:56:37.284585+08:00"
}
```

`location_hint` is the name of the location hint zone (`loc_hint_zones` in the
DFleet map) the AGV is in, or `""` when it is in none. The test server map has
no hint zones yet, so it is `""` there.

## Register by register

| Register | Name | Type | Source | How to get it |
| --- | --- | --- | --- | --- |
| `40n01` | AMR status | uint16 | AGV `status` + `40n23` | See [AMR status](#40n01-amr-status) |
| `40n02` | Battery % | uint16 | AGV `battery` | `round(battery)`, clamp 0-100 |
| `40n03` | Charging | bool | AGV `charging` | `1` if true else `0` |
| `40n04` | Error code | uint16 | AGV `error_code` | As is (same DFleet `ErrorCode` list as note.md 4.4) |
| `40n05` | Zone | uint16 | AGV `location_hint` + zone map | `0` until known, then last known `L`. See [Zone](#40n05-zone) |
| `40n06-07` | Speed | float32 | AGV `velocity` | One unsigned value in m/s: `hypot(velocity[0], velocity[1])`, so reversing gives a positive speed too |
| `40n08-09` | Mileage | float32 | AGV `mileage` | As is |
| `40n10` | Floor | uint16 | Converter config | Hardcoded per AMR: `0` ground (AMR 1, 2), `1` first (AMR 3, 4). See [Floor](#40n10-floor) |
| `40n11-12` | X | float32 | AGV `pose.x` | As is |
| `40n13-14` | Y | float32 | AGV `pose.y` | As is |
| `40n15-16` | Theta | float32 | AGV `pose.theta` | As is (radians) |
| `40n17` | Current task type | uint16 | Task name | Template name -> type via `TASK_TEMPLATES`; `0` if no task. See [Task fields](#40n17-40n22-task-fields) |
| `40n18` | Destination L | uint16 | Task params `Pickup L` / `Drop L` | By progress code; `0` if no task |
| `40n19` | Destination X | uint16 | Task params `Pickup X` / `Drop X` | By progress code; `0` if no task |
| `40n20` | Destination Y | uint16 | Task params `Pickup Y` / `Drop Y` | By progress code; `0` if no task |
| `40n21` | Destination Z | uint16 | Task params `Pickup Z` / `Drop Z` | By progress code; `0` if no task |
| `40n22` | Command ID | uint16 | Converter memory (backed by `FCn0`) | See [Command ID](#command-id-40n22-and-fcn0) |
| `40n23` | Task progress | int16 | `FCn1` + task status/progress | See [Task progress](#40n23-task-progress) |

Write `40n01-40n23` as one FC16 write (`write_holding_registers`), only when
a value changed. `float32` is big endian word order (ABCD): high word at the
lower address. `int16` values (`40n23`) are written as two's complement.

### `40n01` AMR status

Mapped from the AGV `status` string. DFleet sends the name only (e.g.
`"Idle"`), without a number.

| DFleet `status` | SCADA code |
| --- | --- |
| `Powered Off` | 5 Disconnected |
| `Not Ready` | 5 Disconnected |
| `Running App` | 4 Manual mode |
| `Running App (Sync Pending)` | 4 Manual mode |
| `Idle` | 0 Idle |
| `Suspended` | 3 Paused |
| `Working` | 1 Working, or 2 Holding (see below) |
| `Paused` | 3 Paused |
| `Sync Pending` | 4 Manual mode |
| `Syncing` | 4 Manual mode |
| `Incompatible` | 5 Disconnected |
| `Disconnected` | 5 Disconnected |

By SCADA code:

| Code | Meaning | DFleet `status` |
| --- | --- | --- |
| 0 | Idle | `Idle` |
| 1 | Working | `Working` (including going back to the charger) |
| 2 | Holding | `Working` and `40n23` is a wait point: `1`, `3`, `6` or `9` |
| 3 | Paused | `Suspended`, `Paused` |
| 4 | Manual mode | `Running App`, `Running App (Sync Pending)`, `Sync Pending`, `Syncing` |
| 5 | Disconnected | `Powered Off`, `Not Ready`, `Incompatible`, `Disconnected` |

- Keep this as a configurable `AGV_STATUS_MAP` constant (`status` string ->
  code) in `scada.py`; Holding is the only rule on top of it.
- An AMR in `AMR_UUIDS` that DFleet doesn't return is also `5`.
- An unknown `status` string logs a warning and is written as `5`
  Disconnected.
- Holding only applies to `Working`: a `Paused` AMR at a wait point stays
  `3` Paused.

### `40n05` Zone

The zone uses its own DFleet lookup table (global param), like the location
map but string -> int: location hint zone name -> `L`. It is loaded by
`LookupManager.refresh()` together with the other lookup maps.

```python
ZONE_MAP_NAME = "Zone Map"        # configurable, like LOCATION_MAP_NAME
ZONE_MAP_TYPE = "lookup_str_int"  # type string to confirm on DFleet
```

Like the location map, `refresh()` checks that it exists and has
`ZONE_MAP_TYPE`, and logs an error if not (zone then stays `0`). The test
server has no string -> int lookup yet, so the exact type name still has to
be checked once one is created.

Each key is a **prefix** of the hint zone name: the converter checks the
table in order and uses the first key that the current `location_hint`
starts with. So several hint zones share one value, e.g. `zone1A`, `zone1B`
and `zone1C` all match the key `zone1`.

Example `Zone Map`:

| Key (hint zone prefix) | Value (`L`) | Matches |
| --- | --- | --- |
| `OCR 1` | `11` | `OCR 1`, `OCR 1 IN`, `OCR 1 OUT` |
| `LG LIFT 2` | `21` | `LG LIFT 2`, `LG LIFT 2 PRE` |
| `STAGING PRE` | `33` | `STAGING PRE A`, `STAGING PRE B` |
| `SPM Reject` | `36` | `SPM Reject`, `SPM Reject 1`, `SPM Reject 2` (note.md 12.5) |

Overlapping keys: first match wins, so put more specific keys before shorter
ones that share the same start (note.md 12.5): `SPM Reject` before `SPM`,
`OCR 10` before `OCR 1`.

1. Zone name = AGV `location_hint`.
2. `L` = `LookupManager.get_zone(name)`: the value of the first zone map
   key that `name` starts with.
3. Default is `0` (unknown location) until a hint is recognised.
4. When the hint maps to an `L`, the zone becomes that `L`.
5. When the hint is empty or matches no key, keep the last known zone
   (log a warning for an unknown, non-empty hint name). So an AMR that leaves
   a known area keeps reporting that area until it enters another known one.

| Hint seen | Zone written |
| --- | --- |
| (start, nothing recognised yet) | `0` |
| `OCR 1 IN` | `11` |
| `""` (left the zone) | `11` (last known) |
| `Corridor` (matches no key) | `11` (last known) |
| `STAGING PRE B` | `33` |

In DFleet, draw a location hint zone (`loc_hint_zones`) for each area SCADA
needs to see and add its name, or a prefix shared by several hint zones, to
the zone map with the area's `L`. The hint zone names are free to choose;
they don't have to match the location map station names. The zone follows
the AMR anywhere inside the area, not only on a station junction.

### `40n10` Floor

The AMR ID fixes the floor (note.md section 1): AMR 1 Zetha and AMR 2 Zamma 1
on the ground floor, AMR 3 Zamma 2 and AMR 4 Zamma 3 on the first floor. The
AGV object has no floor or map field, so for now the value is hardcoded per
AMR:

| AMR ID | `40n10` |
| --- | --- |
| 1, 2 | `0` (ground floor) |
| 3, 4 | `1` (first floor) |

### `40n17`-`40n22` Task fields

#### Where the task comes from

- **Initial / recovery:** in `INITIALIZING`, `GET /api/v3/tasks/running`
  gives the tasks running now. Keep the ones whose name parses as
  `<Command ID> <template name>` (see below) and match them to the AMR by
  `agv_id`. After a converter restart this is how it learns what each AMR is
  doing.
- **After that:** `task_create` and `task_update` webhooks update the task per
  AMR (status, params, progress). Tasks are not polled.
- No task for the AMR: all `0`.

#### Task name (`40n17` task type)

The converter names each task it creates with the Command ID, then the task
template name, so a restart can read both back from the task name alone,
without the converter's memory:

```
<Command ID> <task template name>
"8 1B Pick And Place GF", "9 2A Staging To OCR GF"
```

- Built as `f"{command.command_id} {template['name']}"` in
  `_process_command`. Today it is `SCADA <Command ID>`, which has no template
  and must change.
- On start-up / recovery: split a running task's name at the first space.
  The first part is the Command ID, the rest is the template name; find it in
  `TASK_TEMPLATES` (reverse lookup name -> command type) for `40n17`.
- Tasks whose name doesn't parse this way (no number first, or a template
  not in `TASK_TEMPLATES`) were not created by SCADA: ignore them for
  `40n17-40n22` (all `0`).
- The `1A`...`2B` identities are not used by any logic: template selection
  uses the `TASK_TEMPLATES` keys (`unloading_to_staging`, `ground_floor`,
  `first_floor`). They only appear in comments and in the placeholder
  template names, so the DFleet template names are free to choose.
- `40n22` Command ID: see [Command ID](#command-id-40n22-and-fcn0) below.

#### Command ID (`40n22`) and `FCn0`

The converter keeps each AMR's current Command ID in **memory**; that is what
`40n22` shows. `FCn0` is its persistent copy in DFleet, so it survives a
converter restart. It is never polled.

- **Write:** when the converter gives an AMR a command, it sets the Command ID
  in memory and writes it to `FCn0` (`PUT /api/v3/registers/FCn0`, note.md
  12.3: "DFleet sets it to the Command ID it read from Modbus"). That is when
  the type 1 / type 2 task is created, and when a type 3 command is handed to
  the waiting type 2 task.
- **Read:** only in `INITIALIZING`, to recover. This matters most after a type
  3 hand-over (OCR -> machine, rack, ...): the DFleet task still has the type 2
  name and params, so only `FCn0` knows the type 3 Command ID that SCADA
  follows.
- On recovery, if `FCn0` differs from the Command ID in the running task's
  name, the AMR is running a type 3 on that task: use `FCn0` for
  `40n22`, `40n17 = 3`, and the type 3 destination from `FCn4-FCn7` (see
  [Type 2 and type 3](#type-2-and-type-3)).

#### Destination (`40n18-40n21`)

Chosen by the task progress code (`FCn1`, the value written to `40n23`,
note.md 4.2), not by the progress text:

| Progress code | Phase | `40n18-40n21` |
| --- | --- | --- |
| `1` - `4`, `-2` | Before the pallet is picked (received, going to pickup, at pickup pre-station, picking, no pallet) | Pickup: params `Pickup L/X/Y/Z` |
| `5` - `8` | Pallet on board (going to destination, at destination pre-station, placing, completed) | Destination: params `Drop L/X/Y/Z` |
| `9` | Type 2 at the OCR station | Destination (the OCR station), so `40n18` tells SCADA which OCR (note.md 4.1) |
| `-1` | Aborted | Keep the last values |

Keep the code ranges as a converter setting (constant in `scada.py`), for
example:

```python
PICKUP_PHASE_PROGRESS = (1, 2, 3, 4, -2)
```

Any other code with a task uses the destination.

#### Type 2 and type 3

Type 3 creates no task. It continues the type 2 task (2A/2B) that waits at
the type 3 pickup OCR station (`40n23 = 9`), through the AMR's DFleet
registers (note.md 12.2, 12.3, 13):

| Register | Name | Value |
| --- | --- | --- |
| `FCn3` | DFleet task signal | `1` to continue from OCR, back to `0` once `FCn1` is no longer `9` |
| `FCn4` | OCR final destination `L` | Type 3 destination `L` (`40007`) |
| `FCn5` | OCR final destination `X` | Type 3 destination `X` (`40008`) |
| `FCn6` | OCR final destination `Y` | Type 3 destination `Y` (`40009`) |
| `FCn7` | OCR final destination `Z` | Type 3 destination `Z` (`40010`) |

When the converter accepts a type 3 command for an AMR:

1. Write the type 3 destination to `FCn4-FCn7`.
2. Write the type 3 Command ID to `FCn0` (and memory).
3. Set `FCn3 = 1`. The task template reads `FCn4-FCn7` and continues.
4. When `FCn1` is no longer `9`, set `FCn3 = 0`. `FCn4-FCn7` keep their
   values until the next type 3 command.

The same DFleet task continues, and progress starts again from `1`. From then
on SCADA sees type 3 as its own command:

| Register | Value |
| --- | --- |
| `40n17` | `3` |
| `40n18-40n21`, pickup phase | Type 3 pickup = the OCR station (the type 2 task params `Drop L/X/Y/Z`) |
| `40n18-40n21`, destination phase | Type 3 destination: `FCn4-FCn7` (same as the converter's memory) |
| `40n22` | Type 3 Command ID (`FCn0`) |

The same progress rule above picks pickup or destination. Like `FCn0`, the
converter keeps the type 3 destination in memory and only reads `FCn4-FCn7`
in `INITIALIZING` to recover, never polls them.

**After the task ends** (`40n23 = 8`, `-1`): keep the values until the next
task, so SCADA can read which Command ID finished. When the next task is
assigned, `40n23` goes to `0` first (see [Task progress](#40n23-task-progress)).

### `40n23` Task progress

| Value | Rule |
| --- | --- |
| `-1` | Task `status` is `aborted`, `cancelled` or `incomplete` (`TASK_ABORTED_STATUSES`) |
| `-2` | Task `progress` text is `"ERR! No Pallet"` (note.md 12) |
| `0` | New task assigned, until the task template sets its first code (see below) |
| `FCn1` | Otherwise: the code the task template sets (`1`-`9`) |
| `0` | No task and no task finished since start |

`FCn1` is **left at `8`** when a task completes; the task template only sets
it back to `0` when the next task starts. Without help, SCADA would briefly
see the new task's Command ID (`40n22`) together with the old `8` and think
the new command is already done.

So when the converter detects that the AGV got a **new task** (a
`task_create` webhook, or `task_id` changed to a new non-null id):

1. Write `40n23 = 0` to Modbus right away, in the same write as the new
   `40n17-40n22`. The DFleet register `FCn1` is **not** written; the task
   template owns it.
2. Remember the `FCn1` value at that moment (the stale one, e.g. `8`). Keep
   writing `0` until `FCn1` changes from that value (the template reset it to
   `0` or set `1`), then follow `FCn1` again.

## How the converter collects it

Two phases, following the Executor state machine in `scada.md`: read every
value once from the DFleet REST API while `INITIALIZING`, then keep it up to
date while `WORKING`, by webhook where DFleet has one and by timer where it
doesn't.

### 1. Initial values (`INITIALIZING`)

Read after `lookup.refresh()`, next to `_read_initial_ack()`, so the per-AMR
state is complete before any timer starts:

| Value | Request | Fills |
| --- | --- | --- |
| AGV objects | `GET /api/v3/agvs` (one call, `results` list) | Last AGV object per AMR ID |
| Current task | `GET /api/v3/tasks/running`, keep tasks whose name parses as `<Command ID> <template name>`, matched by `agv_id` | Current task per AMR |
| Command ID / progress | `GET /api/v3/registers/FCn0`, `/FCn1` for each AMR | Command ID in memory (recovered from `FCn0`), `FCn1` per AMR |
| Type 3 destination | `GET /api/v3/registers/FCn4` ... `/FCn7`, only for an AMR whose `FCn0` differs from its task name's Command ID | Type 3 destination in memory |
| Zone | From the initial AGV `location_hint` | Last known zone (`0` if the hint is not recognised) |

- An AMR in `AMR_UUIDS` that DFleet doesn't return starts as Disconnected
  (`40n01 = 5`), all other values `0`.
- A failed request is logged and that value is left unset (zone `0`, others
  `0`); the next webhook (AGV, task) or register poll fills it in. Only the Modbus
  connection and the ACK read stay fatal for `INITIALIZING`.
- The first `40n01-40n23` write happens when `WORKING` starts, the same way
  all four `FCn2` registers are written once at start.

### 2. Updates over time (`WORKING`)

AGV and task data come by **webhook only**; only the DFleet registers, which
have no webhook, are polled.

| Value | How |
| --- | --- |
| AGV object (status, battery, pose, `location_hint`, `task_id`, ...) | `agv_update` webhook |
| Current task (template, params, status, progress text) | `task_create`, `task_update` webhooks |
| Zone | Follows the AGV object (`location_hint`) |
| `FCn1` (progress) | `register_sync` timer: `GET /api/v3/registers/FCn1` (see poll plan below) |
| Command ID | Not polled: kept in converter memory, written to `FCn0` when a command is given to the AMR; `FCn0` is only read at start to recover |
| Zone map | Refreshed with the other lookups on every command (throttled, see below); the zone uses the latest copy |

**Register poll plan** (DFleet has no bulk read: `GET /api/v3/registers`
lists names only, so each register is one request):

- Poll `FCn1` only for AMRs that have a running task. An idle AMR's `FCn1`
  doesn't change, so no requests then.
- `FCn0` is never polled: the converter writes it and keeps the value in
  memory.
- New constant `REGISTER_SYNC_INTERVAL` (default 1 s).
- Cost: at most 4 requests/s (4 AMRs busy), 0 when all are idle.

**General**

- After each webhook or poll update the converter rebuilds the 23 values and
  writes them only if they changed.
- A failed poll is logged and retried on the next tick.
- Webhook handlers and the timer run on different threads: guard the per-AMR
  state with a lock.

### Lookup refresh throttle

`LookupManager.refresh()` is called on every command (and loads the zone map
too), so throttle it:

- Skip the request if the last successful refresh was less than
  `LOOKUP_REFRESH_MIN_INTERVAL` (default 10 s) ago, and keep using the
  cached maps.
- Always refresh when there is no value yet (first call, or every refresh so
  far failed / returned no maps).
- Only a successful refresh updates the timestamp, so a failed one is retried
  on the next call.
- `refresh(force=True)` bypasses the throttle (startup, tests).
- Trade-off: a station or zone added in DFleet is seen at most 10 s later.
  The test `test_lookup_refreshed_before_validation` must then use
  `force` or a `0` interval.

### Per AMR state and mapping

- **Per AMR state** in the Executor: last AGV object, current task, Command
  ID (mirrored to `FCn0`), `FCn1`, stale `FCn1` to ignore after a new task,
  type 3 destination (mirrored to `FCn4-FCn7`), last known zone (starts at `0`), last written block (to
  write only on change).
- **AGV -> AMR ID:** `LookupManager.get_amr_id(agv["uuid"])`; ignore AGVs not
  in `AMR_UUIDS`.

## Open questions

None at the moment.

## Implementation steps

Implemented in `scada.py` (`AmrState`, `Executor` "AMR status block"
methods). Notes from the implementation:

- A task not created by the converter (e.g. idle / charging) that is newer
  than the AMR's SCADA task clears the command fields, so `40n17-40n23` show
  `0`. Events for a task older than the newest one seen are ignored.
- The type 3 hand-over tries each register write (`FCn4-FCn7`, `FCn0`,
  `FCn3`) up to `HAND_OVER_ATTEMPTS` (3) times. If one still fails it logs an
  error and stops before `FCn3 = 1`, so the AMR stays at OCR with the type 2
  values. The hand-over runs before the ACK, so no ACK is written and the
  command is retried on the next tick.
- The FCn0 write happens when the task is assigned to an AMR (`task_create` /
  `task_update` / `agv_update` with a new `task_id`), since `create_task` does
  not pick the AMR yet.
- After a task finishes, `FCn1` is read once more so the final `8` is not
  missed.
- With a task present and progress `0`, `40n18-40n21` show the pickup.

- [x] Throttle `LookupManager.refresh()`: skip if refreshed less than
      `LOOKUP_REFRESH_MIN_INTERVAL` (10 s) ago, unless no maps are loaded yet;
      `force=True` to bypass
- [x] Zone map: `ZONE_MAP_NAME` / `ZONE_MAP_TYPE` checked in
      `LookupManager.refresh()`, `LookupManager.get_zone(name)` -> `L` (first
      key that `name` starts with)
- [x] Task name `<Command ID> <template name>` replacing `SCADA <Command ID>`
      in `_process_command`; parse it back (Command ID, template name ->
      command type) for recovery
- [x] Progress phase constant `PICKUP_PHASE_PROGRESS` (pickup vs
      destination for `40n18-40n21`)
- [x] `AmrStatus` builder: AGV object + task + Command ID + `FCn1` -> 23 register values
      (float32 ABCD, int16)
- [x] Initial read in `INITIALIZING`: `GET /agvs`, running tasks, `FCn0` /
      `FCn1` per AMR (non-fatal on failure)
- [x] Executor keeps per-AMR state (with a lock), updated by `agv_update` /
      `task_*` webhooks and the `register_sync` timer
      (`REGISTER_SYNC_INTERVAL`, `FCn1` of busy AMRs only)
- [x] Type 3: write `FCn4-FCn7`, `FCn0`, then `FCn3 = 1`; reset `FCn3 = 0`
      when `FCn1` leaves `9`; keep the type 3 destination per AMR in memory
- [x] Command ID per AMR in memory, written to `FCn0` when a command is given
      (task created, type 3 handed over); read `FCn0` only at start to recover
- [x] On a new task for an AMR: write `40n23 = 0` (not `FCn1`) and ignore the
      stale `FCn1` until it changes
- [x] Write `40n01-40n23` in one FC16 write when changed
- [x] Tests: builder unit tests per register; initial values from
      `FakeDFleetClient` written when `WORKING` starts; fake webhook events and
      changed fake AGVs / registers -> registers in `ModbusSim`
