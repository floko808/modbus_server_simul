# Changelog

All notable changes to the Modbus Server Simulator are documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.0.3] - 2026-06-25

### Added
- `THIRD_PARTY_LICENSES` file with full license texts for all bundled dependencies
  (pymodbus, pyserial, Python standard library) for license compliance.

## [0.0.2] - 2026-06-19

### Added
- **CLI data type support** — the `-D` flag now accepts an optional type specifier: `-D FC:ADDRESS:VALUE[:TYPE]`. Supported types for FC 3/4: `float32` (default), `int16`, `uint16`, `int32`, `uint32`. Backward compatible — omitting the type defaults to `float32`.
- **Overlap detection** — both CLI and GUI now detect and reject overlapping address ranges within the same function code.
- **Thread-safe live register updates** — GUI live editing uses a lock to prevent torn reads when updating multi-register values (Float32, Int32, UInt32).
- **Log size limit** — GUI log panel is capped at 5000 lines to prevent unbounded memory growth.

### Fixed
- **CLI input validation** — Unit ID is now validated to the Modbus range (1–247). Addresses must be non-negative. Non-numeric FC and address values produce clear error messages instead of tracebacks.
- **GUI validation feedback** — inline editing now shows error dialogs when address or value validation fails, instead of silently discarding the edit.
- **Partial register write prevention** — live updates now verify all registers fit in the data block before writing any, preventing corrupted half-written values.
- **Server stop race condition** — `ServerRunner.stop()` now waits for the asyncio loop to start before attempting shutdown, preventing silent failures on rapid start/stop.
- **Native pymodbus DataTypes** — switched from manually packing values into `DataType.UINT16` with `count=len(payload)` to using pymodbus's native data types (`DataType.FLOAT32`, `DataType.INT16`, etc.) with `count=1`. The old approach caused pymodbus to reject valid contiguous register entries.

### Removed
- Removed reference to `calc_modbus_crc.py` from README (file did not exist in the project).

## [0.0.1] - 2026-06-18

First release of the Modbus Server Simulator.

### Added
- **CLI simulator** (`modbus_server_simul.py`) supporting RTU (serial) and TCP (network) modes.
- **GUI application** (`modbus_server_simul_gui.py`) built with tkinter.
  - Server configuration panel with RTU/TCP mode selection, Unit ID, serial port settings (port, baudrate, parity, data bits, stop bits), and TCP settings (host, port).
  - Data points table with columns: Function Code, Data Type, Address, Value.
  - Inline cell editing via double-click — text entries for numeric values, dropdown selectors for FC, Data Type, and boolean coil/discrete values.
  - Live value editing while the server is running — changes are pushed to the in-memory registers immediately; Modbus clients see updates on the next read.
  - CSV import — bulk-load data points from a CSV file with flexible FC naming (`1`, `FC1`, `FC1 - Coils`), optional header row, and 3- or 4-column formats.
  - CSV export — save all configured data points to a CSV file.
  - Start/Stop server controls with live status indicator.
  - Timestamped log panel showing PDU traffic and server events, with Clear Log button.
  - Configuration widgets are locked while the server is running to prevent invalid changes.
  - Graceful shutdown on window close.
- **All four primary Modbus function codes**: FC 1 (Read Coils), FC 2 (Read Discrete Inputs), FC 3 (Read Holding Registers), FC 4 (Read Input Registers).
- **Multiple data types** for FC 3/4 registers: Float32, Int16, UInt16, Int32, UInt32.
- **Windows executable** built via Wine + PyInstaller with a custom banana pixel-art icon.
- **Linux executable** built with PyInstaller.
- `calc_modbus_crc.py` — standalone Modbus CRC-16 calculator utility.
- Sample CSV file (`example_data.csv`) included in the project.
- `version.py` — single source of truth for the project version number.
- `CHANGELOG.md` — this file, tracking all releases and changes.
- `README.md` — comprehensive documentation covering CLI usage, GUI features, CSV format, build instructions, and project structure.
- `setup_venv.sh` — virtual environment setup script.
- BSD 3-Clause License with use-at-your-own-risk disclaimer.
- Code comments throughout all source files for readability.
