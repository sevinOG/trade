"""Build standalone windowless Windows executables (TradeServer.exe and Trade.exe) with PyInstaller."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    for script, name in (("launch_trade_server.pyw", "TradeServer"), ("launch_trade.pyw", "Trade")):
        cmd = [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--onefile", "--noconsole",
            "--name", name,
            "--add-data", f"{ROOT / 'trade' / 'mobile_web'};trade/mobile_web",
            str(ROOT / script),
        ]
        print("Running:", " ".join(cmd))
        rc = subprocess.call(cmd, cwd=str(ROOT))
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
