# CLAUDE.md — Modbus RTU Universal Tool
> Este archivo es el contexto del proyecto para Claude Code.
> Léelo completo antes de modificar cualquier archivo.

---

## Objetivo del Proyecto

Aplicación de escritorio en **Python + CustomTkinter** para monitorización, simulación y
redirección de tráfico **Modbus RTU** sobre puertos serie (RS485/USB-VCP).

Caso de uso principal del usuario:
```
[Slave físico RS485] ── COM1 (USB-VCP) ── [Esta tool] ── TCP:52000 ── [Script Python master]
```

---

## Arquitectura — 5 archivos

```
modbus_tool/
├── main.py              # Punto de entrada — llama a gui_app.main()
├── gui_app.py           # GUI CustomTkinter — 4 pestañas
├── modbus_engine.py     # Lógica Modbus: CRC, decode, engines de comunicación
├── config_manager.py    # Parser JSON de configuración de registros
├── virtual_bridge.py    # Servidor TCP puro (COM1 ↔ socket TCP)
├── bridge.py            # Script cliente de ejemplo (master Python)
├── config_sample.json   # Config de ejemplo con 17 registros
├── Esserts_mJumoT.json  # Config real del usuario (COM11, 9600, slave ID=1)
└── requirements.txt     # customtkinter, pyserial, pymodbus
```

---

## GUI — 4 Pestañas

### ⚙ Setup
- Carga de archivo JSON de configuración
- Parámetros serie: Port A, Port B, Baudrate, Parity, Stop Bits, Data Bits, Timeout
- Selector de modo de operación (4 modos, ver abajo)
- Panel de estado/info con log de texto

### 📡 Traffic Monitor
- Log en tiempo real con colores:
  - **Azul** `[TX]` — peticiones del master
  - **Verde** `[RX]` — respuestas del slave
  - **Rojo** — frame con CRC error
  - **Ámbar** — valor decodificado del registro
- Botones: Pause, Clear, Save Log (.txt)
- Filtro por texto (hex, nombre de registro, dirección)

### 🗂 Register Map
- Treeview con todos los registros del JSON
- Columnas: Address HEX, Address Dec, Name, Category, Type, R/W, Value
- En modo Slave: doble clic en Value para editar el valor en tiempo real

### 🔌 Virtual COM
- Abre COM1 (serial real) y expone los bytes en bruto por TCP en localhost:52000
- **Sin RFC2217** — TCP puro, bytes Modbus RTU directos
- Muestra URL activa con botón copiar
- Log de actividad (conexiones, desconexiones)

---

## Modos de Operación

| Modo | Descripción | Puertos necesarios |
|------|-------------|-------------------|
| **Master** | La tool interroga esclavos (FC03 polling) | Port A |
| **Slave** | La tool emula un dispositivo Modbus | Port A |
| **Analyzer** | Sniffer pasivo, solo escucha | Port A |
| **Analyzer + Bridge** | Relay bidireccional transparente | Port A + Port B |

---

## Módulos Clave

### `modbus_engine.py`
- `crc16_modbus(data)` / `append_crc(data)` / `check_crc(data)`
- `decode_frame(raw, direction, port_tag)` → `ModbusFrame`
- `decode_register_value(data_bytes, fmt, byteorder, wordorder, factor, mask)`
  - Formatos: `float`, `int16`, `uint16`, `int32`, `uint32`, `bit`, `bool`
- `BridgeEngine` — 2 hilos, reenvío prioritario antes del callback GUI
- `AnalyzerEngine` — sniffer pasivo en 1 hilo
- `MasterEngine` — polling cíclico con lista de registros
- `SlaveEngine` — responde FC03/FC06/FC10, banco de registros editable

### `config_manager.py`
- `load_config(path)` / `load_config_from_string(json_str)` → `ProjectConfig`
- `ProjectConfig`: equipment, connection, registers (List[RegisterDefinition])
- `RegisterDefinition`: name, category, slave_id, address, fmt, read_fc, write_fc,
  byteorder, wordorder, factor, mask, current_value
- Parser robusto: maneja claves con espacios/colons (`"factor: "→"factor"`),
  direcciones con prefijo (`:0x0071`→`0x0071`), wordorder case-insensitive

### `virtual_bridge.py`
- `VirtualBridgeServer(real_serial, tcp_port, on_data, on_status)`
- TCP puro sin RFC2217 — bytes en bruto
- Un cliente a la vez (RS485 es half-duplex)
- Hilos `serial→tcp` y `tcp→serial` con reenvío prioritario
- `on_data(bytes, direction)` → callback para el Traffic Monitor
- `on_status(str)` → callback para el log de actividad

### `bridge.py` (script cliente de ejemplo)
- Socket TCP directo a `127.0.0.1:52000`
- CRC-16 propio (sin dependencias de pymodbus)
- Lee FC03 con timeout generoso (3s) y lectura acumulativa
- Muestra float32 en ambos word-orders (Little y Big)

---

## Formato JSON de Configuración

```json
[{
  "mbc": [
    { "Equipment": [{ "Name": "...", "Version": "...", "code": 21, "Tag": "..." }] },
    { "Connection": [{ "COM": "COM11", "BaudRate": 9600, "Parity": "None",
                       "Bytesize": 8, "StopBits": 1, "Timeout": 50 }] },
    { "ModBusMap": [
        { "Temperature": [
            { "Product": [{ "sID": "1", "address": "0x0071", "format": "float",
                            "read": "Read_Holding_Register", "write": "notSupportedCommand",
                            "byteorder": "Endian_Big", "wordorder": "Endian_Little",
                            "factor": 1 }]}
        ]},
        { "Alarms": [
            { "Overtemperature": [{ "sID": "1", "address": "0x0071", "format": "bit",
                                    "read": "Read_Holding_Register", "mask": "0x1000" }]}
        ]}
    ]}
  ]
}]
```

**Quirks conocidos del JSON del usuario:**
- Claves con espacios: `"factor: "`, `"timeout: "` → el parser los limpia automáticamente
- Direcciones con prefijo: `":0x0071"` → el parser elimina el `:` inicial
- `wordorder: "Endian_LITTLE"` (mayúsculas mixtas) → comparación case-insensitive

---

## Estado Actual y Problemas Conocidos

### ✅ Funcionando
- GUI completa con 4 pestañas
- Carga de JSON (incluido el formato real del usuario)
- Virtual COM: servidor TCP puro en localhost:52000
- bridge.py conecta y envía peticiones Modbus RTU
- CRC-16 correcto

### ⚠ Pendiente / En investigación
- **Sin respuesta del slave**: el bridge.py envía TX correctamente pero recibe
  `00 00 00` o nada. Causa probable: el dispositivo RS485 físico no está respondiendo
  o el timing de COM1 necesita ajuste (el driver USB-VCP puede estar cerrándose)
- **`serial→tcp thread terminado` en bucle**: indica que COM1 se cierra o el
  cliente TCP se desconecta antes de recibir la respuesta
- El label URL en Virtual COM sigue mostrando `rfc2217://...` — debería decir
  `tcp://127.0.0.1:52000` o `socket://127.0.0.1:52000`

### 🔧 Mejoras pendientes posibles
- Detector de baudrate automático
- Test de loopback para verificar COM1 sin slave físico
- Soporte para FC01 (Read Coils), FC02 (Read Discrete Inputs)
- Exportar Register Map a CSV
- Configuración de inter-frame gap ajustable

---

## Dependencias

```
customtkinter>=5.2.0   # GUI
pyserial>=3.5          # Serial + TCP socket URL handler
pymodbus>=3.5.0        # (instalado pero bridge.py no lo usa — usa socket directo)
```

Instalar:
```bash
pip install customtkinter pyserial pymodbus
# o
pip install -r requirements.txt
```

Ejecutar:
```bash
python main.py
```

---

## Decisiones de Diseño Importantes

1. **TCP puro en lugar de RFC2217**: pyserial RFC2217 client/server tenía problemas
   de handshake (`Remote does not seem to support RFC2217`). Se reemplazó por
   socket TCP en bruto — más simple y compatible con cualquier código Python.

2. **Reenvío prioritario en Bridge**: en `BridgeEngine` y `VirtualBridgeServer`,
   los bytes se reenvían al destino ANTES de notificar a la GUI, para evitar
   latencias que causen timeouts en dispositivos industriales.

3. **CRC en bridge.py sin pymodbus**: pymodbus 3.x cambió la API (`slave=` →
   `unit=`, luego eliminado), causando errores. El bridge.py usa CRC propio con
   socket directo, sin dependencias problemáticas.

4. **Un solo cliente TCP a la vez**: RS485 es half-duplex, no tiene sentido
   permitir múltiples masters simultáneos.

5. **Parser JSON robusto**: el JSON real del usuario tiene claves malformadas
   (`"factor: "` con espacio y dos puntos). El parser las normaliza en lugar de
   fallar, para ser compatible con el firmware C existente del cliente.
