"""Colours, fonts and the Qt stylesheet. One restrained dark theme."""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

BG = "#121417"
PANEL = "#181b20"
PANEL_ALT = "#1d2127"
BORDER = "#2a2f37"
TEXT = "#d5d9df"
MUTED = "#8b939e"
FAINT = "#5c636d"
ACCENT = "#4f8cc9"
CALL = "#5aa9a0"     # teal
PUT = "#d08a52"      # amber
UP = "#3fa66b"
DOWN = "#d4574e"
WARN = "#c9a13b"

MONO_CANDIDATES = ("Cascadia Mono", "Consolas", "Courier New")


def mono_font(size: int = 9) -> QFont:
    families = set(QFontDatabase.families())
    for fam in MONO_CANDIDATES:
        if fam in families:
            f = QFont(fam, size)
            break
    else:
        f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        f.setPointSize(size)
    f.setStyleHint(QFont.StyleHint.Monospace)
    return f


STYLESHEET = f"""
* {{ outline: 0; }}
QWidget {{ background: {BG}; color: {TEXT}; font-family: "Segoe UI"; font-size: 9pt; }}
QMainWindow::separator, QSplitter::handle {{ background: {BORDER}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QFrame#Panel, QWidget#Panel {{ background: {PANEL}; }}
QLabel#PanelTitle {{ color: {MUTED}; font-size: 8pt; font-weight: 600;
                     background: transparent; padding: 0; }}
QLabel#Muted {{ color: {MUTED}; background: transparent; }}
QLabel#Banner {{ background: #2b2615; color: {WARN}; padding: 5px 10px; border-bottom: 1px solid #3d3519; }}
QLabel#ErrorBanner {{ background: #2d1b1a; color: #e08a83; padding: 5px 10px; border-bottom: 1px solid #442624; }}
QWidget#TopBar {{ background: {PANEL}; border-bottom: 1px solid {BORDER}; }}
QPushButton, QToolButton {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; padding: 4px 12px;
                            border-radius: 2px; color: {TEXT}; }}
QPushButton:hover, QToolButton:hover {{ border-color: #3a414b; background: #232830; }}
QPushButton:pressed, QToolButton:pressed {{ background: #2a3039; }}
QPushButton:disabled {{ color: {FAINT}; }}
QPushButton#Primary {{ background: #2f5f8f; border-color: #3a6fa3; color: #f2f5f8; }}
QPushButton#Primary:hover {{ background: #356a9f; }}
QToolButton::menu-indicator {{ subcontrol-position: right center; right: 4px; }}
QToolButton {{ padding-right: 18px; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {BG}; border: 1px solid {BORDER}; padding: 3px 6px;
                                                 border-radius: 2px; selection-background-color: {ACCENT}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox::drop-down {{ border: 0; width: 18px; }}
QComboBox QAbstractItemView {{ background: {PANEL}; border: 1px solid {BORDER}; selection-background-color: #26384d; }}
QMenu {{ background: {PANEL}; border: 1px solid {BORDER}; padding: 4px 0; }}
QMenu::item {{ padding: 4px 22px 4px 22px; }}
QMenu::item:selected {{ background: #26384d; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 0; }}
QTabWidget::pane {{ border: 0; border-top: 1px solid {BORDER}; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 6px 14px; border: 0;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTableWidget, QTableView {{ background: {PANEL}; alternate-background-color: {PANEL_ALT}; gridline-color: {BORDER};
                            border: 0; selection-background-color: #26384d; selection-color: {TEXT}; }}
QHeaderView::section {{ background: {PANEL}; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER};
                        border-right: 1px solid {BORDER}; padding: 4px 6px; font-weight: 600; }}
QStatusBar {{ background: {PANEL}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QStatusBar QLabel {{ background: transparent; color: {MUTED}; padding: 0 8px; }}
QScrollBar:vertical {{ background: {PANEL}; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #333a44; min-height: 24px; }}
QScrollBar:horizontal {{ background: {PANEL}; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: #333a44; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QCheckBox {{ background: transparent; spacing: 6px; }}
QCheckBox::indicator {{ width: 12px; height: 12px; border: 1px solid #4a525d; background: {BG}; border-radius: 2px; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QScrollArea {{ background: {PANEL}; border: 0; }}
QDialog {{ background: {PANEL}; }}
QGroupBox {{ border: 1px solid {BORDER}; margin-top: 14px; padding: 10px 8px 8px 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 4px; color: {MUTED}; }}
QToolTip {{ background: {PANEL_ALT}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
"""


def apply(app: QApplication):
    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in ((QPalette.ColorRole.Window, BG), (QPalette.ColorRole.Base, PANEL),
                      (QPalette.ColorRole.AlternateBase, PANEL_ALT), (QPalette.ColorRole.Text, TEXT),
                      (QPalette.ColorRole.WindowText, TEXT), (QPalette.ColorRole.Button, PANEL_ALT),
                      (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.Highlight, "#26384d"),
                      (QPalette.ColorRole.HighlightedText, TEXT), (QPalette.ColorRole.ToolTipBase, PANEL_ALT),
                      (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.PlaceholderText, FAINT),
                      (QPalette.ColorRole.Link, ACCENT)):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setStyleSheet(STYLESHEET)
