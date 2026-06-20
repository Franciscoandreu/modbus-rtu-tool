# modbus-rtu-tool
Modbus RTU testing toolkit in Python/CustomTkinter — passive sniffer, active master, COM↔UDP/TCP bridge, and software slave with live register edit.
Four operating modes in a single window:
Sniffer — passive RS485 bus listener that decodes Modbus RTU frames on the fly. When a frame matches a register in the loaded JSON config, the line is annotated inline as [Category][Name][Value] in yellow.
Master — acts as a Modbus master, polling FC03 across every readable register in the JSON. Transport is selectable: serial RS485, UDP, or TCP (RTU frames carried verbatim, not standard Modbus-TCP with MBAP header).
Bridge — transparent COM ↔ UDP/TCP gateway: a physical master on RS485 talks to a software slave over the network while the tool sniffs and decodes every frame in passing.
Slave — emulates a Modbus device, responding to FC03/FC06/FC10 from an in-memory register bank built from the JSON. Live editor: double-click any value to push it into the bank with the correct byteorder / wordorder / factor packing.
Plus: auto-selection of the first free USB-VCP port (with chip info), inline yellow annotations, alarm-only-when-active rule, log text filter, font size selector, pause / clear / save log.
