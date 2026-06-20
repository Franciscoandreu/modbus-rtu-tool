# modbus-rtu-tool

Modbus RTU testing toolkit in Python/CustomTkinter — passive sniffer, active master, COM↔UDP/TCP bridge, and software slave with live register edit.

Desktop tool for inspecting, generating, and emulating **Modbus RTU** traffic over RS485/USB-VCP serial ports — or encapsulated over UDP/TCP. Built for debugging industrial devices without writing one-off scripts every time.

---

## Features

Four operating modes in a single window:

- **Sniffer** — passive RS485 bus listener that decodes Modbus RTU frames on the fly. When a frame matches a register in the loaded JSON config, the line is annotated inline as `[Category][Name][Value]` in yellow.
- **Master** — acts as a Modbus master, polling FC03 across every readable register in the JSON. Transport is selectable: serial RS485, UDP, or TCP (RTU frames carried verbatim, **not** standard Modbus-TCP with MBAP header).
- **Bridge** — transparent COM ↔ UDP/TCP gateway: a physical master on RS485 talks to a software slave over the network while the tool sniffs and decodes every frame in passing.
- **Slave** — emulates a Modbus device, responding to FC03/FC06/FC10 from an in-memory register bank built from the JSON. Live editor: double-click any value to push it into the bank with the correct byteorder / wordorder / factor packing.

Plus: auto-selection of the first free USB-VCP port (with chip info), CRC-16 validation with red-highlight on bad frames, alarm-only-when-active rule, log text filter, font size selector, pause / clear / save log.

Supported register formats: `float`, `int16`, `uint16`, `int32`, `uint32`, `bit` (with mask), `bool`.

---

## Installation

```bash
git clone https://github.com/Franciscoandreu/modbus-rtu-tool.git
cd modbus-rtu-tool
pip install -r requirements.txt
python main.py
```

Requires Python **3.10+** with Tkinter (bundled on Windows / macOS; on Debian/Ubuntu: `sudo apt-get install python3-tk`).

---

## Quick start

1. Launch `python main.py`.
2. Click **Browse…** to load your register-map JSON (or **Sample** for the built-in demo).
3. The Port dropdown auto-selects the first free USB-VCP and shows the chip ("Silicon Labs CP210x — free"). Verify Baud / Parity / Stop / Data.
4. Pick a mode:
   - **Sniffer** — just press Start; passive listening on the COM.
   - **Master** — choose Transport (Serial / UDP / TCP) and Poll interval; for UDP/TCP fill in Host/Port of the slave.
   - **Bridge** — pick UDP/TCP and the slave's Host/Port; the tool reads the master from the COM and forwards in both directions.
   - **Slave** — set Slave ID and Transport. For UDP/TCP, Host is the bind address (use `0.0.0.0` to accept remote masters). A live-edit window opens — double-click any value to update it.
5. Watch the log: TX in blue, RX in green, CRC errors in red, decoded values in yellow.

---

## JSON config format

```json
[{
  "mbc": [
    { "Equipment":  [{ "Name": "MyDevice", "Version": "1.0" }] },
    { "Connection": [{ "COM": "COM3", "BaudRate": 9600, "Parity": "None",
                       "Bytesize": 8, "StopBits": 1, "Timeout": 50 }] },
    { "ModBusMap": [
        { "Temperature": [
            { "Product": [{ "sID": "1", "address": "0x0000", "format": "int16",
                            "read": "Read_Holding_Register", "write": "notSupportedCommand",
                            "byteorder": "Endian_Big", "wordorder": "Endian_Little",
                            "factor": 1 }]}
        ]},
        { "Alarms": [
            { "Overtemp": [{ "sID": "1", "address": "0x001C", "format": "bit",
                             "read": "Read_Holding_Register", "mask": "0x0001" }]}
        ]}
    ]}
  ]
}]
```

Two example configs ship with the repo: `config_sample.json` (minimal) and the real-world device maps `Esserts_mJumoT.json` and `Hoyer_Hybrid_V03.json`.

Categories define the inline label prefix — alarms (`category == "Alarms"`) are special: they show up only when the bit is active (`1`) and are hidden when `0`.

---

## Architecture

```
main.py              # Entry point
gui_app.py           # CustomTkinter GUI (single window)
modbus_engine.py     # CRC, frame decode, Analyzer/Master/Bridge/Slave engines,
                     # SerialTransport / NetTransport / NetServerTransport
config_manager.py    # JSON parser, RegisterDefinition model
config_sample.json   # Demo config
```

Network transports carry **raw RTU frames with CRC intact** — this is *not* Modbus-TCP (no MBAP header). UDP is preferred where supported because each datagram is exactly one frame; TCP uses an inter-byte silence reader to reassemble the stream.

---

## License

MIT — free to use, modify, and distribute.
