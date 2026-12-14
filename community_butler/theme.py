"""Unified native PySide6 design tokens and stylesheets for all four terminals.

Strictly native Qt Widgets + QPainter styling (no web/WebView).
Prioritizes WCAG AAA contrast for elderly users and calm medical-care aesthetics
for community, care, and operations workbenches.
"""
from __future__ import annotations

PALETTE = {
    "bg_canvas": "#f3f7f5",
    "bg_surface": "#ffffff",
    "bg_subtle": "#edf3f0",
    "bg_rail": "#ffffff",
    "border": "#d6e2dd",
    "border_strong": "#b5cbc2",
    "ink_primary": "#142c28",
    "ink_secondary": "#47615b",
    "ink_muted": "#627b75",
    "brand": "#1a685b",
    "brand_hover": "#145348",
    "brand_pressed": "#0f4038",
    "brand_soft": "#e4f2ed",
    "urgent": "#c0353a",
    "urgent_soft": "#fff1f0",
    "urgent_border": "#efc2c0",
    "warning": "#b5651d",
    "warning_soft": "#fff6e9",
    "warning_border": "#ecd3b2",
    "info": "#2460a8",
    "info_soft": "#eef5ff",
    "info_border": "#c8ddf7",
    "success": "#177b61",
    "success_soft": "#e6f7f1",
    "success_border": "#b8e3d5",
}

WORKBENCH_STYLE = """
QWidget { color: #162e2a; font-family: 'Microsoft YaHei UI', 'Segoe UI'; font-size: 14px; }
QMainWindow, QDialog { background: #f3f7f5; }
QFrame#rail { background: #ffffff; border-right: 1px solid #d9e4df; }
QFrame#card { background: #ffffff; border: 1px solid #d7e3de; border-radius: 14px; }
QLabel#brand { font-size: 20px; font-weight: 700; color: #143932; }
QLabel#title { font-size: 28px; font-weight: 700; color: #132c28; }
QLabel#section { font-size: 18px; font-weight: 700; color: #193832; }
QLabel#subtle { color: #4d6660; }
QPushButton, QToolButton {
    background: #ffffff; border: 1px solid #cddbd5; border-radius: 9px;
    padding: 0 14px; min-height: 40px; color: #1a3530;
}
QPushButton:hover, QToolButton:hover { background: #edf6f2; border-color: #8ebcae; }
QPushButton:pressed, QToolButton:pressed { background: #dceee7; }
QPushButton:focus, QToolButton:focus { border: 2px solid #1a685b; }
QPushButton:disabled, QToolButton:disabled { color: #758a84; background: #eff4f2; border-color: #dfe8e4; }
QPushButton#primary {
    background: #1a685b; color: #ffffff; border: 1px solid #1a685b; font-weight: 700;
}
QPushButton#primary:hover { background: #145348; border-color: #145348; }
QPushButton#primary:pressed { background: #0f4038; }
QPushButton#primary:focus { border: 2px solid #0b2d27; }
QPushButton#primary:disabled { background: #e3ece8; color: #718781; border-color: #d7e3de; }
QPushButton#danger {
    background: #c0353a; color: #ffffff; border: 1px solid #c0353a; font-weight: 700;
}
QPushButton#danger:hover { background: #a42a2f; }
QPushButton#quickChip {
    background: #f2f8f5; border: 1px solid #cde0d8; border-radius: 14px;
    color: #1a5448; min-height: 30px; padding: 0 11px; font-size: 12px; font-weight: 600;
}
QPushButton#quickChip:hover { background: #e0f1ea; border-color: #7eb5a4; }
QPushButton#filterPill {
    background: transparent; border: 1px solid #d5e2dc; border-radius: 14px;
    color: #46615a; min-height: 28px; padding: 0 10px; font-size: 12px; font-weight: 600;
}
QPushButton#filterPill:checked {
    background: #1a685b; border-color: #1a685b; color: #ffffff;
}
QPushButton#filterPill:hover:!checked { background: #edf6f2; }
QPushButton#role { text-align: left; background: transparent; border-color: transparent; }
QPushButton#role:hover, QPushButton#role:focus { background: #eef6f3; border-color: #9dc5b7; }
QPushButton#role:checked { background: #ffffff; border-color: #cde0d8; color: #155246; font-weight: 700; }
QLineEdit, QTextEdit, QComboBox {
    background: #ffffff; border: 1px solid #cddbd5; border-radius: 8px;
    padding: 8px 10px; selection-background-color: #1a685b; selection-color: #ffffff;
}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus { border: 1.5px solid #1a685b; }
QComboBox QAbstractItemView {
    background: #ffffff; color: #162e2a; border: 1px solid #bdd1c9;
    selection-background-color: #dff0e9; selection-color: #12443b; padding: 3px;
}
QComboBox:disabled { color: #5b726b; background: #eef3f1; }
QTableWidget {
    background: #ffffff; alternate-background-color: #f7faf8; border: 1px solid #d7e3de;
    border-radius: 10px; gridline-color: #e6eeea; selection-background-color: #dff0e9; selection-color: #11433a;
}
QListWidget, QPlainTextEdit {
    background: #ffffff; alternate-background-color: #f7faf8; border: 1px solid #d7e3de;
    border-radius: 10px; selection-background-color: #dff0e9; selection-color: #11433a;
    padding: 6px;
}
QHeaderView::section {
    background: #eef4f1; color: #3a544e; border: none; padding: 11px 8px; font-weight: 600;
}
QTabWidget::pane { border: none; }
QTabBar::tab {
    background: #eaf1ee; color: #435c56; min-height: 40px; padding: 0 16px;
    border: 1px solid #d6e2dd; border-radius: 9px; margin-right: 8px;
}
QTabBar::tab:selected { background: #ffffff; border-color: #8ebcae; color: #145348; font-weight: 700; }
QTabBar::tab:focus { border-color: #1a685b; }
QMenu { background: #ffffff; border: 1px solid #cfe0d9; border-radius: 8px; padding: 6px; }
QMenu::item { padding: 9px 18px; border-radius: 5px; }
QMenu::item:selected { background: #dff0e9; color: #12443b; }
QToolButton#overviewOptions::menu-indicator { image: none; }
QProgressBar { border: 1px solid #cddbd5; border-radius: 6px; text-align: center; background: #edf3f0; }
QProgressBar::chunk { background: #1a685b; border-radius: 5px; }
QProgressBar#overviewOnline { background: #e3eee9; border: 0; border-radius: 4px; }
QProgressBar#overviewOnline::chunk { background: #1c7b67; border-radius: 4px; }
QWidget#workspaceCanvas, QScrollArea#deskScroll, QWidget#deskViewport, QWidget#deskContent {
    background: #f3f7f5;
}
QFrame#workspaceRail { background: #ffffff; border-right: 1px solid #dae5e0; }
QLabel#workspaceBrand { color: #143f37; font-size: 18px; font-weight: 700; }
QLabel#workspaceTitle { color: #142c28; font-size: 26px; font-weight: 700; }
QLabel#workspaceScope { color: #49635d; font-size: 13px; }
QPushButton#workspaceNav {
    color: #3f5c54; background: transparent; border: 1px solid transparent;
    border-radius: 8px; min-height: 40px; text-align: left; padding: 0 12px; font-size: 14px;
}
QPushButton#workspaceNav:hover, QPushButton#workspaceNav:focus { background: #edf6f2; border-color: #b4d4c8; }
QPushButton#workspaceNav:checked {
    background: #e2f2ec; color: #134d42; border-color: #c7e5da; font-weight: 700;
}
QFrame#workspacePanel { background: #ffffff; border: 1px solid #d7e3de; border-radius: 12px; }
QFrame#urgentBanner {
    background: #fff1f0; border: 1.5px solid #e9aba7; border-radius: 12px;
}
QLabel#urgentBannerText { color: #9a2429; font-size: 14px; font-weight: 700; }
QLabel#workspaceHeading { color: #183832; font-size: 16px; font-weight: 700; }
QFrame#workspaceDivider { background: #e2ece7; border: none; }
QWidget#workspaceCanvas QPushButton#primary { background: #1a685b; border-color: #1a685b; color: #ffffff; }
QWidget#workspaceCanvas QPushButton#primary:hover { background: #145348; }
QWidget#workspaceCanvas QPushButton#primary:disabled { background: #e4ede9; color: #6c817b; border-color: #d6e3dd; }
QTabWidget#peopleSwitch::pane { border: none; margin-top: 8px; }
QTabWidget#peopleSwitch > QTabBar::tab {
    background: transparent; border: 0; border-bottom: 2px solid transparent; border-radius: 0;
    color: #48635b; min-height: 34px; padding: 0 14px; margin-right: 8px;
}
QTabWidget#peopleSwitch > QTabBar::tab:selected { color: #16564a; border-bottom-color: #1a685b; font-weight: 700; }
QTabWidget#peopleSwitch > QTabBar::tab:focus { background: #e9f4ef; }
QScrollBar:vertical { background: #edf3f0; border: 0; width: 8px; margin: 2px; border-radius: 4px; }
QScrollBar::handle:vertical { background: #b1c8bf; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #89aa9e; }
QScrollBar:horizontal { background: #edf3f0; border: 0; height: 8px; margin: 2px; border-radius: 4px; }
QScrollBar::handle:horizontal { background: #b1c8bf; border-radius: 4px; min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QListWidget#careQueue { background: #ffffff; border: 0; padding: 0; }
QTextBrowser#careConversation {
    background: #f2f6f4; border: 1px solid #dce7e2; border-radius: 10px; padding: 10px 12px;
}
QFrame#residentCard {
    background: #f7fbf9; border: 1px solid #d7e6df; border-radius: 10px;
}
QLabel#badgeReady {
    background: #e5f6ef; color: #146c53; border: 1px solid #b5e0cf;
    border-radius: 10px; padding: 3px 9px; font-size: 12px; font-weight: 700;
}
QLabel#badgePending {
    background: #fff5e8; color: #9c5618; border: 1px solid #ebd0ad;
    border-radius: 10px; padding: 3px 9px; font-size: 12px; font-weight: 700;
}
"""
