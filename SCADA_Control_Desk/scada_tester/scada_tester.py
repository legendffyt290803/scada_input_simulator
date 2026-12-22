#!/usr/bin/env python3
"""SCADA tester: plays the SCADA Modbus TCP server for the converter.

Shows every register of the note.md map (command block, ACK, AMR status
blocks and task signals) live, with a hint for each value, and lets you
edit values vim-style and apply them. Settings come from the environment,
or the .env next to this file (see .env.example).

Run:  python3 scada_tester/scada_tester.py
"""
import logging
import os
import sys

try:
    import curses
except ModuleNotFoundError:
    print(
        "The SCADA tester terminal UI is unavailable.\n"
        "On Windows, activate the virtual environment and install "
        "dependencies with:\n"
        "  .venv\\Scripts\\python.exe -m pip install -r requirements.txt",
        file=sys.stderr,
    )
    sys.exit(1)

from dotenv import load_dotenv

from editor import Editor
from modbus_server import ModbusServer
from register_map import build_groups
from tui import run

HERE = os.path.dirname(os.path.abspath(__file__))


def load_settings():
    """Settings from the environment, then scada_tester/.env."""
    load_dotenv(os.path.join(HERE, ".env"))
    return {
        "host": os.environ.get("SCADA_TESTER_HOST", "0.0.0.0"),
        "port": int(os.environ.get("SCADA_TESTER_PORT", "8502")),
        "refresh": float(os.environ.get("SCADA_TESTER_REFRESH", "0.2")),
        "log_file": os.environ.get("SCADA_TESTER_LOG", ""),
        "columns": int(os.environ.get("SCADA_TESTER_COLUMNS", "0")),
        "column_width": int(
            os.environ.get("SCADA_TESTER_COLUMN_WIDTH", "100")),
    }


def setup_logging(log_file):
    """Log to a file, or nowhere: output on the terminal breaks the TUI."""
    root = logging.getLogger()
    if log_file:
        handler = logging.FileHandler(log_file)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        root.setLevel(logging.INFO)
    else:
        handler = logging.NullHandler()
    root.addHandler(handler)


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("scada_tester needs a terminal (it is a TUI)", file=sys.stderr)
        sys.exit(1)
    settings = load_settings()
    setup_logging(settings["log_file"])
    server = ModbusServer(settings["host"], settings["port"])
    try:
        server.start()
    except (OSError, RuntimeError) as e:
        print(f"Cannot serve Modbus on {settings['host']}:{settings['port']}"
              f": {e}", file=sys.stderr)
        sys.exit(1)
    title = (f"SCADA tester  Modbus server "
             f"{settings['host']}:{settings['port']}")
    os.environ.setdefault("ESCDELAY", "25")  # quick Esc, as in vim
    try:
        editor = Editor(build_groups(), server)
        curses.wrapper(run, editor, title, settings["refresh"],
                       settings["columns"], settings["column_width"])
    finally:
        server.stop()


if __name__ == "__main__":
    main()
