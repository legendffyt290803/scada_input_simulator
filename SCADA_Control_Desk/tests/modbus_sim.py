"""In-process SCADA Modbus server for tests, built on scada_sim's datastore.

Runs ModbusTcpServer on its own asyncio loop in a background thread, and
lets tests read/write holding registers directly with 4xxxx numbering.
"""
import asyncio
import socket
import threading
import time

from pymodbus.server import ModbusTcpServer

from scada import hr
from scada_sim import build_context

HOLDING_REGISTERS = 3  # Modbus function code for holding registers


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ModbusSim:
    def __init__(self, host="127.0.0.1", port=None):
        self.host = host
        self.port = port or free_port()
        self.context = build_context()
        self._loop = None
        self._server = None
        self._thread = None

    def start(self, timeout=5.0):
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(ready,), daemon=True)
        self._thread.start()
        if not ready.wait(timeout):
            raise RuntimeError("Modbus simulator did not start")
        self._wait_listening(timeout)

    def stop(self):
        if self._loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            self._server.shutdown(), self._loop)
        future.result(timeout=5)
        self._thread.join(timeout=5)
        self._loop = None

    def _run(self, ready):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve(ready))
        self._loop.close()

    async def _serve(self, ready):
        # pymodbus needs a running loop to construct the server.
        self._server = ModbusTcpServer(
            context=self.context, address=(self.host, self.port))
        ready.set()
        await self._server.serve_forever()

    def _wait_listening(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((self.host, self.port), 0.5):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("Modbus simulator is not listening")

    def get(self, address, count=1):
        """Read holding registers, address in 4xxxx numbering."""
        return self.context[0].getValues(
            HOLDING_REGISTERS, hr(address), count)

    def set(self, address, values):
        """Write holding registers, address in 4xxxx numbering."""
        if isinstance(values, int):
            values = [values]
        self.context[0].setValues(HOLDING_REGISTERS, hr(address), values)
