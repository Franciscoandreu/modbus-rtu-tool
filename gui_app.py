"""
gui_app.py
Single-window CustomTkinter GUI for the Modbus RTU Universal Tool.
Modes: Sniffer (passive) | Master (polling).
Recognized registers are annotated inline as [name][value] in yellow.
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import queue
import os
import struct
import serial
import serial.tools.list_ports
from datetime import datetime
from typing import Optional, Dict, List, Any, Tuple

from modbus_engine import (
    OperationMode, AnalyzerEngine, MasterEngine, SerialNetBridge, SlaveEngine,
    SerialTransport, NetTransport, NetServerTransport,
    ModbusFrame, decode_register_value, encode_register_value,
)
from config_manager import (
    ProjectConfig, RegisterDefinition,
    load_config, load_config_from_string, create_sample_config,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

COLOR_TX      = "#4FC3F7"
COLOR_RX      = "#81C784"
COLOR_ERR     = "#EF9A9A"
COLOR_DECODED = "#FFD54F"
COLOR_DIM     = "#888888"

FONT_MONO    = ("Consolas", 11)
FONT_MONO_SM = ("Consolas", 10)
FONT_LABEL   = ("Segoe UI", 11)
FONT_BOLD    = ("Segoe UI", 11, "bold")
FONT_TITLE   = ("Segoe UI", 13, "bold")


class ModbusApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Modbus RTU Tool  |  Sniffer · Master")
        self.geometry("1100x780")
        self.minsize(900, 600)

        self._config: Optional[ProjectConfig] = None
        self._engine: Any = None
        self._ser: Optional[serial.Serial] = None
        self._running = False
        self._paused  = False
        self._frame_queue: queue.Queue = queue.Queue(maxsize=500)
        self._frame_count = 0
        self._log_entries: List[str] = []
        self._slave_editor: Optional["SlaveRegisterEditor"] = None

        # Last TX seen per (slave_id, fc) so we can map an RX response back to a register.
        # Value: (address, quantity)
        self._pending_tx: Dict[Tuple[int, int], Tuple[int, int]] = {}

        self._build_ui()
        self._process_frame_queue()

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, height=44, corner_radius=0, fg_color="#1a1a2e")
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        ctk.CTkLabel(hdr, text="⚡  Modbus RTU Tool",
                     font=("Segoe UI", 14, "bold"),
                     text_color="#4FC3F7").pack(side="left", padx=14, pady=8)
        self._status_label = ctk.CTkLabel(hdr, text="● Idle",
                                          font=FONT_LABEL, text_color=COLOR_DIM)
        self._status_label.pack(side="right", padx=14)

        ctrl = ctk.CTkFrame(self)
        ctrl.pack(fill="x", padx=10, pady=(8, 4))
        self._build_controls(ctrl)

        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.pack(fill="x", padx=10, pady=(4, 2))
        self._build_toolbar(toolbar)

        log_wrap = ctk.CTkFrame(self)
        log_wrap.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self._build_log(log_wrap)

    def _build_controls(self, parent):
        # Row 0: config file
        row0 = ctk.CTkFrame(parent, fg_color="transparent")
        row0.pack(fill="x", padx=8, pady=(8, 2))
        ctk.CTkLabel(row0, text="Config:", font=FONT_BOLD, width=70,
                     anchor="w").pack(side="left")
        self._config_path_var = tk.StringVar(value="No file loaded")
        ctk.CTkLabel(row0, textvariable=self._config_path_var, font=FONT_MONO_SM,
                     text_color=COLOR_DIM, anchor="w").pack(
                         side="left", expand=True, fill="x", padx=4)
        ctk.CTkButton(row0, text="Browse…", width=80,
                      command=self._browse_config).pack(side="left", padx=2)
        ctk.CTkButton(row0, text="Sample", width=70, fg_color="#37474F",
                      command=self._load_sample_config).pack(side="left", padx=2)

        # Row 1: serial parameters
        row1 = ctk.CTkFrame(parent, fg_color="transparent")
        row1.pack(fill="x", padx=8, pady=2)
        ports = self._get_ports()

        ctk.CTkLabel(row1, text="Port:", font=FONT_LABEL, width=70,
                     anchor="w").pack(side="left")
        self._port_var = tk.StringVar()
        self._port_cb = ctk.CTkComboBox(row1, values=ports or ["(no ports)"],
                                        variable=self._port_var, width=110,
                                        command=lambda v: self._on_port_change(v))
        self._port_cb.pack(side="left", padx=2)
        # Refresh the port list whenever the user opens the dropdown,
        # so it always reflects what's plugged in right now.
        self._hook_port_dropdown(self._port_cb)
        ctk.CTkButton(row1, text="↺", width=28,
                      command=lambda: self._refresh_ports(verbose=True)).pack(
                          side="left", padx=2)
        # Chip info / availability for the selected port.
        self._port_info_var = tk.StringVar(value="")
        ctk.CTkLabel(row1, textvariable=self._port_info_var,
                     font=FONT_MONO_SM, text_color=COLOR_DIM,
                     anchor="w").pack(side="left", padx=(6, 0))
        self._auto_select_default_port()

        for label, attr, vals, default, w in [
            ("Baud",    "baud",     ["1200","2400","4800","9600","19200","38400","57600","115200"], "9600", 90),
            ("Parity",  "parity",   ["None","Even","Odd"], "None", 80),
            ("Stop",    "stop",     ["1","1.5","2"],       "1",    60),
            ("Data",    "databits", ["7","8"],             "8",    50),
        ]:
            ctk.CTkLabel(row1, text=label, font=FONT_LABEL).pack(side="left", padx=(8, 2))
            var = tk.StringVar(value=default)
            setattr(self, f"_{attr}_var", var)
            ctk.CTkComboBox(row1, values=vals, variable=var,
                            width=w).pack(side="left", padx=2)

        ctk.CTkLabel(row1, text="Timeout(ms):", font=FONT_LABEL).pack(side="left", padx=(8, 2))
        self._timeout_var = tk.StringVar(value="50")
        ctk.CTkEntry(row1, textvariable=self._timeout_var,
                     width=60).pack(side="left", padx=2)

        # Row 2: mode + start/stop
        row2 = ctk.CTkFrame(parent, fg_color="transparent")
        row2.pack(fill="x", padx=8, pady=(2, 8))

        ctk.CTkLabel(row2, text="Mode:", font=FONT_BOLD, width=70,
                     anchor="w").pack(side="left")
        self._mode_var = tk.StringVar(value=OperationMode.ANALYZER)
        ctk.CTkRadioButton(row2, text="👁  Sniffer",
                           value=OperationMode.ANALYZER,
                           variable=self._mode_var,
                           command=self._on_mode_change,
                           font=FONT_LABEL).pack(side="left", padx=6)
        ctk.CTkRadioButton(row2, text="🔼  Master",
                           value=OperationMode.MASTER,
                           variable=self._mode_var,
                           command=self._on_mode_change,
                           font=FONT_LABEL).pack(side="left", padx=6)
        ctk.CTkRadioButton(row2, text="🔄  Bridge",
                           value=OperationMode.BRIDGE,
                           variable=self._mode_var,
                           command=self._on_mode_change,
                           font=FONT_LABEL).pack(side="left", padx=6)
        ctk.CTkRadioButton(row2, text="🔽  Slave",
                           value=OperationMode.SLAVE,
                           variable=self._mode_var,
                           command=self._on_mode_change,
                           font=FONT_LABEL).pack(side="left", padx=6)

        self._poll_label = ctk.CTkLabel(row2, text="Poll(s):", font=FONT_LABEL)
        self._poll_var = tk.StringVar(value="1.0")
        self._poll_entry = ctk.CTkEntry(row2, textvariable=self._poll_var, width=60)
        self._poll_label.pack_forget()
        self._poll_entry.pack_forget()

        # Slave-only field: slave ID
        self._slave_id_label = ctk.CTkLabel(row2, text="Slave ID:", font=FONT_LABEL)
        self._slave_id_var = tk.StringVar(value="1")
        self._slave_id_entry = ctk.CTkEntry(row2, textvariable=self._slave_id_var, width=50)
        self._slave_editor_btn = ctk.CTkButton(row2, text="📋 Editor", width=90,
                                                fg_color="#37474F",
                                                command=self._show_slave_editor)
        self._slave_id_label.pack_forget()
        self._slave_id_entry.pack_forget()
        self._slave_editor_btn.pack_forget()

        # Network endpoint controls — shared between Master (when UDP/TCP) and Bridge.
        self._net_host_var = tk.StringVar(value="127.0.0.1")
        self._net_port_var = tk.StringVar(value="5020")
        self._net_transport_var = tk.StringVar(value="UDP")
        self._build_net_controls(row2)

        self._stop_btn = ctk.CTkButton(row2, text="■  Stop", font=FONT_BOLD,
                                       width=90, fg_color="#B71C1C",
                                       hover_color="#C62828",
                                       state="disabled",
                                       command=self._stop_engine)
        self._stop_btn.pack(side="right", padx=2)
        self._start_btn = ctk.CTkButton(row2, text="▶  Start", font=FONT_BOLD,
                                        width=90, fg_color="#1B5E20",
                                        hover_color="#2E7D32",
                                        command=self._start_engine)
        self._start_btn.pack(side="right", padx=2)

    def _build_toolbar(self, parent):
        self._pause_btn = ctk.CTkButton(parent, text="⏸  Pause", width=90,
                                        command=self._toggle_pause)
        self._pause_btn.pack(side="left", padx=2)
        ctk.CTkButton(parent, text="🗑  Clear", width=80,
                      command=self._clear_log).pack(side="left", padx=2)
        ctk.CTkButton(parent, text="💾  Save Log", width=100,
                      command=self._save_log).pack(side="left", padx=2)
        ctk.CTkLabel(parent, text="Filter:", font=FONT_LABEL).pack(side="left", padx=(12, 4))
        self._filter_var = tk.StringVar()
        ctk.CTkEntry(parent, textvariable=self._filter_var, width=180,
                     placeholder_text="hex, name, address…").pack(side="left")

        ctk.CTkLabel(parent, text="Font:", font=FONT_LABEL).pack(side="left", padx=(12, 4))
        self._font_size_var = tk.StringVar(value=str(FONT_MONO[1]))
        ctk.CTkComboBox(parent, values=["8","9","10","11","12","14","16","18","20","24"],
                        variable=self._font_size_var, width=70,
                        command=self._on_font_size_change).pack(side="left")

        self._frame_count_var = tk.StringVar(value="Frames: 0")
        ctk.CTkLabel(parent, textvariable=self._frame_count_var,
                     font=FONT_MONO_SM, text_color=COLOR_DIM).pack(side="right", padx=8)

    def _build_log(self, parent):
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)

        self._log_text = tk.Text(parent, bg="#0d1117", fg="#e6edf3",
                                 font=FONT_MONO, wrap="word",
                                 insertbackground="white",
                                 selectbackground="#264f78",
                                 relief="flat", bd=0, padx=8, pady=6)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(parent, command=self._log_text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self._log_text.configure(yscrollcommand=sb.set)

        self._log_text.tag_configure("TX",      foreground=COLOR_TX)
        self._log_text.tag_configure("RX",      foreground=COLOR_RX)
        self._log_text.tag_configure("ERR",     foreground=COLOR_ERR)
        self._log_text.tag_configure("DECODED", foreground=COLOR_DECODED)
        self._log_text.tag_configure("TS",      foreground="#666666")
        self._log_text.tag_configure("INFO",    foreground=COLOR_DIM)
        self._log_text.configure(state="disabled")

        self._append_info("Ready. Load a configuration file or click 'Sample'.\n")

    def _build_net_controls(self, parent):
        self._trans_label = ctk.CTkLabel(parent, text="Trans:", font=FONT_LABEL)
        self._trans_cb = ctk.CTkComboBox(parent, values=["UDP", "TCP"],
                                         variable=self._net_transport_var, width=80,
                                         command=lambda v: self._on_transport_change())
        self._host_label = ctk.CTkLabel(parent, text="Host:", font=FONT_LABEL)
        self._host_entry = ctk.CTkEntry(parent, textvariable=self._net_host_var, width=110)
        self._port_label = ctk.CTkLabel(parent, text="Port:", font=FONT_LABEL)
        self._port_entry = ctk.CTkEntry(parent, textvariable=self._net_port_var, width=70)
        for w in self._net_widgets_all():
            w.pack_forget()

    def _net_widgets_all(self):
        return [self._trans_label, self._trans_cb,
                self._host_label, self._host_entry,
                self._port_label, self._port_entry]

    def _net_widgets_hostport(self):
        return [self._host_label, self._host_entry,
                self._port_label, self._port_entry]

    # ── Mode / Config Actions ─────────────────────────────────────────────

    def _on_mode_change(self, *args):
        mode = self._mode_var.get()
        # Hide everything optional, then show only what applies.
        self._poll_label.pack_forget()
        self._poll_entry.pack_forget()
        self._slave_id_label.pack_forget()
        self._slave_id_entry.pack_forget()
        self._slave_editor_btn.pack_forget()
        for w in self._net_widgets_all():
            w.pack_forget()

        if mode == OperationMode.MASTER:
            # Poll interval + transport selector (Serial / UDP / TCP).
            self._poll_label.pack(side="left", padx=(12, 2))
            self._poll_entry.pack(side="left", padx=2)
            self._trans_cb.configure(values=["Serial", "UDP", "TCP"])
            if self._net_transport_var.get() not in ("Serial", "UDP", "TCP"):
                self._net_transport_var.set("Serial")
            self._trans_label.pack(side="left", padx=(12, 2))
            self._trans_cb.pack(side="left", padx=2)
            if self._net_transport_var.get() != "Serial":
                for i, w in enumerate(self._net_widgets_hostport()):
                    pad = (8, 2) if i % 2 == 0 else (0, 2)
                    w.pack(side="left", padx=pad)
        elif mode == OperationMode.BRIDGE:
            # Bridge always uses a network endpoint; never Serial here.
            self._trans_cb.configure(values=["UDP", "TCP"])
            if self._net_transport_var.get() not in ("UDP", "TCP"):
                self._net_transport_var.set("UDP")
            for i, w in enumerate(self._net_widgets_all()):
                pad = (8, 2) if i % 2 == 0 else (0, 2)
                w.pack(side="left", padx=pad)
        elif mode == OperationMode.SLAVE:
            # Slave ID + transport (Serial / UDP / TCP — for net, this is the bind address).
            self._slave_id_label.pack(side="left", padx=(12, 2))
            self._slave_id_entry.pack(side="left", padx=2)
            self._slave_editor_btn.pack(side="left", padx=(8, 2))
            self._trans_cb.configure(values=["Serial", "UDP", "TCP"])
            if self._net_transport_var.get() not in ("Serial", "UDP", "TCP"):
                self._net_transport_var.set("Serial")
            self._trans_label.pack(side="left", padx=(12, 2))
            self._trans_cb.pack(side="left", padx=2)
            if self._net_transport_var.get() != "Serial":
                for i, w in enumerate(self._net_widgets_hostport()):
                    pad = (8, 2) if i % 2 == 0 else (0, 2)
                    w.pack(side="left", padx=pad)

    def _on_transport_change(self):
        # Re-show widgets — in Master/Slave mode, host/port appears/disappears
        # depending on whether Serial vs. UDP/TCP is selected.
        if self._mode_var.get() in (OperationMode.MASTER, OperationMode.SLAVE):
            self._on_mode_change()

    def _browse_config(self):
        path = filedialog.askopenfilename(
            title="Open Configuration File",
            filetypes=[("JSON Files", "*.json"), ("All Files", "*.*")])
        if not path:
            return
        try:
            self._config = load_config(path)
            self._config_path_var.set(os.path.basename(path))
            self._apply_config_to_ui()
            self._append_info(f"Loaded: {path}\n")
            self._append_info(f"Device: {self._config.equipment.name} v{self._config.equipment.version}\n")
            self._append_info(f"Registers: {len(self._config.registers)}\n")
        except Exception as e:
            messagebox.showerror("Config Error", str(e))

    def _load_sample_config(self):
        import json as _j
        self._config = load_config_from_string(_j.dumps(create_sample_config()))
        self._config_path_var.set("[sample config]")
        self._apply_config_to_ui()
        self._append_info("Loaded sample configuration.\n")

    def _show_slave_editor(self):
        """Bring the slave register editor to the front, or open it if missing."""
        if not isinstance(self._engine, SlaveEngine) or not self._config:
            return
        if self._slave_editor is None or not self._slave_editor.winfo_exists():
            self._slave_editor = SlaveRegisterEditor(self, self._engine, self._config)
        else:
            self._slave_editor._show_front()

    def _build_slave_bank(self) -> Dict[int, int]:
        """Allocate one uint16 slot per word the config covers (float = 2 words)."""
        bank: Dict[int, int] = {}
        if not self._config:
            return bank
        for r in self._config.registers:
            words = 2 if r.fmt.lower() in ('float', 'int32', 'uint32') else 1
            for off in range(words):
                bank.setdefault(r.address + off, 0)
        return bank

    def _apply_config_to_ui(self):
        if not self._config:
            return
        conn = self._config.connection
        pm = {'N': 'None', 'E': 'Even', 'O': 'Odd'}
        self._port_var.set(conn.com_port)
        self._baud_var.set(str(conn.baudrate))
        self._parity_var.set(pm.get(conn.parity, 'None'))
        self._stop_var.set(str(conn.stopbits))
        self._timeout_var.set(str(conn.timeout))

    # ── Start / Stop Engine ───────────────────────────────────────────────

    def _start_engine(self):
        if self._running:
            return
        mode = self._mode_var.get()
        # Transport kind: Serial/UDP/TCP for Master+Slave, UDP/TCP for Bridge.
        transport_kind = self._net_transport_var.get()
        master_transport_kind = transport_kind  # legacy alias used below

        needs_serial = (
            mode in (OperationMode.ANALYZER, OperationMode.BRIDGE)
            or (mode in (OperationMode.MASTER, OperationMode.SLAVE)
                and transport_kind == "Serial")
        )

        self._ser = None
        if needs_serial:
            port = self._port_var.get().strip()
            if not port:
                messagebox.showwarning("Missing Port", "Selecciona un puerto serie.")
                return
            pm = {'None': 'N', 'Even': 'E', 'Odd': 'O'}
            try:
                self._ser = serial.Serial(
                    port=port,
                    baudrate=int(self._baud_var.get()),
                    parity=pm.get(self._parity_var.get(), 'N'),
                    bytesize=int(self._databits_var.get()),
                    stopbits=float(self._stop_var.get()),
                    timeout=int(self._timeout_var.get()) / 1000.0,
                )
            except Exception as e:
                messagebox.showerror("Serial Error", f"Cannot open {port}:\n{e}")
                return

        self._pending_tx.clear()

        if mode == OperationMode.ANALYZER:
            self._engine = AnalyzerEngine(self._ser, self._on_frame, self._on_engine_error)
        elif mode == OperationMode.BRIDGE:
            host = self._net_host_var.get().strip()
            transport = master_transport_kind.upper()
            try:
                bport = int(self._net_port_var.get())
            except ValueError:
                self._ser.close()
                messagebox.showerror("Bad Port", "El puerto del slave debe ser numérico.")
                return
            if not host:
                self._ser.close()
                messagebox.showwarning("Missing Host", "Indica host del slave.")
                return
            try:
                self._engine = SerialNetBridge(self._ser, host, bport, transport,
                                               self._on_frame, self._on_engine_error)
            except Exception as e:
                self._ser.close()
                messagebox.showerror("Bridge Error", str(e))
                return
        elif mode == OperationMode.MASTER:
            registers = self._config.registers if self._config else []
            poll_regs = [
                {'sID': str(r.slave_id), 'address': r.address_hex,
                 'format': r.fmt, 'name': r.name}
                for r in registers if r.is_readable
            ]
            if not poll_regs:
                if self._ser:
                    self._ser.close()
                messagebox.showwarning("No Registers",
                    "Master mode necesita una config con registros legibles.")
                return
            try:
                interval = float(self._poll_var.get())
            except ValueError:
                interval = 1.0

            if master_transport_kind == "Serial":
                tx = SerialTransport(self._ser)
            else:
                host = self._net_host_var.get().strip()
                if not host:
                    messagebox.showwarning("Missing Host", "Indica host del slave.")
                    return
                try:
                    bport = int(self._net_port_var.get())
                except ValueError:
                    messagebox.showerror("Bad Port", "El puerto del slave debe ser numérico.")
                    return
                try:
                    tx = NetTransport(host, bport, master_transport_kind)
                except Exception as e:
                    messagebox.showerror("Network Error", str(e))
                    return

            self._engine = MasterEngine(tx, poll_regs,
                                        self._on_frame, self._on_engine_error, interval)
        elif mode == OperationMode.SLAVE:
            if not self._config or not self._config.registers:
                if self._ser:
                    self._ser.close()
                messagebox.showwarning("No Registers",
                    "Slave mode necesita una config con registros.")
                return
            try:
                slave_id = int(self._slave_id_var.get())
            except ValueError:
                if self._ser:
                    self._ser.close()
                messagebox.showerror("Bad Slave ID", "Slave ID debe ser numérico.")
                return
            bank = self._build_slave_bank()

            if transport_kind == "Serial":
                tx = SerialTransport(self._ser)
            else:
                host = self._net_host_var.get().strip()
                if not host:
                    messagebox.showwarning("Missing Host", "Indica la dirección a la que vincular el slave (ej. 0.0.0.0).")
                    return
                try:
                    bport = int(self._net_port_var.get())
                except ValueError:
                    messagebox.showerror("Bad Port", "Puerto debe ser numérico.")
                    return
                try:
                    tx = NetServerTransport(host, bport, transport_kind)
                except Exception as e:
                    messagebox.showerror("Network Error", str(e))
                    return

            self._engine = SlaveEngine(tx, slave_id, bank,
                                       self._on_frame, self._on_engine_error)

        try:
            self._engine.start()
        except Exception as e:
            self._engine = None
            if self._ser and self._ser.is_open:
                self._ser.close()
            self._ser = None
            messagebox.showerror("Engine Error", f"Cannot start {mode}:\n{e}")
            return

        self._running = True
        self._paused = False
        self._start_btn.configure(state="disabled")
        self._stop_btn.configure(state="normal")

        if mode == OperationMode.SLAVE:
            self._slave_editor = SlaveRegisterEditor(self, self._engine, self._config)

        # Build status string describing the actual endpoint(s) in use.
        ser_tag = self._port_var.get().strip() if needs_serial else ""
        net_tag = (f"{master_transport_kind.upper()}://"
                   f"{self._net_host_var.get()}:{self._net_port_var.get()}")
        if mode == OperationMode.BRIDGE:
            endpoint = f"{ser_tag}  ↔  {net_tag}"
        elif mode == OperationMode.MASTER and master_transport_kind != "Serial":
            endpoint = net_tag
        else:
            endpoint = ser_tag
        self._set_status(f"● Running  [{mode}]  {endpoint}", "#81C784")
        self._append_info(f"[{datetime.now().strftime('%H:%M:%S')}] Engine started: {mode} on {endpoint}\n")

    def _stop_engine(self):
        if not self._running:
            return
        if self._slave_editor is not None:
            try:
                self._slave_editor.destroy()
            except Exception:
                pass
            self._slave_editor = None
        if self._engine:
            self._engine.stop()
            self._engine = None
        if self._ser and self._ser.is_open:
            self._ser.close()
        self._ser = None
        self._running = False
        self._start_btn.configure(state="normal")
        self._stop_btn.configure(state="disabled")
        self._set_status("● Idle", COLOR_DIM)
        self._append_info(f"[{datetime.now().strftime('%H:%M:%S')}] Engine stopped.\n")

    # ── Frame Pipeline ────────────────────────────────────────────────────

    def _on_frame(self, frame: ModbusFrame):
        try:
            self._frame_queue.put_nowait(frame)
        except queue.Full:
            pass

    def _on_engine_error(self, msg: str):
        self.after(0, lambda: self._append_info(f"[ERR] {msg}\n", "ERR"))

    def _process_frame_queue(self):
        for _ in range(20):
            try:
                frame = self._frame_queue.get_nowait()
            except queue.Empty:
                break
            if not self._paused:
                self._annotate(frame)
                self._display_frame(frame)
        self.after(50, self._process_frame_queue)

    def _annotate(self, frame: ModbusFrame):
        """Populate frame.decoded_entries by matching the raw bytes to registers."""
        if not self._config:
            return

        regs_by_addr = self._config.registers_by_address()

        # TX with explicit address: cache it for later RX, and decode if it carries data
        # (FC06 single write embeds the value alongside the address).
        if frame.address is not None:
            self._pending_tx[(frame.slave_id, frame.function_code)] = (
                frame.address, frame.quantity or 1)
            if frame.data_bytes:
                for reg in regs_by_addr.get(frame.address, []):
                    val = decode_register_value(frame.data_bytes, reg.fmt,
                                                reg.byteorder, reg.wordorder,
                                                reg.factor, reg.mask)
                    if val is not None:
                        frame.decoded_entries.append((reg.category, reg.name, val))
            return

        # RX without address: look up the most recent matching TX.
        if frame.data_bytes:
            key = (frame.slave_id, frame.function_code)
            pending = self._pending_tx.get(key)
            if pending is None:
                return
            addr, _qty = pending
            for reg in regs_by_addr.get(addr, []):
                val = decode_register_value(frame.data_bytes, reg.fmt,
                                            reg.byteorder, reg.wordorder,
                                            reg.factor, reg.mask)
                if val is not None:
                    frame.decoded_entries.append((reg.category, reg.name, val))

    def _display_frame(self, frame: ModbusFrame):
        hex_str = frame.hex_str()
        decoded_str = self._format_decoded(frame)

        filt = self._filter_var.get().strip().lower()
        if filt and filt not in hex_str.lower() and filt not in decoded_str.lower():
            return

        self._frame_count += 1
        self._frame_count_var.set(f"Frames: {self._frame_count}")
        ts = datetime.fromtimestamp(frame.timestamp).strftime("%H:%M:%S.%f")[:-3]
        dir_tag = "TX" if frame.direction == "TX" else "RX"
        crc_str = "" if frame.valid_crc else "  [CRC ERR]"

        self._log_text.configure(state="normal")
        self._log_text.insert("end", f"[{ts}] ", "TS")
        self._log_text.insert("end", f"[{frame.direction}] ", dir_tag)
        body_tag = "ERR" if not frame.valid_crc else dir_tag
        self._log_text.insert("end", f"{hex_str}{crc_str}", body_tag)
        if decoded_str:
            self._log_text.insert("end", f"  {decoded_str}", "DECODED")
        self._log_text.insert("end", "\n")
        self._log_text.see("end")
        self._log_text.configure(state="disabled")

        self._log_entries.append(f"[{ts}] [{frame.direction}] {hex_str}"
                                 + (f"  {decoded_str}" if decoded_str else ""))

    @staticmethod
    def _fmt_value(v: Any) -> str:
        if isinstance(v, float):
            return f"{v:.4g}"
        return str(v)

    def _format_decoded(self, frame: ModbusFrame) -> str:
        """Render decoded_entries as inline tags `[Category][Name][Value]`.
        Alarms (category == 'Alarms') drop the value: shown as `[Alarms][Name]`
        when active (truthy) and omitted when inactive (0)."""
        if not frame.decoded_entries:
            return ""
        parts: List[str] = []
        for cat, name, val in frame.decoded_entries:
            cat_tag = f"[{cat}]" if cat else ""
            if cat.lower() == "alarms":
                if val:
                    parts.append(f"{cat_tag}[{name}]")
                # else: alarm inactive → omit entirely
            else:
                parts.append(f"{cat_tag}[{name}][{self._fmt_value(val)}]")
        return "".join(parts)

    # ── Toolbar Actions ───────────────────────────────────────────────────

    def _on_font_size_change(self, value: str):
        try:
            size = int(value)
        except ValueError:
            return
        self._log_text.configure(font=(FONT_MONO[0], size))

    def _toggle_pause(self):
        self._paused = not self._paused
        self._pause_btn.configure(text="▶  Resume" if self._paused else "⏸  Pause")

    def _clear_log(self):
        self._log_text.configure(state="normal")
        self._log_text.delete("1.0", "end")
        self._log_text.configure(state="disabled")
        self._frame_count = 0
        self._frame_count_var.set("Frames: 0")
        self._log_entries.clear()

    def _save_log(self):
        if not self._log_entries:
            messagebox.showinfo("Empty Log", "No hay frames para guardar.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
            initialfile=f"modbus_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        if path:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(f"# Modbus RTU Traffic Log\n# {datetime.now().isoformat()}\n\n")
                f.write('\n'.join(self._log_entries))
            self._append_info(f"Log saved: {path}\n")

    # ── Helpers ───────────────────────────────────────────────────────────

    def _set_status(self, text: str, color: str):
        self._status_label.configure(text=text, text_color=color)

    def _append_info(self, text: str, tag: str = "INFO"):
        self._log_text.configure(state="normal")
        self._log_text.insert("end", text, tag)
        self._log_text.see("end")
        self._log_text.configure(state="disabled")

    def _get_ports(self) -> List[str]:
        return [p.device for p in serial.tools.list_ports.comports()]

    def _refresh_ports(self, verbose: bool = False):
        ports = self._get_ports() or ["(no ports)"]
        self._port_cb.configure(values=ports)
        if verbose:
            self._append_info(f"Ports refreshed: {ports}\n")
        # Keep the chip-info label in sync with whatever is currently selected.
        self._on_port_change(self._port_var.get())

    @staticmethod
    def _is_usb_vcp(info) -> bool:
        """Heuristic: any port the OS sees as a USB device is a VCP candidate."""
        return info.vid is not None or 'USB' in (info.hwid or '').upper()

    @staticmethod
    def _port_is_free(device: str) -> bool:
        """Open the port briefly (with DTR/RTS held low to avoid resetting
        attached boards) and close it. Returns False if it's already in use
        or doesn't exist."""
        if not device or device.startswith("("):
            return False
        s = serial.Serial()
        s.port = device
        s.dtr = False
        s.rts = False
        try:
            s.open()
            s.close()
            return True
        except Exception:
            return False

    def _auto_select_default_port(self):
        """Pick the first free USB-VCP port as the default. Falls back to the
        first port in the list otherwise."""
        ports_info = list(serial.tools.list_ports.comports())
        for info in ports_info:
            if self._is_usb_vcp(info) and self._port_is_free(info.device):
                self._port_var.set(info.device)
                self._on_port_change(info.device)
                return
        if ports_info:
            self._port_var.set(ports_info[0].device)
            self._on_port_change(ports_info[0].device)

    def _on_port_change(self, value: str):
        """Update the chip-info label to describe the selected port."""
        if not value or value.startswith("("):
            self._port_info_var.set("")
            return
        info = next((i for i in serial.tools.list_ports.comports()
                     if i.device == value), None)
        if info is None:
            self._port_info_var.set("(unknown)")
            return
        desc = info.description or info.manufacturer or ""
        # Trim the trailing "(COM5)" pyserial appends to the description.
        if desc.endswith(f"({value})"):
            desc = desc[: -(len(value) + 3)].strip()
        free = self._port_is_free(value)
        suffix = "free" if free else "busy"
        self._port_info_var.set(f"{desc} — {suffix}" if desc else f"({suffix})")

    def _hook_port_dropdown(self, combo: ctk.CTkComboBox):
        """Refresh the port list right before the dropdown opens."""
        original_open = combo._open_dropdown_menu

        def _open_with_refresh():
            self._refresh_ports()
            original_open()

        combo._open_dropdown_menu = _open_with_refresh

    def on_closing(self):
        if self._running:
            self._stop_engine()
        self.destroy()


class _ValueEditDialog(ctk.CTkToplevel):
    def __init__(self, parent, reg_name: str, current_value: str):
        super().__init__(parent)
        self.title(f"Edit: {reg_name}")
        self.geometry("320x140")
        self.resizable(False, False)
        self.result: Optional[str] = None
        self.grab_set()
        ctk.CTkLabel(self, text=f"New value for  {reg_name}:",
                     font=FONT_BOLD).pack(pady=(16, 4))
        self._entry_var = tk.StringVar(value=current_value if current_value != "—" else "0")
        entry = ctk.CTkEntry(self, textvariable=self._entry_var, width=200)
        entry.pack(pady=4)
        entry.focus()
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(pady=8)
        ctk.CTkButton(row, text="OK", width=80,
                      command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(row, text="Cancel", width=80, fg_color="#37474F",
                      command=self.destroy).pack(side="left", padx=6)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def _ok(self):
        self.result = self._entry_var.get().strip()
        self.destroy()


class SlaveRegisterEditor(ctk.CTkToplevel):
    """Live-edit window for the slave's register bank.
    Double-click on the Value column opens a small dialog and pushes the
    new value into the engine's bank with the right packing per format."""

    def __init__(self, parent, slave_engine: SlaveEngine, config):
        super().__init__(parent)
        # On Windows, CTkToplevel often flashes (briefly shown with default
        # theme then redrawn). Hide until everything's built, then show.
        self.withdraw()
        self.title("Slave Registers — Live Edit")
        self.geometry("640x500")
        self._engine = slave_engine
        self._config = config
        self._build_ui()
        self._populate()
        # Closing the X just hides — the parent re-opens via "📋 Editor" button.
        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        self.after(80, self._show_front)

    def _show_front(self):
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except Exception:
            pass

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(10, 4))
        ctk.CTkLabel(hdr, text="Doble clic en Value para editar.",
                     font=FONT_LABEL, text_color=COLOR_DIM).pack(side="left")

        wrap = ctk.CTkFrame(self)
        wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        style = ttk.Style()
        style.configure("SlaveEdit.Treeview",
                        background="#161b22", foreground="#e6edf3",
                        fieldbackground="#161b22", rowheight=22,
                        font=("Consolas", 10))
        style.configure("SlaveEdit.Treeview.Heading",
                        background="#21262d", foreground="#8b949e",
                        font=("Segoe UI", 10, "bold"), relief="flat")
        style.map("SlaveEdit.Treeview",
                  background=[("selected", "#264f78")],
                  foreground=[("selected", "#ffffff")])

        cols = ("addr", "name", "category", "fmt", "value")
        self._tree = ttk.Treeview(wrap, columns=cols, show="headings",
                                  style="SlaveEdit.Treeview")
        headers = {"addr": ("Address", 90), "name": ("Name", 200),
                   "category": ("Category", 110), "fmt": ("Type", 70),
                   "value": ("Value", 130)}
        for c, (h, w) in headers.items():
            self._tree.heading(c, text=h)
            self._tree.column(c, width=w,
                              anchor="w" if c in ("name", "category") else "center")
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self._tree.tag_configure("even", background="#0d1117")
        self._tree.tag_configure("odd",  background="#161b22")
        self._tree.bind("<Double-1>", self._on_double_click)

    def _populate(self):
        for i, r in enumerate(self._config.registers):
            tag = "even" if i % 2 == 0 else "odd"
            self._tree.insert("", "end", iid=str(i), tags=(tag,),
                              values=(r.address_hex, r.name, r.category,
                                      r.fmt, "0"))

    def _on_double_click(self, event):
        if self._tree.identify("region", event.x, event.y) != "cell":
            return
        # column #5 is "value"
        if self._tree.identify_column(event.x) != "#5":
            return
        row_id = self._tree.identify_row(event.y)
        if not row_id:
            return
        try:
            reg = self._config.registers[int(row_id)]
        except (ValueError, IndexError):
            return
        current = self._tree.set(row_id, "value")
        dialog = _ValueEditDialog(self, reg.name, current)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        if self._apply(reg, dialog.result):
            self._tree.set(row_id, "value", dialog.result)

    def _apply(self, reg, raw: str) -> bool:
        fmt = (reg.fmt or "").lower()
        try:
            if fmt == "bit":
                bit_on = raw.strip().lower() in ("1", "true", "on", "yes")
                mask = int(reg.mask, 16) if isinstance(reg.mask, str) else (reg.mask or 0)
                current = self._engine.register_bank.get(reg.address, 0)
                new_word = (current | mask) if bit_on else (current & ~mask & 0xFFFF)
                self._engine.set_register(reg.address, new_word)
                return True
            words = encode_register_value(raw, reg.fmt, reg.byteorder,
                                          reg.wordorder, reg.factor)
            if not words:
                messagebox.showerror("Unsupported",
                                     f"Formato {reg.fmt} no soportado.")
                return False
            self._engine.set_register_words(reg.address, words)
            return True
        except (ValueError, struct.error):
            messagebox.showerror("Invalid Value",
                                 "Introduce un valor compatible con el formato.")
            return False


def main():
    app = ModbusApp()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    app.mainloop()


if __name__ == "__main__":
    main()
