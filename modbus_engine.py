"""
modbus_engine.py
Core Modbus RTU communication logic: CRC, frame parsing, serial I/O, sniffer/master engines.
"""

import socket
import struct
import threading
import queue
import time
import logging
from dataclasses import dataclass, field
from typing import Optional, Callable, Dict, Any, List, Tuple

logger = logging.getLogger(__name__)


# ─── CRC-16 (Modbus) ────────────────────────────────────────────────────────

def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def append_crc(data: bytes) -> bytes:
    crc = crc16_modbus(data)
    return data + struct.pack('<H', crc)


def check_crc(data: bytes) -> bool:
    if len(data) < 3:
        return False
    payload = data[:-2]
    received_crc = struct.unpack('<H', data[-2:])[0]
    return crc16_modbus(payload) == received_crc


# ─── Modbus Function Codes ───────────────────────────────────────────────────

FC_READ_COILS          = 0x01
FC_READ_DISCRETE       = 0x02
FC_READ_HOLDING        = 0x03
FC_READ_INPUT          = 0x04
FC_WRITE_SINGLE_COIL   = 0x05
FC_WRITE_SINGLE_REG    = 0x06
FC_WRITE_MULTI_COILS   = 0x0F
FC_WRITE_MULTI_REGS    = 0x10

FC_NAMES = {
    0x01: "Read Coils",
    0x02: "Read Discrete Inputs",
    0x03: "Read Holding Registers",
    0x04: "Read Input Registers",
    0x05: "Write Single Coil",
    0x06: "Write Single Register",
    0x0F: "Write Multiple Coils",
    0x10: "Write Multiple Registers",
}

# Modbus exception codes used by the emulated slave.
EXC_ILLEGAL_FUNCTION = 0x01
EXC_ILLEGAL_ADDRESS  = 0x02
EXC_ILLEGAL_VALUE    = 0x03

# The four Modbus data spaces. Coils and discrete inputs are 1-bit and live in
# their own address space — a coil at 200 is NOT the holding register at 200.
SPACE_BY_FC = {
    FC_READ_COILS:        'coil',
    FC_WRITE_SINGLE_COIL: 'coil',
    FC_WRITE_MULTI_COILS: 'coil',
    FC_READ_DISCRETE:     'discrete',
    FC_READ_INPUT:        'input',
    FC_READ_HOLDING:      'holding',
    FC_WRITE_SINGLE_REG:  'holding',
    FC_WRITE_MULTI_REGS:  'holding',
}


def space_for_fc(fc: int) -> Optional[str]:
    """'coil' | 'discrete' | 'input' | 'holding', or None if unknown."""
    return SPACE_BY_FC.get(fc)


def pack_bits(values: List[int]) -> bytes:
    """Pack coil/discrete values LSB-first, as FC01/FC02/FC0F require."""
    out = bytearray((len(values) + 7) // 8)
    for i, v in enumerate(values):
        if v:
            out[i // 8] |= 1 << (i % 8)
    return bytes(out)


def unpack_bits(data: bytes, count: int) -> List[int]:
    """Inverse of pack_bits: the first `count` coils in a FC01/FC02 payload."""
    bits = []
    for i in range(count):
        byte_i = i // 8
        bits.append((data[byte_i] >> (i % 8)) & 1 if byte_i < len(data) else 0)
    return bits


# ─── Frame Decoding ──────────────────────────────────────────────────────────

@dataclass
class ModbusFrame:
    raw: bytes
    direction: str          # "TX" | "RX" | "UNKNOWN"
    valid_crc: bool
    slave_id: int
    function_code: int
    fc_name: str
    address: Optional[int]
    quantity: Optional[int]
    data_bytes: bytes
    # List of (category, name, value) tuples — preserves order and avoids
    # name collisions across categories (e.g. Temperature/Product vs
    # Setpoints/Product, both named "Product").
    decoded_entries: List[Tuple[str, str, Any]] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)
    port_tag: str = ""

    def hex_str(self) -> str:
        return ' '.join(f'{b:02X}' for b in self.raw)


def decode_frame(raw: bytes, direction: str = "UNKNOWN", port_tag: str = "") -> Optional[ModbusFrame]:
    """Attempt to decode a raw Modbus RTU frame."""
    if len(raw) < 4:
        return None

    valid = check_crc(raw)
    slave_id = raw[0]
    fc = raw[1]
    fc_name = FC_NAMES.get(fc, f"FC 0x{fc:02X}")
    payload = raw[2:-2]

    address = None
    quantity = None
    data_bytes = b''

    try:
        if fc in (FC_READ_COILS, FC_READ_DISCRETE, FC_READ_HOLDING, FC_READ_INPUT):
            # A read request and its response have the same shape on the wire;
            # only the direction tells them apart. A payload shorter than 4
            # bytes cannot be a request, so it is a response either way.
            as_response = (direction == "RX") or len(payload) < 4
            if as_response:
                if len(payload) >= 1:
                    # Response frame: first byte = byte count, rest = data
                    byte_count = payload[0]
                    data_bytes = payload[1:1 + byte_count]
            else:
                # Request frame
                address = struct.unpack('>H', payload[0:2])[0]
                quantity = struct.unpack('>H', payload[2:4])[0]
        elif fc in (FC_WRITE_SINGLE_COIL, FC_WRITE_SINGLE_REG):
            if len(payload) >= 4:
                address = struct.unpack('>H', payload[0:2])[0]
                data_bytes = payload[2:4]
        elif fc in (FC_WRITE_MULTI_REGS, FC_WRITE_MULTI_COILS):
            if len(payload) >= 5:
                address = struct.unpack('>H', payload[0:2])[0]
                quantity = struct.unpack('>H', payload[2:4])[0]
                byte_count = payload[4]
                data_bytes = payload[5:5 + byte_count]
    except (struct.error, IndexError):
        pass

    return ModbusFrame(
        raw=raw,
        direction=direction,
        valid_crc=valid,
        slave_id=slave_id,
        function_code=fc,
        fc_name=fc_name,
        address=address,
        quantity=quantity,
        data_bytes=data_bytes,
        port_tag=port_tag,
    )


# ─── Register Map / Value Decoder ───────────────────────────────────────────

def decode_register_value(data_bytes: bytes, fmt: str,
                           byteorder: str = "Endian_Big",
                           wordorder: str = "Endian_Little",
                           factor: float = 1.0,
                           mask: Optional[str] = None) -> Any:
    """Decode raw register bytes into a Python value based on format string."""
    if not data_bytes:
        return None

    fmt = fmt.lower()
    bo = '>' if 'big' in byteorder.lower() else '<'
    word_little = 'little' in wordorder.lower()

    def _join(nbytes: int) -> Optional[bytes]:
        """Reassemble `nbytes` of payload into big-endian word order, honouring
        byteorder (inside each word) and wordorder (between words)."""
        if len(data_bytes) < nbytes:
            return None
        words = [struct.unpack(bo + 'H', data_bytes[i:i + 2])[0]
                 for i in range(0, nbytes, 2)]
        if word_little:
            words.reverse()
        return struct.pack('>' + 'H' * len(words), *words)

    # Multi-word numeric formats: (payload bytes, struct code, round result)
    _WIDE = {
        'float':  (4, 'f', True),  'int32':  (4, 'i', False), 'uint32': (4, 'I', False),
        'double': (8, 'd', True),  'int64':  (8, 'q', False), 'uint64': (8, 'Q', False),
    }

    try:
        if fmt in _WIDE:
            nbytes, code, do_round = _WIDE[fmt]
            combined = _join(nbytes)
            if combined is None:
                return None
            value = struct.unpack('>' + code, combined)[0]
            return round(value * factor, 4) if do_round else value * factor

        elif fmt in ('int16', 'int') and len(data_bytes) >= 2:
            value = struct.unpack(bo + 'h', data_bytes[0:2])[0]
            return value * factor

        elif fmt in ('uint16', 'uint') and len(data_bytes) >= 2:
            value = struct.unpack(bo + 'H', data_bytes[0:2])[0]
            return value * factor

        elif fmt == 'bit':
            if len(data_bytes) >= 2 and mask:
                raw_val = struct.unpack(bo + 'H', data_bytes[0:2])[0]
                mask_val = int(mask, 16) if isinstance(mask, str) else mask
                return 1 if (raw_val & mask_val) else 0
            return None

        elif fmt == 'bool' and len(data_bytes) >= 1:
            return bool(data_bytes[0])

    except (struct.error, ValueError):
        pass

    return None


def encode_register_value(value: Any, fmt: str,
                           byteorder: str = "Endian_Big",
                           wordorder: str = "Endian_Little",
                           factor: float = 1.0) -> Optional[List[int]]:
    """Inverse of decode_register_value: pack a Python value into the uint16
    word list to store at consecutive addresses in the slave bank. Returns
    None if the format requires read-modify-write (e.g. 'bit')."""
    fmt = (fmt or "").lower()
    bo = '>' if 'big' in (byteorder or "").lower() else '<'
    word_little = 'little' in (wordorder or "").lower()
    factor = factor or 1.0

    def _split(packed: bytes) -> List[int]:
        """Big-endian payload -> the uint16 words to store, in wire order."""
        words = [struct.unpack('>H', packed[i:i + 2])[0]
                 for i in range(0, len(packed), 2)]
        if word_little:
            words.reverse()
        # Re-express each word under the configured byte order.
        return [struct.unpack(bo + 'H', struct.pack('>H', w))[0] for w in words]

    try:
        if fmt == 'float':
            return _split(struct.pack('>f', float(value) / factor))
        if fmt == 'double':
            return _split(struct.pack('>d', float(value) / factor))
        if fmt in ('int16', 'int'):
            v = int(float(value) / factor)
            return [struct.unpack(bo + 'H', struct.pack(bo + 'h', v))[0]]
        if fmt in ('uint16', 'uint'):
            v = int(float(value) / factor) & 0xFFFF
            return [v]
        if fmt == 'int32':
            return _split(struct.pack('>i', int(float(value) / factor)))
        if fmt == 'uint32':
            v = int(float(value) / factor) & 0xFFFFFFFF
            return _split(struct.pack('>I', v))
        if fmt == 'int64':
            return _split(struct.pack('>q', int(float(value) / factor)))
        if fmt == 'uint64':
            v = int(float(value) / factor) & 0xFFFFFFFFFFFFFFFF
            return _split(struct.pack('>Q', v))
        if fmt == 'bool':
            return [1 if str(value).strip().lower() in ('1', 'true', 'on', 'yes') else 0]
        if fmt == 'bit':
            return None  # caller must do read-modify-write using `mask`
    except (struct.error, ValueError):
        pass
    return None


# ─── Serial Port Helper ──────────────────────────────────────────────────────

def read_frame(ser, inter_char_timeout: float = 0.02, max_bytes: int = 256) -> bytes:
    """Read one complete Modbus RTU frame from a serial port using inter-character gap."""
    buf = bytearray()
    ser.timeout = 0.05
    deadline = time.monotonic() + 1.0

    # Wait for first byte
    while time.monotonic() < deadline:
        b = ser.read(1)
        if b:
            buf.extend(b)
            break

    if not buf:
        return b''

    # Keep reading until inter-character silence
    while time.monotonic() < deadline:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf.extend(chunk)
            if len(buf) >= max_bytes:
                break
        else:
            if len(buf) >= 4:
                break
            time.sleep(inter_char_timeout)

    return bytes(buf)


# ─── Operation Modes ─────────────────────────────────────────────────────────

class OperationMode:
    MASTER = "Master"
    ANALYZER = "Sniffer"
    BRIDGE = "Bridge"
    SLAVE = "Slave"


# ─── Analyzer Engine ─────────────────────────────────────────────────────────

class AnalyzerEngine:
    """Passive sniffer – reads one port, does not transmit."""

    def __init__(self,
                 port,
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None]):
        self.port = port
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._sniff_loop,
                                        daemon=True, name="analyzer")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _sniff_loop(self):
        port_name = getattr(self.port, 'port', '?')
        while not self._stop_event.is_set():
            try:
                frame_bytes = read_frame(self.port)
                if not frame_bytes:
                    continue
                # Heuristic: short frames (<=8 bytes) are likely requests (TX)
                direction = "TX" if len(frame_bytes) <= 8 else "RX"
                frame = decode_frame(frame_bytes, direction, port_tag=port_name)
                if frame:
                    self.on_frame(frame)
            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Analyzer error: {e}")
                    time.sleep(0.1)


# ─── Master Transport Adapters ───────────────────────────────────────────────
#
# MasterEngine talks to a "transport" object exposing send / recv / close / tag.
# Two implementations: serial (RS485) and network (UDP/TCP with RTU encapsulated).

class SerialTransport:
    def __init__(self, ser):
        self._ser = ser
        self.tag = getattr(ser, 'port', '')

    def send(self, data: bytes):
        self._ser.write(data)

    def recv(self) -> bytes:
        return read_frame(self._ser)

    def close(self):
        try:
            if self._ser and self._ser.is_open:
                self._ser.close()
        except Exception:
            pass


class NetTransport:
    """UDP or TCP transport carrying raw RTU frames (CRC intact, no MBAP)."""

    def __init__(self, host: str, port: int, transport: str,
                 recv_timeout: float = 1.0):
        self.host = host
        self.port = port
        self.transport = transport.upper()
        self.tag = f"{self.transport}://{host}:{port}"
        if self.transport == "UDP":
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.bind(("", 0))
            self._sock.settimeout(recv_timeout)
        elif self.transport == "TCP":
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.settimeout(3.0)
            self._sock.connect((host, port))
            self._sock.settimeout(recv_timeout)
        else:
            raise ValueError(f"Unsupported transport: {transport}")

    def send(self, data: bytes):
        if self.transport == "UDP":
            self._sock.sendto(data, (self.host, self.port))
        else:
            self._sock.sendall(data)

    def recv(self) -> bytes:
        if self.transport == "UDP":
            try:
                data, _ = self._sock.recvfrom(1024)
                return data
            except (socket.timeout, ConnectionResetError, OSError):
                # On Windows, sending UDP to a closed port surfaces as
                # ConnectionResetError on the next recv. Treat as "no response".
                return b''
        else:
            return _read_socket_frame(self._sock)

    def close(self):
        try:
            self._sock.close()
        except Exception:
            pass


class NetServerTransport:
    """Server-side UDP/TCP transport for slave mode. `recv()` blocks until a
    request arrives and remembers the sender; `send()` replies to that last
    sender. Use with SlaveEngine."""

    def __init__(self, bind_host: str, bind_port: int, transport: str,
                 recv_timeout: float = 0.5):
        self.transport = transport.upper()
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.tag = f"{self.transport}-listen://{bind_host}:{bind_port}"
        self._last_addr: Optional[Tuple[str, int]] = None
        self._conn: Optional[socket.socket] = None
        if self.transport == "UDP":
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind((bind_host, bind_port))
            self._sock.settimeout(recv_timeout)
            self._listen = None
        elif self.transport == "TCP":
            self._sock = None
            self._listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._listen.bind((bind_host, bind_port))
            self._listen.listen(1)
            self._listen.settimeout(recv_timeout)
        else:
            raise ValueError(f"Unsupported transport: {transport}")

    def recv(self) -> bytes:
        if self.transport == "UDP":
            try:
                data, addr = self._sock.recvfrom(1024)
                self._last_addr = addr
                return data
            except (socket.timeout, ConnectionResetError, OSError):
                return b''
        else:  # TCP
            if self._conn is None:
                try:
                    self._conn, _ = self._listen.accept()
                    self._conn.settimeout(0.5)
                except (socket.timeout, OSError):
                    return b''
            try:
                data = _read_socket_frame(self._conn)
                if not data:
                    return b''
                return data
            except OSError:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
                return b''

    def send(self, data: bytes):
        if self.transport == "UDP":
            if self._last_addr is not None and self._sock:
                try:
                    self._sock.sendto(data, self._last_addr)
                except OSError:
                    pass
        else:
            if self._conn is not None:
                try:
                    self._conn.sendall(data)
                except OSError:
                    self._conn = None

    def close(self):
        for s in (self._conn, self._sock, self._listen):
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        self._conn = self._sock = self._listen = None


# ─── Master Engine ───────────────────────────────────────────────────────────

class MasterEngine:
    """Polls slave devices based on register map definitions.

    `transport` must expose: send(bytes), recv() -> bytes, close(), tag (str).
    Use `SerialTransport` for RS485 or `NetTransport` for UDP/TCP slaves.
    """

    def __init__(self,
                 transport,
                 poll_list: List[Dict],
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None],
                 poll_interval: float = 1.0):
        self.transport = transport
        self.poll_list = poll_list
        self.on_frame = on_frame
        self.on_error = on_error
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop,
                                        daemon=True, name="master")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        try:
            self.transport.close()
        except Exception:
            pass

    def _poll_loop(self):
        while not self._stop_event.is_set():
            for reg in self.poll_list:
                if self._stop_event.is_set():
                    break
                try:
                    self._poll_register(reg)
                except Exception as e:
                    self.on_error(f"Master poll error: {e}")
                # Sleep `poll_interval` between each register (interruptible by Stop).
                if self._stop_event.wait(self.poll_interval):
                    break

    # Read command names (as written in the config JSON) -> function code.
    READ_FC_BY_NAME = {
        'read_coil': FC_READ_COILS, 'read_coils': FC_READ_COILS,
        'read_discrete_input': FC_READ_DISCRETE,
        'read_discrete_inputs': FC_READ_DISCRETE,
        'read_input_register': FC_READ_INPUT,
        'read_input_registers': FC_READ_INPUT,
        'read_holding_register': FC_READ_HOLDING,
        'read_holding_registers': FC_READ_HOLDING,
    }

    def _poll_register(self, reg: Dict):
        try:
            slave_id = int(reg.get('sID', 1))
            addr_str = reg.get('address', '0x0000')
            address = int(addr_str, 16) if isinstance(addr_str, str) and addr_str.startswith('0x') else int(addr_str)
            fmt = reg.get('format', 'float')

            # Each register is read with the function its config declares;
            # FC03 only as a fallback when nothing (valid) is given.
            fc = self.READ_FC_BY_NAME.get(
                str(reg.get('read', '')).strip().lower(), FC_READ_HOLDING)
            if fc in (FC_READ_COILS, FC_READ_DISCRETE):
                quantity = 1          # one coil / discrete input per entry
            else:
                quantity = int(reg.get('words') or (2 if fmt == 'float' else 1))

            req = struct.pack('>BBHH', slave_id, fc, address, quantity)
            req = append_crc(req)

            self.transport.send(req)
            tx_frame = decode_frame(req, direction="TX", port_tag=self.transport.tag)
            if tx_frame:
                self.on_frame(tx_frame)

            resp_bytes = self.transport.recv()
            if resp_bytes:
                rx_frame = decode_frame(resp_bytes, direction="RX", port_tag=self.transport.tag)
                if rx_frame:
                    self.on_frame(rx_frame)

        except Exception as e:
            self.on_error(f"Poll error for {reg.get('name','?')}: {e}")


# ─── Serial ↔ Network Bridge ─────────────────────────────────────────────────

def _read_socket_frame(sock: socket.socket,
                       inter_char_timeout: float = 0.02,
                       max_bytes: int = 512) -> bytes:
    """Read one Modbus RTU frame from a TCP socket using inter-byte silence."""
    buf = bytearray()
    sock.settimeout(0.5)
    try:
        first = sock.recv(1)
    except socket.timeout:
        return b''
    if not first:
        return b''
    buf.extend(first)
    sock.settimeout(inter_char_timeout)
    while True:
        try:
            chunk = sock.recv(max_bytes - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) >= max_bytes:
                break
        except socket.timeout:
            if len(buf) >= 4:
                break
            break
    return bytes(buf)


class SerialNetBridge:
    """
    Transparent bridge between a serial port (RTU master side) and a network
    slave (UDP or TCP). Forwards each frame byte-for-byte and notifies the GUI
    so it can sniff/decode in parallel.

    Topology:
        [Master RS485] ── COM ── [SerialNetBridge] ── UDP|TCP ── [Slave software]
    """

    UDP = "UDP"
    TCP = "TCP"

    def __init__(self,
                 port,
                 slave_host: str,
                 slave_port: int,
                 transport: str,
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None]):
        self.port = port
        self.slave_host = slave_host
        self.slave_port = slave_port
        self.transport = transport.upper()
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []
        self._sock: Optional[socket.socket] = None
        self._slave_addr: Tuple[str, int] = (slave_host, slave_port)

    def start(self):
        self._stop_event.clear()
        if self.transport == self.UDP:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.bind(("", 0))
            self._sock.settimeout(0.1)
        elif self.transport == self.TCP:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.settimeout(3.0)
            self._sock.connect(self._slave_addr)
        else:
            raise ValueError(f"Unsupported transport: {self.transport}")

        t1 = threading.Thread(target=self._serial_to_net, daemon=True, name="bridge-s2n")
        t2 = threading.Thread(target=self._net_to_serial, daemon=True, name="bridge-n2s")
        self._threads = [t1, t2]
        t1.start()
        t2.start()

    def stop(self):
        self._stop_event.set()
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        for t in self._threads:
            t.join(timeout=2.0)

    def _send_to_slave(self, data: bytes):
        if not self._sock:
            return
        if self.transport == self.UDP:
            self._sock.sendto(data, self._slave_addr)
        else:
            self._sock.sendall(data)

    def _recv_from_slave(self) -> bytes:
        if not self._sock:
            return b''
        if self.transport == self.UDP:
            try:
                data, _ = self._sock.recvfrom(1024)
                return data
            except (socket.timeout, ConnectionResetError, OSError):
                return b''
        else:
            return _read_socket_frame(self._sock)

    def _serial_to_net(self):
        port_name = getattr(self.port, 'port', '?')
        while not self._stop_event.is_set():
            try:
                frame_bytes = read_frame(self.port)
                if not frame_bytes:
                    continue
                # PRIORITY: forward to slave before notifying GUI to keep
                # half-duplex timing tight for industrial slaves.
                try:
                    self._send_to_slave(frame_bytes)
                except Exception as e:
                    self.on_error(f"Bridge send to slave failed: {e}")
                frame = decode_frame(frame_bytes, direction="TX", port_tag=port_name)
                if frame:
                    self.on_frame(frame)
            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Bridge serial→net error: {e}")
                    time.sleep(0.1)

    def _net_to_serial(self):
        port_name = getattr(self.port, 'port', '?')
        while not self._stop_event.is_set():
            try:
                data = self._recv_from_slave()
                if not data:
                    continue
                # PRIORITY: write back to master immediately.
                try:
                    self.port.write(data)
                except Exception as e:
                    self.on_error(f"Bridge write to serial failed: {e}")
                frame = decode_frame(data, direction="RX", port_tag=port_name)
                if frame:
                    self.on_frame(frame)
            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Bridge net→serial error: {e}")
                    time.sleep(0.1)


# ─── Slave Engine ────────────────────────────────────────────────────────────

class SlaveEngine:
    """Responds to master requests using an in-memory register bank.
    Works over any transport that exposes `recv()` / `send(bytes)` / `close()`:
    use SerialTransport for RS485 or NetServerTransport for UDP/TCP."""

    def __init__(self,
                 transport,
                 slave_id: int,
                 register_bank: Dict[int, int],
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None],
                 input_bank: Optional[Dict[int, int]] = None,
                 coil_bank: Optional[Dict[int, int]] = None,
                 discrete_bank: Optional[Dict[int, int]] = None):
        self.transport = transport
        self.slave_id = slave_id
        # One bank per Modbus data space (address -> value).
        self.register_bank = register_bank              # holding: FC03/06/10
        self.input_bank    = input_bank    if input_bank    is not None else {}  # FC04
        self.coil_bank     = coil_bank     if coil_bank     is not None else {}  # FC01/05/0F
        self.discrete_bank = discrete_bank if discrete_bank is not None else {}  # FC02
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def bank(self, space: str = 'holding') -> Dict[int, int]:
        """The bank backing a data space."""
        return {'holding':  self.register_bank,
                'input':    self.input_bank,
                'coil':     self.coil_bank,
                'discrete': self.discrete_bank}.get(space, self.register_bank)

    def set_register(self, address: int, value: int, space: str = 'holding'):
        with self._lock:
            self.bank(space)[address] = value & 0xFFFF

    def set_register_words(self, address: int, words: List[int],
                           space: str = 'holding'):
        with self._lock:
            target = self.bank(space)
            for i, w in enumerate(words):
                target[address + i] = w & 0xFFFF

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop,
                                        daemon=True, name="slave")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        try:
            self.transport.close()
        except Exception:
            pass

    def _serve_loop(self):
        while not self._stop_event.is_set():
            try:
                req = self.transport.recv()
                if not req or len(req) < 6:
                    continue

                req_frame = decode_frame(req, direction="TX", port_tag=self.transport.tag)
                if not req_frame or not req_frame.valid_crc:
                    continue
                if req_frame.slave_id != self.slave_id:
                    # Not for us; ignore but still surface for visibility.
                    self.on_frame(req_frame)
                    continue

                self.on_frame(req_frame)

                resp = self._build_response(req)
                if resp:
                    self.transport.send(resp)
                    resp_frame = decode_frame(resp, direction="RX", port_tag=self.transport.tag)
                    if resp_frame:
                        self.on_frame(resp_frame)

            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Slave error: {e}")
                    time.sleep(0.1)

    @staticmethod
    def _exception(sid: int, fc: int, code: int) -> bytes:
        """Modbus exception response: FC with the high bit set + error code."""
        return append_crc(bytes([sid, fc | 0x80, code]))

    def _build_response(self, req: bytes) -> Optional[bytes]:
        if len(req) < 6:
            return None
        sid = req[0]
        fc = req[1]
        addr = struct.unpack('>H', req[2:4])[0]
        qty  = struct.unpack('>H', req[4:6])[0]

        if fc in (FC_READ_HOLDING, FC_READ_INPUT):
            if not 1 <= qty <= 125:
                return self._exception(sid, fc, EXC_ILLEGAL_VALUE)
            # Input registers fall back to the holding bank when no input
            # register is defined, which is how this tool behaved before the
            # spaces were split.
            if fc == FC_READ_INPUT:
                src = self.input_bank if self.input_bank else self.register_bank
            else:
                src = self.register_bank
            resp = bytearray([sid, fc, qty * 2])
            with self._lock:
                for i in range(qty):
                    resp += struct.pack('>H', src.get(addr + i, 0) & 0xFFFF)
            return append_crc(bytes(resp))

        elif fc in (FC_READ_COILS, FC_READ_DISCRETE):
            if not 1 <= qty <= 2000:
                return self._exception(sid, fc, EXC_ILLEGAL_VALUE)
            src = self.coil_bank if fc == FC_READ_COILS else self.discrete_bank
            with self._lock:
                bits = [1 if src.get(addr + i, 0) else 0 for i in range(qty)]
            data = pack_bits(bits)
            return append_crc(bytes(bytearray([sid, fc, len(data)]) + data))

        elif fc == FC_WRITE_SINGLE_REG:
            val = struct.unpack('>H', req[4:6])[0]
            with self._lock:
                self.register_bank[addr] = val
            # Echo the request (without CRC, then re-CRC).
            return append_crc(req[:6])

        elif fc == FC_WRITE_SINGLE_COIL:
            val = struct.unpack('>H', req[4:6])[0]
            if val not in (0x0000, 0xFF00):
                return self._exception(sid, fc, EXC_ILLEGAL_VALUE)
            with self._lock:
                self.coil_bank[addr] = 1 if val == 0xFF00 else 0
            return append_crc(req[:6])

        elif fc == FC_WRITE_MULTI_REGS and len(req) >= 7:
            with self._lock:
                for i in range(qty):
                    offset = 7 + i * 2
                    if offset + 2 <= len(req) - 2:
                        val = struct.unpack('>H', req[offset:offset+2])[0]
                        self.register_bank[addr + i] = val
            resp = bytearray([sid, fc])
            resp += struct.pack('>HH', addr, qty)
            return append_crc(bytes(resp))

        elif fc == FC_WRITE_MULTI_COILS and len(req) >= 7:
            if not 1 <= qty <= 1968:
                return self._exception(sid, fc, EXC_ILLEGAL_VALUE)
            byte_count = req[6]
            data = req[7:7 + byte_count]
            bits = unpack_bits(data, qty)
            with self._lock:
                for i, bit in enumerate(bits):
                    self.coil_bank[addr + i] = bit
            resp = bytearray([sid, fc])
            resp += struct.pack('>HH', addr, qty)
            return append_crc(bytes(resp))

        return self._exception(sid, fc, EXC_ILLEGAL_FUNCTION)
