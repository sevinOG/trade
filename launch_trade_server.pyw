"""Windowless launcher for the standalone Trade server + AI picker loop.

Run with pythonw.exe on Windows (no console window) or build as TradeServer.exe (--noconsole).
"""

import sys
from trade.server import main

if __name__ == "__main__":
    sys.exit(main())
