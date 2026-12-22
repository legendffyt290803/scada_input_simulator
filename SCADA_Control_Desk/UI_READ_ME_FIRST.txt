SCADA CONTROL DESK — QUICK START (WINDOWS)
==========================================
This is a local browser UI packaged with the ORIGINAL converter project supplied
in this chat. It is not connected to your existing PC's project automatically.
It does not install or configure DFleet or modify any DFleet backup.

1. Extract this ZIP into a new folder on your Windows computer. Do not run
   from inside the ZIP. Do not overwrite your working production project.
2. Install Python 3.10+ if needed (select 'Add Python to PATH'). Open a terminal
   in the extracted folder. Run:
       python -m venv .venv
       .venv\Scripts\python.exe -m pip install -r requirements.txt
3. Double-click START_UI.bat. Keep that black window open. Your browser opens
   http://127.0.0.1:18765. If it does not, type that address into the browser.
4. Open Settings. Set the DFleet URL and token, Modbus host and port, and
   webhook settings. Save. No credentials are included in this package.
   Simulated SCADA on this same PC: simulator listen 127.0.0.1:8502 and
   converter Modbus host 127.0.0.1, port 8502. Use your correct endpoints.
5. On Overview, start the simulator, then (only after verifying the settings)
   the converter. Check the log for errors/readiness. Process 'Running' means
   only that the process has not exited; it is NOT proof of connectivity.
6. In SCADA inputs, enter a unique command ID, a command type, pickup and
   destination location keys and XYZ, and an AMR ID. Review and send. The
   simulator writes 40002-40011 before 40001. Monitor ACK 40051/40052 and
   AMR status. Only send a task signal when its wait point requires it.
7. To close, stop the converter and simulator in the UI, then press Ctrl+C in
   the console. Stopping the converter does not cancel tasks already created.

LOOKUP TABLE — IMPORTANT
The original scada.py fetches the active 'Location Map' from DFleet, type
lookup_int_Station. Location lookup > Fetch active maps performs a read-only
DFleet GET. Copy a map into the local draft, edit it, and save/copy the rows.
The local CSV is only a draft; it does not change DFleet or the converter.
Apply approved changes in DFleet itself and fetch again to verify. This tool
does not guess an unsupported DFleet write API. Maps and names in a modified
test converter can differ from this original project.

SAFETY AND SCOPE
- The UI creates its own simulated Modbus server using the original tester's
  server module; it does not run the old curses-based scada_tester.py.
- The Start converter button runs the unmodified original scada.py, NOT the
  later scada_testing_converter.py from earlier in the conversation.
- UI command and signal buttons only write to this UI's simulator, not directly
  to actual SCADA. The original converter, however, can create real DFleet
  tasks and write DFleet registers. Use a simulator and approved isolation first.
- The original scada.py contains placeholders/hard-coded AMR UUIDs, task
  template names, parameter maps and routing rules. The UI does not change
  those. Verify them and the DFleet task templates before any real operation.
- Do not run the original tester and this UI simulator on the same host/port,
  or run multiple converters controlling the same registers. There is no
  automatic safe interlock for external processes.
- UI service binds only to 127.0.0.1; keep it on a trusted machine and close it
  when not in use. Its simulator can be exposed separately if configured so.
- .env tokens are stored in plaintext. Protect your folder and do not share it
  after adding secrets. Blank token fields retain existing tokens; remove or
  change a token manually in .env if you need to clear it.
- Environment variables inherited from Windows override .env. Restart the
  simulator/converter after changing settings; restart the UI after changing
  system environment variables. SCADA_TESTER_REFRESH/COLUMNS settings apply
  only to the old terminal tester, not this browser UI.
- Register map, task validation, floor logic and unsupported write behavior
  come from the original converter and DFleet, not this UI. Verify locally
  against your actual versions and site procedures; no production test was run.
