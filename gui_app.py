"""
gui_app.py
Single-window CustomTkinter GUI for the Modbus RTU Universal Tool.
Modes: Sniffer (passive) | Master (polling).
Recognized registers are annotated inline as [name][value] in yellow.
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import json
import queue
import os
import random
import struct
import serial
import serial.tools.list_ports
from datetime import datetime
from typing import Optional, Dict, List, Any, Tuple

from modbus_engine import (
    OperationMode, AnalyzerEngine, MasterEngine, SerialNetBridge, SlaveEngine,
    SerialTransport, NetTransport, NetServerTransport,
    ModbusFrame, decode_register_value, encode_register_value,
    space_for_fc, unpack_bits, FC_WRITE_MULTI_COILS,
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

# Session state (last-used settings + register connections), saved as you
# change things and restored on startup. Overridable for tests.
SESSION_FILE = os.environ.get("MODBUS_TOOL_SESSION") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "session_state.json")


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

        # Session persistence: register connections survive Stop/Start and
        # app restarts. Keyed by "addr_hex|name" -> list of hex target addrs.
        self._saved_connections: Dict[str, List[str]] = {}
        self._loaded_config_path: Optional[str] = None
        self._loading_session = False
        self._save_after: Optional[str] = None
        # Slave editor "Simular" switch ("1"/"0"); lives here so it persists.
        self._slave_sim_var = tk.StringVar(value="1")

        self._build_ui()
        self._load_session()
        self._wire_session_autosave()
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

        self._log_wrap = ctk.CTkFrame(self)
        self._log_wrap.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self._build_log(self._log_wrap)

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
        # Column 0 = traffic log, column 2 = embedded slave editor (when shown).
        # The "half" uniform group keeps them at exactly 50/50 of the width.
        parent.columnconfigure(0, weight=1, uniform="half")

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

    # ── Session persistence ───────────────────────────────────────────────

    def _session_vars(self) -> Dict[str, tk.StringVar]:
        return {
            "port": self._port_var, "baud": self._baud_var,
            "parity": self._parity_var, "stop": self._stop_var,
            "databits": self._databits_var, "timeout": self._timeout_var,
            "mode": self._mode_var, "poll": self._poll_var,
            "slave_id": self._slave_id_var,
            "net_host": self._net_host_var, "net_port": self._net_port_var,
            "net_transport": self._net_transport_var,
            "font_size": self._font_size_var,
            "slave_sim": self._slave_sim_var,
        }

    def _wire_session_autosave(self):
        """Save the session (debounced) every time any control changes."""
        for var in self._session_vars().values():
            var.trace_add("write", lambda *a: self._schedule_session_save())

    def _schedule_session_save(self):
        if self._loading_session:
            return
        if self._save_after is not None:
            self.after_cancel(self._save_after)
        self._save_after = self.after(400, self._save_session)

    def _save_session(self):
        if self._save_after is not None:
            try:
                self.after_cancel(self._save_after)
            except Exception:
                pass
        self._save_after = None
        state = {
            "config_path": self._loaded_config_path,
            "ui": {k: v.get() for k, v in self._session_vars().items()},
            "connections": self._saved_connections,
        }
        try:
            with open(SESSION_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
        except OSError:
            pass  # never let a save failure break the app

    def _load_session(self):
        try:
            with open(SESSION_FILE, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            return
        self._loading_session = True
        try:
            path = state.get("config_path")
            if path and os.path.isfile(path):
                try:
                    self._config = load_config(path)
                    self._loaded_config_path = path
                    self._config_path_var.set(os.path.basename(path))
                    self._append_info(f"Session: config reloaded ({os.path.basename(path)})\n")
                except Exception:
                    pass
            svars = self._session_vars()
            for key, value in (state.get("ui") or {}).items():
                if key in svars and isinstance(value, str) and value:
                    svars[key].set(value)
            conns = state.get("connections")
            if isinstance(conns, dict):
                self._saved_connections = {
                    k: [str(t) for t in v] for k, v in conns.items()
                    if isinstance(v, list)
                }
            # Re-render widgets that depend on the restored values.
            self._on_mode_change()
            self._on_font_size_change(self._font_size_var.get())
            self._on_port_change(self._port_var.get())
        finally:
            self._loading_session = False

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
            self._loaded_config_path = path
            self._schedule_session_save()
            self._config_path_var.set(os.path.basename(path))
            self._apply_config_to_ui()
            self._append_info(f"Loaded: {path}\n")
            self._append_info(f"Device: {self._config.equipment.name} v{self._config.equipment.version}\n")
            self._append_info(f"Registers: {len(self._config.registers)}\n")
        except Exception as e:
            messagebox.showerror("Config Error", str(e))

    def _load_sample_config(self):
        self._config = load_config_from_string(json.dumps(create_sample_config()))
        self._loaded_config_path = None
        self._schedule_session_save()
        self._config_path_var.set("[sample config]")
        self._apply_config_to_ui()
        self._append_info("Loaded sample configuration.\n")

    def _show_slave_editor(self):
        """Toggle the embedded slave register editor panel next to the log."""
        if not isinstance(self._engine, SlaveEngine) or not self._config:
            return
        if self._slave_editor is None or not self._slave_editor.winfo_exists():
            self._mount_slave_editor()
        elif self._slave_editor.winfo_ismapped():
            self._slave_editor.grid_remove()
            self._log_wrap.columnconfigure(2, weight=0)
        else:
            self._slave_editor.grid()
            self._log_wrap.columnconfigure(2, weight=1, uniform="half")

    def _mount_slave_editor(self):
        """Show the register editor as a panel occupying the right half of the
        log area (no separate window)."""
        self._slave_editor = SlaveRegisterEditor(self._log_wrap, self._engine,
                                                 self._config, app=self)
        self._slave_editor.grid(row=0, column=2, sticky="nsew", padx=(6, 0))
        self._log_wrap.columnconfigure(2, weight=1, uniform="half")

    def _unmount_slave_editor(self):
        if self._slave_editor is not None:
            try:
                self._slave_editor.destroy()
            except Exception:
                pass
            self._slave_editor = None
        self._log_wrap.columnconfigure(2, weight=0)

    def _build_slave_banks(self) -> Dict[str, Dict[int, int]]:
        """One bank per Modbus data space. Registers get a slot per word they
        occupy (float/int32 = 2, int64/double = 4; coils and discrete inputs are
        always 1 bit). Registers served locally by the device (`source`:
        hct_dio, hct_aio, const…) have no bus address and are skipped."""
        banks: Dict[str, Dict[int, int]] = {
            'holding': {}, 'input': {}, 'coil': {}, 'discrete': {}}
        if not self._config:
            return banks
        for r in self._config.registers:
            if r.is_local:
                continue
            bank = banks[r.space]
            words = 1 if r.is_bit_space else r.word_count
            for off in range(words):
                bank.setdefault(r.address + off, 0)
        # Numeric registers start at the middle of their accepted range instead
        # of 0; bits, alarms and words that hold bit flags stay at 0 (inactive).
        bit_words = SlaveRegisterEditor.bit_words(self._config)
        for r in self._config.registers:
            if not SlaveRegisterEditor.is_numeric(r, bit_words):
                continue
            lo, hi = SlaveRegisterEditor.sim_range(r)
            words = SlaveRegisterEditor.encode_display(r, (lo + hi) / 2)
            if words:
                for off, w in enumerate(words):
                    banks[r.space][r.address + off] = w
        return banks

    def _apply_config_to_ui(self):
        if not self._config:
            return
        conn = self._config.connection
        pm = {'N': 'None', 'E': 'Even', 'O': 'Odd'}
        # Only override the port when the config actually names one, so a
        # config without "COM" doesn't drag the user off the port in use.
        if conn.com_port:
            self._port_var.set(conn.com_port)
        self._baud_var.set(str(conn.baudrate))
        self._parity_var.set(pm.get(conn.parity, 'None'))
        self._stop_var.set(str(conn.stopbits))
        self._timeout_var.set(str(conn.timeout))
        sid = self._config_slave_id()
        if sid is not None:
            self._slave_id_var.set(str(sid))

    def _config_slave_id(self) -> Optional[int]:
        """The slave ID this config describes: the one most of its registers
        use, falling back to the Connection block."""
        if not self._config:
            return None
        ids = [r.slave_id for r in self._config.registers if not r.is_local]
        if ids:
            return max(set(ids), key=ids.count)
        return self._config.connection.slave_id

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
                 'format': r.fmt, 'name': r.name,
                 'read': r.read_fc, 'words': r.word_count}
                for r in registers if r.is_readable and not r.is_local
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
            banks = self._build_slave_banks()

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

            self._engine = SlaveEngine(tx, slave_id, banks['holding'],
                                       self._on_frame, self._on_engine_error,
                                       input_bank=banks['input'],
                                       coil_bank=banks['coil'],
                                       discrete_bank=banks['discrete'])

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
            self._mount_slave_editor()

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
        self._unmount_slave_editor()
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
            # In Slave mode, light up the editor rows the master is querying.
            # Done even while paused: it reflects live bus activity, not the log.
            # Only master requests count (direction TX) — write responses echo
            # the address and would otherwise double-count.
            if (self._slave_editor is not None
                    and self._slave_editor.winfo_exists()
                    and frame.address is not None
                    and frame.direction == "TX"):
                self._slave_editor.mark_read(frame.slave_id, frame.address,
                                             frame.quantity or 1,
                                             frame.function_code)
        self.after(50, self._process_frame_queue)

    def _annotate(self, frame: ModbusFrame):
        """Populate frame.decoded_entries by matching the raw bytes to registers."""
        if not self._config:
            return

        regs_by_addr = self._config.registers_by_address()
        # Only registers of the space the function code addresses: a FC01 read
        # of 200 is coil 200, never the holding register at 200.
        space = space_for_fc(frame.function_code)

        def regs_at(address: int) -> List[RegisterDefinition]:
            return [r for r in regs_by_addr.get(address, [])
                    if not r.is_local and (space is None or r.space == space)]

        def add_bits(address: int, data: bytes, count: int):
            for i, bit in enumerate(unpack_bits(data, count)):
                for reg in regs_at(address + i):
                    frame.decoded_entries.append((reg.category, reg.name, bit))

        # TX with explicit address: cache it for later RX, and decode if it carries data
        # (FC06 single write embeds the value alongside the address).
        if frame.address is not None:
            self._pending_tx[(frame.slave_id, frame.function_code)] = (
                frame.address, frame.quantity or 1)
            if frame.data_bytes:
                if space in ("coil", "discrete"):
                    if frame.function_code == FC_WRITE_MULTI_COILS:
                        add_bits(frame.address, frame.data_bytes,
                                 frame.quantity or 1)
                    else:   # FC05: 0xFF00 = on, 0x0000 = off
                        on = 1 if frame.data_bytes[:2] == b"\xff\x00" else 0
                        for reg in regs_at(frame.address):
                            frame.decoded_entries.append(
                                (reg.category, reg.name, on))
                else:
                    for reg in regs_at(frame.address):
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
            addr, qty = pending
            qty = qty or 1
            if space in ("coil", "discrete"):
                add_bits(addr, frame.data_bytes, qty)
                return
            # Split a block response across every register it covers, so a
            # multi-register read (the HCT `blocks`) annotates them all.
            for off in range(qty):
                chunk_start = off * 2
                for reg in regs_at(addr + off):
                    chunk = frame.data_bytes[chunk_start:
                                             chunk_start + reg.word_count * 2]
                    if len(chunk) < reg.word_count * 2:
                        continue
                    val = decode_register_value(chunk, reg.fmt,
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
        self._save_session()  # final flush so nothing debounced is lost
        self.destroy()


class SlaveRegisterEditor(ctk.CTkFrame):
    """Embedded live-edit panel for the slave's register bank, shown side by
    side with the traffic log (right half). Double-click on the Value column
    edits the cell in place with an inline Entry — Enter applies, Escape
    cancels. No popup windows; errors go to the status line at the top."""

    STATUS_DEFAULT = "Doble clic en Value/Connect para editar  ·  Enter aplica · Esc cancela"

    WRITE_FCS = {5, 6, 15, 16}

    def __init__(self, parent, slave_engine: SlaveEngine, config, app=None):
        super().__init__(parent)
        self._engine = slave_engine
        self._config = config
        self._app = app
        self._edit_entry: Optional[tk.Entry] = None
        self._edit_row: Optional[str] = None
        self._edit_col: Optional[str] = None
        self._read_counts: Dict[str, int] = {}
        self._write_counts: Dict[str, int] = {}
        self._written_rows: set = set()
        # Rows edited by hand: the simulation leaves them alone.
        self._pinned_rows: set = set()
        # row_id -> list of target addresses that mirror this register's value
        self._connections: Dict[str, List[int]] = {}
        self._sim_var = app._slave_sim_var if app is not None else tk.StringVar(value="1")
        self._sim_after: Optional[str] = None
        self._build_ui()
        self._populate()
        self._sim_after = self.after(self.SIM_PERIOD_MS, self._sim_tick)

    def destroy(self):
        if self._sim_after is not None:
            try:
                self.after_cancel(self._sim_after)
            except Exception:
                pass
            self._sim_after = None
        super().destroy()

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(8, 4))
        ctk.CTkLabel(hdr, text="Slave Registers — Live Edit",
                     font=FONT_BOLD, text_color="#4FC3F7").pack(side="left")
        ctk.CTkSwitch(hdr, text="Simular", variable=self._sim_var,
                      onvalue="1", offvalue="0", font=FONT_LABEL,
                      width=40).pack(side="left", padx=(12, 0))
        self._status_var = tk.StringVar(value=self.STATUS_DEFAULT)
        self._status_label = ctk.CTkLabel(hdr, textvariable=self._status_var,
                                          font=FONT_MONO_SM,
                                          text_color=COLOR_DIM, anchor="e")
        self._status_label.pack(side="right")

        wrap = ctk.CTkFrame(self)
        wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        style = ttk.Style()
        style.configure("SlaveEdit.Treeview",
                        background="#161b22", foreground="#e6edf3",
                        fieldbackground="#161b22", rowheight=28,
                        font=("Consolas", 13))
        style.configure("SlaveEdit.Treeview.Heading",
                        background="#21262d", foreground="#8b949e",
                        font=("Segoe UI", 11, "bold"), relief="flat")
        style.map("SlaveEdit.Treeview",
                  background=[("selected", "#264f78")],
                  foreground=[("selected", "#ffffff")])

        cols = ("addr", "name", "category", "fmt", "value", "range",
                "reads", "writes", "connect")
        self._tree = ttk.Treeview(wrap, columns=cols, show="headings",
                                  style="SlaveEdit.Treeview")
        headers = {"addr": ("Address", 88), "name": ("Name", 160),
                   "category": ("Category", 90), "fmt": ("Type", 60),
                   "value": ("Value", 100), "range": ("Accepted", 120),
                   "reads": ("Reads", 65), "writes": ("Writes", 65),
                   "connect": ("Connect", 110)}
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
        # Rows read by the master stay green; rows that received a write
        # command stay red (write wins over read).
        self._tree.tag_configure("active", background="#1B5E20",
                                 foreground="#C8E6C9")
        self._tree.tag_configure("written", background="#B71C1C",
                                 foreground="#FFCDD2")
        self._tree.bind("<Double-1>", self._on_double_click)
        # Any scroll or resize invalidates the inline entry's position.
        self._tree.bind("<MouseWheel>", lambda e: self._cancel_edit(), add="+")
        self._tree.bind("<Configure>",  lambda e: self._cancel_edit(), add="+")

    # Display order of the data spaces; locals go after everything.
    SPACE_ORDER = {"holding": 0, "input": 1, "coil": 2, "discrete": 3}
    SPACE_TAG   = {"input": "I:", "coil": "C:", "discrete": "D:"}

    def _populate(self):
        # Grouped by data space, then by address (the JSON groups by category,
        # which reads out of order in the table). iid stays the config index so
        # mark_read/_commit_edit keep working regardless of display order.
        def sort_key(i: int):
            r = self._config.registers[i]
            return (1 if r.is_local else 0,
                    self.SPACE_ORDER.get(r.space, 9), r.address)

        order = sorted(range(len(self._config.registers)), key=sort_key)
        valid = {r.address for r in self._config.registers if not r.is_local}
        for pos, i in enumerate(order):
            r = self._config.registers[i]
            tag = "even" if pos % 2 == 0 else "odd"
            # Restore any connection persisted in the session for this register.
            connect_text = "NC"
            if self._app is not None:
                saved = self._app._saved_connections.get(self._reg_key(r)) or []
                addrs = []
                for t in saved:
                    try:
                        a = int(str(t), 16)
                    except ValueError:
                        continue
                    if a in valid and a != r.address:
                        addrs.append(a)
                if addrs:
                    self._connections[str(i)] = addrs
                    connect_text = ",".join(f"0x{a:04X}" for a in addrs)
            # Locals (hct_dio, hct_aio, const…) have no bus address: name the
            # source instead of showing a misleading 0x0000. Non-holding spaces
            # get a tag so coil 200 can't be mistaken for holding 200.
            addr_text = (f"({r.source})" if r.is_local else
                         self.SPACE_TAG.get(r.space, "") + r.address_hex)
            self._tree.insert("", "end", iid=str(i), tags=(tag,),
                              values=(addr_text, r.name, r.category,
                                      r.fmt, "0", self._range_text(r),
                                      "0", "0", connect_text))
        # The banks start at mid-range, not 0: show the real initial values.
        for space, addr in {(r.space, r.address) for r in self._config.registers
                            if not r.is_local}:
            self._refresh_rows_at(addr, space)

    @staticmethod
    def _reg_key(r) -> str:
        """Stable identity of a register across sessions. Holding registers
        keep the plain key so connections saved before the data spaces existed
        still restore."""
        prefix = "" if r.space == "holding" else f"{r.space}|"
        return f"{prefix}{r.address_hex}|{r.name}"

    # ── Accepted-range helpers ────────────────────────────────────────────

    FMT_RANGES = {"int16": (-32768, 32767), "uint16": (0, 65535),
                  "int32": (-2147483648, 2147483647),
                  "uint32": (0, 4294967295),
                  "int64": (-9223372036854775808, 9223372036854775807),
                  "uint64": (0, 18446744073709551615)}

    @classmethod
    def _range_for(cls, reg) -> Optional[Tuple[float, float]]:
        """Accepted range in DISPLAY units. Priority per bound:
        setpoint_range_min/max from the config JSON (already display units)
        > `limits` (raw × factor) > the format's natural range. None for a
        float with no explicit bounds."""
        fmt = (reg.fmt or "").lower()
        if fmt in ("bit", "bool"):
            return (0, 1)
        base = getattr(reg, "limits_range", None)
        if base is None:
            base = cls.FMT_RANGES.get(fmt)
        if base is not None:
            f = reg.factor or 1
            base = (base[0] * f, base[1] * f)
            if base[0] > base[1]:
                base = (base[1], base[0])
        rmin = getattr(reg, "range_min", None)
        rmax = getattr(reg, "range_max", None)
        if rmin is None and rmax is None:
            return base
        lo = rmin if rmin is not None else (base[0] if base else float("-inf"))
        hi = rmax if rmax is not None else (base[1] if base else float("inf"))
        return (lo, hi) if lo <= hi else (hi, lo)

    def _range_text(self, reg) -> str:
        rng = self._range_for(reg)
        if rng is None:
            return (reg.fmt or "float").lower()
        if rng == (0, 1):
            return "0 / 1"
        g = lambda x: "∞" if x == float("inf") else (
            "-∞" if x == float("-inf") else f"{x:.6g}")
        return f"{g(rng[0])} … {g(rng[1])}"

    # ── Simulated values ──────────────────────────────────────────────────

    SIM_PERIOD_MS = 1000
    SIM_STEP = 0.02          # max change per tick, as a fraction of the span
    SIM_FLOAT_SPAN = 100.0   # span assumed for a float with no bounds at all

    @staticmethod
    def bit_words(config) -> set:
        """(space, address) of every word that holds bit flags (`bit` rows):
        those words are status/alarm words and must not get numeric values."""
        return {(r.space, r.address) for r in config.registers
                if not r.is_local and (r.fmt or "").lower() == "bit"}

    @staticmethod
    def is_numeric(reg, bit_words: set) -> bool:
        """True for a register that carries a number (gets a mid-range start
        value and can be simulated). Bits, bools, coils, alarms and bit-flag
        words are excluded so no alarm ever fires on its own."""
        return not (reg.is_local or reg.is_bit_space
                    or (reg.fmt or "").lower() in ("bit", "bool")
                    or (reg.category or "").lower() == "alarms"
                    or (reg.space, reg.address) in bit_words)

    @classmethod
    def sim_range(cls, reg) -> Tuple[float, float]:
        """Finite range (display units) to start in and simulate within: the
        Accepted range when the config bounds it. With only the type's range
        to go on, the negative half is dropped (its midpoint would be 0
        again) and an unbounded float gets 0…SIM_FLOAT_SPAN."""
        explicit = (getattr(reg, "limits_range", None) is not None
                    or reg.range_min is not None or reg.range_max is not None)
        rng = cls._range_for(reg)
        if rng is None:
            return (0.0, cls.SIM_FLOAT_SPAN)
        lo, hi = rng
        if not explicit and lo < 0 < hi:
            lo = 0
        inf = float("inf")
        if lo == -inf and hi == inf:
            lo, hi = 0.0, cls.SIM_FLOAT_SPAN
        elif lo == -inf:
            lo = hi - cls.SIM_FLOAT_SPAN
        elif hi == inf:
            hi = lo + cls.SIM_FLOAT_SPAN
        return (lo, hi)

    @staticmethod
    def encode_display(reg, value: float) -> Optional[List[int]]:
        """Bank words for a display-unit value. Integer formats go through
        the raw integer so the factor's float error can't truncate 22.5 → 22.4."""
        fmt = (reg.fmt or "").lower()
        if fmt in ("float", "double"):
            return encode_register_value(value, reg.fmt, reg.byteorder,
                                         reg.wordorder, reg.factor)
        raw = int(round(value / (reg.factor or 1)))
        return encode_register_value(raw, reg.fmt, reg.byteorder,
                                     reg.wordorder, 1)

    def _bank_value(self, reg) -> Optional[float]:
        bank = self._engine.bank(reg.space)
        words = [bank.get(reg.address + k, 0) for k in range(reg.word_count)]
        data = b"".join(struct.pack(">H", w) for w in words)
        val = decode_register_value(data, reg.fmt, reg.byteorder,
                                    reg.wordorder, reg.factor, reg.mask)
        return float(val) if isinstance(val, (int, float)) else None

    def _sim_tick(self):
        self._sim_after = None
        if self._sim_var.get() == "1":
            try:
                self._simulate_step()
            except Exception as e:
                self._set_status(f"⚠ Simulación: {e}", ok=False)
        self._sim_after = self.after(self.SIM_PERIOD_MS, self._sim_tick)

    def _simulate_step(self):
        """Random walk of every read-only numeric register within its range.
        Writable registers (setpoints) keep their value until the master
        writes them; rows written by the master, edited by hand or fed by a
        connection are left alone too."""
        bit_words = self.bit_words(self._config)
        targets = {a for addrs in self._connections.values() for a in addrs}
        for i, r in enumerate(self._config.registers):
            row_id = str(i)
            if (not self.is_numeric(r, bit_words) or r.is_writable
                    or row_id in self._written_rows
                    or row_id in self._pinned_rows or r.address in targets):
                continue
            cur = self._bank_value(r)
            if cur is None:
                continue
            lo, hi = self.sim_range(r)
            step = (hi - lo) * self.SIM_STEP
            if (r.fmt or "").lower() not in ("float", "double"):
                step = max(step, abs(r.factor or 1))  # at least one raw count
            new = min(hi, max(lo, cur + random.uniform(-step, step)))
            words = self.encode_display(r, new)
            if not words:
                continue
            self._engine.set_register_words(r.address, words, r.space)
            self._refresh_rows_at(r.address, r.space)
            self._propagate(row_id)

    def _set_status(self, text: str, ok: bool = True):
        self._status_var.set(text)
        self._status_label.configure(text_color=COLOR_DIM if ok else COLOR_ERR)

    # ── Master-activity highlight ─────────────────────────────────────────

    def mark_read(self, slave_id: int, address: int, quantity: int,
                  function_code: int = 3):
        """Color the rows covered by a master request and bump the read or
        write counter. Reads leave the row permanently green; a write command
        (FC05/06/15/16) leaves it permanently red — and red is sticky:
        later reads don't turn a written row back to green."""
        is_write = function_code in self.WRITE_FCS
        # A request only touches its own data space: coil 200 is not holding 200.
        req_space = space_for_fc(function_code)
        for i, r in enumerate(self._config.registers):
            if r.is_local:
                continue  # no bus address — never the target of a request
            if req_space is not None and r.space != req_space:
                continue
            try:
                if int(r.slave_id) != slave_id:
                    continue
            except (TypeError, ValueError):
                pass
            if address <= r.address < address + quantity:
                row_id = str(i)
                counts, col = ((self._write_counts, "writes") if is_write
                               else (self._read_counts, "reads"))
                counts[row_id] = counts.get(row_id, 0) + 1
                if not self._tree.exists(row_id):
                    continue
                self._tree.set(row_id, col, str(counts[row_id]))
                if is_write:
                    self._written_rows.add(row_id)
                    self._tree.item(row_id, tags=("written",))
                    # The engine already applied the write to the bank:
                    # refresh the displayed value and mirror it into any
                    # connected registers.
                    self._refresh_rows_at(r.address, r.space)
                    self._propagate(row_id)
                elif row_id not in self._written_rows:
                    self._tree.item(row_id, tags=("active",))

    # ── Inline cell editing ───────────────────────────────────────────────

    EDITABLE_COLS = ("value", "connect")

    def _col_name(self, col_id: str) -> Optional[str]:
        """Map a '#n' display column id to its symbolic name."""
        try:
            return self._tree["columns"][int(col_id.lstrip("#")) - 1]
        except (ValueError, IndexError):
            return None

    def _on_double_click(self, event):
        if self._tree.identify("region", event.x, event.y) != "cell":
            return
        col = self._col_name(self._tree.identify_column(event.x))
        if col not in self.EDITABLE_COLS:
            return
        row_id = self._tree.identify_row(event.y)
        if not row_id:
            return
        self._begin_edit(row_id, col)

    def _begin_edit(self, row_id: str, col: str = "value"):
        self._cancel_edit()
        bbox = self._tree.bbox(row_id, col)
        if not bbox:
            return
        x, y, w, h = bbox
        current = self._tree.set(row_id, col)
        entry = tk.Entry(self._tree, bg="#264f78", fg="#ffffff",
                         insertbackground="white", relief="flat",
                         font=("Consolas", 13), justify="center")
        entry.insert(0, "0" if current == "—" else current)
        entry.select_range(0, "end")
        entry.place(x=x, y=y, width=w, height=h)
        entry.focus_set()
        entry.bind("<Return>",   lambda e: self._commit_edit())
        entry.bind("<Escape>",   lambda e: self._cancel_edit())
        entry.bind("<FocusOut>", lambda e: self._commit_edit())
        self._edit_entry = entry
        self._edit_row = row_id
        self._edit_col = col
        self._set_status(self.STATUS_DEFAULT)

    def _commit_edit(self):
        entry, row_id, col = self._edit_entry, self._edit_row, self._edit_col
        if entry is None or row_id is None:
            return
        raw = entry.get().strip()
        self._cancel_edit()
        if col == "connect":
            self._apply_connect(row_id, raw)
            return
        if not raw:
            return
        try:
            reg = self._config.registers[int(row_id)]
        except (ValueError, IndexError):
            return
        if self._apply(reg, raw):
            self._pinned_rows.add(row_id)  # a hand-set value isn't simulated
            self._tree.set(row_id, "value", raw)
            self._propagate(row_id)

    def _cancel_edit(self):
        entry = self._edit_entry
        # Null the state first: destroy() fires <FocusOut>, which would
        # otherwise re-enter _commit_edit.
        self._edit_entry = None
        self._edit_row = None
        self._edit_col = None
        if entry is not None:
            entry.destroy()

    # ── Register connections (Connect column) ────────────────────────────

    def _apply_connect(self, row_id: str, raw: str):
        """Parse the Connect cell: 'NC' (or empty) disconnects; otherwise a
        comma-separated list of hex addresses to mirror this register into."""
        try:
            reg = self._config.registers[int(row_id)]
        except (ValueError, IndexError):
            return
        if reg.is_local:
            self._set_status(f"⚠ {reg.name} es local ({reg.source}): no tiene "
                             "dirección Modbus", ok=False)
            return
        s = raw.strip()
        if not s or s.upper() in ("NC", "N/C", "-"):
            self._connections.pop(row_id, None)
            self._tree.set(row_id, "connect", "NC")
            self._persist_connection(reg, [])
            self._set_status(f"{reg.name}: desconectado")
            return
        try:
            addrs = [int(p.strip(), 16) for p in s.split(",") if p.strip()]
        except ValueError:
            self._set_status("⚠ Formato: NC o direcciones hex separadas por coma",
                             ok=False)
            return
        valid = {r.address for r in self._config.registers if not r.is_local}
        for a in addrs:
            if a == reg.address:
                self._set_status("⚠ Un registro no puede conectarse a sí mismo",
                                 ok=False)
                return
            if a not in valid:
                self._set_status(f"⚠ 0x{a:04X} no existe en el mapa", ok=False)
                return
        self._connections[row_id] = addrs
        text = ",".join(f"0x{a:04X}" for a in addrs)
        self._tree.set(row_id, "connect", text)
        self._persist_connection(reg, addrs)
        self._set_status(f"{reg.name} → {text}")
        self._propagate(row_id)

    def _persist_connection(self, reg, addrs: List[int]):
        """Mirror the connection into the app's session store so it survives
        Stop/Start and app restarts."""
        if self._app is None:
            return
        key = self._reg_key(reg)
        if addrs:
            self._app._saved_connections[key] = [f"0x{a:04X}" for a in addrs]
        else:
            self._app._saved_connections.pop(key, None)
        self._app._schedule_session_save()

    def _propagate(self, row_id: str):
        """Copy this register's bank words into every connected address.
        One level only — a target's own connections are NOT followed, so
        loops (A→B, B→A) can't runaway."""
        targets = self._connections.get(row_id)
        if not targets:
            return
        reg = self._config.registers[int(row_id)]
        src = self._engine.bank(reg.space)
        n = 1 if reg.is_bit_space else reg.word_count
        words = [src.get(reg.address + k, 0) for k in range(n)]
        for addr in targets:
            # Write into the space(s) the target address belongs to.
            spaces = {r.space for r in self._config.registers
                      if r.address == addr and not r.is_local} or {"holding"}
            for space in spaces:
                self._engine.set_register_words(addr, words, space)
                self._refresh_rows_at(addr, space)

    def _refresh_rows_at(self, addr: int, space: str = "holding"):
        """Re-read the bank at `addr` and update the Value cell of every row
        that lives there (same data space, bit rows excluded)."""
        bank = self._engine.bank(space)
        for i, r in enumerate(self._config.registers):
            if r.address != addr or r.is_local or r.space != space:
                continue
            if not self._tree.exists(str(i)):
                continue
            if r.is_bit_space:
                self._tree.set(str(i), "value", "1" if bank.get(addr) else "0")
                continue
            if (r.fmt or "").lower() == "bit":
                continue
            words = [bank.get(addr + k, 0) for k in range(r.word_count)]
            data = b"".join(struct.pack(">H", w) for w in words)
            val = decode_register_value(data, r.fmt, r.byteorder,
                                        r.wordorder, r.factor, r.mask)
            if val is not None:
                if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
                    txt = str(int(val))  # 15330, not 1.533e+04
                elif isinstance(val, float):
                    txt = f"{val:.6g}"
                else:
                    txt = str(val)
                self._tree.set(str(i), "value", txt)

    # ── Bank update ───────────────────────────────────────────────────────

    def _apply(self, reg, raw: str) -> bool:
        fmt = (reg.fmt or "").lower()
        if reg.is_local:
            # Served by the device itself, not from the Modbus bank — writing
            # it here would land on bus address 0.
            self._set_status(f"⚠ {reg.name} es local ({reg.source}): no editable",
                             ok=False)
            return False
        truthy = raw.strip().lower() in ("1", "true", "on", "yes")
        try:
            if reg.is_bit_space:
                # A whole coil / discrete input: the value IS the bit.
                self._engine.set_register(reg.address, 1 if truthy else 0,
                                          reg.space)
                self._set_status(f"{reg.name} = {1 if truthy else 0}")
                return True
            if fmt == "bit":
                mask = int(reg.mask, 16) if isinstance(reg.mask, str) else (reg.mask or 0)
                current = self._engine.bank(reg.space).get(reg.address, 0)
                new_word = (current | mask) if truthy else (current & ~mask & 0xFFFF)
                self._engine.set_register(reg.address, new_word, reg.space)
                self._set_status(f"{reg.name} = {raw}")
                return True
            rng = self._range_for(reg)
            if rng is not None:
                val = float(raw.replace(",", "."))
                if not (rng[0] <= val <= rng[1]):
                    self._set_status(
                        f"⚠ {reg.name}: fuera de rango ({self._range_text(reg)})",
                        ok=False)
                    return False
            words = encode_register_value(raw, reg.fmt, reg.byteorder,
                                          reg.wordorder, reg.factor)
            if not words:
                self._set_status(f"⚠ Formato {reg.fmt} no soportado", ok=False)
                return False
            self._engine.set_register_words(reg.address, words, reg.space)
            self._set_status(f"{reg.name} = {raw}")
            return True
        except (ValueError, struct.error):
            self._set_status(f"⚠ Valor no válido para {reg.fmt}", ok=False)
            return False


def main():
    app = ModbusApp()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    app.mainloop()


if __name__ == "__main__":
    main()
