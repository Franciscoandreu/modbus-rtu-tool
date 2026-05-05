"""
virtual_bridge.py
─────────────────────────────────────────────────────────────────────────────
Puente TCP puro entre COM1 (RS485) y cualquier cliente TCP.

SIN RFC2217 — bytes en bruto, sin negociación de protocolo.

Arquitectura:
  [Slave RS485] ── COM1 ── [VirtualBridgeServer] ── TCP:52000 ── [Master Python]

Cliente Python (bridge.py):
    ser = serial.Serial()
    ser._port    = None
    ser.baudrate = 9600
    ... o simplemente usar socket directamente (ver bridge.py)
─────────────────────────────────────────────────────────────────────────────
"""

import socket
import threading
import time
import logging
from typing import Optional, Callable

logger = logging.getLogger(__name__)


class VirtualBridgeServer:
    """
    Abre COM1 (serial real) y lo expone como servidor TCP en localhost:PORT.
    Relay bidireccional en bruto — sin RFC2217, sin overhead de protocolo.

    El cliente se conecta con un socket TCP normal y envía/recibe
    bytes Modbus RTU directamente.
    """

    DEFAULT_PORT = 52000

    def __init__(self,
                 real_serial,
                 tcp_port: int = DEFAULT_PORT,
                 on_data: Optional[Callable[[bytes, str], None]] = None,
                 on_status: Optional[Callable[[str], None]] = None):
        self.serial   = real_serial
        self.tcp_port = tcp_port
        self.on_data  = on_data
        self.on_status= on_status

        self._stop        = threading.Event()
        self._server_sock: Optional[socket.socket] = None
        self._accept_thr:  Optional[threading.Thread] = None
        self._conn_lock   = threading.Lock()
        self._conn:        Optional[socket.socket] = None

    # ── Public ────────────────────────────────────────────────────────────

    def start(self):
        self._stop.clear()
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_sock.settimeout(1.0)
        self._server_sock.bind(('127.0.0.1', self.tcp_port))
        self._server_sock.listen(1)
        self._accept_thr = threading.Thread(target=self._accept_loop,
                                            daemon=True, name="vbridge-accept")
        self._accept_thr.start()
        self._notify(f"TCP bridge listo en  127.0.0.1:{self.tcp_port}")
        self._notify(f"Conecta tu script Python a:  ('127.0.0.1', {self.tcp_port})")

    def stop(self):
        self._stop.set()
        with self._conn_lock:
            if self._conn:
                try: self._conn.close()
                except Exception: pass
                self._conn = None
        if self._server_sock:
            try: self._server_sock.close()
            except Exception: pass
        if self._accept_thr:
            self._accept_thr.join(timeout=2.0)
        self._notify("TCP bridge detenido.")

    @property
    def address(self) -> str:
        return f"socket://127.0.0.1:{self.tcp_port}"

    # ── Internal ──────────────────────────────────────────────────────────

    def _notify(self, msg: str):
        logger.info(msg)
        if self.on_status:
            self.on_status(msg)

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            self._notify(f"Master conectado desde {addr[0]}:{addr[1]}")
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(0.05)

            # Cerrar conexión anterior si existía
            with self._conn_lock:
                if self._conn:
                    try: self._conn.close()
                    except Exception: pass
                self._conn = conn

            # Dos hilos: serial→tcp y tcp→serial
            t1 = threading.Thread(target=self._serial_to_tcp, args=(conn,),
                                  daemon=True, name="vb-s2t")
            t2 = threading.Thread(target=self._tcp_to_serial, args=(conn,),
                                  daemon=True, name="vb-t2s")
            t1.start()
            t2.start()

    def _serial_to_tcp(self, conn: socket.socket):
        """Lee del puerto serie → envía al cliente TCP."""
        self.serial.timeout = 0.02
        while not self._stop.is_set():
            try:
                waiting = self.serial.in_waiting
                data = self.serial.read(waiting if waiting > 0 else 1)
                if data:
                    try:
                        conn.sendall(data)          # prioridad: reenvío primero
                    except (OSError, BrokenPipeError):
                        break
                    if self.on_data:
                        self.on_data(data, "RX")    # luego notificar GUI
            except Exception:
                if not self._stop.is_set():
                    time.sleep(0.005)

        self._notify("serial→tcp thread terminado.")

    def _tcp_to_serial(self, conn: socket.socket):
        """Lee del cliente TCP → escribe en el puerto serie."""
        while not self._stop.is_set():
            try:
                data = conn.recv(256)
                if not data:
                    break
                self.serial.write(data)             # prioridad: reenvío primero
                if self.on_data:
                    self.on_data(data, "TX")        # luego notificar GUI
            except socket.timeout:
                continue
            except (OSError, BrokenPipeError):
                break
            except Exception:
                if not self._stop.is_set():
                    time.sleep(0.005)

        self._notify("Master desconectado.")
        with self._conn_lock:
            if self._conn is conn:
                self._conn = None
