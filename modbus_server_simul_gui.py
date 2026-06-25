#!/usr/bin/env python3
# Version: 0.0.3
# Copyright (c) 2026, Fabio Barros. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause
# USE AT YOUR OWN RISK — see LICENSE file for full terms.
"""
Modbus Server Simulator — GUI version using tkinter.

Provides a graphical interface for configuring and running a Modbus server
simulator in either RTU (serial) or TCP (network) mode with support for
all four primary function codes (FC1–FC4).

Supports live editing of values while the server is running and
multiple data types: Float32, Int16, UInt16, Int32, UInt32.
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import asyncio
import struct
import queue
import platform
import csv
import os
import time
from datetime import datetime

from version import __version__
from pymodbus.server import ModbusTcpServer, ModbusSerialServer
from pymodbus.simulator import SimDevice, SimData
from pymodbus.simulator.simdata import DataType
from pymodbus.pdu import ModbusPDU


# ---------------------------------------------------------------------------
# Data-type definitions — maps label to (struct format, register count, pymodbus DataType)
# ---------------------------------------------------------------------------
DATA_TYPES = {
    "Float32":  (">f",  2, DataType.FLOAT32),
    "Int16":    (">h",  1, DataType.INT16),
    "UInt16":   (">H",  1, DataType.UINT16),
    "Int32":    (">i",  2, DataType.INT32),
    "UInt32":   (">I",  2, DataType.UINT32),
}

BOOL_FCS = {1, 2}

MAX_LOG_LINES = 5000


# ---------------------------------------------------------------------------
# Encoding / decoding helpers
# ---------------------------------------------------------------------------
def value_to_registers(value_str, dtype):
    """Convert a value string into a list of 16-bit register words."""
    fmt, _, _ = DATA_TYPES[dtype]
    if "f" in fmt:
        raw = float(value_str)
    else:
        raw = int(value_str)
    packed = struct.pack(fmt, raw)
    return [struct.unpack(">H", packed[i:i+2])[0] for i in range(0, len(packed), 2)]


def registers_to_value(regs, dtype):
    """Convert a list of 16-bit register words back into a display string."""
    fmt, _, _ = DATA_TYPES[dtype]
    raw = b"".join(struct.pack(">H", r) for r in regs)
    val = struct.unpack(fmt, raw)[0]
    if "f" in fmt:
        return f"{val:g}"
    return str(val)


def parse_native_value(value_str, dtype):
    """Parse a value string into its native Python type."""
    fmt, _, _ = DATA_TYPES[dtype]
    if "f" in fmt:
        return float(value_str)
    return int(value_str)


# ---------------------------------------------------------------------------
# ServerRunner — manages the Modbus server in a background thread
# ---------------------------------------------------------------------------
class ServerRunner:
    """
    Wraps a pymodbus server (TCP or Serial) and runs it in a dedicated
    daemon thread with its own asyncio event loop, so the GUI stays
    responsive.
    """

    def __init__(self):
        self._loop = None
        self._thread = None
        self._server = None
        self._error = None
        self._config = None
        self.register_lock = threading.Lock()

    def start(self, device, mode, trace_pdu=None, **kwargs):
        self._error = None
        self._config = {'device': device, 'mode': mode,
                        'trace_pdu': trace_pdu, **kwargs}
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    async def _serve(self):
        self._loop = asyncio.get_running_loop()
        cfg = self._config
        if cfg['mode'] == 'rtu':
            self._server = ModbusSerialServer(
                context=cfg['device'],
                port=cfg['port'],
                baudrate=cfg['baudrate'],
                parity=cfg['parity'],
                stopbits=cfg['stopbits'],
                bytesize=cfg['bytesize'],
                trace_pdu=cfg['trace_pdu'],
            )
        else:
            self._server = ModbusTcpServer(
                context=cfg['device'],
                address=(cfg['host'], cfg['tcp_port']),
                trace_pdu=cfg['trace_pdu'],
            )
        await self._server.serve_forever()

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self._error = str(exc)

    def stop(self):
        if self._thread and self._thread.is_alive():
            for _ in range(50):
                if self._loop and self._loop.is_running() and self._server:
                    break
                time.sleep(0.1)
            if self._server and self._loop and self._loop.is_running():
                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        self._server.shutdown(), self._loop)
                    fut.result(timeout=5)
                except Exception:
                    pass
        if self._thread:
            self._thread.join(timeout=3)
        self._loop = None
        self._thread = None
        self._server = None
        self._config = None

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def error(self):
        return self._error

    def get_runtime(self, unit_id):
        """Return the SimRuntime for the given unit ID (live register arrays)."""
        if not self._server:
            return None
        try:
            return self._server.context.devices.get(unit_id)
        except Exception:
            return None


# ---------------------------------------------------------------------------
# ModbusSlaveGUI — main application window
# ---------------------------------------------------------------------------
class ModbusSlaveGUI:

    FC_MAP = {
        "1": 1,
        "2": 2,
        "3": 3,
        "4": 4,
    }
    FC_LABELS = {1: "1", 2: "2", 3: "3", 4: "4"}
    # Accept various formats from CSV ("1", "FC1", "FC1 - Coils", etc.)
    FC_ALIASES = {
        "1": 1, "2": 2, "3": 3, "4": 4,
        "FC1": 1, "FC2": 2, "FC3": 3, "FC4": 4,
        "FC1 - Coils": 1, "FC2 - Discrete Inputs": 2,
        "FC3 - Holding Registers": 3, "FC4 - Input Registers": 4,
    }

    BAUD_RATES = ["9600", "19200", "38400", "57600", "115200"]

    def __init__(self, root):
        self.root = root
        self.root.title(f"Modbus Server Simulator v{__version__}")
        self.root.geometry("920x750")
        self.root.minsize(840, 680)

        self.server = ServerRunner()
        self.log_queue = queue.Queue()

        # Inline editor state
        self._edit_widget = None
        self._edit_saving = False

        # Treeview style
        style = ttk.Style()
        style.configure("Treeview", rowheight=28, font=("TkDefaultFont", 10))
        style.configure("Treeview.Heading", font=("TkDefaultFont", 10, "bold"))

        self._build_config_section()
        self._build_data_section()
        self._build_control_section()
        self._build_log_section()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_log()

    # ------------------------------------------------------------------
    # Section 1: Server Configuration
    # ------------------------------------------------------------------
    def _build_config_section(self):
        cfg = ttk.LabelFrame(self.root, text="Server Configuration", padding=10)
        cfg.pack(fill=tk.X, padx=10, pady=(10, 5))

        top_row = ttk.Frame(cfg)
        top_row.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(top_row, text="Mode:").pack(side=tk.LEFT, padx=(0, 5))
        self.mode_var = tk.StringVar(value="RTU")
        self.mode_cb = ttk.Combobox(
            top_row, textvariable=self.mode_var,
            values=["RTU", "TCP"], state="readonly", width=6)
        self.mode_cb.pack(side=tk.LEFT, padx=(0, 25))
        self.mode_cb.bind("<<ComboboxSelected>>", lambda _: self._toggle_mode())

        ttk.Label(top_row, text="Unit ID:").pack(side=tk.LEFT, padx=(0, 5))
        self.unit_id_var = tk.IntVar(value=69)
        self.unit_id_spin = ttk.Spinbox(
            top_row, from_=1, to=247,
            textvariable=self.unit_id_var, width=6)
        self.unit_id_spin.pack(side=tk.LEFT)

        # RTU
        self.rtu_frame = ttk.LabelFrame(cfg, text="RTU (Serial)", padding=5)
        self.rtu_frame.pack(fill=tk.X, pady=(0, 5))
        rtu_row = ttk.Frame(self.rtu_frame)
        rtu_row.pack(fill=tk.X)

        default_port = "COM1" if platform.system() == "Windows" else "/dev/ttyUSB0"
        self.rtu_widgets = []

        ttk.Label(rtu_row, text="Port:").pack(side=tk.LEFT, padx=(0, 3))
        self.serial_port_var = tk.StringVar(value=default_port)
        w = ttk.Entry(rtu_row, textvariable=self.serial_port_var, width=16)
        w.pack(side=tk.LEFT, padx=(0, 12)); self.rtu_widgets.append(("entry", w))

        ttk.Label(rtu_row, text="Baud:").pack(side=tk.LEFT, padx=(0, 3))
        self.baudrate_var = tk.StringVar(value="19200")
        w = ttk.Combobox(rtu_row, textvariable=self.baudrate_var,
                         values=self.BAUD_RATES, state="readonly", width=8)
        w.pack(side=tk.LEFT, padx=(0, 12)); self.rtu_widgets.append(("combo", w))

        ttk.Label(rtu_row, text="Parity:").pack(side=tk.LEFT, padx=(0, 3))
        self.parity_var = tk.StringVar(value="N")
        w = ttk.Combobox(rtu_row, textvariable=self.parity_var,
                         values=["N", "E", "O"], state="readonly", width=3)
        w.pack(side=tk.LEFT, padx=(0, 12)); self.rtu_widgets.append(("combo", w))

        ttk.Label(rtu_row, text="Data Bits:").pack(side=tk.LEFT, padx=(0, 3))
        self.bytesize_var = tk.StringVar(value="8")
        w = ttk.Combobox(rtu_row, textvariable=self.bytesize_var,
                         values=["7", "8"], state="readonly", width=3)
        w.pack(side=tk.LEFT, padx=(0, 12)); self.rtu_widgets.append(("combo", w))

        ttk.Label(rtu_row, text="Stop:").pack(side=tk.LEFT, padx=(0, 3))
        self.stopbits_var = tk.StringVar(value="1")
        w = ttk.Combobox(rtu_row, textvariable=self.stopbits_var,
                         values=["1", "2"], state="readonly", width=3)
        w.pack(side=tk.LEFT); self.rtu_widgets.append(("combo", w))

        # TCP
        self.tcp_frame = ttk.LabelFrame(cfg, text="TCP (Network)", padding=5)
        self.tcp_frame.pack(fill=tk.X)
        tcp_row = ttk.Frame(self.tcp_frame)
        tcp_row.pack(fill=tk.X)
        self.tcp_widgets = []

        ttk.Label(tcp_row, text="Host:").pack(side=tk.LEFT, padx=(0, 3))
        self.host_var = tk.StringVar(value="0.0.0.0")
        w = ttk.Entry(tcp_row, textvariable=self.host_var, width=16)
        w.pack(side=tk.LEFT, padx=(0, 12)); self.tcp_widgets.append(("entry", w))

        ttk.Label(tcp_row, text="Port:").pack(side=tk.LEFT, padx=(0, 3))
        self.tcp_port_var = tk.IntVar(value=5020)
        w = ttk.Spinbox(tcp_row, from_=1, to=65535,
                         textvariable=self.tcp_port_var, width=8)
        w.pack(side=tk.LEFT); self.tcp_widgets.append(("entry", w))

        self._toggle_mode()

    def _toggle_mode(self):
        is_rtu = self.mode_var.get() == "RTU"
        for wtype, widget in self.rtu_widgets:
            widget.configure(
                state=("readonly" if wtype == "combo" else "normal")
                if is_rtu else "disabled")
        for wtype, widget in self.tcp_widgets:
            widget.configure(
                state=("readonly" if wtype == "combo" else "normal")
                if not is_rtu else "disabled")

    # ------------------------------------------------------------------
    # Section 2: Data Points table
    # ------------------------------------------------------------------
    def _build_data_section(self):
        frame = ttk.LabelFrame(self.root, text="Data Points", padding=10)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        # Treeview
        tree_container = ttk.Frame(frame)
        tree_container.pack(fill=tk.BOTH, expand=True)

        columns = ("fc", "dtype", "address", "value")
        self.tree = ttk.Treeview(
            tree_container, columns=columns,
            show="headings", height=8, selectmode="extended")
        self.tree.heading("fc", text="FC")
        self.tree.heading("dtype", text="Data Type")
        self.tree.heading("address", text="Address")
        self.tree.heading("value", text="Value")
        self.tree.column("fc", width=50, minwidth=40, anchor=tk.CENTER)
        self.tree.column("dtype", width=110, minwidth=80, anchor=tk.CENTER)
        self.tree.column("address", width=100, minwidth=60, anchor=tk.CENTER)
        self.tree.column("value", width=160, minwidth=80, anchor=tk.CENTER)

        self.tree.tag_configure("even", background="#f0f0f0")
        self.tree.tag_configure("odd", background="#ffffff")

        tree_scroll = ttk.Scrollbar(
            tree_container, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Delete>", lambda _: self._remove_data_point())

        # Input row
        input_row = ttk.Frame(frame)
        input_row.pack(fill=tk.X, pady=(8, 0))

        ttk.Label(input_row, text="FC:").pack(side=tk.LEFT, padx=(0, 3))
        self.fc_var = tk.StringVar(value=list(self.FC_MAP.keys())[0])
        self.fc_cb = ttk.Combobox(
            input_row, textvariable=self.fc_var,
            values=list(self.FC_MAP.keys()), state="readonly", width=4)
        self.fc_cb.pack(side=tk.LEFT, padx=(0, 8))
        self.fc_cb.bind("<<ComboboxSelected>>", self._on_fc_input_change)

        ttk.Label(input_row, text="Type:").pack(side=tk.LEFT, padx=(0, 3))
        self.dtype_var = tk.StringVar(value="Float32")
        self.dtype_cb = ttk.Combobox(
            input_row, textvariable=self.dtype_var,
            values=list(DATA_TYPES.keys()), state="readonly", width=9)
        self.dtype_cb.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(input_row, text="Addr:").pack(side=tk.LEFT, padx=(0, 3))
        self.addr_var = tk.StringVar(value="0")
        self.addr_entry = ttk.Entry(input_row, textvariable=self.addr_var, width=7)
        self.addr_entry.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(input_row, text="Value:").pack(side=tk.LEFT, padx=(0, 3))
        self.val_var = tk.StringVar(value="0")
        self.val_entry = ttk.Entry(input_row, textvariable=self.val_var, width=12)
        self.val_entry.pack(side=tk.LEFT, padx=(0, 8))
        self.val_entry.bind("<Return>", lambda _: self._add_data_point())

        self.add_btn = ttk.Button(
            input_row, text="Add", command=self._add_data_point)
        self.add_btn.pack(side=tk.LEFT, padx=(0, 5))

        self.del_btn = ttk.Button(
            input_row, text="Remove", command=self._remove_data_point)
        self.del_btn.pack(side=tk.LEFT, padx=(0, 5))

        self.import_btn = ttk.Button(
            input_row, text="Import CSV", command=self._import_csv)
        self.import_btn.pack(side=tk.LEFT, padx=(0, 5))

        self.export_btn = ttk.Button(
            input_row, text="Export CSV", command=self._export_csv)
        self.export_btn.pack(side=tk.LEFT)

        self._on_fc_input_change()

    def _on_fc_input_change(self, event=None):
        fc = self.FC_MAP.get(self.fc_var.get(), 0)
        if fc in BOOL_FCS:
            self.dtype_var.set("Bit")
            self.dtype_cb.configure(state="disabled")
        else:
            if self.dtype_var.get() == "Bit":
                self.dtype_var.set("Float32")
            self.dtype_cb.configure(state="readonly")

    def _get_register_count(self, fc, dtype):
        """Return how many Modbus registers a data point occupies."""
        if fc in BOOL_FCS:
            return 1
        _, count, _ = DATA_TYPES[dtype]
        return count

    def _check_overlap(self, fc, address, dtype, exclude_item=None):
        """
        Check if a new data point overlaps any existing one in the tree.
        Returns an error message string or None if no overlap.
        """
        new_count = self._get_register_count(fc, dtype)
        new_range = range(address, address + new_count)
        for item_id in self.tree.get_children():
            if item_id == exclude_item:
                continue
            fc_label, ex_dtype, ex_addr_str, _ = self.tree.item(
                item_id, "values")
            ex_fc = self.FC_MAP.get(fc_label, 0)
            if ex_fc != fc:
                continue
            ex_addr = int(ex_addr_str)
            ex_count = self._get_register_count(ex_fc, ex_dtype)
            ex_range = range(ex_addr, ex_addr + ex_count)
            if new_range.start < ex_range.stop and ex_range.start < new_range.stop:
                return (f"FC{fc} address {address} (span {new_count}) "
                        f"overlaps with existing address {ex_addr} "
                        f"(span {ex_count}).")
        return None

    def _validate_value(self, value_str, fc, dtype):
        """Return an error message string or None if valid."""
        if fc in BOOL_FCS:
            if value_str not in ("0", "1"):
                return "Boolean FCs accept only 0 or 1."
            return None
        try:
            fmt, _, _ = DATA_TYPES[dtype]
            if "f" in fmt:
                float(value_str)
            else:
                v = int(value_str)
                if fmt == ">h" and not (-32768 <= v <= 32767):
                    return "Int16 range: -32768 to 32767."
                if fmt == ">H" and not (0 <= v <= 65535):
                    return "UInt16 range: 0 to 65535."
                if fmt == ">i" and not (-2147483648 <= v <= 2147483647):
                    return "Int32 range: -2147483648 to 2147483647."
                if fmt == ">I" and not (0 <= v <= 4294967295):
                    return "UInt32 range: 0 to 4294967295."
        except ValueError:
            return "Value must be a valid number."
        return None

    def _add_data_point(self):
        fc_label = self.fc_var.get()
        fc = self.FC_MAP.get(fc_label)

        try:
            address = int(self.addr_var.get())
            if address < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Input",
                                 "Address must be a non-negative integer.")
            return

        value_str = self.val_var.get().strip()
        dtype = "Bit" if fc in BOOL_FCS else self.dtype_var.get()

        err = self._validate_value(value_str, fc, dtype)
        if err:
            messagebox.showerror("Invalid Input", err)
            return

        overlap = self._check_overlap(fc, address, dtype)
        if overlap:
            messagebox.showerror("Address Overlap", overlap)
            return

        self.tree.insert("", tk.END, values=(fc_label, dtype, address, value_str))
        self._recolor_rows()
        self.val_var.set("0")
        self.addr_entry.focus_set()

    def _remove_data_point(self):
        self._cancel_edit()
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("No Selection",
                                "Select one or more rows to remove.")
            return
        for item in selected:
            self.tree.delete(item)
        self._recolor_rows()

    def _recolor_rows(self):
        for idx, item_id in enumerate(self.tree.get_children()):
            self.tree.item(item_id, tags=("even" if idx % 2 == 0 else "odd",))

    # ------------------------------------------------------------------
    # CSV import
    # ------------------------------------------------------------------
    def _import_csv(self):
        """
        Import data points from a CSV file.

        Expected columns (header row is optional):
            FC, Type, Address, Value

        FC accepts: 1, FC1, or "FC1 - Coils" (same for 2/3/4).
        Type accepts: Bit, Float32, Int16, UInt16, Int32, UInt32.
        For FC 1/2, Type can be omitted or set to "Bit".
        """
        path = filedialog.askopenfilename(
            title="Import CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return

        errors = []
        added = 0
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                reader = csv.reader(f)
                for line_num, row in enumerate(reader, start=1):
                    # Skip empty lines and header rows
                    if not row or all(c.strip() == "" for c in row):
                        continue
                    first = row[0].strip()
                    if first.lower() in ("fc", "function code", "function_code"):
                        continue

                    if len(row) < 3:
                        errors.append(f"Line {line_num}: need at least 3 columns")
                        continue

                    # Parse FC
                    fc_raw = first
                    fc_num = self.FC_ALIASES.get(fc_raw)
                    if fc_num is None:
                        errors.append(f"Line {line_num}: unknown FC '{fc_raw}'")
                        continue
                    fc_label = self.FC_LABELS[fc_num]

                    # Parse based on column count
                    if len(row) >= 4:
                        dtype_raw = row[1].strip()
                        addr_raw = row[2].strip()
                        val_raw = row[3].strip()
                    else:
                        # 3 columns: FC, Address, Value (dtype auto)
                        dtype_raw = ""
                        addr_raw = row[1].strip()
                        val_raw = row[2].strip()

                    # Resolve dtype
                    if fc_num in BOOL_FCS:
                        dtype = "Bit"
                    elif dtype_raw in DATA_TYPES:
                        dtype = dtype_raw
                    elif dtype_raw == "" or dtype_raw.lower() == "bit":
                        dtype = "Float32" if fc_num not in BOOL_FCS else "Bit"
                    else:
                        errors.append(
                            f"Line {line_num}: unknown type '{dtype_raw}'")
                        continue

                    # Validate address
                    try:
                        address = int(addr_raw)
                        if address < 0:
                            raise ValueError
                    except ValueError:
                        errors.append(f"Line {line_num}: bad address '{addr_raw}'")
                        continue

                    # Validate value
                    err = self._validate_value(val_raw, fc_num, dtype)
                    if err:
                        errors.append(f"Line {line_num}: {err}")
                        continue

                    self.tree.insert("", tk.END,
                                     values=(fc_label, dtype, address, val_raw))
                    added += 1

        except Exception as exc:
            messagebox.showerror("Import Error", f"Failed to read file:\n{exc}")
            return

        self._recolor_rows()

        msg = f"Imported {added} data point(s) from {os.path.basename(path)}."
        if errors:
            msg += f"\n\n{len(errors)} error(s):\n" + "\n".join(errors[:20])
        messagebox.showinfo("CSV Import", msg)
        self._log(f"CSV import: {added} rows from {os.path.basename(path)}")

    # ------------------------------------------------------------------
    # CSV export
    # ------------------------------------------------------------------
    def _export_csv(self):
        """Export all data points in the table to a CSV file."""
        children = self.tree.get_children()
        if not children:
            messagebox.showinfo("Nothing to Export",
                                "The data points table is empty.")
            return

        path = filedialog.asksaveasfilename(
            title="Export CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return

        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["FC", "Type", "Address", "Value"])
                for item_id in children:
                    fc_label, dtype, address, value = self.tree.item(
                        item_id, "values")
                    writer.writerow([fc_label, dtype, address, value])
        except Exception as exc:
            messagebox.showerror("Export Error",
                                 f"Failed to write file:\n{exc}")
            return

        count = len(children)
        messagebox.showinfo("CSV Export",
                            f"Exported {count} data point(s) to "
                            f"{os.path.basename(path)}.")
        self._log(f"CSV export: {count} rows to {os.path.basename(path)}")

    # ------------------------------------------------------------------
    # Inline cell editing — double-click to edit
    # ------------------------------------------------------------------
    def _cancel_edit(self):
        if self._edit_widget:
            try:
                self._edit_widget.destroy()
            except tk.TclError:
                pass
            self._edit_widget = None

    def _save_and_close_edit(self, item_id, col_idx, current_values,
                              var, fc, col_name):
        """
        Validate and save the inline editor value, then close the editor.
        Used by both Return and FocusOut so both paths save the data.
        """
        if self._edit_saving:
            return
        self._edit_saving = True

        try:
            new_val = var.get().strip()
            if col_name == "address":
                try:
                    addr = int(new_val)
                    if addr < 0:
                        raise ValueError
                except ValueError:
                    messagebox.showerror(
                        "Invalid Input",
                        "Address must be a non-negative integer.")
                    return
            elif col_name == "value":
                dtype = current_values[1]
                err = self._validate_value(new_val, fc, dtype)
                if err:
                    messagebox.showerror("Invalid Input", err)
                    return
                if self.server.is_running:
                    self._update_live_value(
                        fc, dtype, int(current_values[2]), new_val)
            current_values[col_idx] = new_val
            self.tree.item(item_id, values=current_values)
        finally:
            self._edit_saving = False
            self._cancel_edit()

    def _on_double_click(self, event):
        self._cancel_edit()

        item_id = self.tree.identify_row(event.y)
        col_id = self.tree.identify_column(event.x)
        if not item_id or not col_id:
            return

        col_idx = int(col_id.replace("#", "")) - 1
        col_name = ("fc", "dtype", "address", "value")[col_idx]
        current_values = list(self.tree.item(item_id, "values"))
        fc_label = current_values[0]
        fc = self.FC_MAP.get(fc_label, 0)

        # While server runs, only the Value column is editable
        if self.server.is_running and col_name != "value":
            return

        bbox = self.tree.bbox(item_id, col_id)
        if not bbox:
            return
        x, y, w, h = bbox

        # --- FC column: combobox ---
        if col_name == "fc":
            var = tk.StringVar(value=current_values[col_idx])
            editor = ttk.Combobox(
                self.tree, textvariable=var,
                values=list(self.FC_MAP.keys()), state="readonly")

            def on_fc_select(_e=None):
                new_label = var.get()
                new_fc = self.FC_MAP.get(new_label, 0)
                current_values[0] = new_label
                if new_fc in BOOL_FCS:
                    current_values[1] = "Bit"
                    if current_values[3] not in ("0", "1"):
                        current_values[3] = "0"
                elif current_values[1] == "Bit":
                    current_values[1] = "Float32"
                self.tree.item(item_id, values=current_values)
                self._cancel_edit()

            editor.bind("<<ComboboxSelected>>", on_fc_select)

        # --- Data Type column: combobox ---
        elif col_name == "dtype":
            if fc in BOOL_FCS:
                return
            var = tk.StringVar(value=current_values[col_idx])
            editor = ttk.Combobox(
                self.tree, textvariable=var,
                values=list(DATA_TYPES.keys()), state="readonly")

            def on_dtype_select(_e=None):
                current_values[col_idx] = var.get()
                self.tree.item(item_id, values=current_values)
                self._cancel_edit()

            editor.bind("<<ComboboxSelected>>", on_dtype_select)

        # --- Value column for boolean FCs: combobox with 0/1 ---
        elif col_name == "value" and fc in BOOL_FCS:
            var = tk.StringVar(value=current_values[col_idx])
            editor = ttk.Combobox(
                self.tree, textvariable=var,
                values=["0", "1"], state="readonly")

            def on_bool_select(_e=None):
                new_val = var.get()
                if self.server.is_running:
                    self._update_live_value(
                        fc, "Bit", int(current_values[2]), new_val)
                current_values[col_idx] = new_val
                self.tree.item(item_id, values=current_values)
                self._cancel_edit()

            editor.bind("<<ComboboxSelected>>", on_bool_select)

        # --- Address or Value (numeric FCs): text entry ---
        else:
            var = tk.StringVar(value=current_values[col_idx])
            editor = ttk.Entry(self.tree, textvariable=var)

            save = lambda _e=None: self._save_and_close_edit(
                item_id, col_idx, current_values, var, fc, col_name)
            editor.bind("<Return>", save)
            editor.bind("<FocusOut>", save)
            editor.bind("<Escape>", lambda _: self._cancel_edit())

        editor.place(x=x, y=y, width=w, height=h)
        editor.focus_set()
        if isinstance(editor, ttk.Entry):
            editor.select_range(0, tk.END)
        self._edit_widget = editor

    # ------------------------------------------------------------------
    # Live register update
    # ------------------------------------------------------------------
    def _update_live_value(self, fc, dtype, address, value_str):
        """
        Mutate the server's in-memory register array so the change
        takes effect immediately for Modbus clients.
        """
        runtime = self.server.get_runtime(self.unit_id_var.get())
        if not runtime:
            self._log(f"Live update FAILED: no runtime for unit "
                      f"{self.unit_id_var.get()}")
            return

        block_key = {1: "c", 2: "d", 3: "h", 4: "i"}.get(fc)
        if not block_key:
            return

        block = runtime.block.get(block_key)
        if not block:
            self._log(f"Live update FAILED: no block '{block_key}'")
            return

        start_addr = block[0]
        values_list = block[2]

        with self.server.register_lock:
            if fc in BOOL_FCS:
                reg_offset = address // 16 - start_addr
                bit_pos = address % 16
                if reg_offset < 0 or reg_offset >= len(values_list):
                    self._log(
                        f"Live update FAILED: addr {address} out of range")
                    return
                if int(value_str):
                    values_list[reg_offset] |= (1 << bit_pos)
                else:
                    values_list[reg_offset] &= ~(1 << bit_pos)
                self._log(f"Live update: FC{fc} addr {address} = {value_str}")
            else:
                regs = value_to_registers(value_str, dtype)
                idx = address - start_addr
                for i, reg_val in enumerate(regs):
                    pos = idx + i
                    if pos < 0 or pos >= len(values_list):
                        self._log(
                            f"Live update FAILED: addr {address} + offset "
                            f"{i} out of range (need {len(regs)} registers)")
                        return
                for i, reg_val in enumerate(regs):
                    values_list[idx + i] = reg_val
                self._log(
                    f"Live update: FC{fc} addr {address} = {value_str} "
                    f"({dtype}) -> {[hex(r) for r in regs]}")

    # ------------------------------------------------------------------
    # Section 3: Controls
    # ------------------------------------------------------------------
    def _build_control_section(self):
        frame = ttk.Frame(self.root, padding=(10, 5))
        frame.pack(fill=tk.X)

        self.start_btn = ttk.Button(
            frame, text="Start Server", command=self._start_server)
        self.start_btn.pack(side=tk.LEFT, padx=(0, 5))

        self.stop_btn = ttk.Button(
            frame, text="Stop Server", command=self._stop_server,
            state="disabled")
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 20))

        ttk.Label(frame, text="Status:").pack(side=tk.LEFT, padx=(0, 5))
        self.status_var = tk.StringVar(value="Stopped")
        self.status_label = ttk.Label(
            frame, textvariable=self.status_var, foreground="red",
            font=("TkDefaultFont", 10, "bold"))
        self.status_label.pack(side=tk.LEFT)

    # ------------------------------------------------------------------
    # Section 4: Log
    # ------------------------------------------------------------------
    def _build_log_section(self):
        frame = ttk.LabelFrame(self.root, text="Log", padding=5)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(5, 10))

        log_container = ttk.Frame(frame)
        log_container.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(
            log_container, height=6, state=tk.DISABLED,
            wrap=tk.WORD, font=("Consolas", 9))
        log_scroll = ttk.Scrollbar(
            log_container, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(5, 0))
        ttk.Button(btn_frame, text="Clear Log",
                   command=self._clear_log).pack(side=tk.RIGHT)

    def _clear_log(self):
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _log(self, msg):
        self.log_queue.put(msg)

    def _poll_log(self):
        while not self.log_queue.empty():
            msg = self.log_queue.get_nowait()
            self.log_text.configure(state=tk.NORMAL)
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_text.insert(tk.END, f"{timestamp}  {msg}\n")
            line_count = int(self.log_text.index("end-1c").split(".")[0])
            if line_count > MAX_LOG_LINES:
                self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)

        if self.status_var.get() == "Running" and not self.server.is_running:
            error_msg = self.server.error or "Unknown error"
            self._log(f"SERVER CRASHED: {error_msg}")
            self._set_stopped_state()

        self.root.after(100, self._poll_log)

    # ------------------------------------------------------------------
    # PDU trace handler
    # ------------------------------------------------------------------
    def _trace_pdu(self, is_request, pdu):
        if not is_request:
            address = getattr(pdu, 'address', '?')
            self._log(f"FC {pdu.function_code}  address {address}")
        else:
            self._log(f"TX: {pdu.encode().hex()}")
        return pdu

    # ------------------------------------------------------------------
    # Device builder
    # ------------------------------------------------------------------
    def _build_device(self):
        coils, discrete, holding, inputs = [], [], [], []

        for item_id in self.tree.get_children():
            fc_label, dtype, addr_str, val_str = self.tree.item(
                item_id, "values")
            fc = self.FC_MAP[fc_label]
            address = int(addr_str)

            if fc == 1:
                coils.append(SimData(
                    address=address, count=1,
                    values=bool(int(val_str)), datatype=DataType.BITS))
            elif fc == 2:
                discrete.append(SimData(
                    address=address, count=1,
                    values=bool(int(val_str)), datatype=DataType.BITS))
            elif fc in (3, 4):
                _, _, pymodbus_dtype = DATA_TYPES[dtype]
                native_val = parse_native_value(val_str, dtype)
                entry = SimData(address=address, count=1,
                                values=native_val, datatype=pymodbus_dtype)
                (holding if fc == 3 else inputs).append(entry)

        if not coils:
            coils.append(SimData(address=0, count=1, values=False,
                                 datatype=DataType.BITS))
        if not discrete:
            discrete.append(SimData(address=0, count=1, values=False,
                                     datatype=DataType.BITS))
        if not holding:
            holding.append(SimData(address=0, count=1, values=0,
                                    datatype=DataType.UINT16))
        if not inputs:
            inputs.append(SimData(address=0, count=1, values=0,
                                   datatype=DataType.UINT16))

        return SimDevice(
            id=self.unit_id_var.get(),
            simdata=(coils, discrete, holding, inputs))

    # ------------------------------------------------------------------
    # Server start / stop
    # ------------------------------------------------------------------
    def _start_server(self):
        if self.server.is_running:
            return
        if not self.tree.get_children():
            messagebox.showwarning("No Data Points",
                                   "Add at least one data point first.")
            return
        try:
            device = self._build_device()
        except Exception as exc:
            messagebox.showerror("Device Error",
                                 f"Failed to build device:\n{exc}")
            return

        mode = self.mode_var.get().lower()
        try:
            if mode == "rtu":
                self.server.start(
                    device, mode, trace_pdu=self._trace_pdu,
                    port=self.serial_port_var.get(),
                    baudrate=int(self.baudrate_var.get()),
                    parity=self.parity_var.get(),
                    stopbits=int(self.stopbits_var.get()),
                    bytesize=int(self.bytesize_var.get()))
                self._log(
                    f"Server started — RTU on {self.serial_port_var.get()} "
                    f"({self.baudrate_var.get()}-{self.bytesize_var.get()}"
                    f"{self.parity_var.get()}{self.stopbits_var.get()})  "
                    f"Unit ID {self.unit_id_var.get()}")
            else:
                self.server.start(
                    device, mode, trace_pdu=self._trace_pdu,
                    host=self.host_var.get(),
                    tcp_port=self.tcp_port_var.get())
                self._log(
                    f"Server started — TCP on "
                    f"{self.host_var.get()}:{self.tcp_port_var.get()}  "
                    f"Unit ID {self.unit_id_var.get()}")
        except Exception as exc:
            messagebox.showerror("Start Error",
                                 f"Failed to start server:\n{exc}")
            return
        self._set_running_state()

    def _stop_server(self):
        self._cancel_edit()
        self.server.stop()
        self._log("Server stopped.")
        self._set_stopped_state()

    # ------------------------------------------------------------------
    # UI state management
    # ------------------------------------------------------------------
    def _set_running_state(self):
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("Running")
        self.status_label.configure(foreground="green")
        self._set_config_enabled(False)

    def _set_stopped_state(self):
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.status_var.set("Stopped")
        self.status_label.configure(foreground="red")
        self._set_config_enabled(True)

    def _set_config_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        self.mode_cb.configure(state="readonly" if enabled else "disabled")
        self.unit_id_spin.configure(state=state)

        is_rtu = self.mode_var.get() == "RTU"
        for wtype, widget in self.rtu_widgets:
            if not enabled:
                widget.configure(state="disabled")
            else:
                widget.configure(
                    state="readonly" if wtype == "combo" and is_rtu
                    else ("normal" if is_rtu else "disabled"))
        for wtype, widget in self.tcp_widgets:
            if not enabled:
                widget.configure(state="disabled")
            else:
                widget.configure(
                    state="readonly" if wtype == "combo" and not is_rtu
                    else ("normal" if not is_rtu else "disabled"))

        self.fc_cb.configure(state="readonly" if enabled else "disabled")
        fc = self.FC_MAP.get(self.fc_var.get(), 0)
        self.dtype_cb.configure(
            state=("readonly" if enabled and fc not in BOOL_FCS
                   else "disabled"))
        self.addr_entry.configure(state=state)
        self.val_entry.configure(state=state)
        self.add_btn.configure(state=state)
        self.del_btn.configure(state=state)
        self.import_btn.configure(state=state)
        self.export_btn.configure(state=state)

    # ------------------------------------------------------------------
    # Window close
    # ------------------------------------------------------------------
    def _on_close(self):
        if self.server.is_running:
            self.server.stop()
        self.root.destroy()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main():
    root = tk.Tk()
    ModbusSlaveGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
