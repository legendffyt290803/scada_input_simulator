#!/usr/bin/env python3
import asyncio
import logging

from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusServerContext,
    ModbusSlaveContext,
)
from pymodbus.server import StartAsyncTcpServer

MODBUS_PORT = 8502

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger(__name__)


class LoggingDataBlock(ModbusSequentialDataBlock):
    """Data block that logs every value change."""

    def __init__(self, name, address, values):
        super().__init__(address, values)
        self.name = name

    def setValues(self, address, values):
        old = self.getValues(address, len(values))
        for i, (o, n) in enumerate(zip(old, values)):
            if o != n:
                log.info(
                    "%s[%d] changed: %s -> %s", self.name, address + i, o, n
                )
        super().setValues(address, values)


NUM_REGISTERS = 1000


def build_context(num_registers=NUM_REGISTERS):
    """Build the Modbus datastore used by the simulator (and the tests)."""
    store = ModbusSlaveContext(
        di=LoggingDataBlock("Discrete Input", 0, [0] * num_registers),
        co=LoggingDataBlock("Coil", 0, [0] * num_registers),
        hr=LoggingDataBlock("Holding Register", 0, [0] * num_registers),
        ir=LoggingDataBlock("Input Register", 0, [0] * num_registers),
    )
    return ModbusServerContext(slaves=store, single=True)


async def main():
    context = build_context()

    log.info("Starting Modbus TCP server on port %d", MODBUS_PORT)
    await StartAsyncTcpServer(
        context=context,
        address=("0.0.0.0", MODBUS_PORT),
    )


if __name__ == "__main__":
    asyncio.run(main())
