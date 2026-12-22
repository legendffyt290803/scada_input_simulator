# SCADA <-> DFleet Converter (`scada.py`)

Register numbers follow the register map in `cipla-planning/note.md`.
`40001` is holding register offset `0` (`hr()` in `scada.py`).

## Executor state machine

```mermaid
stateDiagram-v2
    [*] --> WakeUp
    WakeUp --> Initializing : Executor()
    Initializing --> Initialized : all sub items ready,<br/>initial ACK read
    Initializing --> Closed : setup failed
    Initialized --> Working : spin()
    Working --> Closed : Ctrl+C / close()
    Closed --> [*]
```

| State          | Entered by            | What happens                                                                                                                                                                                                 |
| ---            | ---                   | ---                                                                                                                                                                                                          |
| `WAKE_UP`      | `Executor()`          | Object created, nothing set up yet.                                                                                                                                                                          |
| `INITIALIZING` | `Executor.__init__`   | Set up everything: DFleet client, lookup maps (`refresh(force=True)`, retried every `INIT_RETRY_INTERVAL` (2 s) while the location map is invalid), Modbus connection, webhook server. Read the initial ACK values `40051` (ACK Command ID) and `40052` (ACK result) into `ack_command_id` / `ack_result`. Read the initial AMR status from DFleet (AGVs, running tasks, `FCn0` / `FCn1`, see `agv_status.md`); failures there are logged, not fatal. |
| `INITIALIZED`  | `__init__` succeeded  | Everything is set up. No timer runs yet.                                                                                                                                                                     |
| `WORKING`      | `spin()`              | Start all timers (see Timers) and run the main loop. The AMR status blocks `40n01-40n23` are only written from here on.                                                                                  |
| `CLOSED`       | `close()`             | Stop timers, disable the webhook, close Modbus and the DFleet session. Also reached if `INITIALIZING` fails; the error is then re-raised, and `main()` waits `EXIT_DELAY` (2 s) and exits with code 1 for supervisord to restart it. |

## Executor state values

| Attribute        | Source                      | Set when                               |
| ---              | ---                         | ---                                    |
| `ack_command_id` | `40051`                     | Read once during `INITIALIZING`        |
| `ack_result`     | `40052`                     | Read once during `INITIALIZING`        |
| `task_signals`   | `40n51` per AMR ID          | Last value written to DFleet `FCn2` (`None` until the first sync) |
| `amrs`           | DFleet AGVs, tasks, `FCn*`  | `AmrState` per AMR ID: source of `40n01-40n23`. Read in `INITIALIZING`, then updated by webhooks and `register_sync` (guarded by `_status_lock`; DFleet calls are made outside it, so a slow DFleet never blocks webhooks or `register_sync`) |

## Timers

| Timer           | Interval | Action                                                          |
| ---             | ---      | ---                                                             |
| `command_block` | 1 s      | Read `40001-40011`; if `40001 != ack_command_id`, call `on_command_block(values)` |
| `task_signal_sync` | 1 s    | Read each AMR's `40n51`; write it to DFleet register `FCn2` when it changed (see Register sync) |
| `register_sync` | 1 s      | Read `FCn1` of AMRs with a running task, reset `FCn3` once past OCR, write each `40n01-40n23` block that changed (see AMR status block) |

## Command handling

When the `command_block` timer sees `40001 != ack_command_id`, it re-reads
`40001` (note.md 6, accepting step 2). If it changed during the block read,
SCADA was writing a new command: the block is dropped and the next tick reads
it again. Otherwise it calls `on_command_block(values)`:

1. Parse the 11 registers into a `Command`.
2. `lookup.refresh()`: reload the lookup maps from DFleet, at most once every
   `LOOKUP_REFRESH_MIN_INTERVAL` (10 s); within that it uses the cached maps.
   If the location map is invalid or DFleet can't be reached, an error is
   logged and the command stays queued: no ACK, retried every tick.
3. `validate_command_block(command)` returns an `AckResult` (`40052`, note.md 3.1),
   checking in this order:
   - `40002` is a known `CommandType`, else `UNKNOWN_COMMAND_TYPE` (1)
   - pickup and destination `L` are in the location map, and a type 2
     destination is in `STAGING_TO_OCR_DST_L` (OCR stations), else
     `UNKNOWN_LOCATION` (2)
   - pickup and destination are on the same floor, else
     `DIFFERENT_FLOORS` (3)
   - types 1 and 2 with AMR ID `40011 != 0`: the AMR is known and on the
     pickup floor (`AMR_FLOORS`), else `AMR_NOT_ALLOWED` (4). Type 3 ignores
     `40011`
   - type 3 only: an AMR is holding a pallet at the pickup OCR station (its
     type 2 task's `Drop L`, progress `9`), else `NO_AMR_AT_OCR` (5)
4. If accepted, select the task template, fill its params and
   `create_task()` in DFleet (with the AMR's `agv_id` if `40011 != 0`),
   named `<Command ID> <template name>` (e.g. `8 1B Pick And Place GF`) so a
   restart can read both back. If a running task already has that name
   (created before a restart, never ACKed), no second task is created.
   Type 3 creates no task: it writes the destination to `FCn4-FCn7`, the
   Command ID to `FCn0`, then `FCn3 = 1` (each write tried up to
   `HAND_OVER_ATTEMPTS` = 3 times), and the waiting type 2 task continues
   (note.md 12.2).
5. Write the ACK: `40052` = result first, then `40051` = Command ID. Update
   `ack_command_id` / `ack_result`.

The task is created before the ACK (note.md 6.4), so ACK `0` always means
the task exists. If step 2, 4 or 5 fails (DFleet or Modbus unreachable,
invalid location map), no ACK is written and the next tick retries the
command, for as long as it takes. A command already processed whose ACK
write failed is only ACKed again on the next tick. A type 3 hand-over that
was started but not confirmed is retried on the same AMR without validating
again, since that AMR may have left the OCR already; it is dropped (and the
command validated again) if that AMR's task ends meanwhile. A type 3 whose
AMR already shows its Command ID and destination (hand-over done, then a
restart before the ACK) is ACKed `0` without writing again.

DFleet task statuses: `suspended`, `pending`, `cancelling`, `in_progress`
and `aborting` count as running (all listed in `/tasks/running`);
`completed`, `aborted`, `cancelled` and `incomplete` are finished, and the
last three show `40n23 = -1`.

## Register sync

SCADA writes the task signal `40n51` (note.md 4.3); the converter mirrors it to
the DFleet register `FCn2` (note.md 12.3), which the task template reads.
`TASK_SIGNAL_SYNC` maps AMR ID -> (`40n51`, `FCn2`):

| AMR ID | SCADA   | DFleet |
| ---    | ---     | ---    |
| 1      | `40151` | `FC12` |
| 2      | `40251` | `FC22` |
| 3      | `40351` | `FC32` |
| 4      | `40451` | `FC42` |

- Every `TASK_SIGNAL_SYNC_INTERVAL` (1 s) the `task_signal_sync` timer reads
  each `40n51` (as int16) and writes it with `PUT /api/v3/registers/FCn2`
  `{"value": n}` when it differs from the last value written. All four are
  written once when `WORKING` starts.
- A failed DFleet write is logged and retried on the next tick.
- The AMR status block (`40n01-40n23`, DFleet -> SCADA) is described below.

## AMR status block

`40n01-40n23` per AMR, planned in `agv_status.md` (register-by-register rules).
In short:

- `INITIALIZING` reads `GET /agvs`, `GET /tasks/running` (tasks named
  `<Command ID> <template name>`), `FCn1`, and `FCn0` / `FCn4-FCn7` to recover
  a type 3 in progress.
- `WORKING`: `agv_update`, `task_create` and `task_update` webhooks update the
  AMR state; `register_sync` polls `FCn1` only for AMRs with a running task.
  Each block is written in one FC16 write when it changed.
- When an AMR gets a new task, the converter writes its Command ID to `FCn0`
  and shows `40n23 = 0` until `FCn1` moves away from the previous task's value
  (usually `8`). `FCn1` = `0`, `1` or `2` is never hidden this way
  (`TASK_START_PROGRESS`): the template may already have set `1` and then
  `2` (`FCn2` already `0`) before the task webhook arrives.
- A task not created by the converter (e.g. charging) clears the command
  fields: `40n17-40n23` show `0` until the next SCADA task.
- Zone `40n05` comes from the AGV `location_hint` via the `Zone Map` global
  param (`ZONE_MAP_NAME`, type `ZONE_MAP_TYPE`): the first key the hint
  starts with. `0` until a hint is recognised, then the last known zone.

## Location map

`LOCATION_MAP_NAME` (default `"Location Map"`, note.md 12.4) names the DFleet global param
that maps `L` values to DFleet stations. On every `refresh()` the
`LookupManager` checks that it exists and has type `lookup_int_Station`
(`LOCATION_MAP_TYPE`). If not, it logs an error, `get_station()` returns
`None`, and `refresh()` returns `False`. The `Zone Map` is checked the same
way against `ZONE_MAP_TYPE`.

`refresh()` is throttled: it skips the DFleet request if the last valid
refresh was less than `LOOKUP_REFRESH_MIN_INTERVAL` (10 s) ago, unless
`force=True` or no valid map is loaded yet.

## AMR mapping

`AMR_UUIDS` maps the AMR ID (`40011`, note.md section 1) to the DFleet AGV
UUID. The AMR ID also picks the AMR's status block (`40n01-40n51`).

| AMR ID | AMR     | Floor  | Block   |
| ---    | ---     | ---    | ---     |
| 1      | Zetha   | Ground | `401xx` |
| 2      | Zamma 1 | Ground | `402xx` |
| 3      | Zamma 2 | First  | `403xx` |
| 4      | Zamma 3 | First  | `404xx` |

`LookupManager.get_amr_uuid(amr_id)` and `get_amr_id(uuid)` convert both ways
(`None` if unknown; AMR ID `0` means DFleet auto-assigns).

## Command types and task templates

Configured at the top of `scada.py` (note.md sections 2.1 and 12).

| `CommandType`        | `40002` | DFleet task template (`TASK_TEMPLATES`)                                      |
| ---                  | ---     | ---                                                                          |
| `PICK_AND_PLACE`     | 1       | `unloading_to_staging` (1A), `ground_floor` (1B), `first_floor` (1C)          |
| `STAGING_TO_OCR`     | 2       | `ground_floor` (2A), `first_floor` (2B)                                       |
| `OCR_TO_RACK`        | 3       | None, continues the waiting 2A / 2B task                                      |

Each template has a DFleet `name` and `params`, a dict of
`"<DFleet param name>": "<value source>"`. The value sources are listed in
`TASK_PARAM_SOURCES` (`command_id`, `src_station`, `src_l` ... `dst_z`,
`amr_id`). When a command is processed, each source is replaced with its
actual value from the command block. `src_station` / `dst_station` come from
the Location Map.

`LookupManager.select_task_template(command_type, src_l)` picks the template:

- Type 1 with pickup `L` in `UNLOADING_TO_STAGING_SRC_L` (default `31`, `32`,
  the RM / SPM unloading stations) uses `unloading_to_staging` (1A).
- Otherwise the floor of the pickup `L` picks `ground_floor` or
  `first_floor` (`L` 10000-19999 is the first floor).
- Type 3 has no template (`None`).

`DFleetClient.create_task()` takes the template **name** and sends it as
`task_template` in `POST /api/v3/tasks`.

## Milestones

### Milestone 1: type 1 command end to end

Done: `tests/test_executor_commands.py::test_type_1_command` and
`test_type_1_command_invalid` pass.

- [x] `test_type_1_command`: same-floor type 1 command creates the 1B/1C task
      with params filled in, then ACK `40052 = 0`, `40051 = Command ID`.
- [x] `test_type_1_command_invalid`: different-floor type 1 command creates no
      task, ACK `40052 = 3`, `40051 = Command ID`.

Steps:

- [x] Command type and task template constants with param mapping
- [x] `create_task` by task template name
- [x] Select the task template for a command (`LookupManager.select_task_template`)
- [x] Fill template params from the command block and Location Map
- [x] Create the DFleet task from `on_command_block`
- [x] Write the ACK (`40052` then `40051`) and update `ack_command_id`

Open items:

- [x] AMR ID (`40011`) passed to DFleet as `agv_id`; `40052 = 4` when the AMR
      is unknown or on another floor. Per-route AMR rules (note.md 2.1) not
      checked yet.
- [x] Type 3: `40052 = 5` check and hand-over to the waiting type 2 task
      through `FCn0`, `FCn3`, `FCn4-FCn7`.

## Deployment

See `SETUP.md` for the build (`build_pex.sh` -> `dist/scada.pex`), the
`.env` settings, DFleet global params, registers, task templates and
webhooks needed on site. Connection settings come from `.env` (see
`.env.example`); webhooks are only handled from `WEBHOOK_ALLOWED_HOSTS` and,
if `WEBHOOK_TOKEN` is set, with a matching `X-DFleet-Token` header.

## Development and testing

```bash
pip install -r requirements-dev.txt
pytest          # run all tests
flake8          # lint
```

Tests run without real SCADA or DFleet hardware:

| Piece    | In tests                                    | File                   |
| ---      | ---                                         | ---                    |
| SCADA    | `ModbusSim`: in-process Modbus TCP server on a free port, same datastore as `scada_sim.py`. `sim.set(40051, [7, 0])` / `sim.get(40001, 11)` use 4xxxx numbering. | `tests/modbus_sim.py` |
| DFleet   | `FakeDFleetClient`: canned global params, records `create_task` calls | `tests/fakes.py` |
| Webhook  | `FakeWebhook`: `emit(event, payload)` calls the registered callbacks | `tests/fakes.py` |

`Executor(dfleet=..., modbus=..., webhook=..., command_poll_interval=...)` takes
these in place of the real clients. The `make_executor` fixture in
`tests/conftest.py` wires them up with 50 ms timers, no lookup refresh
throttle (`lookup_refresh_min_interval=0`), and closes the
executor after each test. Use `executor.start()` to enter `WORKING` without
blocking; `spin()` blocks until `stop()` or Ctrl+C.
