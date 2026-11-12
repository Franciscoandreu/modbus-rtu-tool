# CLAUDE.md — Modbus RTU Tool
> Este archivo es el contexto del proyecto para Claude Code.
> Léelo completo antes de modificar cualquier archivo.

---

## Objetivo del Proyecto

Aplicación de escritorio en **Python + CustomTkinter** para monitorización
y polling de tráfico **Modbus RTU** sobre puertos serie (RS485/USB-VCP).

Casos de uso:
```
[Slave físico RS485] ── COM (USB-VCP) ── [Esta tool] ── log en pantalla
[Master físico RS485] ── COM ── [Esta tool] ── UDP/TCP ── [Slave software]   (Bridge)
[Master cualquiera] ── Serial/UDP/TCP ── [Esta tool actuando como slave]     (Slave)
```

La tool tiene cuatro modos:
- **Sniffer**: escucha pasiva del bus, identifica frames y registros.
- **Master**: hace polling activo a un slave usando la lista de registros del JSON.
- **Bridge**: encapsula el RTU del COM dentro de UDP/TCP hacia un slave software
  (y viceversa), sniffeando todo en paralelo. UDP es el transporte preferido
  (1 datagrama = 1 frame, sin problemas de framing).
- **Slave**: la tool emula un slave Modbus. Responde a **FC01/FC02/FC03/FC04/
  FC05/FC06/FC0F/FC10** usando **cuatro bancos** en memoria (uno por espacio de
  datos) construidos desde el JSON. Editable en vivo en el panel lateral (doble
  clic en `Value`). Transporte: Serial / UDP / TCP (server-side: bind+listen).

---

## Arquitectura — 4 archivos

```
modbus_tool/
├── main.py              # Punto de entrada — llama a gui_app.main()
├── gui_app.py           # GUI CustomTkinter — ventana única, sin tabs
├── modbus_engine.py     # CRC, decode_frame, AnalyzerEngine, MasterEngine
├── config_manager.py    # Parser JSON de configuración de registros
├── config_sample.json   # Config de ejemplo
├── Esserts_mJumoT.json  # Config real del usuario (COM11, 9600, slave ID=1)
├── Hoyer_Hybrid_V03.json        # Hoyer Hybrid 1.1 (sID 15)
├── GFlex2Agitator.json          # Loebbe GFlex 2 stirrers, mbet 23 (sID 15)
├── GFlexDualStirrer.json        # Igual que el anterior + setpoint ranges (test)
├── NTTank_THS_E30.json          # NTTank THS E30
├── HCT_TEST.json        # Config universal de test (esquema HCT, ver abajo)
└── requirements.txt     # customtkinter, pyserial
```

---

## GUI — Ventana única

Layout vertical, todo visible a la vez:

1. **Header** — título + indicador de estado (`● Idle` / `● Running [Mode] [Port]`).
2. **Controls panel**:
   - Fila 0: archivo de configuración (`Browse…` / `Sample`).
   - Fila 1: Port + Baud + Parity + Stop + Data + Timeout(ms).
     Al arrancar la app, Port se inicializa con el **primer USB-VCP libre**
     (detección por `vid != None`); a la derecha del dropdown se muestra
     el chip detectado (ej. `Silicon Labs CP210x — free`) y si está
     libre o `busy`. Se refresca al cambiar de puerto o pulsar `↺`.
   - Fila 2: radio buttons Sniffer/Master + (Poll(s) si Master) + `▶ Start` / `■ Stop`.
3. **Toolbar**: `⏸ Pause` · `🗑 Clear` · `💾 Save Log` · filtro de texto · selector de tamaño de fuente del log · contador de frames.

En **modo Master** aparece además `Poll(s):` y un selector `Trans:` con
opciones `Serial / UDP / TCP`. Si eliges UDP o TCP aparecen también `Host:` y
`Port:` (con default `127.0.0.1:5020`).

En **modo Bridge** aparecen `Trans:` (UDP/TCP), `Host:` y `Port:`. Comparte
las mismas StringVars que Master (los valores persisten al cambiar de modo).

En **modo Slave** aparece `Slave ID:` (default 1) más el mismo `Trans:` con
`Serial / UDP / TCP`. Para Serial usa el COM seleccionado; para UDP/TCP el
`Host:` es la dirección de bind (`0.0.0.0` para aceptar de fuera). Al pulsar
Start se monta **`SlaveRegisterEditor`** como **panel embebido** (CTkFrame)
que ocupa la **mitad derecha** del área del log (50/50 vía `grid` con
`uniform="half"`; el botón `📋 Editor` lo oculta/muestra). Edición **inline
sin popups**: doble clic en `Value` superpone un `tk.Entry` sobre la celda —
Enter aplica, Esc cancela, los errores salen en la línea de estado del panel.
Usa `encode_register_value` para empacar correctamente por `fmt` +
`byteorder` + `wordorder` + `factor`. `bit` hace read-modify-write usando
`mask`. Las filas **leídas** por el master quedan con **fondo verde fijo**;
las que reciben un **comando de escritura** (FC05/06/15/16) quedan con
**fondo rojo fijo** (el rojo es prioritario: lecturas posteriores no lo
borran). Columna **`Accepted`** (junto a `Value`): rango de valores aceptados en
unidades de display, con prioridad por bound:
`setpoint_range_min`/`setpoint_range_max` del JSON de config (ya en
unidades de display) > `limits` (raw ×`factor`) > rango natural del
formato (int16 → `-3276.8 … 3276.7` con factor 0.1; bit → `0 / 1`;
float → `float`). La edición manual valida contra ese rango y rechaza
con aviso en la línea de estado. Columnas **`Reads`** y
**`Writes`** cuentan las consultas por tipo. Solo cuentan las peticiones (direction
`TX`) — los ecos de respuesta de escritura no se doble-cuentan
(`mark_read` en `SlaveRegisterEditor`). La tabla se lista **ordenada por
dirección** (no por categoría del JSON); el iid de cada fila sigue siendo
el índice del registro en la config. Columna **`Connect`** (la última):
`NC` = sin conexión, o direcciones hex separadas por coma (`0x0064,0x0065`)
— cuando el registro cambia (escritura del master o edición manual) sus
palabras del banco se copian a los registros conectados y sus celdas
`Value` se re-decodifican. Propagación de **un solo nivel** (las conexiones
del destino no se siguen — sin bucles). Al conectar se propaga
inmediatamente el valor actual.

**Valores iniciales y simulación**: los bancos ya no arrancan a 0. Cada
registro numérico empieza en el **punto medio** de `sim_range` (el rango
`Accepted`; si solo hay rango de tipo se descarta la mitad negativa —si no, el
medio volvería a ser 0— y un float sin límites usa `0…100`). Bits, bools,
coils/discretos, categoría `Alarms` y las palabras que contienen filas `bit`
(palabras de estado) quedan a 0, así no salta ninguna alarma sola. El switch
**`Simular`** de la cabecera del panel (persistido en la sesión como
`slave_sim`, activo por defecto) hace cada 1 s un *random walk* (±2 % del
rango, mínimo una cuenta raw) de los registros numéricos **de solo lectura**.
No se tocan: los escribibles (setpoints, que mantienen su valor hasta que el
master los escribe), las filas escritas por el master (rojas), las editadas a
mano (`_pinned_rows`) ni los destinos de una conexión.

Los registros **locales** (`is_local`, con `source`) se listan con `(fuente)`
en la columna Address en vez de `0x0000`, no se pueden editar ni conectar, no
entran en los bancos del slave (`_build_slave_banks`) ni en el polling de
Master, y nunca se marcan como leídos/escritos por el master.

La tabla se agrupa por **espacio de datos** (holding → input → coil → discrete,
locales al final) y dentro de cada uno por dirección. Las direcciones que no son
holding llevan prefijo: `I:0x0064` (input), `C:0x00C8` (coil), `D:0x012C`
(discrete). Editar una fila de coil/discrete escribe el bit en su banco, y una
petición solo marca/cuenta los registros de **su** espacio (un FC01 a 200 no
toca el holding 200).

**Persistencia de sesión**: `session_state.json` (junto a la tool, en
`.gitignore`; ruta overridable con env `MODBUS_TOOL_SESSION`). Se guarda con
debounce de 400 ms cada vez que cambia cualquier control (trace sobre las
StringVars) y con flush final en `on_closing`. Contiene: ruta del JSON de
config cargado, todos los parámetros de UI (port, baud, parity, stop, data,
timeout, mode, poll, slave_id, net host/port/transport, font size) y las
conexiones entre registros (clave estable `"addr_hex|name"` → lista de hex).
Al arrancar se restaura todo: config recargada, controles, y el editor Slave
re-aplica las conexiones válidas al montarse.
4. **Log de tráfico** (área grande). Líneas con colores:
   - **Azul** `[TX]` — peticiones (corto / con address explícito)
   - **Verde** `[RX]` — respuestas (largo / con data_bytes)
   - **Rojo** — frame con CRC error
   - **Amarillo** — anotación inline `[name][value]` cuando se reconoce el registro

Formato de línea:
```
[12:34:56.789] [RX] 01 03 04 41 66 33 33 6B A2  [Temperature][Product][230.4]
```

Formato de las anotaciones inline: **`[Category][Name][Value]`**.
Las categorías típicas en el JSON del usuario son `Temperature`, `Setpoints`,
`Counters`, `Variables`, `DIO`, `AIO`, `Alarms`.

**Regla especial para alarmas** (registros con `category == "Alarms"`):
- Si el bit está **activo** (valor truthy / 1) → se muestra `[Alarms][Name]` sin valor.
- Si está **inactivo** (0) → se omite por completo.
- Resto de registros mantienen el formato completo `[Category][Name][Value]`.

---

## Modos de Operación

| Modo | Descripción | Engine |
|------|-------------|--------|
| **Sniffer** | Escucha pasiva en COM, no transmite | `AnalyzerEngine` |
| **Master**  | Polling registro a registro (1 s por defecto) **con la función que declara cada registro** (FC01/02/03/04). Transporte: **Serial / UDP / TCP** | `MasterEngine` + `SerialTransport` / `NetTransport` |
| **Bridge**  | Encapsula RTU del COM en UDP/TCP hacia un slave software y reenvía las respuestas al COM | `SerialNetBridge` |
| **Slave**   | Emula un slave Modbus; responde FC01/02/03/04/05/06/0F/10 desde 4 bancos editables. Transporte: **Serial / UDP / TCP** (server-side) | `SlaveEngine` + `SerialTransport` / `NetServerTransport` |

### Espacios de datos Modbus

Los cuatro espacios son **independientes**: el coil 200 no es el holding 200.

| Espacio | Lectura | Escritura | Banco |
|---|---|---|---|
| `holding`  | FC03 | FC06 / FC10 | `SlaveEngine.register_bank` |
| `input`    | FC04 | — (solo lectura) | `SlaveEngine.input_bank` |
| `coil`     | FC01 | FC05 / FC0F | `SlaveEngine.coil_bank` |
| `discrete` | FC02 | — (solo lectura) | `SlaveEngine.discrete_bank` |

`RegisterDefinition.space` deduce el espacio del comando `read` (o del `write`
si no hay `read`). `SlaveEngine.bank(space)`, `set_register(addr, val, space)` y
`set_register_words(addr, words, space)` operan sobre el banco que toca; el
default es `holding`, así que todas las llamadas antiguas siguen valiendo.
**Compatibilidad**: si no hay ningún input register definido, FC04 se sirve del
banco holding (que es como se comportaba antes de separar los espacios).
El slave devuelve **excepciones** Modbus reales (01 función ilegal, 03 valor
ilegal) en vez de callarse.

Para reconocer registros en sniffer/bridge, el JSON cargado se usa como diccionario;
no es obligatorio en estos modos pero sí en master.

---

## Módulos Clave

### `modbus_engine.py`
- `crc16_modbus(data)` / `append_crc(data)` / `check_crc(data)`
- `decode_frame(raw, direction, port_tag)` → `ModbusFrame`
- `decode_register_value(data_bytes, fmt, byteorder, wordorder, factor, mask)`
  - Formatos: `float`, `double`, `int16`, `uint16`, `int32`, `uint32`,
    `int64`, `uint64`, `bit`, `bool`
  - **Todos** los formatos multi-palabra respetan `wordorder` (`Endian_Little`
    = palabra baja primero). Antes solo lo hacía `float`; `int32`/`uint32` lo
    ignoraban.
- `read_frame(ser)` — lee un frame completo usando inter-character gap
- `OperationMode.ANALYZER` / `OperationMode.MASTER` / `OperationMode.BRIDGE`
- `AnalyzerEngine` — sniffer pasivo en 1 hilo, heurística TX/RX por longitud
- `MasterEngine` — polling FC03 secuencial sobre un transport intercambiable
  (`SerialTransport` o `NetTransport`). Pollea un registro, espera
  `poll_interval` segundos (interrumpible vía `_stop_event.wait`), pasa al
  siguiente. Al final de la lista vuelve al primero. `.stop()` cierra el
  transport.
- `SerialTransport` / `NetTransport` — adaptadores con `send/recv/close/tag`.
  `NetTransport` encapsula UDP o TCP. En Windows, `recvfrom` UDP a un puerto
  cerrado dispara `ConnectionResetError` → tratado como timeout.
- `SerialNetBridge` — gateway COM ↔ UDP/TCP. Dos hilos (`serial→net` y
  `net→serial`) con reenvío *prioritario* antes del callback al GUI para
  minimizar latencia (RS485 half-duplex tiene timeouts ajustados). UDP usa
  `sendto`/`recvfrom`; TCP usa `_read_socket_frame` (lector con inter-byte
  silence al estilo RTU).
- `SlaveEngine` — 1 hilo, `transport.recv()` → decode → si `slave_id` coincide
  responde FC01/FC02/FC03/FC04/FC05/FC06/FC0F/FC10 (ver *Espacios de datos*).
  Cada banco es `Dict[int, int]`, protegido por `_lock`. Métodos
  `bank(space)`, `set_register(addr, val, space)` y
  `set_register_words(addr, words, space)` para edición desde el GUI.
- `pack_bits(values)` / `unpack_bits(data, count)` — empaquetado LSB-first de
  coils, como exigen FC01/FC02/FC0F.
- `space_for_fc(fc)` — función code → `'coil'|'discrete'|'input'|'holding'`.
- `decode_frame` distingue petición de respuesta **por `direction`**: un RX
  siempre se parsea como respuesta (antes una respuesta con ≥4 bytes de payload
  —p.ej. FC03 de 2 registros— se malinterpretaba como petición y daba una
  dirección basura).
- `NetServerTransport` — server-side UDP/TCP (`bind`, y `listen+accept` para
  TCP). `recv()` recuerda al último cliente; `send()` reenvía a ese cliente.
- `encode_register_value(value, fmt, byteorder, wordorder, factor) -> List[int]`
  — inverso de `decode_register_value`. Para `bit` devuelve `None` (la edición
  hace read-modify-write con la máscara).

### `config_manager.py`
- `load_config(path)` / `load_config_from_string(json_str)` → `ProjectConfig`
- `ProjectConfig`: equipment, connection, registers (List[RegisterDefinition])
- `RegisterDefinition`: name, category, slave_id, address, fmt, read_fc, write_fc,
  byteorder, wordorder, factor, mask, limits, range_min, range_max, source,
  message, extras, current_value
  - `limits_range` (property): parsea `limits` ("1-900", "50-100") → `(lo, hi)`
    en valores raw, o `None`
  - `word_count` (property): palabras de 16 bits que ocupa (float/int32 = 2,
    int64/uint64/double = 4, resto 1). Úsala en vez de listas de formatos.
  - `is_local` (property): `True` si el registro tiene `source` (lo sirve el
    propio equipo, **no** tiene dirección Modbus).
  - `space` / `is_bit_space` (properties): espacio de datos Modbus deducido del
    comando `read` (o del `write` si no hay `read`).
- `ProjectConfig.blocks`: sección opcional `blocks` del mbc (grupos de lectura
  contiguos `{sID, read, address, count}`). Se guarda tal cual; la tool sigue
  polleando registro a registro.
- `ProjectConfig.modbus_registers()`: registros que sí están en el bus.
- `ConnectionConfig.slave_id`: `sID` del bloque Connection; es el default para
  los registros que no declaran el suyo.
- Bloques opcionales del mbc **`setpoint_range_min`** / **`setpoint_range_max`**:
  `[{"Product": 80.0}, {"Stirrer_1": 100.0}, …]` — valores en unidades de
  display, asignados por **nombre** a los registros (prioridad a los
  escribibles cuando varios comparten nombre, p.ej. `Product` de Temperature
  vs. el setpoint `Product`). Rellenan `range_min`/`range_max`.
- Parser robusto: maneja claves con espacios/colons (`"factor: "→"factor"`),
  direcciones con prefijo (`":0x0071"→0x0071`), wordorder case-insensitive
- `registers_by_address()` — índice rápido para anotación de frames

#### Variante de esquema "HCT" (ver `HCT_TEST.json`)

El parser acepta además la forma que usa el firmware HCT, sin tocar la antigua:

| Clave HCT | Se mapea a | Notas |
|---|---|---|
| `word_order: "high_first"` | `wordorder: Endian_Big` | `low_first` → `Endian_Little` |
| `bit: 14` | `mask = 1 << 14` | alternativa a `mask` |
| `write: true` | `write_fc = "Write_Local"` | salida local; **ojo**: antes un bool reventaba `is_writable` |
| `min` / `max` | `range_min` / `range_max` | en unidades de display, como los `setpoint_range_*` |
| `source: hct_dio\|hct_aio\|hct_alarms\|const` | `source` → `is_local` | sin dirección de bus |
| `message` | `message` | texto de alarma |
| `address: 500` (int) | igual que `"0x01F4"` | ya soportado |
| resto (`invert`, `wspan`, `waddress`, `wbase`, `wmirror`, `wpair`, `deadband`, `pct_of`, `map`, `default`, `channel`, `value`, `min_ref`, `max_ref`) | `extras` | se conservan; la tool no actúa sobre ellos |

Defaults cuando la clave falta (ninguna config previa omite `read`/`format`,
así que esto solo afecta al esquema nuevo):
- `read` ausente y sin `source` → `Read_Coil` si el `write` es de coils, si no
  `Read_Holding_Register`.
- `format` ausente → `bool` si el FC es del espacio de coils/discretos, si no
  `int16`.

En `ModBusMap`, `setpoint_range_min`/`setpoint_range_max` pueden aparecer como
**categorías** (registros reales que llevan el límite en runtime, referenciados
con `min_ref`/`max_ref`) — distinto de los bloques mbc con valores literales.

### `gui_app.py`
- Ventana única `ModbusApp` (sin `CTkTabview`).
- Cola `_frame_queue` (Tk-safe) entre engine threads y el bucle GUI (`after(50, ...)`)
- `_pending_tx: Dict[(slave_id, fc), (address, qty)]` — cache para mapear
  RX (sin address) al registro de la última TX matching.
- `_annotate(frame)` — rellena `frame.decoded_entries` con `[(category, name, value), …]`. Lista (no dict) para preservar orden y permitir mismo `name` en categorías distintas (ej. `Temperature.Product` y `Setpoints.Product`).
- `_display_frame(frame)` — renderiza la línea con `[name][value]` en amarillo.

---

## Reconocimiento de registros (cómo se anotan los frames)

Modbus RTU plantea un problema: la **respuesta** (RX) no contiene la dirección
del registro, solo `[byte_count][data...]`. Para mapear RX → registro:

1. Cuando llega un **TX** con address explícito (FC03 request, FC06 write…),
   se guarda en `_pending_tx[(slave_id, fc)] = (address, qty)`.
2. Cuando llega un **RX** sin address, se busca en el cache la entrada con
   el mismo `(slave_id, fc)` y se decodifica `data_bytes` usando los
   `RegisterDefinition` de esa address.

El cache se limpia al hacer Start/Stop. En sniffer multi-slave funciona
porque la clave incluye `slave_id`.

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
- Claves con espacios: `"factor: "`, `"timeout: "` → el parser los limpia automáticamente.
- Direcciones con prefijo: `":0x0071"` → el parser elimina el `:` inicial.
- `wordorder: "Endian_LITTLE"` (mayúsculas mixtas) → comparación case-insensitive.

---

## Estado Actual

### ✅ Funcionando
- Ventana única con todos los controles visibles.
- Carga de JSON (incluido el formato real del usuario con quirks).
- Sniffer pasivo con anotación inline `[name][value]` en amarillo.
- Master con polling FC01/FC02/FC03/FC04 según el registro, mapeo TX/RX
  correcto, transporte Serial / UDP / TCP.
- Bridge COM ↔ UDP/TCP con reenvío bidireccional y sniff simultáneo.
- Slave emulado (FC01/02/03/04/05/06/0F/10, 4 espacios de datos separados y
  excepciones Modbus) sobre Serial / UDP / TCP, con edición en vivo de valores
  via `SlaveRegisterEditor`.
- CRC-16 correcto, marcado en rojo si falla.
- Pause / Clear / Save Log / filtro de texto.

### ⚠ Pendiente / En investigación
- Heurística TX/RX por longitud (`<=8 bytes`) en sniffer puede fallar con
  respuestas FC03 muy cortas (1 registro = 7 bytes con CRC).
- El `blocks` del JSON se parsea pero no se usa: Master pollea registro a
  registro, no por bloques contiguos. (La **anotación** sí reparte una respuesta
  multi-registro entre todos los registros que cubre, así que sniffear a un
  master que lee por bloques se lee bien.)

### 🔧 Mejoras pendientes posibles
- Detector de baudrate automático.
- Polling por bloques en Master usando la sección `blocks`.
- Configuración de inter-frame gap ajustable.

---

## Dependencias

```
customtkinter>=5.2.0
pyserial>=3.5
```

Instalar:
```bash
pip install -r requirements.txt
```

Ejecutar:
```bash
python main.py
```

---

## Decisiones de Diseño Importantes

1. **Ventana única, sin tabs**: el usuario quiere ver todo el tráfico y los
   controles a la vez, sin cambiar de pestaña. Toda la información cabe en
   un layout vertical compacto.

2. **Sniffer, Master, Bridge y Slave**: el viejo Bridge COM↔COM y su Virtual
   COM RFC2217 fueron sustituidos. El Bridge actual es **COM↔UDP/TCP**. El
   Slave actual es transport-agnóstico (Serial/UDP/TCP) y con edición en vivo
   del banco de registros.

3. **UDP es el transporte preferido para Bridge**: 1 datagrama = 1 frame, sin
   ambigüedad de framing. TCP funciona pero requiere reensamblado por silencio
   inter-byte (`_read_socket_frame`). Los frames RTU van con CRC intacto en el
   payload — **NO es Modbus TCP estándar** (sin cabecera MBAP).

4. **Anotación inline `[name][value]`**: en lugar de líneas separadas con
   `↳ name: value`, el valor reconocido aparece en la misma línea que el raw
   en amarillo. Más compacto y más fácil de leer en streams largos.

5. **Cache `_pending_tx` para mapear RX → registro**: las respuestas Modbus
   RTU no incluyen la dirección, así que se mantiene un diccionario de la
   última petición vista por `(slave_id, fc)`. Funciona bien en escenarios
   half-duplex con ≤1 master por slave.

6. **Parser JSON robusto**: el JSON real del usuario tiene claves malformadas
   (`"factor: "` con espacio y dos puntos). El parser las normaliza en lugar
   de fallar, para ser compatible con el firmware C existente del cliente.
