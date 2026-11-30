"""MicRelay for Windows. Double-click to open the window (no console).

Command-line use: python MicRelay.pyw --help
"""
import sys

from micrelay_pc.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
