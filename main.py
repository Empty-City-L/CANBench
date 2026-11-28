"""CAN Bench 启动器。

    python -m bench            或      python main.py
"""
from __future__ import annotations

import ctypes
import os
import sys


def _dpi_aware() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:
            pass


def main() -> int:
    _dpi_aware()
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
    from PySide6.QtWidgets import QApplication

    from bench import theme
    from bench.ui.main_window import MainWindow

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
    app = QApplication(sys.argv)
    app.setApplicationName("CAN Bench")
    app.setOrganizationName("CANBench")
    app.setStyleSheet(theme.build_qss(theme.ACCENT_CAN))
    app.setWindowIcon(_make_icon())
    win = MainWindow()
    win.show()
    return app.exec()


def _make_icon() -> "QIcon":
    import os as _os
    here = _os.path.dirname(_os.path.abspath(__file__))
    for cand in (_os.path.join(getattr(sys, "_MEIPASS", here), "assets", "app.ico"),
                 _os.path.join(here, "assets", "app.ico")):
        if _os.path.exists(cand):
            from PySide6.QtGui import QIcon
            return QIcon(cand)
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#16191E"))
    p.setPen(QPen(QColor("#F0A94A"), 2))
    p.drawRoundedRect(QRectF(4, 4, 56, 56), 12, 12)
    p.setPen(QPen(QColor("#F0A94A"), 2.4))
    p.drawLine(16, 24, 48, 24)
    p.drawLine(16, 40, 48, 40)
    for x in (24, 32, 40):
        p.drawLine(x, 18, x, 30)
        p.drawLine(x, 34, x, 46)
    p.end()
    return QIcon(pm)


if __name__ == "__main__":
    sys.exit(main())
