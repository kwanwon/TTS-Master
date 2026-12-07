from __future__ import annotations
"""
Theme Manager for AI Master TTS Controller
Provides high-contrast, professional styling for both macOS Dark Mode and Light Mode.
Guarantees consistent text and background visibility across QComboBox, QLineEdit, QListWidget, and buttons.
"""

from PyQt6.QtWidgets import (
    QApplication, QProxyStyle, QStyle, QSlider, QComboBox,
    QAbstractScrollArea, QWidget,
)
from PyQt6.QtCore import Qt, QObject, QEvent, QPointF
from PyQt6.QtGui import QWheelEvent


class SliderDirectClickProxyStyle(QProxyStyle):
    """Left-clicking anywhere on any QSlider jumps to and grabs the handle directly."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return int(Qt.MouseButton.LeftButton.value)
        return super().styleHint(hint, option, widget, returnData)


class GlobalNoWheelSliderFilter(QObject):
    """Blocks mouse-wheel/trackpad accidental changes on sliders & closed comboboxes and forwards scroll to parent scroll area."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._forwarding = False

    def eventFilter(self, obj, event):
        if self._forwarding or event.type() != QEvent.Type.Wheel:
            return False

        block_wheel = False
        if isinstance(obj, QSlider):
            block_wheel = True
        elif isinstance(obj, QComboBox):
            try:
                view = obj.view()
                if not (view and view.isVisible()):
                    block_wheel = True
            except Exception:
                block_wheel = True

        if not block_wheel:
            return False

        # Find nearest ancestor QAbstractScrollArea to forward smooth page scrolling
        parent = obj.parentWidget() if isinstance(obj, QWidget) else None
        scroll_area = None
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                scroll_area = parent
                break
            parent = parent.parentWidget()

        if scroll_area is not None and scroll_area.viewport() is not None:
            vp = scroll_area.viewport()
            try:
                gpos_f = event.globalPosition()
                local_f = QPointF(vp.mapFromGlobal(gpos_f.toPoint()))
                cloned = QWheelEvent(
                    local_f,
                    gpos_f,
                    event.pixelDelta(),
                    event.angleDelta(),
                    event.buttons(),
                    event.modifiers(),
                    event.phase(),
                    event.inverted(),
                )
                self._forwarding = True
                try:
                    QApplication.sendEvent(vp, cloned)
                finally:
                    self._forwarding = False
            except Exception:
                pass

        event.ignore()
        return True


def install_global_slider_guard(app: QApplication) -> None:
    """Installs GlobalNoWheelSliderFilter once on the QApplication."""
    if app is None:
        return
    if getattr(app, "_global_slider_guard", None) is None:
        guard = GlobalNoWheelSliderFilter(app)
        app.installEventFilter(guard)
        app._global_slider_guard = guard


def get_dark_stylesheet() -> str:
    """High-contrast dark mode stylesheet for macOS/Windows."""
    return """
        * {
            font-size: 13px;
            font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
        }
        QWidget {
            background-color: #212529;
            color: #f8f9fa;
        }
        QMainWindow {
            background-color: #1a1d20;
        }
        QLabel, QRadioButton, QCheckBox {
            background-color: transparent;
        }
        QRadioButton::indicator {
            width: 15px;
            height: 15px;
            border-radius: 8px;
            border: 1.5px solid #94a3b8;
            background-color: #1e293b;
        }
        QRadioButton::indicator:checked {
            border: 4px solid #3b82f6;
            background-color: #ffffff;
        }

        /* ── QComboBox (고대비 다크 스타일: 흰 글씨 + 차콜 배경 + 명확한 테두리) ── */
        QComboBox {
            background-color: #2c3238;
            color: #ffffff;
            border: 1px solid #495057;
            border-radius: 5px;
            padding: 5px 10px;
            min-height: 24px;
        }
        QComboBox:hover {
            border: 1px solid #3b82f6;
            background-color: #343a40;
        }
        QComboBox:focus {
            border: 1.5px solid #60a5fa;
        }
        QComboBox::drop-down {
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 25px;
            border-left: 1px solid #495057;
        }
        QComboBox::down-arrow {
            width: 0px;
            height: 0px;
            border-left: 5px solid transparent;
            border-right: 5px solid transparent;
            border-top: 6px solid #cbd5e1;
        }
        QComboBox QAbstractItemView {
            background-color: #2c3238;
            color: #ffffff;
            selection-background-color: #2563eb;
            selection-color: #ffffff;
            border: 1px solid #495057;
            padding: 4px;
        }

        /* ── QLineEdit & QTextEdit ── */
        QLineEdit, QTextEdit, QPlainTextEdit {
            background-color: #2c3238;
            color: #ffffff;
            border: 1px solid #495057;
            border-radius: 4px;
            padding: 5px;
        }
        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {
            border: 1.5px solid #60a5fa;
            background-color: #343a40;
        }

        /* ── QListWidget & QTableWidget ── */
        QListWidget, QTableWidget {
            background-color: #212529;
            color: #ffffff;
            border: 1px solid #495057;
            border-radius: 4px;
        }
        QListWidget::item:selected, QTableWidget::item:selected {
            background-color: #2563eb;
            color: #ffffff;
        }

        /* ── QPushButton (기본 버튼) ── */
        QPushButton {
            background-color: #343a40;
            color: #ffffff;
            border: 1px solid #495057;
            border-radius: 5px;
            padding: 6px 12px;
        }
        QPushButton:hover {
            background-color: #495057;
        }
        QPushButton:pressed {
            background-color: #212529;
        }

        /* ── QTabBar ── */
        QTabBar::tab {
            background-color: #2c3238;
            color: #adb5bd;
            padding: 8px 18px;
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
            margin-right: 2px;
        }
        QTabBar::tab:selected {
            background-color: #2563eb;
            color: #ffffff;
            font-weight: bold;
        }
        QTabWidget::pane {
            border: 1px solid #495057;
            background-color: #212529;
        }

        /* ── QGroupBox ── */
        QGroupBox {
            border: 1px solid #495057;
            border-radius: 6px;
            margin-top: 1.2ex;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            padding: 0 5px;
            color: #93c5fd;
            font-weight: bold;
        }

        /* ── QProgressBar ── */
        QProgressBar {
            background-color: #2c3238;
            border: 1px solid #495057;
            border-radius: 4px;
            text-align: center;
            color: #ffffff;
        }
        QProgressBar::chunk {
            background-color: #2563eb;
            border-radius: 3px;
        }

        /* ── QSlider ── */
        QSlider:horizontal {
            min-height: 24px;
        }
        QSlider::groove:horizontal {
            height: 6px;
            background: #495057;
            border-radius: 3px;
        }
        QSlider::sub-page:horizontal {
            background: #2563eb;
            border-radius: 3px;
        }
        QSlider::handle:horizontal {
            background: #ffffff;
            border: 1px solid #2563eb;
            width: 18px;
            height: 18px;
            margin: -6px 0;
            border-radius: 9px;
        }
        QSlider::handle:horizontal:hover {
            background: #dbeafe;
            border: 2px solid #1d4ed8;
        }

        /* ── QToolTip (선명하고 큰 고대비 말풍선 도움말) ── */
        QToolTip {
            background-color: #0f172a;
            color: #f8fafc;
            border: 1.5px solid #38bdf8;
            border-radius: 6px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: bold;
        }
    """


def get_light_stylesheet() -> str:
    """Crisp light mode stylesheet with high readability."""
    return """
        * {
            font-size: 13px;
            font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
        }
        QWidget {
            background-color: #f8fafc;
            color: #0f172a;
        }
        QMainWindow {
            background-color: #f1f5f9;
        }
        QLabel, QRadioButton, QCheckBox {
            background-color: transparent;
        }

        /* ── QComboBox (고대비 라이트 스타일: 짙은 텍스트 + 순백 배경 + 명확한 테두리) ── */
        QComboBox {
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: 5px;
            padding: 5px 10px;
            min-height: 24px;
        }
        QComboBox:hover {
            border: 1px solid #2563eb;
            background-color: #f8fafc;
        }
        QComboBox:focus {
            border: 1.5px solid #2563eb;
        }
        QComboBox::drop-down {
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 25px;
            border-left: 1px solid #cbd5e1;
        }
        QComboBox::down-arrow {
            width: 0px;
            height: 0px;
            border-left: 5px solid transparent;
            border-right: 5px solid transparent;
            border-top: 6px solid #475569;
        }
        QComboBox QAbstractItemView {
            background-color: #ffffff;
            color: #0f172a;
            selection-background-color: #2563eb;
            selection-color: #ffffff;
            border: 1px solid #cbd5e1;
            padding: 4px;
        }

        /* ── QLineEdit & QTextEdit ── */
        QLineEdit, QTextEdit, QPlainTextEdit {
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: 4px;
            padding: 5px;
        }
        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {
            border: 1.5px solid #2563eb;
        }

        /* ── QListWidget & QTableWidget ── */
        QListWidget, QTableWidget {
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: 4px;
        }
        QListWidget::item:selected, QTableWidget::item:selected {
            background-color: #2563eb;
            color: #ffffff;
        }

        /* ── QPushButton (기본 버튼) ── */
        QPushButton {
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: 5px;
            padding: 6px 12px;
        }
        QPushButton:hover {
            background-color: #f1f5f9;
            border-color: #94a3b8;
        }
        QPushButton:pressed {
            background-color: #e2e8f0;
        }

        /* ── QTabBar ── */
        QTabBar::tab {
            background-color: #e2e8f0;
            color: #475569;
            padding: 8px 18px;
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
            margin-right: 2px;
        }
        QTabBar::tab:selected {
            background-color: #2563eb;
            color: #ffffff;
            font-weight: bold;
        }
        QTabWidget::pane {
            border: 1px solid #cbd5e1;
            background-color: #ffffff;
        }

        /* ── QGroupBox ── */
        QGroupBox {
            border: 1px solid #cbd5e1;
            border-radius: 6px;
            margin-top: 1.2ex;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            padding: 0 5px;
            color: #1e40af;
            font-weight: bold;
        }

        /* ── QProgressBar ── */
        QProgressBar {
            background-color: #e2e8f0;
            border: 1px solid #cbd5e1;
            border-radius: 4px;
            text-align: center;
            color: #0f172a;
        }
        QProgressBar::chunk {
            background-color: #2563eb;
            border-radius: 3px;
        }

        /* ── QSlider ── */
        QSlider:horizontal {
            min-height: 24px;
        }
        QSlider::groove:horizontal {
            height: 6px;
            background: #cbd5e1;
            border-radius: 3px;
        }
        QSlider::sub-page:horizontal {
            background: #2563eb;
            border-radius: 3px;
        }
        QSlider::handle:horizontal {
            background: #ffffff;
            border: 1px solid #2563eb;
            width: 18px;
            height: 18px;
            margin: -6px 0;
            border-radius: 9px;
        }
        QSlider::handle:horizontal:hover {
            background: #dbeafe;
            border: 2px solid #1d4ed8;
        }

        /* ── QToolTip (선명하고 큰 고대비 말풍선 도움말) ── */
        QToolTip {
            background-color: #ffffff;
            color: #0f172a;
            border: 1.5px solid #0284c7;
            border-radius: 6px;
            padding: 8px 12px;
            font-size: 13px;
            font-weight: bold;
        }
    """


def apply_app_theme(app: QApplication) -> None:
    """Applies Fusion proxy style (direct-click sliders + no-wheel guard) and responsive high-contrast theme."""
    try:
        app.setStyle(SliderDirectClickProxyStyle("Fusion"))
    except Exception as e:
        print(f"[ThemeManager] setStyle error: {e}")

    install_global_slider_guard(app)

    try:
        hints = app.styleHints()
        is_dark = (hints.colorScheme() == Qt.ColorScheme.Dark)
    except Exception:
        is_dark = False

    sheet = get_dark_stylesheet() if is_dark else get_light_stylesheet()
    app.setStyleSheet(sheet)


def setup_theme_listener(app: QApplication) -> None:
    """Listens for OS-level theme change events (e.g. sunset dark mode) and dynamically updates styles."""
    apply_app_theme(app)
    try:
        hints = app.styleHints()
        hints.colorSchemeChanged.connect(lambda scheme: apply_app_theme(app))
    except Exception as e:
        print(f"[ThemeManager] colorSchemeChanged listener warning: {e}")
