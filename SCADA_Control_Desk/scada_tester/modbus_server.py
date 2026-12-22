"""Modbus TCP server playing SCADA, with direct access to its registers.

The server runs on its own asyncio loop in a background thread. read() and
write() use the 4xxxx numbering of note.md (40001 = holding register 0).
"""
import asyncio
import socket
import threading
import time

from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusServerContext,
    ModbusSlaveContext,
)
from pymodbus.server import ModbusTcpServer

HR_BASE = 40001
HOLDING_REGISTERS = 3  # Modbus function code for holding registers
NUM_REGISTERS = 1000


def build_context(num_registers=NUM_REGISTERS):
    def block():
        return ModbusSequentialDataBlock(0, [0] * num_registers)

    store = ModbusSlaveContext(di=block(), co=block(), hr=block(),
                               ir=block())
    return ModbusServerContext(slaves=store, single=True)


class ModbusServer:
    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.context = build_context()
        self._loop = None
        self._server = None
        self._thread = None
        self._error = None

    def start(self, timeout=5.0):
        """Start serving; raise OSError if the port can't be used."""
        self._check_port()
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(ready,), daemon=True)
        self._thread.start()
        if not ready.wait(timeout):
            raise RuntimeError("Modbus server did not start")
        self._wait_listening(timeout)

    def stop(self):
        if self._loop is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            self._server.shutdown(), self._loop)
        try:
            future.result(timeout=5)
        finally:
            self._thread.join(timeout=5)
            self._loop = None

    def _check_port(self):
        with socket.socket() as sock:
            sock.bind((self.host, self.port))

    def _run(self, ready):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve(ready))
        except Exception as e:  # reported by _wait_listening
            self._error = e
        finally:
            # Finish client connection handlers before closing the loop.
            tasks = asyncio.all_tasks(self._loop)
            for task in tasks:
                task.cancel()
            self._loop.run_until_complete(
                asyncio.gather(*tasks, return_exceptions=True))
            self._loop.close()

    async def _serve(self, ready):
        # pymodbus needs a running loop to construct the server.
        self._server = ModbusTcpServer(
            context=self.context, address=(self.host, self.port))
        ready.set()
        await self._server.serve_forever()

    def _wait_listening(self, timeout):
        host = "127.0.0.1" if self.host in ("", "0.0.0.0") else self.host
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._error is not None:
                raise RuntimeError(f"Modbus server failed: {self._error}")
            try:
                with socket.create_connection((host, self.port), 0.5):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("Modbus server is not listening")

    def read(self, address, count=1):
        """Holding registers from address (4xxxx numbering)."""
        return self.context[0].getValues(
            HOLDING_REGISTERS, address - HR_BASE, count)

    def write(self, address, values):
        """Write holding registers from address (4xxxx numbering)."""
        self.context[0].setValues(
            HOLDING_REGISTERS, address - HR_BASE, list(values))
