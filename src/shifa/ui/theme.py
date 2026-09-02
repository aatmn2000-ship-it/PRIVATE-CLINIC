"""Visual theme.

Two hand-tuned Qt stylesheets (light and dark) plus a palette builder, so the
application looks the same on every Windows release and does not depend on a
Qt Quick style plugin being present.

Colours are chosen for a clinical setting: high contrast, low chroma, and a
single accent so that red is reserved for genuine alerts.
"""

from __future__ import annotations

from dataclasses import dataclass

from shifa.ui.i18n import urdu_font_families

__all__ = ["DARK", "LIGHT", "Theme", "apply_theme", "build_stylesheet", "font_stack"]

_ACCENT = "#0f766e"          # teal - calm, clinical
_ACCENT_DARK = "#14b8a6"
_DANGER = "#b91c1c"
_WARNING = "#b45309"
_SUCCESS = "#15803d"


@dataclass(slots=True, frozen=True)
class Theme:
    name: str
    window: str
    surface: str
    surface_alt: str
    border: str
    text: str
    text_muted: str
    accent: str
    accent_text: str
    selection: str
    header: str
    danger: str
    warning: str
    success: str
    is_dark: bool


LIGHT = Theme(
    name="light", window="#f4f6f8", surface="#ffffff", surface_alt="#f8fafc",
    border="#d7dde3", text="#111827", text_muted="#6b7280", accent=_ACCENT,
    accent_text="#ffffff", selection="#d9f2ef", header="#eef2f6",
    danger=_DANGER, warning=_WARNING, success=_SUCCESS, is_dark=False)

DARK = Theme(
    name="dark", window="#11151b", surface="#1a2028", surface_alt="#212934",
    border="#2f3944", text="#e8edf3", text_muted="#93a1b1", accent=_ACCENT_DARK,
    accent_text="#05201d", selection="#134e4a", header="#232c37",
    danger="#f87171", warning="#fbbf24", success="#4ade80", is_dark=True)


def font_stack() -> list[str]:
    """Preferred UI fonts, ending in fonts that always exist."""
    return [*urdu_font_families(), "Segoe UI", "Ubuntu", "DejaVu Sans", "Arial"]


def build_stylesheet(theme: Theme, *, font_size: int = 11, scale: float = 1.0) -> str:
    size = max(8, int(round(font_size * max(0.7, min(2.0, scale)))))
    small = max(7, size - 2)
    large = size + 3
    return f"""
* {{
    font-family: "{font_stack()[0]}", "Segoe UI", "DejaVu Sans", sans-serif;
    font-size: {size}pt;
    outline: none;
}}
QMainWindow, QDialog {{ background: {theme.window}; color: {theme.text}; }}
QWidget {{ color: {theme.text}; }}
QLabel {{ background: transparent; }}
QLabel[role="title"] {{ font-size: {large}pt; font-weight: 700; }}
QLabel[role="muted"] {{ color: {theme.text_muted}; font-size: {small}pt; }}
QLabel[role="danger"] {{ color: {theme.danger}; font-weight: 600; }}
QLabel[role="success"] {{ color: {theme.success}; font-weight: 600; }}

/* --- navigation rail ------------------------------------------------- */
#NavRail {{ background: {theme.surface}; border-right: 1px solid {theme.border}; }}
#NavBrand {{ font-size: {large}pt; font-weight: 700; padding: 14px 12px 4px 12px; }}
#NavGroup {{ color: {theme.text_muted}; font-size: {small}pt; font-weight: 700;
             padding: 12px 14px 2px 14px; letter-spacing: 0.4px; }}
#NavButton {{ text-align: left; padding: 9px 14px; border: none;
              border-left: 3px solid transparent; background: transparent;
              color: {theme.text}; }}
#NavButton:hover {{ background: {theme.surface_alt}; }}
#NavButton[active="true"] {{ background: {theme.selection};
                             border-left: 3px solid {theme.accent}; font-weight: 600; }}

/* --- cards and panels ------------------------------------------------ */
#Card {{ background: {theme.surface}; border: 1px solid {theme.border};
         border-radius: 8px; }}
#CardTitle {{ font-weight: 700; padding: 10px 12px 0 12px; }}
#KpiValue {{ font-size: {large + 6}pt; font-weight: 700; }}
#KpiLabel {{ color: {theme.text_muted}; font-size: {small}pt; }}
#StatusBar {{ background: {theme.surface}; border-top: 1px solid {theme.border};
              color: {theme.text_muted}; }}
#StatusBar QLabel {{ padding: 0 8px; }}
#SplashTitle {{ font-size: {large + 8}pt; font-weight: 700; color: {theme.accent}; }}

/* --- inputs ---------------------------------------------------------- */
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox,
QDateEdit, QDateTimeEdit, QTimeEdit {{
    background: {theme.surface}; color: {theme.text};
    border: 1px solid {theme.border}; border-radius: 5px;
    padding: 5px 8px; selection-background-color: {theme.accent};
    selection-color: {theme.accent_text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {{
    border: 1px solid {theme.accent};
}}
QLineEdit[invalid="true"], QComboBox[invalid="true"], QSpinBox[invalid="true"] {{
    border: 1px solid {theme.danger}; background: rgba(185, 28, 28, 0.07);
}}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{ background: {theme.surface}; color: {theme.text};
    border: 1px solid {theme.border}; selection-background-color: {theme.accent};
    selection-color: {theme.accent_text}; }}

/* --- buttons --------------------------------------------------------- */
QPushButton {{ background: {theme.surface_alt}; color: {theme.text};
               border: 1px solid {theme.border}; border-radius: 5px;
               padding: 6px 14px; }}
QPushButton:hover {{ border-color: {theme.accent}; }}
QPushButton:pressed {{ background: {theme.selection}; }}
QPushButton:disabled {{ color: {theme.text_muted}; background: {theme.surface}; }}
QPushButton[role="primary"] {{ background: {theme.accent}; color: {theme.accent_text};
                               border: none; font-weight: 600; }}
QPushButton[role="primary"]:hover {{ background: {theme.accent}; }}
QPushButton[role="danger"] {{ background: {theme.danger}; color: #ffffff; border: none; }}
QPushButton[role="ghost"] {{ background: transparent; border: none;
                             color: {theme.accent}; }}

/* --- tables ---------------------------------------------------------- */
QTableView, QTreeView, QListWidget {{
    background: {theme.surface}; alternate-background-color: {theme.surface_alt};
    border: 1px solid {theme.border}; border-radius: 6px; gridline-color: {theme.border};
    selection-background-color: {theme.selection}; selection-color: {theme.text};
}}
QHeaderView::section {{ background: {theme.header}; color: {theme.text};
                        border: none; border-right: 1px solid {theme.border};
                        border-bottom: 1px solid {theme.border};
                        padding: 7px 8px; font-weight: 600; }}
QTableCornerButton::section {{ background: {theme.header}; border: none; }}
QTableView::item {{ padding: 5px 8px; }}

/* --- tabs, scrollbars, misc ------------------------------------------ */
QTabWidget::pane {{ border: 1px solid {theme.border}; border-radius: 6px;
                    background: {theme.surface}; }}
QTabBar::tab {{ background: transparent; padding: 8px 16px; color: {theme.text_muted};
                border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {theme.text}; border-bottom: 2px solid {theme.accent};
                         font-weight: 600; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {theme.border}; border-radius: 5px;
                               min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {theme.text_muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {theme.border}; border-radius: 5px;
                                 min-width: 28px; }}
QProgressBar {{ border: 1px solid {theme.border}; border-radius: 5px;
                background: {theme.surface_alt}; text-align: center; height: 14px; }}
QProgressBar::chunk {{ background: {theme.accent}; border-radius: 4px; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
QGroupBox {{ border: 1px solid {theme.border}; border-radius: 6px; margin-top: 12px;
             padding-top: 8px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
QToolTip {{ background: {theme.surface}; color: {theme.text};
            border: 1px solid {theme.border}; padding: 4px; }}
QMenu {{ background: {theme.surface}; border: 1px solid {theme.border}; }}
QMenu::item {{ padding: 6px 22px; }}
QMenu::item:selected {{ background: {theme.selection}; }}
QMessageBox {{ background: {theme.surface}; }}
QSplitter::handle {{ background: {theme.border}; }}
"""


def apply_theme(app, theme_name: str = "light", *, font_size: int = 11,
                scale: float = 1.0) -> Theme:
    """Apply a theme to a ``QApplication`` and return the palette used."""
    from PySide6.QtGui import QColor, QFont, QPalette

    theme = DARK if str(theme_name).lower() == "dark" else LIGHT
    app.setStyleSheet(build_stylesheet(theme, font_size=font_size, scale=scale))

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(theme.window))
    palette.setColor(QPalette.Base, QColor(theme.surface))
    palette.setColor(QPalette.AlternateBase, QColor(theme.surface_alt))
    palette.setColor(QPalette.WindowText, QColor(theme.text))
    palette.setColor(QPalette.Text, QColor(theme.text))
    palette.setColor(QPalette.Button, QColor(theme.surface_alt))
    palette.setColor(QPalette.ButtonText, QColor(theme.text))
    palette.setColor(QPalette.Highlight, QColor(theme.accent))
    palette.setColor(QPalette.HighlightedText, QColor(theme.accent_text))
    palette.setColor(QPalette.ToolTipBase, QColor(theme.surface))
    palette.setColor(QPalette.ToolTipText, QColor(theme.text))
    palette.setColor(QPalette.PlaceholderText, QColor(theme.text_muted))
    app.setPalette(palette)

    font = QFont(font_stack()[0])
    font.setPointSize(max(8, int(round(font_size * scale))))
    font.setStyleStrategy(QFont.PreferAntialias)
    app.setFont(font)
    return theme


def resolve_theme_name(preference: str, *, system_dark: bool = False) -> str:
    value = (preference or "auto").lower()
    if value in ("light", "dark"):
        return value
    return "dark" if system_dark else "light"
