#!/usr/bin/env python3
"""
main.py – Modbus RTU Universal Tool
Entry point.
"""

import sys
import os

# Ensure the package root is on sys.path
sys.path.insert(0, os.path.dirname(__file__))

from gui_app import main

if __name__ == "__main__":
    main()
