"""视觉设计令牌与全局样式表。

设计取向：仪器台（instrument bench）——深石墨底、细分隔线、
单色强调色随通道切换、等宽字体承载数据。避免圆角卡片堆叠与渐变滥用，
用留白、行高和字重建立层次。
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase

# ------------------------------------------------------------------ 色板
BG_APP = "#0E1013"
BG_PANEL = "#14171B"
BG_CARD = "#191D23"
BG_INPUT = "#1F242B"
BG_HOVER = "#252B33"
BG_ACTIVE = "#2C333D"

LINE = "#272D35"
LINE_SOFT = "#1F242A"
LINE_STRONG = "#39424E"

TEXT = "#E4E8ED"
TEXT_DIM = "#9AA5B1"
TEXT_MUTE = "#66707D"
TEXT_FAINT = "#4A525D"

OK = "#4FBF8B"
WARN = "#E0AE4E"
ERR = "#E0584A"
INFO = "#59A9E8"

# 四个通道的强调色（用于导航选中、表头强调、图表）
ACCENT_CAN = "#F0A94A"
ACCENT_TTL = "#57C99A"
ACCENT_232 = "#5C9FE8"
ACCENT_485 = "#E0884F"
ACCENT_TOOL = "#9C8CE0"

MONO_FAMILIES = ("Cascadia Mono", "JetBrains Mono", "Consolas", "DejaVu Sans Mono", "Courier New")
UI_FAMILIES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Noto Sans CJK SC")


def mono_font(size: int = 10, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(list(MONO_FAMILIES))
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPointSize(size)
    f.setBold(bold)
    return f


def ui_font(size: int = 10) -> QFont:
    f = QFont()
    f.setFamilies(list(UI_FAMILIES))
    f.setPointSize(size)
    return f


def build_qss(accent: str = ACCENT_CAN) -> str:
    """生成整体样式表；accent 决定当前通道的强调色。"""
    return f"""
* {{ outline: none; }}
QWidget {{
    color: {TEXT};
    font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', 'Segoe UI';
    font-size: 12px;
}}
QMainWindow, QDialog, QWidget#Root, QWidget#Page {{ background: {BG_APP}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ---------------- 面板与卡片 ---------------- */
QFrame#Card {{
    background: {BG_CARD};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QFrame#Panel {{
    background: {BG_PANEL};
    border: 1px solid {LINE};
    border-radius: 8px;
}}
QFrame#Rail {{
    background: #0B0D10;
    border: none;
    border-right: 1px solid {LINE};
}}
QLabel#CardTitle {{
    color: {TEXT_DIM};
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.6px;
}}
QLabel#PageTitle {{
    color: {TEXT};
    font-size: 17px;
    font-weight: 600;
}}
QLabel#PageSubtitle {{
    color: {TEXT_MUTE};
    font-size: 11px;
}}
QLabel#Hint {{ color: {TEXT_MUTE}; font-size: 11px; }}
QLabel#Mono {{ font-family: 'Cascadia Mono','Consolas'; }}
QLabel#MetricValue {{
    color: {TEXT};
    font-family: 'Cascadia Mono','Consolas';
    font-size: 18px;
    font-weight: 600;
}}
QLabel#MetricLabel {{ color: {TEXT_MUTE}; font-size: 10px; }}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {BG_INPUT};
    color: {TEXT};
    border: 1px solid {LINE_STRONG};
    border-radius: 6px;
    padding: 5px 12px;
    min-height: 18px;
}}
QPushButton:hover {{ background: {BG_HOVER}; border-color: #4A5563; }}
QPushButton:pressed {{ background: {BG_ACTIVE}; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; border-color: {LINE}; background: #171A1F; }}
QPushButton[variant="primary"] {{
    background: {accent};
    color: #14161A;
    border: 1px solid {accent};
    font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{ background: {accent}; border-color: #FFFFFF55; }}
QPushButton[variant="primary"]:disabled {{ background: #2A2F37; color: {TEXT_FAINT}; border-color: {LINE}; }}
QPushButton[variant="danger"] {{ color: {ERR}; border-color: #4A2B29; }}
QPushButton[variant="danger"]:hover {{ background: #2A1B1A; border-color: {ERR}; }}
QPushButton[variant="ghost"] {{
    background: transparent; border-color: transparent; color: {TEXT_DIM}; padding: 4px 8px;
}}
QPushButton[variant="ghost"]:hover {{ background: {BG_HOVER}; color: {TEXT}; }}
QPushButton[variant="chip"] {{
    background: transparent; border: 1px solid {LINE_STRONG}; border-radius: 11px;
    padding: 3px 10px; color: {TEXT_DIM}; font-size: 11px;
}}
QPushButton[variant="chip"]:checked {{ background: {accent}22; border-color: {accent}; color: {accent}; }}

QToolButton {{
    background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px;
}}
QToolButton:hover {{ background: {BG_HOVER}; }}
QToolButton:checked {{ background: {BG_ACTIVE}; border-color: {LINE_STRONG}; }}

/* ---------------- 输入控件 ---------------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox {{
    background: {BG_INPUT};
    border: 1px solid {LINE_STRONG};
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: {accent};
    selection-color: #101216;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {accent}; }}
QLineEdit:disabled, QPlainTextEdit:disabled {{ color: {TEXT_FAINT}; }}
QLineEdit#Mono, QPlainTextEdit#Mono, QTextEdit#Mono {{
    font-family: 'Cascadia Mono','Consolas'; font-size: 12px;
}}
QComboBox {{
    background: {BG_INPUT};
    border: 1px solid {LINE_STRONG};
    border-radius: 6px;
    padding: 4px 8px;
    min-height: 20px;
}}
QComboBox:hover {{ border-color: #4A5563; }}
QComboBox:focus {{ border-color: {accent}; }}
QComboBox::drop-down {{ width: 18px; border: none; }}
QComboBox::down-arrow {{
    image: none; border-left: 3px solid transparent; border-right: 3px solid transparent;
    border-top: 4px solid {TEXT_DIM}; margin-right: 6px;
}}
QComboBox QAbstractItemView {{
    background: {BG_CARD}; border: 1px solid {LINE_STRONG}; border-radius: 6px;
    selection-background-color: {BG_ACTIVE}; outline: none; padding: 3px;
}}
QCheckBox, QRadioButton {{ spacing: 6px; color: {TEXT_DIM}; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 13px; height: 13px; border: 1px solid {LINE_STRONG};
    border-radius: 3px; background: {BG_INPUT};
}}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}
QRadioButton::indicator {{ border-radius: 7px; }}
QRadioButton::indicator:checked {{ background: {accent}; border-color: {accent}; }}

/* ---------------- 表格 ---------------- */
QTableView, QTreeView, QListWidget, QTableView::item {{
    background: {BG_CARD};
    alternate-background-color: #1C2128;
    border: 1px solid {LINE};
    border-radius: 6px;
    gridline-color: {LINE_SOFT};
    selection-background-color: #2E3641;
    selection-color: {TEXT};
    font-family: 'Cascadia Mono','Consolas';
    font-size: 12px;
}}
QHeaderView::section {{
    background: {BG_PANEL};
    color: {TEXT_MUTE};
    border: none;
    border-bottom: 1px solid {LINE};
    border-right: 1px solid {LINE_SOFT};
    padding: 5px 8px;
    font-family: 'Microsoft YaHei UI';
    font-size: 11px;
    font-weight: 600;
}}
QHeaderView::section:hover {{ color: {TEXT}; }}
QTableCornerButton::section {{ background: {BG_PANEL}; border: none; }}

/* ---------------- 标签页 ---------------- */
QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 8px; background: {BG_CARD}; top: -1px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {TEXT_MUTE}; padding: 6px 14px;
    border: none; border-bottom: 2px solid transparent; margin-right: 2px;
    font-size: 12px;
}}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {accent}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #333A44; min-height: 24px; border-radius: 4px; }}
QScrollBar::handle:vertical:hover {{ background: #46505C; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #333A44; min-width: 24px; border-radius: 4px; }}
QScrollBar::handle:horizontal:hover {{ background: #46505C; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------------- 分隔条 ---------------- */
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:hover {{ background: {accent}33; }}
QSplitter::handle:horizontal {{ width: 6px; }}
QSplitter::handle:vertical {{ height: 6px; }}

QGroupBox {{
    border: 1px solid {LINE}; border-radius: 8px; margin-top: 14px;
    padding: 10px 8px 8px 8px; color: {TEXT_DIM};
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {TEXT_MUTE}; }}

QStatusBar {{ background: {BG_PANEL}; border-top: 1px solid {LINE}; color: {TEXT_MUTE}; }}
QStatusBar::item {{ border: none; }}

QMenu {{ background: {BG_CARD}; border: 1px solid {LINE_STRONG}; border-radius: 6px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {BG_ACTIVE}; }}

QToolTip {{
    background: {BG_CARD}; color: {TEXT}; border: 1px solid {LINE_STRONG};
    border-radius: 4px; padding: 5px 8px;
}}

QProgressBar {{
    background: {BG_INPUT}; border: none; border-radius: 3px; height: 6px; text-align: center;
}}
QProgressBar::chunk {{ background: {accent}; border-radius: 3px; }}

QCheckBox#Switch {{ spacing: 0; }}
"""
