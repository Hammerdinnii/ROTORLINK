"""Dark theme (Qt style sheet) matching the web dashboard.

Qt style sheets don't support ``QLabel.someClass`` the way CSS does. The reliable
forms are the *type* selector (``QPushButton``), the *ID* selector
(``QPushButton#primary`` → ``objectName == "primary"``) and the *attribute*
selector against the dynamic ``class`` property (``QLabel[class~="pill"]`` matches
when the widget's ``class`` property contains the word ``pill``). We use those,
and :func:`~opendj.gui.main_window.repolish` re-applies the style when a widget's
``class`` changes at runtime (e.g. a status pill going from grey to green).

When two rules match with the same weight, the later one wins, so the specific
button styles (nav, ghost, link) come after the general ``QPushButton`` rules.
"""

BG = "#0e1116"
SIDEBAR = "#0a0d12"
CARD = "#161b22"
BORDER = "#232b36"
TEXT = "#e6edf3"
MUTED = "#8b98a6"
FAINT = "#5b6673"
ACCENT = "#2f81f7"
OK, WARN, ERR = "#39d0a3", "#e3b341", "#f26b6b"

QSS = f"""
QMainWindow, QWidget#central, QDialog {{ background: {BG}; }}
QWidget {{ color: {TEXT}; font-size: 13px;
    font-family: "Segoe UI", -apple-system, Roboto, Inter, sans-serif; }}
QToolTip {{ background: {CARD}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px 8px; }}

/* ---- sidebar ---------------------------------------------------------- */
QWidget#sidebar {{ background: {SIDEBAR}; border-right: 1px solid #161b22; }}
QLabel#brand {{ font-size: 18px; font-weight: 700; }}
QLabel#brandSub {{ color: {MUTED}; font-size: 12px; }}
QLabel#version {{ color: {FAINT}; font-size: 11px; }}
QFrame#deviceChip {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#deviceChip:hover {{ border-color: #3a4553; }}
QLabel#deviceTitle {{ font-weight: 600; font-size: 12.5px; }}
QLabel#deviceSub {{ color: {MUTED}; font-size: 11.5px; }}

/* ---- page chrome ------------------------------------------------------ */
QLabel#pageTitle {{ font-size: 22px; font-weight: 700; }}
QLabel#pageSub {{ color: {MUTED}; font-size: 13px; }}
QFrame#statusbar {{ background: {SIDEBAR}; border-top: 1px solid #161b22; }}
QLabel#statusMsg {{ color: {MUTED}; font-size: 12.5px; }}

QFrame[class~="card"] {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 14px; }}
QFrame[class~="banner"] {{ background: #121a26; border: 1px solid #22344d; border-radius: 14px; }}
QFrame[class~="banner-warn"] {{ background: #1d1a10; border: 1px solid #4a3d16; }}
QFrame[class~="notice"] {{ background: #121a26; border: 1px solid #22344d; border-radius: 10px; }}
QFrame[class~="notice-err"] {{ background: #241314; border: 1px solid #5a2a2c; }}

QLabel[class~="h2"] {{ font-size: 14px; font-weight: 600; }}
QLabel[class~="h3"] {{ font-size: 13px; font-weight: 600; }}
QLabel[class~="muted"] {{ color: {MUTED}; }}
QLabel[class~="detail"] {{ color: {MUTED}; font-size: 12px; }}
QLabel[class~="faint"] {{ color: {FAINT}; font-size: 12px; }}
QLabel[class~="key"] {{ color: {MUTED}; font-size: 12.5px; }}
QLabel[class~="value"] {{ color: {TEXT}; font-size: 12.5px; }}
QLabel[class~="pluginName"] {{ font-size: 15px; font-weight: 600; }}
QLabel[class~="meta"] {{ color: {FAINT}; font-size: 12px; }}
QLabel[class~="tag"] {{ color: {MUTED}; border: 1px solid {BORDER}; border-radius: 6px; padding: 1px 6px; }}
QLabel[class~="mono"] {{ border-radius: 11px; color: #ffffff; font-weight: 700; font-size: 14px; }}
QLabel[class~="dot"] {{ border-radius: 4px; }}
QLabel[class~="dot-ok"] {{ background: {OK}; }}
QLabel[class~="dot-warn"] {{ background: {WARN}; }}
QLabel[class~="dot-err"] {{ background: {ERR}; }}
QLabel[class~="dot-muted"] {{ background: {FAINT}; }}

QLabel[class~="pill"] {{ border-radius: 10px; padding: 3px 10px; font-weight: 600; font-size: 11.5px; }}
QLabel[class~="pill-ok"] {{ background: #12352b; color: {OK}; }}
QLabel[class~="pill-warn"] {{ background: #3a2f12; color: {WARN}; }}
QLabel[class~="pill-err"] {{ background: #3d1a1b; color: {ERR}; }}
QLabel[class~="pill-muted"] {{ background: #1c232d; color: {MUTED}; }}
QLabel[class~="pill-info"] {{ background: #13284a; color: #79b4ff; }}

/* ---- buttons ---------------------------------------------------------- */
QPushButton, QToolButton {{ background: #1c232d; border: 1px solid #2a333f;
    border-radius: 9px; padding: 7px 16px; font-weight: 600; }}
QPushButton:hover:!disabled, QToolButton:hover:!disabled {{ border-color: #4a5868; background: #212a35; }}
QPushButton:disabled, QToolButton:disabled {{ color: {FAINT}; background: #171c24; border-color: #1f2630; }}
QPushButton#primary {{ background: {ACCENT}; border: 1px solid transparent; color: #ffffff; }}
QPushButton#primary:hover:!disabled {{ background: #4493f8; }}
QPushButton#primary:disabled {{ background: #1c2f4d; color: #6f87a8; }}
QPushButton#danger {{ background: transparent; color: {ERR}; border: 1px solid #3a2629; }}
QPushButton#danger:hover:!disabled {{ background: #2a1719; border-color: #5a2a2c; }}
QPushButton#danger:disabled {{ color: #6b4446; border-color: #2a1d1f; }}
QPushButton#ghost {{ background: transparent; }}
QPushButton#link {{ background: transparent; border: none; color: #79b4ff; padding: 4px 6px; }}
QPushButton#link:hover:!disabled {{ background: transparent; color: #a8ceff; border: none; }}
QToolButton#more {{ background: transparent; border: 1px solid transparent; color: {MUTED};
    padding: 4px 10px; font-size: 16px; }}
QToolButton#more:hover:!disabled {{ border-color: #2a333f; color: {TEXT}; background: #1c232d; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton::menu-indicator {{ image: none; width: 0; }}

QPushButton[class~="nav"] {{ text-align: left; background: transparent; border: none;
    border-radius: 9px; padding: 9px 14px; color: {MUTED}; font-weight: 600; font-size: 13.5px; }}
QPushButton[class~="nav"]:hover {{ background: #141a22; color: {TEXT}; border: none; }}
QPushButton[class~="nav"]:checked {{ background: #17243a; color: #ffffff; border: none; }}

/* ---- menus ------------------------------------------------------------ */
QMenu {{ background: {CARD}; border: 1px solid #2a333f; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 7px 22px 7px 14px; border-radius: 6px; color: {TEXT}; }}
QMenu::item:selected {{ background: #1c3a66; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: #2a333f; margin: 5px 8px; }}

/* ---- inputs ----------------------------------------------------------- */
QCheckBox {{ spacing: 8px; color: #cdd6e0; font-size: 12.5px; }}
QCheckBox:disabled {{ color: {FAINT}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px;
    border: 1px solid #2a333f; background: #0b0e13; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: #4493f8; }}

QProgressBar {{ background: #1c232d; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}

QPlainTextEdit#log, QPlainTextEdit#report {{ background: #0b0e13; border: 1px solid {BORDER};
    border-radius: 12px;
    font-family: "SF Mono", Menlo, Consolas, monospace; font-size: 12px; color: #cdd6e0; padding: 8px 10px; }}

QListWidget#packs, QListWidget#files {{ background: #0b0e13; border: 1px solid {BORDER}; border-radius: 10px;
    padding: 4px; color: #cdd6e0; }}
QListWidget#packs::item, QListWidget#files::item {{ padding: 4px 8px; border-radius: 6px; }}
QListWidget#packs::item:selected {{ background: #1c3a66; color: #ffffff; }}
QListWidget#files {{ font-size: 12px; }}
QLabel#specimen {{ background: #0b0e13; border: 1px solid {BORDER}; border-radius: 10px; padding: 8px; }}

QComboBox, QSpinBox, QLineEdit {{ background: #0b0e13; border: 1px solid #2a333f; border-radius: 8px;
    padding: 6px 9px; color: {TEXT}; min-height: 18px; selection-background-color: #1c3a66; }}
QComboBox:hover:!disabled, QSpinBox:hover:!disabled, QLineEdit:hover {{ border-color: #4a5868; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}
QComboBox:disabled, QSpinBox:disabled {{ color: {FAINT}; }}
QComboBox QAbstractItemView {{ background: {CARD}; color: {TEXT}; border: 1px solid #2a333f;
    selection-background-color: #1c3a66; selection-color: #ffffff; outline: 0; }}
QSlider::groove:horizontal {{ height: 6px; background: #0b0e13; border: 1px solid #2a333f;
    border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 16px; margin: -6px 0; border-radius: 8px; }}

QScrollArea {{ border: none; background: transparent; }}
QWidget#scrollInner, QWidget#page {{ background: transparent; }}
QStackedWidget {{ background: {BG}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2a333f; border-radius: 5px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #3a4553; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #2a333f; border-radius: 5px; min-width: 24px; }}
QScrollBar::handle:horizontal:hover {{ background: #3a4553; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
"""
