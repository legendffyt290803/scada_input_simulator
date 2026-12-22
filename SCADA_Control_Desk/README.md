# SCADA Control Desk

Local browser interface, SCADA Modbus simulator, and DFleet converter for the Cipla SCADA–DFleet integration. This repository contains the modified source code; configuration and credentials are supplied separately on each computer.

> **Safety:** Use an isolated simulator and approved test systems. The converter can create DFleet tasks and write registers. Do not run multiple converters against the same SCADA/DFleet registers. Check whether a converter PEX is already running in DFleet. The **Start simulator + converter** and **Save & restart converter** controls start or restart a local converter; do not use them if the DFleet PEX is the chosen converter.

## What is included

- `ui_backend.py` and `ui/` — local web interface, settings, process monitor and simulator controls.
- `scada.py` — Python Modbus–DFleet converter.
- `scada_tester/` — original tester components and Modbus register map.
- `tests/` — automated tests; not a substitute for integration or safety validation.
- `UI_READ_ME_FIRST.txt`, `SETUP.md`, `scada.md` and `agv_status.md` — original project documentation. The UI has been modified since some of these documents were written; verify behavior against the current source.

## Windows setup

1. Clone or download this repository to the Windows computer where the app should run.
2. Install Python and Git if necessary. Open PowerShell in the project folder:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. Double-click `START_UI.bat`. Keep its terminal window open. The UI opens at `http://127.0.0.1:18765` on that computer. If the port is occupied, `SCADA_UI_PORT` can be set to a free port before starting.
4. Review and save site-specific settings in the UI. Configuration is kept locally in `.env` and `scada_tester/.env`; these files and tokens are excluded from Git. Placeholder addresses, AGV IDs, task mappings and lookup names are not validated for your installation.
5. Start only the components needed for the approved test. If a PEX converter is running in DFleet, do not also start the local converter. Confirm exactly one converter controls the test registers.

Alternatively, copy `.env.example` to `.env` and `scada_tester/.env.example` to `scada_tester/.env`, then edit the copies. Never put real tokens in example files. OS environment variables can override `.env` settings.

## Access from another computer

A GitHub repository stores the source; it does **not** run the Python server. To use the UI on another PC, install and run it on that PC using the steps above. The UI binds to `127.0.0.1` and is accessible only from the machine running it. A remote browser cannot connect to it directly in its current form. Modbus/DFleet communication also requires approved network connectivity and correct settings; `localhost` on a VM is the VM itself.

Do not expose the application or Modbus to the public internet. Remote operation needs a separate security and safety design, including authenticated access, network isolation, least privilege, monitoring and site-specific authorization.

## Lookup maps

The UI can inspect DFleet lookup data and save a local draft; a draft is **not** the active DFleet lookup and does not update it. Make reviewed changes in DFleet and verify the active map.

## Credentials and repository hygiene

- Never commit `.env`, tokens, virtual environments, logs, runtime drafts, lock files, private keys, backups or bundled `.pex` files. A PEX built with `build_pex.sh` can include `.env` and therefore credentials.
- `.gitignore` only prevents untracked files from being added accidentally; it does not remove files already committed or secrets already in history. Rotate a credential if it was exposed.
- Store tokens securely and protect the local project directory. The application stores configured tokens in plaintext `.env` files.
- The repository contains site-specific documentation and integration details. Confirm ownership and permission before sharing or making it public.

## Testing

For local automated tests:

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

Tests do not prove that a live DFleet, SCADA installation, AMR mapping or safety interlock is correct.
