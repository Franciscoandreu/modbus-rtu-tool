"""
gui_app.py
Main CustomTkinter GUI for the Modbus RTU Universal Tool.
Tabs: Setup | Traffic Monitor | Register Map | Virtual COM
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import threading
import queue
import time
import json
import os
import serial
import serial.tools.list_ports
from datetime import datetime
from typing import Optional, Dict, List, Any

from modbus_engine import (
    OperationMode, BridgeEngine, AnalyzerEngine, MasterEngine, SlaveEngine,
    ModbusFrame, decode_register_value, decode_frame
)
from config_manager import (
    ProjectConfig, RegisterDefinition, ConnectionConfig,
    load_config, load_config_from_string, create_sample_config
)
from virtual_bridge import VirtualBridgeServer

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

COLOR_TX   = "#4FC3F7"
COLOR_RX   = "#81C784"
COLOR_ERR  = "#EF9A9A"
COLOR_INFO = "#FFD54F"
COLOR_DIM  = "#888888"

FONT_MONO    = ("Consolas", 11)
FONT_MONO_SM = ("Consolas", 10)
FONT_LABEL   = ("Segoe UI", 11)
FONT_BOLD    = ("Segoe UI", 11, "bold")
FONT_TITLE   = ("Segoe UI", 13, "bold")


class ModbusApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Modbus RTU Universal Tool  |  Analyzer · Master · Slave · Bridge")
        self.geometry("1150x820")
        self.minsize(950, 680)

        self._config: Optional[ProjectConfig] = None
        self._engine: Any = None
        self._vbridge: Optional[VirtualBridgeServer] = None
        self._ser_main: Optional[serial.Serial] = None
        self._ser_bridge: Optional[serial.Serial] = None
        self._running = False
        self._paused  = False
        self._log_entries: List[str] = []
        self._frame_queue: queue.Queue = queue.Queue(maxsize=500)
        self._slave_register_bank: Dict[int, int] = {}
        self._frame_count = 0

        self._build_ui()
        self._start_gui_queue_consumer()

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, height=48, corner_radius=0, fg_color="#1a1a2e")
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        ctk.CTkLabel(hdr, text="⚡  Modbus RTU Universal Tool",
                     font=("Segoe UI", 14, "bold"), text_color="#4FC3F7").pack(side="left", padx=16, pady=8)
        self._status_label = ctk.CTkLabel(hdr, text="● Idle", font=FONT_LABEL, text_color=COLOR_DIM)
        self._status_label.pack(side="right", padx=16)

        self._tabs = ctk.CTkTabview(self, corner_radius=8)
        self._tabs.pack(fill="both", expand=True, padx=10, pady=(6, 10))
        for t in ("⚙  Setup", "📡  Traffic Monitor", "🗂  Register Map", "🔌  Virtual COM"):
            self._tabs.add(t)

        self._build_setup_tab(self._tabs.tab("⚙  Setup"))
        self._build_monitor_tab(self._tabs.tab("📡  Traffic Monitor"))
        self._build_regmap_tab(self._tabs.tab("🗂  Register Map"))
        self._build_virtualcom_tab(self._tabs.tab("🔌  Virtual COM"))

    # ── Setup Tab ─────────────────────────────────────────────────────────

    def _build_setup_tab(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)
        parent.rowconfigure(3, weight=1)

        cfg_frame = ctk.CTkFrame(parent)
        cfg_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(8,4))
        ctk.CTkLabel(cfg_frame, text="Configuration File", font=FONT_TITLE).pack(anchor="w", padx=12, pady=(8,2))
        row = ctk.CTkFrame(cfg_frame, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=(0,8))
        self._config_path_var = tk.StringVar(value="No file loaded")
        ctk.CTkLabel(row, textvariable=self._config_path_var, font=FONT_MONO_SM,
                     text_color=COLOR_DIM, anchor="w").pack(side="left", expand=True, fill="x")
        ctk.CTkButton(row, text="Browse…", width=90, command=self._browse_config).pack(side="left", padx=(8,0))
        ctk.CTkButton(row, text="Sample",  width=80, command=self._load_sample_config,
                      fg_color="#37474F").pack(side="left", padx=4)

        serial_frame = ctk.CTkFrame(parent)
        serial_frame.grid(row=1, column=0, sticky="nsew", padx=(8,4), pady=4)
        ctk.CTkLabel(serial_frame, text="Serial Parameters", font=FONT_TITLE).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(8,4))

        self._ports_cache = self._get_ports()
        lbl = {"font": FONT_LABEL, "anchor": "w"}

        ctk.CTkLabel(serial_frame, text="Port A (Main)", **lbl).grid(row=1, column=0, padx=12, sticky="w")
        self._port_a_var = tk.StringVar()
        self._port_a_cb  = ctk.CTkComboBox(serial_frame, values=self._ports_cache,
                                            variable=self._port_a_var, width=130)
        self._port_a_cb.grid(row=1, column=1, padx=6, pady=3, sticky="ew")
        ctk.CTkButton(serial_frame, text="↺", width=30, command=self._refresh_ports).grid(row=1, column=2, padx=2)

        ctk.CTkLabel(serial_frame, text="Port B (Bridge)", **lbl).grid(row=2, column=0, padx=12, sticky="w")
        self._port_b_var = tk.StringVar()
        self._port_b_cb  = ctk.CTkComboBox(serial_frame, values=self._ports_cache,
                                            variable=self._port_b_var, width=130)
        self._port_b_cb.grid(row=2, column=1, padx=6, pady=3, sticky="ew")

        for i, (label, attr, vals, default) in enumerate([
            ("Baudrate",   "baud",     ["1200","2400","4800","9600","19200","38400","57600","115200"], "9600"),
            ("Parity",     "parity",   ["None","Even","Odd"],  "None"),
            ("Stop Bits",  "stop",     ["1","1.5","2"],        "1"),
            ("Data Bits",  "databits", ["7","8"],              "8"),
        ], start=3):
            ctk.CTkLabel(serial_frame, text=label, **lbl).grid(row=i, column=0, padx=12, sticky="w")
            var = tk.StringVar(value=default)
            setattr(self, f"_{attr}_var", var)
            ctk.CTkComboBox(serial_frame, values=vals, variable=var, width=130).grid(
                row=i, column=1, padx=6, pady=3, sticky="ew")

        ctk.CTkLabel(serial_frame, text="Timeout (ms)", **lbl).grid(row=7, column=0, padx=12, sticky="w")
        self._timeout_var = tk.StringVar(value="50")
        ctk.CTkEntry(serial_frame, textvariable=self._timeout_var, width=130).grid(
            row=7, column=1, padx=6, pady=3, sticky="ew")
        serial_frame.columnconfigure(1, weight=1)

        mode_frame = ctk.CTkFrame(parent)
        mode_frame.grid(row=1, column=1, sticky="nsew", padx=(4,8), pady=4)
        ctk.CTkLabel(mode_frame, text="Operation Mode", font=FONT_TITLE).pack(anchor="w", padx=12, pady=(8,4))

        self._mode_var = tk.StringVar(value=OperationMode.ANALYZER)
        for val, lbl_text in [
            (OperationMode.MASTER,   "🔼  Master – poll slave devices"),
            (OperationMode.SLAVE,    "🔽  Slave – emulate a device"),
            (OperationMode.ANALYZER, "👁  Analyzer – passive sniffer"),
            (OperationMode.BRIDGE,   "🔄  Analyzer + Bridge – transparent relay"),
        ]:
            ctk.CTkRadioButton(mode_frame, text=lbl_text, value=val,
                               variable=self._mode_var, command=self._on_mode_change,
                               font=FONT_LABEL).pack(anchor="w", padx=16, pady=5)

        self._slave_id_frame = ctk.CTkFrame(mode_frame, fg_color="transparent")
        self._slave_id_frame.pack(anchor="w", padx=12)
        ctk.CTkLabel(self._slave_id_frame, text="Slave ID:", font=FONT_LABEL).pack(side="left")
        self._slave_id_var = tk.StringVar(value="1")
        ctk.CTkEntry(self._slave_id_frame, textvariable=self._slave_id_var, width=60).pack(side="left", padx=6)
        self._slave_id_frame.pack_forget()

        self._poll_frame = ctk.CTkFrame(mode_frame, fg_color="transparent")
        self._poll_frame.pack(anchor="w", padx=12)
        ctk.CTkLabel(self._poll_frame, text="Poll interval (s):", font=FONT_LABEL).pack(side="left")
        self._poll_var = tk.StringVar(value="1.0")
        ctk.CTkEntry(self._poll_frame, textvariable=self._poll_var, width=60).pack(side="left", padx=6)
        self._poll_frame.pack_forget()

        ctrl = ctk.CTkFrame(parent, fg_color="transparent")
        ctrl.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=6)
        self._start_btn = ctk.CTkButton(ctrl, text="▶  Start", font=FONT_BOLD, height=40,
                                         fg_color="#1B5E20", hover_color="#2E7D32",
                                         command=self._start_engine)
        self._start_btn.pack(side="left", padx=8)
        self._stop_btn = ctk.CTkButton(ctrl, text="■  Stop", font=FONT_BOLD, height=40,
                                        fg_color="#B71C1C", hover_color="#C62828",
                                        state="disabled", command=self._stop_engine)
        self._stop_btn.pack(side="left", padx=4)

        info_frame = ctk.CTkFrame(parent)
        info_frame.grid(row=3, column=0, columnspan=2, sticky="nsew", padx=8, pady=(4,8))
        info_frame.rowconfigure(1, weight=1)
        info_frame.columnconfigure(0, weight=1)
        ctk.CTkLabel(info_frame, text="Status & Information", font=FONT_TITLE).grid(
            row=0, column=0, sticky="w", padx=12, pady=(8,4))
        self._info_text = ctk.CTkTextbox(info_frame, font=FONT_MONO_SM,
                                          fg_color="#0d1117", text_color="#e6edf3", corner_radius=6)
        self._info_text.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0,8))
        self._append_info("Ready. Load a configuration file or click 'Sample'.\n")
        self._append_info("Tip: 🔌 Virtual COM tab → crea un puerto virtual RFC2217\n"
                          "     para conectar tu master SIN instalar drivers.\n")

    # ── Virtual COM Tab ────────────────────────────────────────────────────

    def _build_virtualcom_tab(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(4, weight=1)

        # Banner
        banner = ctk.CTkFrame(parent, fg_color="#0d2137")
        banner.grid(row=0, column=0, sticky="ew", padx=12, pady=(12,6))
        ctk.CTkLabel(banner, text="🔌  Virtual COM — sin drivers adicionales",
                     font=FONT_TITLE, text_color="#4FC3F7").pack(anchor="w", padx=14, pady=(10,2))
        ctk.CTkLabel(banner,
            text=(
                "  [Slave RS485]──USB (COM1)──▶ Esta tool ──▶  rfc2217://127.0.0.1:52000\n"
                "                                                        │\n"
                "                                              [Master software PC]\n"
                "                                         QModMaster · ModScan · tu app"
            ),
            font=("Consolas", 10), text_color="#8ecae6", justify="left"
        ).pack(anchor="w", padx=18, pady=(0,10))

        # Config
        cfg = ctk.CTkFrame(parent)
        cfg.grid(row=1, column=0, sticky="ew", padx=12, pady=4)
        ctk.CTkLabel(cfg, text="Configuración", font=FONT_BOLD).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=12, pady=(10,4))

        lbl = {"font": FONT_LABEL}
        fields_vcom = [
            ("Puerto RS485 real:", "_vcom_port",   None,   None),
            ("Puerto TCP:",        "_vcom_tcp",    None,   "52000"),
            ("Baudrate:",          "_vcom_baud",   ["1200","2400","4800","9600","19200","38400","57600","115200"], "9600"),
            ("Parity:",            "_vcom_parity", ["None","Even","Odd"], "None"),
        ]

        self._vcom_port_var   = tk.StringVar()
        self._vcom_tcp_var    = tk.StringVar(value="52000")
        self._vcom_baud_var   = tk.StringVar(value="9600")
        self._vcom_parity_var = tk.StringVar(value="None")

        ports = self._get_ports()

        # Row 1: port + refresh
        ctk.CTkLabel(cfg, text="Puerto RS485 real:", **lbl).grid(row=1, column=0, padx=12, sticky="w", pady=4)
        self._vcom_port_cb = ctk.CTkComboBox(cfg, values=ports, variable=self._vcom_port_var, width=120)
        self._vcom_port_cb.grid(row=1, column=1, padx=6, pady=4, sticky="w")
        ctk.CTkButton(cfg, text="↺", width=30, command=self._refresh_vcom_ports).grid(row=1, column=2, padx=2)

        # Row 2: TCP port
        ctk.CTkLabel(cfg, text="Puerto TCP:", **lbl).grid(row=2, column=0, padx=12, sticky="w", pady=4)
        ctk.CTkEntry(cfg, textvariable=self._vcom_tcp_var, width=90).grid(row=2, column=1, padx=6, pady=4, sticky="w")

        # Row 3: baudrate
        ctk.CTkLabel(cfg, text="Baudrate:", **lbl).grid(row=3, column=0, padx=12, sticky="w", pady=4)
        ctk.CTkComboBox(cfg, values=["1200","2400","4800","9600","19200","38400","57600","115200"],
                        variable=self._vcom_baud_var, width=120).grid(row=3, column=1, padx=6, pady=4, sticky="w")

        # Row 4: parity
        ctk.CTkLabel(cfg, text="Parity:", **lbl).grid(row=4, column=0, padx=12, sticky="w", pady=(4,10))
        ctk.CTkComboBox(cfg, values=["None","Even","Odd"],
                        variable=self._vcom_parity_var, width=120).grid(row=4, column=1, padx=6, pady=(4,10), sticky="w")

        # Controls
        btn_row = ctk.CTkFrame(parent, fg_color="transparent")
        btn_row.grid(row=2, column=0, sticky="w", padx=12, pady=8)
        self._vcom_start_btn = ctk.CTkButton(btn_row, text="▶  Iniciar Virtual COM",
                                              font=FONT_BOLD, height=38,
                                              fg_color="#1B5E20", hover_color="#2E7D32",
                                              command=self._start_vcom)
        self._vcom_start_btn.pack(side="left", padx=4)
        self._vcom_stop_btn = ctk.CTkButton(btn_row, text="■  Detener",
                                             font=FONT_BOLD, height=38,
                                             fg_color="#B71C1C", hover_color="#C62828",
                                             state="disabled", command=self._stop_vcom)
        self._vcom_stop_btn.pack(side="left", padx=4)

        # Active connection card
        self._vcom_info_card = ctk.CTkFrame(parent, fg_color="#0a1628",
                                             border_color="#1e4a6e", border_width=1)
        self._vcom_info_card.grid(row=3, column=0, sticky="ew", padx=12, pady=4)
        self._vcom_info_card.grid_remove()

        ctk.CTkLabel(self._vcom_info_card,
                     text="✅  Servidor activo — conecta tu software master a:",
                     font=FONT_BOLD, text_color="#81C784").pack(anchor="w", padx=14, pady=(10,2))

        self._vcom_url_var = tk.StringVar(value="")
        url_row = ctk.CTkFrame(self._vcom_info_card, fg_color="transparent")
        url_row.pack(fill="x", padx=14, pady=(0,4))
        ctk.CTkLabel(url_row, textvariable=self._vcom_url_var,
                     font=("Consolas", 13, "bold"), text_color="#FFD54F").pack(side="left")
        ctk.CTkButton(url_row, text="📋 Copiar", width=80,
                      command=self._copy_vcom_url).pack(side="left", padx=8)

        ctk.CTkLabel(self._vcom_info_card,
                     text="QModMaster: Conexión → Tipo → TCP/IP → Host 127.0.0.1 → Puerto 52000  (protocolo RFC2217)",
                     font=FONT_MONO_SM, text_color=COLOR_DIM).pack(anchor="w", padx=14, pady=(0,10))

        # Activity log
        log_wrap = ctk.CTkFrame(parent)
        log_wrap.grid(row=4, column=0, sticky="nsew", padx=12, pady=(4,8))
        log_wrap.rowconfigure(1, weight=1)
        log_wrap.columnconfigure(0, weight=1)
        ctk.CTkLabel(log_wrap, text="Actividad", font=FONT_TITLE).grid(
            row=0, column=0, sticky="w", padx=8, pady=(8,4))
        self._vcom_log = ctk.CTkTextbox(log_wrap, font=FONT_MONO_SM,
                                         fg_color="#0d1117", text_color="#8ecae6",
                                         corner_radius=6)
        self._vcom_log.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0,8))

    # ── Monitor Tab ────────────────────────────────────────────────────────

    def _build_monitor_tab(self, parent):
        parent.rowconfigure(1, weight=1)
        parent.columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        self._pause_btn = ctk.CTkButton(bar, text="⏸  Pause", width=90, command=self._toggle_pause)
        self._pause_btn.pack(side="left", padx=4)
        ctk.CTkButton(bar, text="🗑  Clear",    width=80,  command=self._clear_log).pack(side="left", padx=4)
        ctk.CTkButton(bar, text="💾  Save Log", width=95,  command=self._save_log).pack(side="left", padx=4)
        ctk.CTkLabel(bar, text="Filter:", font=FONT_LABEL).pack(side="left", padx=(16,4))
        self._filter_var = tk.StringVar()
        ctk.CTkEntry(bar, textvariable=self._filter_var, width=160,
                     placeholder_text="hex, name, address…").pack(side="left")
        self._frame_count_var = tk.StringVar(value="Frames: 0")
        ctk.CTkLabel(bar, textvariable=self._frame_count_var,
                     font=FONT_MONO_SM, text_color=COLOR_DIM).pack(side="right", padx=8)

        log_frame = ctk.CTkFrame(parent)
        log_frame.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0,8))
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        self._log_text = tk.Text(log_frame, bg="#0d1117", fg="#e6edf3", font=FONT_MONO,
                                  wrap="word", insertbackground="white",
                                  selectbackground="#264f78", relief="flat", bd=0, padx=8, pady=6)
        self._log_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(log_frame, command=self._log_text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self._log_text.configure(yscrollcommand=sb.set)

        self._log_text.tag_configure("TX",      foreground=COLOR_TX)
        self._log_text.tag_configure("RX",      foreground=COLOR_RX)
        self._log_text.tag_configure("ERR",     foreground=COLOR_ERR)
        self._log_text.tag_configure("DECODED", foreground=COLOR_INFO)
        self._log_text.tag_configure("TS",      foreground="#666666")

    # ── Register Map Tab ───────────────────────────────────────────────────

    def _build_regmap_tab(self, parent):
        parent.rowconfigure(1, weight=1)
        parent.columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        ctk.CTkLabel(bar, text="Modbus Register Map", font=FONT_TITLE).pack(side="left")
        self._slave_edit_hint = ctk.CTkLabel(bar,
            text="(doble clic en valor para editar — modo Slave)",
            font=FONT_MONO_SM, text_color=COLOR_DIM)
        self._slave_edit_hint.pack(side="left", padx=16)
        self._slave_edit_hint.pack_forget()

        tree_frame = ctk.CTkFrame(parent)
        tree_frame.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0,8))
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Modbus.Treeview",
                         background="#161b22", foreground="#e6edf3",
                         fieldbackground="#161b22", rowheight=22, font=("Consolas", 10))
        style.configure("Modbus.Treeview.Heading",
                         background="#21262d", foreground="#8b949e",
                         font=("Segoe UI", 10, "bold"), relief="flat")
        style.map("Modbus.Treeview",
                  background=[("selected","#264f78")], foreground=[("selected","#ffffff")])

        cols = ("addr_hex","addr_dec","name","category","format","access","value")
        self._tree = ttk.Treeview(tree_frame, columns=cols, show="headings", style="Modbus.Treeview")
        for col, (hdr, w) in {
            "addr_hex":("Address (HEX)",100), "addr_dec":("Address (Dec)",90),
            "name":("Name",160), "category":("Category",110),
            "format":("Type",80), "access":("R/W",60), "value":("Value",140),
        }.items():
            self._tree.heading(col, text=hdr)
            self._tree.column(col, width=w, anchor="w" if col in ("name","category") else "center")

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self._tree.tag_configure("even",    background="#0d1117")
        self._tree.tag_configure("odd",     background="#161b22")
        self._tree.tag_configure("updated", foreground="#FFD54F")
        self._tree.bind("<Double-1>", self._on_tree_double_click)

    # ─── Virtual COM Actions ──────────────────────────────────────────────

    def _start_vcom(self):
        if self._vbridge:
            return
        port = self._vcom_port_var.get().strip()
        if not port:
            messagebox.showwarning("Puerto requerido", "Selecciona el puerto RS485 real (ej: COM1).")
            return

        parity_map = {'None':'N','Even':'E','Odd':'O'}
        parity = parity_map.get(self._vcom_parity_var.get(), 'N')
        try:
            tcp_port = int(self._vcom_tcp_var.get())
            baud     = int(self._vcom_baud_var.get())
        except ValueError:
            messagebox.showerror("Error", "Puerto TCP y Baudrate deben ser numéricos.")
            return

        try:
            ser = serial.Serial(port=port, baudrate=baud, parity=parity,
                                bytesize=8, stopbits=1, timeout=0.02)
        except Exception as e:
            messagebox.showerror("Serial Error", f"No se puede abrir {port}:\n{e}")
            return

        def on_data(data: bytes, direction: str):
            frame = decode_frame(data, direction, port_tag="VCOM")
            if frame:
                try:
                    self._frame_queue.put_nowait(frame)
                except queue.Full:
                    pass

        def on_status(msg: str):
            self.after(0, lambda: self._vcom_append(msg))

        try:
            self._vbridge = VirtualBridgeServer(
                real_serial=ser, tcp_port=tcp_port,
                on_data=on_data, on_status=on_status)
            self._vbridge.start()
        except Exception as e:
            ser.close()
            messagebox.showerror("Virtual COM Error", str(e))
            return

        url = f"rfc2217://127.0.0.1:{tcp_port}"
        self._vcom_url_var.set(url)
        self._vcom_info_card.grid()
        self._vcom_start_btn.configure(state="disabled")
        self._vcom_stop_btn.configure(state="normal")
        self._vcom_append(f"✅ Servidor iniciado: {url}")
        self._vcom_append(f"   Puerto real: {port} | Baud: {baud} | Parity: {parity}")
        self._set_status(f"● Virtual COM activo  [{port} → rfc2217:52{tcp_port % 1000:03d}]", "#81C784")
        self._append_info(f"\n[VCOM] RFC2217 activo: {url}\n")

    def _stop_vcom(self):
        if self._vbridge:
            self._vbridge.stop()
            self._vbridge = None
        self._vcom_info_card.grid_remove()
        self._vcom_start_btn.configure(state="normal")
        self._vcom_stop_btn.configure(state="disabled")
        self._set_status("● Idle", COLOR_DIM)
        self._vcom_append("Servidor detenido.")

    def _copy_vcom_url(self):
        url = self._vcom_url_var.get()
        if url:
            self.clipboard_clear()
            self.clipboard_append(url)
            self._vcom_append(f"Copiado al portapapeles: {url}")

    def _refresh_vcom_ports(self):
        ports = self._get_ports()
        self._vcom_port_cb.configure(values=ports)

    def _vcom_append(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._vcom_log.configure(state="normal")
        self._vcom_log.insert("end", f"[{ts}] {msg}\n")
        self._vcom_log.see("end")
        self._vcom_log.configure(state="disabled")

    # ─── Mode & Config Actions ────────────────────────────────────────────

    def _on_mode_change(self, *args):
        mode = self._mode_var.get()
        self._slave_id_frame.pack_forget()
        self._poll_frame.pack_forget()
        if mode == OperationMode.SLAVE:
            self._slave_id_frame.pack(anchor="w", padx=12, pady=(4,0))
        elif mode == OperationMode.MASTER:
            self._poll_frame.pack(anchor="w", padx=12, pady=4)

    def _browse_config(self):
        path = filedialog.askopenfilename(
            title="Open Configuration File",
            filetypes=[("JSON Files","*.json"),("All Files","*.*")])
        if path:
            try:
                self._config = load_config(path)
                self._config_path_var.set(os.path.basename(path))
                self._apply_config_to_ui()
                self._append_info(f"Loaded: {path}\n")
                self._append_info(f"Device: {self._config.equipment.name} v{self._config.equipment.version}\n")
                self._append_info(f"Registers found: {len(self._config.registers)}\n")
                self._populate_register_map()
            except Exception as e:
                messagebox.showerror("Config Error", str(e))

    def _load_sample_config(self):
        import json as _j
        self._config = load_config_from_string(_j.dumps(create_sample_config()))
        self._config_path_var.set("[sample config]")
        self._apply_config_to_ui()
        self._append_info("Loaded sample configuration.\n")
        self._populate_register_map()

    def _apply_config_to_ui(self):
        if not self._config:
            return
        conn = self._config.connection
        pm = {'N':'None','E':'Even','O':'Odd'}
        self._port_a_var.set(conn.com_port)
        self._baud_var.set(str(conn.baudrate))
        self._parity_var.set(pm.get(conn.parity, 'None'))
        self._stop_var.set(str(conn.stopbits))
        self._timeout_var.set(str(conn.timeout))
        self._vcom_port_var.set(conn.com_port)
        self._vcom_baud_var.set(str(conn.baudrate))
        self._vcom_parity_var.set(pm.get(conn.parity, 'None'))

    def _populate_register_map(self):
        for item in self._tree.get_children():
            self._tree.delete(item)
        if not self._config:
            return
        for i, reg in enumerate(self._config.registers):
            tag = "even" if i % 2 == 0 else "odd"
            if reg.is_readable and reg.is_writable: access = "R/W"
            elif reg.is_readable:                    access = "R"
            elif reg.is_writable:                    access = "W"
            else:                                    access = "—"
            self._tree.insert("", "end", iid=str(i), tags=(tag,),
                               values=(reg.address_hex, str(reg.address),
                                       reg.name, reg.category, reg.fmt, access, "—"))

    # ─── Start / Stop Engine ──────────────────────────────────────────────

    def _start_engine(self):
        if self._running:
            return
        mode   = self._mode_var.get()
        port_a = self._port_a_var.get().strip()
        port_b = self._port_b_var.get().strip()

        if not port_a:
            messagebox.showwarning("Missing Port", "Selecciona Port A.")
            return
        if mode == OperationMode.BRIDGE and not port_b:
            messagebox.showwarning("Missing Port B",
                "Bridge necesita Port B.\n\n"
                "→ Usa la pestaña 🔌 Virtual COM para crear uno\n"
                "   sin instalar drivers.")
            return

        pm = {'None':'N','Even':'E','Odd':'O'}
        parity   = pm.get(self._parity_var.get(), 'N')
        try:
            baud     = int(self._baud_var.get())
            stopb    = float(self._stop_var.get())
            databits = int(self._databits_var.get())
            timeout  = int(self._timeout_var.get()) / 1000.0
            self._ser_main = serial.Serial(port=port_a, baudrate=baud, parity=parity,
                                           bytesize=databits, stopbits=stopb, timeout=timeout)
        except Exception as e:
            messagebox.showerror("Serial Error", f"Cannot open {port_a}:\n{e}")
            return

        if mode == OperationMode.BRIDGE:
            try:
                self._ser_bridge = serial.Serial(port=port_b, baudrate=baud, parity=parity,
                                                  bytesize=databits, stopbits=stopb, timeout=timeout)
            except Exception as e:
                self._ser_main.close()
                messagebox.showerror("Serial Error", f"Cannot open {port_b}:\n{e}")
                return

        self._running = True
        self._paused  = False
        self._start_btn.configure(state="disabled")
        self._stop_btn.configure(state="normal")
        self._set_status(f"● Running  [{mode}]  {port_a}", "#81C784")

        registers = self._config.registers if self._config else []

        if mode == OperationMode.ANALYZER:
            self._engine = AnalyzerEngine(self._ser_main, self._on_frame, self._on_engine_error)
        elif mode == OperationMode.BRIDGE:
            self._engine = BridgeEngine(self._ser_main, self._ser_bridge,
                                         self._on_frame, self._on_engine_error)
        elif mode == OperationMode.MASTER:
            poll_regs = [{'sID':str(r.slave_id),'address':r.address_hex,
                          'format':r.fmt,'name':r.name} for r in registers if r.is_readable]
            try:
                interval = float(self._poll_var.get())
            except ValueError:
                interval = 1.0
            self._engine = MasterEngine(self._ser_main, poll_regs,
                                         self._on_frame, self._on_engine_error, interval)
        elif mode == OperationMode.SLAVE:
            try:
                sid = int(self._slave_id_var.get())
            except ValueError:
                sid = 1
            bank: Dict[int, int] = {}
            for r in registers:
                for off in range(4 if r.fmt == 'float' else 1):
                    bank[r.address + off] = 0
            self._slave_register_bank = bank
            self._engine = SlaveEngine(self._ser_main, sid, bank,
                                        self._on_frame, self._on_engine_error)
            self._slave_edit_hint.pack(side="left", padx=16)
            self._tabs.set("🗂  Register Map")

        self._engine.start()
        self._append_info(f"\n[{datetime.now().strftime('%H:%M:%S')}] Engine started: {mode} on {port_a}\n")

    def _stop_engine(self):
        if not self._running:
            return
        if self._engine:
            self._engine.stop()
            self._engine = None
        for s in [self._ser_main, self._ser_bridge]:
            if s and s.is_open:
                s.close()
        self._ser_main = self._ser_bridge = None
        self._running = False
        self._start_btn.configure(state="normal")
        self._stop_btn.configure(state="disabled")
        self._slave_edit_hint.pack_forget()
        self._set_status("● Idle", COLOR_DIM)
        self._append_info(f"[{datetime.now().strftime('%H:%M:%S')}] Engine stopped.\n")

    # ─── Frame Callbacks ──────────────────────────────────────────────────

    def _on_frame(self, frame: ModbusFrame):
        if self._config:
            for reg in self._config.registers_by_address().get(frame.address, []):
                if frame.data_bytes:
                    val = decode_register_value(frame.data_bytes, reg.fmt,
                                                reg.byteorder, reg.wordorder,
                                                reg.factor, reg.mask)
                    if val is not None:
                        frame.decoded_values[reg.name] = val
        try:
            self._frame_queue.put_nowait(frame)
        except queue.Full:
            pass

    def _on_engine_error(self, msg: str):
        self.after(0, lambda: self._append_info(f"[ERR] {msg}\n"))

    def _start_gui_queue_consumer(self):
        self._process_frame_queue()

    def _process_frame_queue(self):
        for _ in range(20):
            try:
                frame = self._frame_queue.get_nowait()
            except queue.Empty:
                break
            if not self._paused:
                self._display_frame(frame)
                self._update_register_values(frame)
        self.after(50, self._process_frame_queue)

    def _display_frame(self, frame: ModbusFrame):
        filt = self._filter_var.get().lower()
        hex_str = frame.hex_str()
        if filt and filt not in hex_str.lower() and filt not in " ".join(frame.decoded_values.keys()).lower():
            return

        self._frame_count += 1
        self._frame_count_var.set(f"Frames: {self._frame_count}")
        ts      = datetime.fromtimestamp(frame.timestamp).strftime("%H:%M:%S.%f")[:-3]
        dir_tag = "TX" if frame.direction == "TX" else "RX"
        crc_str = "" if frame.valid_crc else "  [CRC ERR]"

        self._log_text.configure(state="normal")
        self._log_text.insert("end", f"[{ts}] ", "TS")
        port_info = f" {frame.port_tag}" if frame.port_tag else ""
        self._log_text.insert("end", f"[{frame.direction}]{port_info} ", dir_tag)
        self._log_text.insert("end",
            f"ID:{frame.slave_id:02X} FC:{frame.function_code:02X} ({frame.fc_name}) "
            f"| {hex_str}{crc_str}\n",
            "ERR" if not frame.valid_crc else dir_tag)
        for name, val in frame.decoded_values.items():
            self._log_text.insert("end", f"        ↳ {name}: {val}\n", "DECODED")
        self._log_text.see("end")
        self._log_text.configure(state="disabled")
        self._log_entries.append(
            f"[{ts}] [{frame.direction}] {hex_str}" +
            (f" | {frame.decoded_values}" if frame.decoded_values else ""))

    def _update_register_values(self, frame: ModbusFrame):
        if not self._config or not frame.decoded_values:
            return
        for i, reg in enumerate(self._config.registers):
            if reg.name in frame.decoded_values:
                reg.current_value = frame.decoded_values[reg.name]
                try:
                    self._tree.set(str(i), "value", str(reg.current_value))
                    curr = list(self._tree.item(str(i), "tags"))
                    self._tree.item(str(i), tags=curr + ["updated"])
                    self.after(800, lambda iid=str(i), t=curr:
                               self._tree.item(iid, tags=t) if self._tree.exists(iid) else None)
                except tk.TclError:
                    pass

    # ─── Slave Value Editing ──────────────────────────────────────────────

    def _on_tree_double_click(self, event):
        if self._mode_var.get() != OperationMode.SLAVE or not self._running:
            return
        if self._tree.identify("region", event.x, event.y) != "cell":
            return
        if self._tree.identify_column(event.x) != "#7":
            return
        row_id = self._tree.identify_row(event.y)
        if not row_id:
            return
        try:
            reg = self._config.registers[int(row_id)]
        except (ValueError, IndexError, AttributeError):
            return
        dialog = ValueEditDialog(self, reg.name, self._tree.set(row_id, "value"))
        self.wait_window(dialog)
        if dialog.result is not None:
            try:
                import struct
                fv = float(dialog.result)
                packed = struct.pack('>f', fv)
                w1 = struct.unpack('>H', packed[2:4])[0]
                w0 = struct.unpack('>H', packed[0:2])[0]
                self._slave_register_bank[reg.address]     = w1
                self._slave_register_bank[reg.address + 1] = w0
                self._tree.set(row_id, "value", str(fv))
                self._append_info(f"Slave {reg.address_hex} ({reg.name}) = {fv}\n")
            except ValueError:
                messagebox.showerror("Invalid Value", "Introduce un valor numérico.")

    # ─── Helpers ──────────────────────────────────────────────────────────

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
            filetypes=[("Text Files","*.txt"),("All Files","*.*")],
            initialfile=f"modbus_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        if path:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(f"# Modbus RTU Traffic Log\n# {datetime.now().isoformat()}\n\n")
                f.write('\n'.join(self._log_entries))
            self._append_info(f"Log saved: {path}\n")

    def _set_status(self, text: str, color: str):
        self._status_label.configure(text=text, text_color=color)

    def _append_info(self, text: str):
        self._info_text.configure(state="normal")
        self._info_text.insert("end", text)
        self._info_text.see("end")
        self._info_text.configure(state="disabled")

    def _get_ports(self) -> List[str]:
        return [p.device for p in serial.tools.list_ports.comports()]

    def _refresh_ports(self):
        ports = self._get_ports()
        self._port_a_cb.configure(values=ports)
        self._port_b_cb.configure(values=ports)
        self._append_info(f"Ports refreshed: {ports}\n")

    def on_closing(self):
        if self._vbridge:
            self._stop_vcom()
        if self._running:
            self._stop_engine()
        self.destroy()


# ─── Value Edit Dialog ─────────────────────────────────────────────────────────

class ValueEditDialog(ctk.CTkToplevel):
    def __init__(self, parent, reg_name: str, current_value: str):
        super().__init__(parent)
        self.title(f"Edit: {reg_name}")
        self.geometry("320x140")
        self.resizable(False, False)
        self.result = None
        self.grab_set()
        ctk.CTkLabel(self, text=f"New value for  {reg_name}:", font=FONT_BOLD).pack(pady=(16,4))
        self._entry_var = tk.StringVar(value=current_value if current_value != "—" else "0")
        self._entry = ctk.CTkEntry(self, textvariable=self._entry_var, width=200)
        self._entry.pack(pady=4)
        self._entry.focus()
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(pady=8)
        ctk.CTkButton(row, text="OK", width=80, command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(row, text="Cancel", width=80, command=self.destroy,
                      fg_color="#37474F").pack(side="left", padx=6)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())

    def _ok(self):
        self.result = self._entry_var.get().strip()
        self.destroy()


def main():
    app = ModbusApp()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    app.mainloop()

if __name__ == "__main__":
    main()
