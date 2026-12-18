"""桌面客户端唯一入口: 直接启动原生图形窗口，无需命令行交互。"""
from __future__ import annotations

import sys
import traceback

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from ui.icons import app_icon
from ui.main_window import MainWindow
from ui.theme import APP_QSS
from version import APP_NAME, __version__


def _install_excepthook(app: QApplication) -> None:
    def _handle(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            app.quit()
            return
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        QMessageBox.critical(
            None,
            f"{APP_NAME} 运行异常",
            f"程序发生未预期异常，请重启应用：\n\n{exc_value}\n\n{detail[-1200:]}",
        )

    sys.excepthook = _handle


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(APP_QSS)
    _install_excepthook(app)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
