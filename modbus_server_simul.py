#!/usr/bin/env python3
# Version: 0.0.3
# Copyright (c) 2026, Fabio Barros. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause
# USE AT YOUR OWN RISK — see LICENSE file for full terms.
"""
Modbus Server Simulator — supports RTU (serial) and TCP modes.

Simulates a Modbus server device that responds to master requests.
Supports function codes:
  FC 1 — Read Coils (read/write boolean outputs)
  FC 2 — Read Discrete Inputs (read-only boolean inputs)
  FC 3 — Read Holding Registers (read/write 16-bit registers)
  FC 4 — Read Input Registers (read-only 16-bit registers)

Supported data types for FC 3/4:
  float32 (default), int16, uint16, int32, uint32
"""

import logging
import argparse
import struct
import sys
from datetime import datetime
from version import __version__
from pymodbus.server import StartSerialServer, StartTcpServer
from pymodbus.simulator import SimDevice, SimData
from pymodbus.simulator.simdata import DataType
from pymodbus.pdu import ModbusPDU

# ---------------------------------------------------------------------------
# Logging setup — only show warnings and above from pymodbus internals
# to keep the console output clean while still catching real problems.
# ---------------------------------------------------------------------------
logging.basicConfig()
modbus_log = logging.getLogger("pymodbus.logging")
modbus_log.setLevel(logging.WARNING)

# Global flag that controls whether informational messages are printed.
# Set to True via the -q / --quiet CLI flag.
QUIET = False

# ---------------------------------------------------------------------------
# Data-type definitions — maps label to (struct format, register count)
# ---------------------------------------------------------------------------
DATA_TYPES = {
    "float32": (">f", 2, DataType.FLOAT32),
    "int16":   (">h", 1, DataType.INT16),
    "uint16":  (">H", 1, DataType.UINT16),
    "int32":   (">i", 2, DataType.INT32),
    "uint32":  (">I", 2, DataType.UINT32),
}

BOOL_FCS = {1, 2}

VALID_TYPES_STR = ", ".join(DATA_TYPES.keys())


# ---------------------------------------------------------------------------
# Helper: convert a value into 16-bit Modbus register(s) (for display)
# ---------------------------------------------------------------------------
def value_to_registers(value_str, dtype):
    """Convert a value string into a list of 16-bit register words."""
    fmt, _, _ = DATA_TYPES[dtype]
    if "f" in fmt:
        raw = float(value_str)
    else:
        raw = int(value_str)
    packed = struct.pack(fmt, raw)
    return [struct.unpack(">H", packed[i:i+2])[0]
            for i in range(0, len(packed), 2)]


def parse_native_value(value_str, dtype):
    """Parse a value string into its native Python type."""
    fmt, _, _ = DATA_TYPES[dtype]
    if "f" in fmt:
        return float(value_str)
    return int(value_str)


# ---------------------------------------------------------------------------
# PDU trace handler — called by pymodbus for every request/response
# ---------------------------------------------------------------------------
def trace_pdu_handler(is_request: bool, pdu: ModbusPDU) -> ModbusPDU:
    """
    Intercept every Modbus PDU that passes through the server.

    For responses (is_request=False): prints the function code and target address.
    For requests  (is_request=True):  prints the raw hex payload.
    Useful for live debugging of the Modbus traffic.
    """
    if not QUIET:
        if not is_request:
            address = getattr(pdu, 'address', '?')
            print(f"FC {pdu.function_code} address {address}", flush=True)
        else:
            print(pdu.encode().hex(), flush=True)
    return pdu


# ---------------------------------------------------------------------------
# CLI argument parser for data-point definitions (-D flag)
# ---------------------------------------------------------------------------
def parse_data_point(spec):
    """
    Parse a single data-point specification string.

    Format: FC:ADDRESS:VALUE[:TYPE]
        TYPE is optional — defaults to float32 for FC 3/4, ignored for FC 1/2.
        Valid types: float32, int16, uint16, int32, uint32.

    Returns:
        A tuple (fc, address, value_string, dtype).
    """
    parts = spec.split(':')
    if len(parts) not in (3, 4):
        raise argparse.ArgumentTypeError(
            f"Invalid format '{spec}', expected FC:ADDRESS:VALUE[:TYPE]"
        )
    try:
        fc = int(parts[0])
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"FC must be an integer (got '{parts[0]}')"
        )
    try:
        address = int(parts[1])
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"Address must be an integer (got '{parts[1]}')"
        )
    if address < 0:
        raise argparse.ArgumentTypeError(
            f"Address must be non-negative (got {address})"
        )
    value = parts[2]
    if fc not in (1, 2, 3, 4):
        raise argparse.ArgumentTypeError(
            f"FC must be 1, 2, 3, or 4 (got {fc})"
        )

    if fc in BOOL_FCS:
        dtype = "bit"
        if len(parts) == 4:
            raise argparse.ArgumentTypeError(
                f"FC {fc} is boolean — type specifier not allowed"
            )
    elif len(parts) == 4:
        dtype = parts[3].strip().lower()
        if dtype not in DATA_TYPES:
            raise argparse.ArgumentTypeError(
                f"Unknown type '{parts[3]}' — valid types: {VALID_TYPES_STR}"
            )
    else:
        dtype = "float32"

    return fc, address, value, dtype


# ---------------------------------------------------------------------------
# Build a SimDevice from the user-supplied data points
# ---------------------------------------------------------------------------
def build_device(args):
    """
    Create a pymodbus SimDevice populated with the data points the user
    specified on the command line.

    The SimDevice requires four data stores (one per function-code family):
        1. coils_data     — FC 1 (Read/Write Coils)
        2. discrete_data  — FC 2 (Read Discrete Inputs)
        3. holding_data   — FC 3 (Read/Write Holding Registers)
        4. input_data     — FC 4 (Read Input Registers)

    Each store must contain at least one entry; if the user didn't provide
    data for a given FC, a single zero-valued placeholder is added so the
    server doesn't reject reads to that address space.

    Returns:
        A SimDevice instance ready to be passed to a Modbus server.
    """
    coils_data = []      # FC 1 — boolean outputs (read/write)
    discrete_data = []   # FC 2 — boolean inputs  (read-only)
    holding_data = []    # FC 3 — 16-bit holding registers (read/write)
    input_data = []      # FC 4 — 16-bit input registers   (read-only)

    for fc, address, value, dtype in args.data:

        if fc == 1:
            coil_value = bool(int(value))
            coils_data.append(
                SimData(address=address, count=1,
                        values=coil_value, datatype=DataType.BITS)
            )
            if not QUIET:
                print(f"  FC1 Coil {address}: {coil_value} (1=ON, 0=OFF)")

        elif fc == 2:
            discrete_value = bool(int(value))
            discrete_data.append(
                SimData(address=address, count=1,
                        values=discrete_value, datatype=DataType.BITS)
            )
            if not QUIET:
                print(f"  FC2 Discrete Input {address}: "
                      f"{discrete_value} (1=ON, 0=OFF)")

        elif fc in (3, 4):
            _, _, pymodbus_dtype = DATA_TYPES[dtype]
            native_val = parse_native_value(value, dtype)
            entry = SimData(address=address, count=1,
                            values=native_val, datatype=pymodbus_dtype)
            (holding_data if fc == 3 else input_data).append(entry)
            if not QUIET:
                regs = value_to_registers(value, dtype)
                fc_label = "Holding" if fc == 3 else "Input"
                print(f"  FC{fc} {fc_label} Register {address}: "
                      f"{value} ({dtype}) -> {[hex(r) for r in regs]}")

    # --- Check for overlapping addresses within each FC ---
    fc_ranges = {1: [], 2: [], 3: [], 4: []}
    for fc, address, value, dtype in args.data:
        count = 1 if fc in BOOL_FCS else DATA_TYPES[dtype][1]
        new_range = range(address, address + count)
        for existing in fc_ranges[fc]:
            if new_range.start < existing.stop and existing.start < new_range.stop:
                print(f"WARNING: FC{fc} address {address} overlaps with "
                      f"existing range {existing.start}-{existing.stop - 1}",
                      file=sys.stderr)
        fc_ranges[fc].append(new_range)

    # --- Ensure every data store has at least one entry (pymodbus requirement) ---
    if not coils_data:
        coils_data.append(
            SimData(address=0, count=1, values=False, datatype=DataType.BITS)
        )
    if not discrete_data:
        discrete_data.append(
            SimData(address=0, count=1, values=False, datatype=DataType.BITS)
        )
    if not holding_data:
        holding_data.append(
            SimData(address=0, count=1, values=0, datatype=DataType.UINT16)
        )
    if not input_data:
        input_data.append(
            SimData(address=0, count=1, values=0, datatype=DataType.UINT16)
        )

    # SimDevice expects the four stores in order: coils, discrete, holding, input
    return SimDevice(
        id=args.id,
        simdata=(coils_data, discrete_data, holding_data, input_data),
    )


# ---------------------------------------------------------------------------
# Start the Modbus server (RTU or TCP)
# ---------------------------------------------------------------------------
def run_slave(args):
    """
    Build the simulated device and start the appropriate Modbus server.

    In RTU mode the server listens on a serial port.
    In TCP mode the server listens on a network socket.
    Both modes use the same SimDevice and PDU trace handler.
    """
    if not QUIET:
        print(f"--- Modbus {args.mode.upper()} Debug Slave ---")
        print(f"Unit ID: {args.id}")

    # Build the simulated device from the CLI data points
    device = build_device(args)

    if args.mode == 'rtu':
        # --- RTU mode: serial port communication ---
        if not QUIET:
            print(f"Serial Config: {args.port} | "
                  f"{args.baudrate}-{args.bytesize}{args.parity}{args.stopbits}")
        StartSerialServer(
            context=device,
            port=args.port,
            baudrate=args.baudrate,
            parity=args.parity,
            stopbits=args.stopbits,
            bytesize=args.bytesize,
            trace_pdu=trace_pdu_handler,
        )
    else:
        # --- TCP mode: network socket communication ---
        if not QUIET:
            print(f"Network Config: {args.host}:{args.tcp_port}")
        StartTcpServer(
            context=device,
            address=(args.host, args.tcp_port),
            trace_pdu=trace_pdu_handler,
        )


# ---------------------------------------------------------------------------
# Entry point — parse CLI arguments and launch the slave
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Create the top-level argument parser with usage examples
    parser = argparse.ArgumentParser(
        description="Modbus Server Simulator — Multi-Protocol",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Data types for FC 3/4: float32 (default), int16, uint16, int32, uint32\n"
            "\n"
            "Examples:\n"
            "  %(prog)s -i 100 -D 1:99:1 -D 2:10:1 -D 3:2100:123.45 -D 4:2000:98.765\n"
            "  %(prog)s -i 69  -D 3:100:3.14 -D 3:200:42:int16\n"
            "  %(prog)s -m tcp -i 1 -D 3:0:1000:uint16 -D 3:1:-50:int16 -D 4:0:99.9:float32\n"
        ),
    )

    # --- General options ---
    parser.add_argument(
        '-V', '--version', action='version',
        version=f'%(prog)s {__version__}',
    )
    parser.add_argument(
        '-q', '--quiet', action='store_true',
        help='Suppress all informational print messages',
    )
    parser.add_argument(
        '-m', '--mode', choices=['rtu', 'tcp'], default='rtu',
        help='Communication mode: rtu (serial) or tcp (network). Default: rtu',
    )
    parser.add_argument(
        '-D', '--data', type=parse_data_point, action='append', required=True,
        help=('Data point as FC:ADDRESS:VALUE[:TYPE] '
              '(FC: 1=Coils, 2=Discrete, 3=Holding, 4=Input; '
              'TYPE: float32, int16, uint16, int32, uint32)'),
    )
    def _valid_unit_id(val):
        i = int(val)
        if i < 1 or i > 247:
            raise argparse.ArgumentTypeError(
                f"Unit ID must be 1-247 (got {i})")
        return i

    parser.add_argument(
        '-i', '--id', type=_valid_unit_id, default=69,
        metavar='ID',
        help='Slave/Unit ID, 1-247 (default: 69)',
    )

    # --- RTU (serial) specific settings ---
    group_rtu = parser.add_argument_group('RTU (Serial) Settings')
    group_rtu.add_argument(
        '-S', '--port', default='/dev/ttyUSB0',
        help='Serial port path (default: /dev/ttyUSB0)',
    )
    group_rtu.add_argument(
        '-b', '--baudrate', type=int, default=19200,
        help='Baud rate (default: 19200)',
    )
    group_rtu.add_argument(
        '-P', '--parity', choices=['N', 'E', 'O'], default='N',
        help='Parity: N=None, E=Even, O=Odd (default: N)',
    )
    group_rtu.add_argument(
        '-d', '--bytesize', type=int, choices=[7, 8], default=8,
        help='Data bits per byte (default: 8)',
    )
    group_rtu.add_argument(
        '-s', '--stopbits', type=int, choices=[1, 2], default=1,
        help='Stop bits (default: 1)',
    )

    # --- TCP (network) specific settings ---
    group_tcp = parser.add_argument_group('TCP (Network) Settings')
    group_tcp.add_argument(
        '-H', '--host', default='0.0.0.0',
        help='Network interface to bind to (default: 0.0.0.0 = all interfaces)',
    )
    group_tcp.add_argument(
        '-p', '--tcp-port', type=int, default=5020,
        help='TCP port to listen on (default: 5020)',
    )

    # If no arguments at all, print help and exit
    if len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        sys.exit(1)

    # Parse and act on the arguments
    args = parser.parse_args()
    if args.quiet:
        QUIET = True
    run_slave(args)
