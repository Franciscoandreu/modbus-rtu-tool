"""
bridge.py — Cliente Modbus RTU via TCP puro
Conecta con la tool (pestaña Virtual COM activa) y lee registros del slave.
"""

import socket
import struct
import time

# ── Configuración ─────────────────────────────────────────────────────────────
HOST     = '127.0.0.1'
PORT     = 52000
SLAVE_ID = 1
ADDRESS  = 0x0071
COUNT    = 2        # 2 registros = float 32bit
TIMEOUT  = 3.0      # segundos esperando respuesta del slave


# ── CRC-16 Modbus ─────────────────────────────────────────────────────────────
def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack('<H', crc)

def crc_ok(frame: bytes) -> bool:
    return len(frame) >= 4 and crc16(frame[:-2]) == frame[-2:]

def build_read_holding(slave_id, address, count) -> bytes:
    pdu = struct.pack('>BBHH', slave_id, 0x03, address, count)
    return pdu + crc16(pdu)

def parse_float_le(data: bytes) -> float:
    """Float32 big-endian bytes, little word order (más común en Modbus)."""
    if len(data) < 4:
        return float('nan')
    # word0=data[0:2], word1=data[2:4] → float = word1+word0
    combined = data[2:4] + data[0:2]
    return struct.unpack('>f', combined)[0]


# ── Lectura con timeout generoso ───────────────────────────────────────────────
def read_response(sock: socket.socket, expected_bytes: int, timeout: float) -> bytes:
    """Lee hasta expected_bytes con timeout total."""
    buf = b''
    deadline = time.monotonic() + timeout
    sock.settimeout(0.05)
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(256)
            if chunk:
                buf += chunk
                if len(buf) >= expected_bytes:
                    break
        except socket.timeout:
            if buf:
                # Ya tenemos algo, esperar un poco más por el resto
                time.sleep(0.02)
            continue
    return buf


# ── Main ──────────────────────────────────────────────────────────────────────
def poll_once(sock: socket.socket):
    request = build_read_holding(SLAVE_ID, ADDRESS, COUNT)
    print(f"TX → {request.hex(' ').upper()}")

    sock.sendall(request)

    # Respuesta esperada para FC03, 2 registros:
    # [slave_id][0x03][byte_count=4][reg1_hi][reg1_lo][reg2_hi][reg2_lo][crc_lo][crc_hi]
    # = 9 bytes total
    expected = 3 + COUNT * 2 + 2

    response = read_response(sock, expected, TIMEOUT)

    if not response:
        print("❌ Sin respuesta del slave")
        print("   → Verifica que el dispositivo RS485 está encendido y conectado a COM1")
        print(f"   → Verifica Slave ID={SLAVE_ID}, dirección=0x{ADDRESS:04X}, baudrate=9600")
        return

    print(f"RX ← {response.hex(' ').upper()}  ({len(response)} bytes)")

    if len(response) < 5:
        print(f"❌ Respuesta demasiado corta ({len(response)} bytes)")
        return

    # Verificar CRC
    if crc_ok(response):
        print("CRC: ✅ OK")
    else:
        exp = crc16(response[:-2]).hex(' ').upper()
        got = response[-2:].hex(' ').upper()
        print(f"CRC: ❌ ERROR  (esperado {exp}, recibido {got})")
        return

    # Verificar que es respuesta FC03
    if response[1] != 0x03:
        if response[1] & 0x80:
            error_code = response[2] if len(response) > 2 else '?'
            print(f"❌ Excepción Modbus: código {error_code}")
        else:
            print(f"❌ Function code inesperado: 0x{response[1]:02X}")
        return

    byte_count = response[2]
    data_bytes = response[3: 3 + byte_count]

    print(f"\n{'─'*40}")
    print(f"Slave ID : {response[0]}")
    print(f"Registros: {byte_count // 2}  ({byte_count} bytes)")
    print(f"Raw hex  : {data_bytes.hex(' ').upper()}")

    if byte_count >= 4:
        val_le = parse_float_le(data_bytes)
        val_be = struct.unpack('>f', data_bytes[0:4])[0]
        print(f"Float32 (word-order Little): {val_le:.4f}")
        print(f"Float32 (word-order Big)   : {val_be:.4f}")

    # También mostrar como uint16
    for i in range(byte_count // 2):
        reg_val = struct.unpack('>H', data_bytes[i*2:i*2+2])[0]
        print(f"Register[{i}] = {reg_val}  (0x{reg_val:04X})")
    print(f"{'─'*40}\n")


def main():
    print(f"Conectando a {HOST}:{PORT} ...")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        sock.connect((HOST, PORT))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"✅ Conectado\n")
    except ConnectionRefusedError:
        print("❌ Conexión rechazada.")
        print("   → Abre la tool, pestaña 🔌 Virtual COM, selecciona COM1 y pulsa ▶ Iniciar")
        return None
    except Exception as e:
        print(f"❌ Error: {e}")
        return None
    return sock


if __name__ == '__main__':
    sock = main()
    if not sock:
        exit(1)

    try:
        while True:
            poll_once(sock)
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nParado por el usuario.")
    finally:
        sock.close()
