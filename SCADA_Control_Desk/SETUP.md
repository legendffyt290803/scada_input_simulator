# Deployment setup

Everything that must be configured or created before `scada.py` runs on
site. Section numbers (§) refer to `cipla-planning/note.md`. Items marked
**TODO** are not filled in yet.

## 1. Build and run

The converter ships as one `.pex` file holding `scada.py`, its Python
dependencies and the `.env` settings file.

```bash
cp .env.example .env        # then fill in .env (section 2)
pip install -r requirements-dev.txt   # includes pex
./build_pex.sh              # -> dist/scada.pex
```

On the converter host (Python 3.8 or newer, same major version as the build):

```bash
python3 scada.pex
```

- The host must reach SCADA (Modbus TCP) and DFleet (HTTP), and DFleet must
  reach the host on `WEBHOOK_PORT` for webhooks.
- Run it under **supervisord** with `autorestart=true`. Logs go to stdout;
  let supervisord capture them. If start-up fails (DFleet or Modbus not
  reachable, webhook port in use), the converter waits `EXIT_DELAY` (2 s)
  and exits with code 1, so supervisord restarts it without a tight loop.
- `.env` is in `.gitignore`: it holds the real DFleet token. `.env.example`
  is the tracked template.

```ini
[program:scada]
command=python3 /opt/scada/scada.pex
directory=/opt/scada
autorestart=true
startsecs=5
redirect_stderr=true
```

## 2. Settings

### Connection settings: `.env`

Loaded in this order, the first value found wins: environment variables,
a `.env` in the working directory (site override without rebuilding), the
`.env` bundled in the `.pex`.

| Setting | Default | Set to |
| --- | --- | --- |
| `MODBUS_HOST`, `MODBUS_PORT` | `localhost`, `8502` | SCADA Modbus server (note.md: port `502`) |
| `DFLEET_HOST` | `http://localhost` | DFleet server URL |
| `DFLEET_TOKEN` | `your-token-here` | DFleet API token |
| `WEBHOOK_HOST`, `WEBHOOK_PORT` | `0.0.0.0`, `8080` | Address the webhook server listens on |
| `WEBHOOK_ALLOWED_HOSTS` | `127.0.0.1,::1` | Client addresses allowed to post webhooks, comma-separated. On site DFleet runs on the same host, so keep localhost. For development against an external DFleet, add its address, or leave empty to allow any |
| `WEBHOOK_TOKEN` | empty | Expected `X-DFleet-Token` header (set the same value on the DFleet webhooks). Empty: not checked |

Webhook requests from another address or with a wrong token get `403` and a
log warning.

### Site constants at the top of `scada.py`

| Setting | Default | Set to |
| --- | --- | --- |
| `AMR_UUIDS` | placeholder UUIDs | **TODO:** real DFleet AGV UUID for AMR ID 1-4 (§1) |
| `AMR_FLOORS` | 1, 2 ground; 3, 4 first | Floor of each AMR (`40n10`, and the AMR ID floor check) |
| `TASK_TEMPLATES` | placeholder names `1A ...` - `2B ...` | **TODO:** exact DFleet task template names (§12) |
| `PICK_AND_PLACE_PARAMS` | `Pickup Station` ... `Command ID` | Param names of the DFleet templates (§12.1) |
| `UNLOADING_TO_STAGING_SRC_L` | `31`, `32` | Pickup `L` values that select template 1A |
| `STAGING_TO_OCR_DST_L` | `11`, `12`, `13`, `10011`, `10012` | OCR station `L` values allowed as type 2 destination; others get `40052 = 2` |
| `LOCATION_MAP_NAME` | `Location Map` | Name of the station lookup global param |
| `ZONE_MAP_NAME`, `ZONE_MAP_TYPE` | `Zone Map`, `lookup_str_int` | Name and type of the zone lookup global param |

## 3. DFleet global params

Read at start-up and refreshed before each command (at most every 10 s), so
entries can be added or changed on DFleet without restarting the converter.

| Name | Type | Content |
| --- | --- | --- |
| `Location Map` | `lookup_int_Station` | Every `L` value SCADA may send (§2.2) -> DFleet station. **TODO:** machines, stores and other `L` values still TBC in §2.2. A command with an `L` missing here is rejected with `40052 = 2` |
| `Zone Map` | `lookup_str_int` | Location hint name prefix -> `L` value for `40n05` (§12.5). **TODO:** only `SPM Reject` so far |

If `Location Map` is missing or has another type:

- at start-up the converter logs an error and retries every 2 s until it is
  fixed;
- while running, commands get no ACK and are retried every tick until it
  is fixed (SCADA sees them pending).

A missing or wrong `Zone Map` is logged; `40n05` then stays `0`.

## 4. DFleet registers

Create `FCn0`-`FCn7` for each AMR ID `n` = 1-4 (§13), 32 registers:

| Register | Name | Written by |
| --- | --- | --- |
| `FCn0` | Command ID | Converter |
| `FCn1` | Task progress | Task template |
| `FCn2` | SCADA task signal (mirror of `40n51`) | Converter |
| `FCn3` | DFleet task signal (type 3 go) | Converter |
| `FCn4`-`FCn7` | OCR final destination `L/X/Y/Z` | Converter |

## 5. DFleet task templates

Five templates, 1A, 1B, 1C, 2A, 2B (§12), named exactly as in
`TASK_TEMPLATES`, each with the params of `PICK_AND_PLACE_PARAMS` (§12.1).
Each template must:

- Set `FCn1` to the progress codes of §4.2 at each step, starting with `1`
  and waiting for `FCn2 = 0` before it starts.
- At wait points (`3`, `6`), wait for the `FCn2` value of §4.3.
- On no pallet at pickup, set the task progress text to `ERR! No Pallet`
  (shown as `40n23 = -2`). When the user acknowledges and the AMR retries
  the pickup, set the progress text to something else: `40n23` shows `-2`
  for as long as the text is `ERR! No Pallet`.
- 2A / 2B: at OCR set `FCn1 = 9`, wait for `FCn3 = 1`, read `FCn4`-`FCn7`,
  convert `FCn4` to a station with `Location Map`, then continue (§12.2,
  §12.3.3).

Tasks are named `<Command ID> <template name>` by the converter; a task with
any other name is treated as not from SCADA.

## 6. DFleet webhooks

Point these DFleet webhooks at the converter host, one URL per event:

| Event | URL |
| --- | --- |
| AGV update | `http://<converter-host>:<WEBHOOK_PORT>/agv_update` |
| Task created | `http://<converter-host>:<WEBHOOK_PORT>/task_create` |
| Task updated | `http://<converter-host>:<WEBHOOK_PORT>/task_update` |
| DFleet executor started | `http://<converter-host>:<WEBHOOK_PORT>/dfleet_start`, called by a management task (6.1), not a webhook |

Bodies must be the AGV object (`GET /api/v3/agvs/{uuid}`) and the task
object (`GET /api/v3/tasks/{id}`). If `WEBHOOK_TOKEN` is set, set the DFleet
webhook's `X-DFleet-Token` header to the same value.

### 6.1 DFleet restart: management task

When the DFleet executor restarts, its registers may be reset, but the
converter only writes `FCn2` when SCADA changes `40n51`. An AMR at a wait
point could then wait forever. To avoid this, DFleet tells the converter
when its executor starts, and the converter writes every `FCn2` again on
its next tick (within 1 s).

1. **Management task template**, e.g. `Notify SCADA Converter`, top level,
   no params, one action:

   | Skill | Param | Value |
   | --- | --- | --- |
   | HTTP POST | `url` | `http://127.0.0.1:<WEBHOOK_PORT>/dfleet_start` |
   | | `headers` | `{"X-DFleet-Token": "<WEBHOOK_TOKEN>"}` (or `{}` if `WEBHOOK_TOKEN` is empty) |
   | | `params` | `{}` |
   | | `data` | `{}` |
   | | `verify_ssl` | off (plain HTTP) |
   | | `response_verification` | `0` (exact) |
   | | `expected_response` | `{}` |

   All outcomes (`Success`, `Response Mismatch`, `Error`) end the task.
   The converter answers `200` with the body `{}`.
2. **Management task trigger**, e.g. `Notify SCADA Converter On Start`:
   type **Executor Start**, task template `Notify SCADA Converter`.

The URL host must be allowed by `WEBHOOK_ALLOWED_HOSTS` (localhost by
default, as DFleet runs on the same host). If the converter is not running
when DFleet starts, the request fails (`Error`), which is fine: the
converter writes every `FCn2` when it starts anyway. The log shows
`DFleet executor started, write all task signals again` when it works.

Only `FCn2` is written again. `FCn0` and `FCn3`-`FCn7` are not.

## 7. Check before go-live

- [ ] `.env` filled in (DFleet host and token, Modbus host and port `502`,
      webhook token) and `dist/scada.pex` rebuilt
- [ ] supervisord runs `scada.pex` with `autorestart=true`
- [ ] `AMR_UUIDS` and `TASK_TEMPLATES` names filled in
- [ ] `Location Map` has every `L` of §2.2, `Zone Map` has every zone
- [ ] `FC10`-`FC47` exist
- [ ] Webhooks reach the converter (log shows AGV updates)
- [ ] Management task trigger `Executor Start` set up (6.1); after a DFleet
      restart the log shows `DFleet executor started`
- [ ] One type 1 and one type 2 + 3 command run end to end on site
