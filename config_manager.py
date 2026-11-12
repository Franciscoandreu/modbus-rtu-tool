"""
config_manager.py
Parses the project JSON configuration and exposes a flat register map.
"""

import json
import re
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional


# Words occupied on the wire / in the slave bank, per format.
_FORMAT_WORDS = {
    'float': 2, 'int32': 2, 'uint32': 2,
    'int64': 4, 'uint64': 4, 'double': 4,
}

# Read/write command name (as written in the JSON) -> Modbus data space.
_SPACE_BY_COMMAND = {
    'read_coil': 'coil', 'read_coils': 'coil',
    'write_single_coil': 'coil', 'write_multiple_coils': 'coil',
    'read_discrete_input': 'discrete', 'read_discrete_inputs': 'discrete',
    'read_input_register': 'input', 'read_input_registers': 'input',
    'read_holding_register': 'holding', 'read_holding_registers': 'holding',
    'write_holding_register': 'holding', 'write_multiple_registers': 'holding',
    'write_single_register': 'holding',
}


@dataclass
class RegisterDefinition:
    name: str
    category: str
    slave_id: int
    address: int            # decimal
    address_hex: str        # "0x0071"
    fmt: str                # float, int16, uint16, int64, double, bit, bool …
    read_fc: str
    write_fc: str
    byteorder: str
    wordorder: str
    factor: float
    mask: Optional[str]
    limits: Optional[str] = None    # raw-value range from the JSON, e.g. "1-900"
    range_min: Optional[float] = None  # display-unit bound (setpoint_range_min / "min")
    range_max: Optional[float] = None  # display-unit bound (setpoint_range_max / "max")
    source: Optional[str] = None    # non-Modbus origin: hct_dio, hct_aio, const…
    message: Optional[str] = None   # alarm text from the HCT-style schema
    extras: Dict[str, Any] = field(default_factory=dict)  # schema keys we keep but don't act on
    current_value: Any = None

    @property
    def is_readable(self) -> bool:
        return self.read_fc.lower() not in ('notsupportedcommand', 'none', '')

    @property
    def is_writable(self) -> bool:
        return self.write_fc.lower() not in ('notsupportedcommand', 'none', '')

    @property
    def is_local(self) -> bool:
        """True for registers served by the device itself (no Modbus address)."""
        return self.source is not None

    @property
    def word_count(self) -> int:
        """16-bit words this register occupies."""
        return _FORMAT_WORDS.get((self.fmt or '').lower(), 1)

    @property
    def space(self) -> str:
        """Modbus data space this register lives in: 'coil', 'discrete',
        'input' or 'holding'. Coils and discrete inputs have their OWN address
        space — coil 200 is not holding register 200."""
        space = _SPACE_BY_COMMAND.get((self.read_fc or '').strip().lower())
        if space is None:
            space = _SPACE_BY_COMMAND.get((self.write_fc or '').strip().lower())
        return space or 'holding'

    @property
    def is_bit_space(self) -> bool:
        return self.space in ('coil', 'discrete')

    @property
    def limits_range(self) -> Optional[tuple]:
        """Parse the `limits` string ("1-900", "50-100"…) into (lo, hi) raw
        values. Returns None when absent or unparseable."""
        if not self.limits:
            return None
        m = re.match(r'^\s*(-?\d+(?:[.,]\d+)?)\s*[-–:…]+\s*(-?\d+(?:[.,]\d+)?)\s*$',
                     str(self.limits))
        if not m:
            return None
        lo = float(m.group(1).replace(',', '.'))
        hi = float(m.group(2).replace(',', '.'))
        return (lo, hi) if lo <= hi else (hi, lo)


@dataclass
class ConnectionConfig:
    com_port: str = "COM1"
    framer: str = "RTU"
    baudrate: int = 9600
    parity: str = "N"
    bytesize: int = 8
    stopbits: float = 1
    timeout: int = 50           # ms
    slave_id: int = 1           # default sID for registers that omit it


@dataclass
class EquipmentInfo:
    name: str = ""
    version: str = ""
    description: str = ""
    date: str = ""
    code: int = 0
    tag: str = ""


@dataclass
class ProjectConfig:
    equipment: EquipmentInfo = field(default_factory=EquipmentInfo)
    connection: ConnectionConfig = field(default_factory=ConnectionConfig)
    registers: List[RegisterDefinition] = field(default_factory=list)
    # Optional `blocks` section: contiguous read groups the device expects
    # ({sID, read, address, count}). Kept as-is; the tool polls per register.
    blocks: List[Dict[str, Any]] = field(default_factory=list)

    def registers_by_address(self) -> Dict[int, List[RegisterDefinition]]:
        result: Dict[int, List[RegisterDefinition]] = {}
        for r in self.registers:
            result.setdefault(r.address, []).append(r)
        return result

    def modbus_registers(self) -> List[RegisterDefinition]:
        """Registers that actually live on the bus (locals excluded)."""
        return [r for r in self.registers if not r.is_local]


def _clean_key(k: str) -> str:
    """Strip trailing spaces/colons that appear in the JSON example."""
    return k.strip().rstrip(':').rstrip()


def _parse_address(addr_str: Any) -> int:
    """Convert address to int, handling hex strings and leading colons."""
    if addr_str is None:
        return 0
    s = str(addr_str).strip().lstrip(':')
    try:
        if s.lower().startswith('0x'):
            return int(s, 16)
        return int(s)
    except ValueError:
        return 0


def _parse_connection(conn_list: List[Dict]) -> ConnectionConfig:
    cfg = ConnectionConfig()
    if not conn_list:
        return cfg
    raw = conn_list[0]

    parity_map = {
        'none': 'N', 'n': 'N',
        'even': 'E', 'e': 'E',
        'odd':  'O', 'o': 'O',
    }
    parity_raw = str(raw.get('Parity', 'None')).lower()

    # Empty = the JSON doesn't pin a port, so the UI keeps the one in use.
    cfg.com_port  = raw.get('COM', '')
    cfg.framer    = raw.get('Framer', 'RTU')
    cfg.baudrate  = int(raw.get('BaudRate', 9600))
    cfg.parity    = parity_map.get(parity_raw, 'N')
    cfg.bytesize  = int(raw.get('Bytesize', 8))
    cfg.stopbits  = float(raw.get('StopBits', 1))
    cfg.timeout   = int(raw.get('Timeout', 50))
    try:
        cfg.slave_id = int(raw.get('sID', 1))
    except (TypeError, ValueError):
        cfg.slave_id = 1
    return cfg


def _parse_equipment(eq_list: List[Dict]) -> EquipmentInfo:
    info = EquipmentInfo()
    if not eq_list:
        return info
    raw = eq_list[0]
    info.name        = raw.get('Name', '')
    info.version     = raw.get('Version', '')
    info.description = raw.get('Description', '')
    info.date        = raw.get('Date', '')
    info.code        = int(raw.get('code', 0))
    info.tag         = raw.get('Tag', '')
    return info


_WORD_ORDER_ALIASES = {
    'high_first': 'Endian_Big',
    'low_first':  'Endian_Little',
    'big':        'Endian_Big',
    'little':     'Endian_Little',
}

# Function codes addressing the coil / discrete-input space (1-bit data).
_BIT_SPACE_FCS = ('read_coil', 'read_discrete_input',
                  'write_single_coil', 'write_multiple_coils')

# Keys the parser maps onto RegisterDefinition fields; the rest go to `extras`.
_HANDLED_KEYS = {
    'sID', 'address', 'format', 'read', 'write', 'byteorder', 'wordorder',
    'word_order', 'factor', 'mask', 'bit', 'limits', 'min', 'max',
    'source', 'message', 'timeout',
}


def _normalize_fc(value: Any, default: str = 'notSupportedCommand') -> str:
    """A function-code field is a command name, or a bare `true` for the
    HCT-style local I/O (`"write": true` on a device output)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return 'Write_Local' if value else default
    return str(value)


def _normalize_wordorder(cleaned: Dict[str, Any]) -> str:
    """Accept both `wordorder: Endian_Little` and `word_order: high_first`."""
    raw = cleaned.get('wordorder', cleaned.get('word_order'))
    if raw is None:
        return 'Endian_Little'
    return _WORD_ORDER_ALIASES.get(str(raw).strip().lower(), str(raw))


def _normalize_bound(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_modbus_map(map_list: List[Dict],
                      default_sid: int = 1) -> List[RegisterDefinition]:
    """
    The ModBusMap is a list of category dicts.
    Each category dict maps category_name -> list_of_register_dicts.
    Each register dict maps register_name -> list_of_param_dicts.
    """
    registers: List[RegisterDefinition] = []

    for category_dict in map_list:
        for category_name, register_list in category_dict.items():
            if not isinstance(register_list, list):
                continue
            for reg_dict in register_list:
                if not isinstance(reg_dict, dict):
                    continue
                for reg_name, param_list in reg_dict.items():
                    if not isinstance(param_list, list) or not param_list:
                        continue
                    params = param_list[0]
                    if not isinstance(params, dict):
                        continue

                    # Clean keys (some have trailing spaces/colons in the example)
                    cleaned = {_clean_key(k): v for k, v in params.items()}

                    src = cleaned.get('source')
                    source = str(src) if src is not None else None

                    addr_raw  = cleaned.get('address', '0x0000')
                    addr_int  = _parse_address(addr_raw)
                    addr_hex  = f"0x{addr_int:04X}"

                    try:
                        sid = int(cleaned.get('sID', default_sid))
                    except (ValueError, TypeError):
                        sid = default_sid

                    try:
                        factor = float(cleaned.get('factor', 1))
                    except (ValueError, TypeError):
                        factor = 1.0

                    write_fc = _normalize_fc(cleaned.get('write'))
                    if cleaned.get('read') is None and source is None:
                        # Schemas that omit `read` on a plain readable register:
                        # pick the space the write FC implies (coil vs holding).
                        read_fc = ('Read_Coil' if 'coil' in write_fc.lower()
                                   else 'Read_Holding_Register')
                    else:
                        read_fc = _normalize_fc(cleaned.get('read'))

                    fmt_raw = cleaned.get('format')
                    if fmt_raw is None:
                        in_bit_space = (read_fc.lower() in _BIT_SPACE_FCS
                                        or write_fc.lower() in _BIT_SPACE_FCS)
                        fmt = 'bool' if in_bit_space else 'int16'
                    else:
                        fmt = str(fmt_raw).lower()

                    # A bit index (`"bit": 14`) is an alternative spelling of a mask.
                    mask = cleaned.get('mask')
                    if mask is None and cleaned.get('bit') is not None:
                        try:
                            mask = 1 << int(cleaned['bit'])
                        except (ValueError, TypeError):
                            mask = None

                    registers.append(RegisterDefinition(
                        name       = reg_name,
                        category   = category_name,
                        slave_id   = sid,
                        address    = addr_int,
                        address_hex= addr_hex,
                        fmt        = fmt,
                        read_fc    = read_fc,
                        write_fc   = write_fc,
                        byteorder  = cleaned.get('byteorder', 'Endian_Big'),
                        wordorder  = _normalize_wordorder(cleaned),
                        factor     = factor,
                        mask       = mask,
                        limits     = cleaned.get('limits', None),
                        range_min  = _normalize_bound(cleaned.get('min')),
                        range_max  = _normalize_bound(cleaned.get('max')),
                        source     = source,
                        message    = cleaned.get('message'),
                        extras     = {k: v for k, v in cleaned.items()
                                      if k not in _HANDLED_KEYS},
                    ))

    return registers


def _flatten_named_values(lst: Any) -> Dict[str, float]:
    """Flatten `[{"Product": 80.0}, {"Stirrer_1": 100.0}]` into a dict."""
    out: Dict[str, float] = {}
    if isinstance(lst, list):
        for entry in lst:
            if not isinstance(entry, dict):
                continue
            for k, v in entry.items():
                try:
                    out[_clean_key(k)] = float(v)
                except (TypeError, ValueError):
                    pass
    return out


def _apply_setpoint_ranges(config: 'ProjectConfig',
                           rmin: Dict[str, float],
                           rmax: Dict[str, float]) -> None:
    """Attach setpoint_range_min/max (display units) to the registers they
    name. Writable registers win when several share the name (the ranges
    describe setpoints); otherwise every name match gets them."""
    for name in set(rmin) | set(rmax):
        matches = [r for r in config.registers
                   if r.name == name and r.is_writable]
        if not matches:
            matches = [r for r in config.registers if r.name == name]
        for r in matches:
            if name in rmin:
                r.range_min = rmin[name]
            if name in rmax:
                r.range_max = rmax[name]


def _parse_root(raw: Any) -> ProjectConfig:
    config = ProjectConfig()

    # Top level is a list containing one dict with 'mbc' key
    root = raw
    if isinstance(raw, list) and raw:
        root = raw[0]

    mbc_list = root.get('mbc', [])
    if not mbc_list:
        return config

    items = [i for i in mbc_list if isinstance(i, dict)]

    # Connection first — it carries the default sID for registers that omit it.
    for item in items:
        if 'Connection' in item:
            config.connection = _parse_connection(item['Connection'])

    rmin: Dict[str, float] = {}
    rmax: Dict[str, float] = {}
    for item in items:
        if 'Equipment' in item:
            config.equipment = _parse_equipment(item['Equipment'])
        elif 'ModBusMap' in item:
            config.registers = _parse_modbus_map(
                item['ModBusMap'], default_sid=config.connection.slave_id)
        elif 'blocks' in item:
            raw_blocks = item['blocks']
            if isinstance(raw_blocks, list):
                config.blocks = [b for b in raw_blocks if isinstance(b, dict)]
        elif 'setpoint_range_min' in item:
            rmin = _flatten_named_values(item['setpoint_range_min'])
        elif 'setpoint_range_max' in item:
            rmax = _flatten_named_values(item['setpoint_range_max'])

    _apply_setpoint_ranges(config, rmin, rmax)
    return config


def load_config(json_path: str) -> ProjectConfig:
    """Load and parse a project JSON configuration file."""
    with open(json_path, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    return _parse_root(raw)


def load_config_from_string(json_str: str) -> ProjectConfig:
    """Load and parse a project JSON configuration from a string."""
    return _parse_root(json.loads(json_str))


def create_sample_config() -> dict:
    """Returns a minimal working sample configuration dict."""
    return {
        "mbc": [
            {"Equipment": [{"Name": "Sample Device", "Version": "1.0", "Description": "Test Config", "Date": "01012024", "code": 1, "Tag": "DEV-01"}]},
            {"Connection": [{"Type": "Serial", "COM": "COM1", "Framer": "RTU", "BaudRate": 9600, "Parity": "None", "Bytesize": 8, "StopBits": 1, "Timeout": 50}]},
            {"ModBusMap": [
                {"Temperature": [
                    {"Product": [{"sID": "1", "address": "0x0000", "format": "float", "read": "Read_Holding_Register", "write": "notSupportedCommand", "byteorder": "Endian_Big", "wordorder": "Endian_Little", "factor": 1, "timeout": "N"}]}
                ]},
                {"Setpoints": [
                    {"Setpoint1": [{"sID": "1", "address": "0x0002", "format": "float", "read": "Read_Holding_Register", "write": "Write_Holding_Register", "byteorder": "Endian_Big", "wordorder": "Endian_Little", "factor": 1, "timeout": "N"}]}
                ]},
                {"Alarms": [
                    {"Overtemp": [{"sID": "1", "address": "0x0010", "format": "bit", "read": "Read_Holding_Register", "write": "notSupportedCommand", "mask": "0x0001", "timeout": "N"}]}
                ]},
            ]}
        ]
    }
