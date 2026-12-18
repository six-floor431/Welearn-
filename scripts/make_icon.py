"""在打包前生成多尺寸 Windows 应用图标(.ico)。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication
from ui.icons import export_app_ico


def main() -> int:
    app = QApplication([])
    out = ROOT / "build" / "app_icon.ico"
    export_app_ico(out)
    print(f"Generated icon: {out} ({out.stat().st_size} bytes)")
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
