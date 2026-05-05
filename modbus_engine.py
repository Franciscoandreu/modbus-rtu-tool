"""
modbus_engine.py
Core Modbus RTU communication logic: CRC, frame parsing, serial I/O, bridge threads.
"""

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
FC_WRITE_MULTI_REGS    = 0x10

FC_NAMES = {
    0x01: "Read Coils",
    0x02: "Read Discrete Inputs",
    0x03: "Read Holding Registers",
    0x04: "Read Input Registers",
    0x05: "Write Single Coil",
    0x06: "Write Single Register",
    0x10: "Write Multiple Registers",
}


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
    decoded_values: Dict[str, Any] = field(default_factory=dict)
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
            if len(payload) >= 4:
                # Request frame
                address = struct.unpack('>H', payload[0:2])[0]
                quantity = struct.unpack('>H', payload[2:4])[0]
            elif len(payload) >= 1:
                # Response frame: first byte = byte count, rest = data
                byte_count = payload[0]
                data_bytes = payload[1:1 + byte_count]
        elif fc in (FC_WRITE_SINGLE_COIL, FC_WRITE_SINGLE_REG):
            if len(payload) >= 4:
                address = struct.unpack('>H', payload[0:2])[0]
                data_bytes = payload[2:4]
        elif fc == FC_WRITE_MULTI_REGS:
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

    try:
        if fmt == 'float' and len(data_bytes) >= 4:
            # Two 16-bit words, word order matters
            if 'little' in wordorder.lower():
                w0 = struct.unpack(bo + 'H', data_bytes[0:2])[0]
                w1 = struct.unpack(bo + 'H', data_bytes[2:4])[0]
                combined = struct.pack('>HH', w1, w0)
            else:
                combined = data_bytes[0:4]
            value = struct.unpack('>f', combined)[0]
            return round(value * factor, 4)

        elif fmt in ('int16', 'int') and len(data_bytes) >= 2:
            value = struct.unpack(bo + 'h', data_bytes[0:2])[0]
            return value * factor

        elif fmt in ('uint16', 'uint') and len(data_bytes) >= 2:
            value = struct.unpack(bo + 'H', data_bytes[0:2])[0]
            return value * factor

        elif fmt == 'int32' and len(data_bytes) >= 4:
            value = struct.unpack(bo + 'i', data_bytes[0:4])[0]
            return value * factor

        elif fmt == 'uint32' and len(data_bytes) >= 4:
            value = struct.unpack(bo + 'I', data_bytes[0:4])[0]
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
    SLAVE = "Slave"
    ANALYZER = "Analyzer"
    BRIDGE = "Analyzer + Bridge"


# ─── Bridge Engine ───────────────────────────────────────────────────────────

class BridgeEngine:
    """Transparent bidirectional bridge between two serial ports."""

    def __init__(self,
                 port_master,
                 port_slave,
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None]):
        self.port_master = port_master
        self.port_slave = port_slave
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._threads: List[threading.Thread] = []

    def start(self):
        self._stop_event.clear()
        t1 = threading.Thread(target=self._relay_loop,
                              args=(self.port_master, self.port_slave, "TX"),
                              daemon=True, name="bridge-m2s")
        t2 = threading.Thread(target=self._relay_loop,
                              args=(self.port_slave, self.port_master, "RX"),
                              daemon=True, name="bridge-s2m")
        self._threads = [t1, t2]
        t1.start()
        t2.start()

    def stop(self):
        self._stop_event.set()
        for t in self._threads:
            t.join(timeout=2.0)

    def _relay_loop(self, src, dst, direction: str):
        src_name = getattr(src, 'port', 'SRC')
        dst_name = getattr(dst, 'port', 'DST')

        while not self._stop_event.is_set():
            try:
                frame_bytes = read_frame(src)
                if not frame_bytes:
                    continue

                # PRIORITY: Forward immediately before any processing
                try:
                    dst.write(frame_bytes)
                except Exception as e:
                    self.on_error(f"Bridge write error ({dst_name}): {e}")

                # Then parse & notify GUI
                frame = decode_frame(frame_bytes, direction, port_tag=src_name)
                if frame:
                    self.on_frame(frame)

            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Bridge relay error ({src_name}): {e}")
                    time.sleep(0.1)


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


# ─── Master Engine ───────────────────────────────────────────────────────────

class MasterEngine:
    """Polls slave devices based on register map definitions."""

    def __init__(self,
                 port,
                 poll_list: List[Dict],
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None],
                 poll_interval: float = 1.0):
        self.port = port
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

    def _poll_loop(self):
        while not self._stop_event.is_set():
            for reg in self.poll_list:
                if self._stop_event.is_set():
                    break
                try:
                    self._poll_register(reg)
                except Exception as e:
                    self.on_error(f"Master poll error: {e}")
                time.sleep(0.05)
            time.sleep(self.poll_interval)

    def _poll_register(self, reg: Dict):
        try:
            slave_id = int(reg.get('sID', 1))
            addr_str = reg.get('address', '0x0000')
            address = int(addr_str, 16) if isinstance(addr_str, str) and addr_str.startswith('0x') else int(addr_str)
            fmt = reg.get('format', 'float')
            quantity = 2 if fmt == 'float' else 1

            # Build read holding registers request (FC=03)
            req = struct.pack('>BBHH', slave_id, FC_READ_HOLDING, address, quantity)
            req = append_crc(req)

            self.port.write(req)
            tx_frame = decode_frame(req, direction="TX",
                                    port_tag=getattr(self.port, 'port', ''))
            if tx_frame:
                self.on_frame(tx_frame)

            # Read response
            resp_bytes = read_frame(self.port)
            if resp_bytes:
                rx_frame = decode_frame(resp_bytes, direction="RX",
                                        port_tag=getattr(self.port, 'port', ''))
                if rx_frame:
                    self.on_frame(rx_frame)

        except Exception as e:
            self.on_error(f"Poll error for {reg.get('name','?')}: {e}")


# ─── Slave Engine ────────────────────────────────────────────────────────────

class SlaveEngine:
    """Responds to master requests using an in-memory register bank."""

    def __init__(self,
                 port,
                 slave_id: int,
                 register_bank: Dict[int, int],
                 on_frame: Callable[[ModbusFrame], None],
                 on_error: Callable[[str], None]):
        self.port = port
        self.slave_id = slave_id
        self.register_bank = register_bank  # address -> uint16 value
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def set_register(self, address: int, value: int):
        with self._lock:
            self.register_bank[address] = value & 0xFFFF

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop,
                                        daemon=True, name="slave")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _serve_loop(self):
        while not self._stop_event.is_set():
            try:
                req_bytes = read_frame(self.port)
                if not req_bytes or len(req_bytes) < 6:
                    continue

                req_frame = decode_frame(req_bytes, direction="TX",
                                         port_tag=getattr(self.port, 'port', ''))
                if not req_frame or not req_frame.valid_crc:
                    continue
                if req_frame.slave_id != self.slave_id:
                    continue

                if req_frame:
                    self.on_frame(req_frame)

                resp = self._build_response(req_bytes)
                if resp:
                    self.port.write(resp)
                    resp_frame = decode_frame(resp, direction="RX",
                                             port_tag=getattr(self.port, 'port', ''))
                    if resp_frame:
                        self.on_frame(resp_frame)

            except Exception as e:
                if not self._stop_event.is_set():
                    self.on_error(f"Slave error: {e}")
                    time.sleep(0.1)

    def _build_response(self, req: bytes) -> Optional[bytes]:
        if len(req) < 6:
            return None
        sid = req[0]
        fc = req[1]
        addr = struct.unpack('>H', req[2:4])[0]
        qty  = struct.unpack('>H', req[4:6])[0]

        if fc == FC_READ_HOLDING:
            byte_count = qty * 2
            resp = bytearray([sid, fc, byte_count])
            with self._lock:
                for i in range(qty):
                    val = self.register_bank.get(addr + i, 0)
                    resp += struct.pack('>H', val)
            return append_crc(bytes(resp))

        elif fc == FC_WRITE_SINGLE_REG and len(req) >= 6:
            val = struct.unpack('>H', req[4:6])[0]
            with self._lock:
                self.register_bank[addr] = val
            # Echo back
            resp = req[:6]
            return append_crc(resp)

        elif fc == FC_WRITE_MULTI_REGS and len(req) >= 7:
            byte_count = req[6]
            with self._lock:
                for i in range(qty):
                    offset = 7 + i * 2
                    if offset + 1 < len(req) - 2:
                        val = struct.unpack('>H', req[offset:offset+2])[0]
                        self.register_bank[addr + i] = val
            resp = bytearray([sid, fc])
            resp += struct.pack('>HH', addr, qty)
            return append_crc(bytes(resp))

        return None
