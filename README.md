# Modbus RTU Universal Tool
### Analyzer · Master · Slave · Smart Bridge

A professional Python + CustomTkinter desktop application for monitoring, simulating,
and transparently relaying Modbus RTU traffic over serial (COM) ports.

---

## Features

| Mode | Description |
|------|-------------|
| **Master** | Poll slave devices using FC03 (Read Holding Registers). Cycles through all readable registers from the JSON map. |
| **Slave** | Emulate a Modbus RTU slave device. Register values can be edited in real time from the Register Map tab. |
| **Analyzer** | Passive sniffer — listens on one port, decodes and displays all traffic without transmitting. |
| **Analyzer + Bridge** | Transparent bidirectional relay between two COM ports. Forward priority before GUI processing to avoid industrial timeouts. |

Additional capabilities:
- CRC-16 Modbus validation on every frame
- Color-coded traffic log (blue = TX, green = RX, red = CRC error, amber = decoded value)
- JSON-driven register map with intelligent value decoding (FLOAT32, INT16, UINT16, BIT with mask…)
- Log save to `.txt`
- Compatible with virtual COM port pairs (com0com, VSPD, socat)

---

## Installation

```bash
# 1. Clone / extract the project folder
cd modbus_tool

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run
python main.py
```

Requires Python **3.10+** and a platform with Tkinter (Windows / Linux with `python3-tk` / macOS).

On Linux install Tkinter if needed:
```bash
sudo apt-get install python3-tk
```

---

## Quick Start

1. Launch `python main.py`
2. On the **Setup** tab, click **Sample** to load the built-in register map, or **Browse…** to load your own JSON.
3. Select your COM port(s) and verify baud/parity settings.
4. Choose an operation mode.
5. Click **▶ Start**.
6. Switch to the **Traffic Monitor** tab to see live frames.

---

## JSON Configuration Format

```json
[{
  "mbc": [
    { "Equipment": [{ "Name": "MyDevice", "Version": "1.0", ... }] },
    { "Connection": [{ "COM": "COM3", "BaudRate": 9600, "Parity": "None", "StopBits": 1, ... }] },
    { "ModBusMap": [
        { "Temperature": [
            { "Sensor1": [{ "sID": "1", "address": "0x0000", "format": "float",
                            "read": "Read_Holding_Register", "write": "notSupportedCommand",
                            "byteorder": "Endian_Big", "wordorder": "Endian_Little",
                            "factor": 1 }]}
        ]}
    ]}
  ]
}]
```

Supported formats: `float`, `int16`, `uint16`, `int32`, `uint32`, `bit`, `bool`

---

## Bridge Mode Wiring

```
[Master PC] ──── COM_A ────[Tool Port A]  ←→  [Tool Port B]──── COM_B ────[Slave Device]
                                │                      │
                           reads/logs              reads/logs
```

For testing on a single machine, create a virtual null-modem pair with **com0com** (Windows)
or `socat` (Linux):
```bash
socat PTY,link=/dev/ttyV0,rawer PTY,link=/dev/ttyV1,rawer
```

---

## File Structure

```
modbus_tool/
├── main.py              # Entry point
├── gui_app.py           # CustomTkinter GUI (3 tabs)
├── modbus_engine.py     # CRC, frame decode, Bridge/Analyzer/Master/Slave engines
├── config_manager.py    # JSON config parser, RegisterDefinition model
├── config_sample.json   # Full sample config matching the Esserts_mJumoT spec
└── requirements.txt
```

---

## License
MIT — free to use, modify, and distribute.
