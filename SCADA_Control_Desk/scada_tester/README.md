# SCADA tester

A terminal UI that plays the SCADA side: it is the Modbus TCP server the
converter (`scada.py`) connects to. It shows every register of the
`cipla-planning/note.md` map live, with a hint for each value, and lets you
edit values and apply them.

- Command block `40001-40011`, ACK `40051-40052`
- AMR 1-4 status blocks `40n01-40n23` and task signals `40n51`

```bash
cp scada_tester/.env.example scada_tester/.env   # optional
python3 scada_tester/scada_tester.py
```

On Windows, install the dependencies (including `windows-curses`) and run
the tester with the virtual environment interpreter:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scada_tester\scada_tester.py
```

Point the converter's `MODBUS_HOST` / `MODBUS_PORT` at the tester
(`SCADA_TESTER_PORT`, default `8502`).

## Screen

Register blocks are laid out in columns side by side, as many as fit the
terminal (each at least `SCADA_TESTER_COLUMN_WIDTH`, default 100
characters, or a fixed number with `SCADA_TESTER_COLUMNS`). A block stays
whole in one column when it fits.

Each row shows address, name, value and a hint for the value. A value a
client (the converter) just changed flashes green. An edited value that is
not applied yet is shown in orange, with the live value after it in `( )`.
The `[ Apply (n) ]` button at the top right shows how many registers are
pending.

## Keys (vim style)

| Mode | Keys |
| --- | --- |
| Normal | `j` / `k` move (with a count: `5j`), `h` / `l` previous / next column, `gg` / `G` first / last, `{` / `}` previous / next block, `Ctrl-d` / `Ctrl-u` half page, `Ctrl-f` / `Ctrl-b` a screen of columns |
| Normal | `i` / `a` / `Enter` edit the value, `cc` / `s` / `S` / `C` edit from empty, `Ctrl-a` / `Ctrl-x` add / subtract 1 (or the count) |
| Normal | `u` undo the row's pending edit, `U` undo all pending edits |
| Normal | `Tab` focus the Apply button (`Enter` applies), or click it |
| Insert | type the value (decimal, `0x..` hex, float for float32 rows), `Enter` / `Esc` keep it as pending, `Ctrl-c` cancel |
| Command | `:w` apply, `:q` quit (refused while edits are pending), `:q!` quit and drop edits, `:wq` apply and quit, `:40123` jump to a register |

Apply writes the pending registers in address order with the Command ID
`40001` last, as SCADA must (note.md section 6). So to send a command, edit
`40002-40011` and `40001` together and apply once.
