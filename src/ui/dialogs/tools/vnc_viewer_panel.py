"""Выезжающая панель окна VNC (как в окне удалённого доступа Veyon).

Панель лежит поверх изображения по центру верхней кромки и обычно спрятана.
Щелчок по язычку открывает панель, перетаскивание меняет её положение вдоль
кромки. Уход мыши прячет панель. Кнопка с булавкой оставляет её открытой. Пока нет
соединения, панель не прячется: нужны «Переподключить» и «Закрыть».

Кнопки не берут фокус клавиатуры, поэтому нажатия остаются у удалённого экрана.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QActionGroup, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from src.ui.icons import _icon_from_key
from src.workers.vnc_viewer.keymap import KEY_COMBOS, KEYBOARD_PHYSICAL, KEYBOARD_SYMBOL

DRAG_THRESHOLD_PX = 6
INFO_USER_MAX_WIDTH = 640
HIDE_DELAY_MS = 300
HIDE_MARGIN = 16
POLL_MS = 60
ANIMATION_MS = 160
INTRO_MS = 1200  # после подключения панель ненадолго остаётся видимой

STATE_CONNECTING = "connecting"
STATE_CONNECTED = "connected"
STATE_ERROR = "error"

_STYLE = """
#vncPanel {
    background: palette(window);
    border: 1px solid palette(mid);
    border-top: none;
    border-bottom-left-radius: 10px;
    border-bottom-right-radius: 10px;
}
#vncPanel QToolButton {
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 3px 6px;
}
#vncPanel QToolButton:hover { background: palette(midlight); border-color: palette(mid); }
#vncPanel QToolButton:checked { background: palette(highlight); color: palette(highlighted-text); }
#vncPanel QToolButton::menu-indicator { image: none; width: 0; }
#vncPanel #vncSeparator { background: palette(mid); }
#vncHandle {
    background: palette(window);
    border: 1px solid palette(mid);
    border-top: none;
    border-bottom-left-radius: 7px;
    border-bottom-right-radius: 7px;
    padding: 0 6px 1px 6px;
}
"""


def _separator() -> QFrame:
    line = QFrame()
    line.setObjectName("vncSeparator")
    line.setFixedWidth(1)
    line.setMinimumHeight(36)
    return line


# Качество JPEG для Tight (как пресеты RustDesk); None — без потерь.
QUALITY_PRESETS: tuple[tuple[str, int | None], ...] = (
    ("Лучшее качество", 9),
    ("Сбалансированное", 6),
    ("Быстрый отклик", 2),
    ("Без потерь", None),
)
CODEC_CHOICES: tuple[tuple[str, str], ...] = (
    ("Tight — JPEG и сжатие без потерь", "tight"),
    ("Zlib — без потерь, трафик больше", "zlib"),
    ("Без сжатия — только для быстрой локальной сети", "raw"),
)
CODEC_NAMES = {"tight": "Tight", "zlib": "Zlib", "raw": "без сжатия"}
FPS_CHOICES: tuple[tuple[str, int], ...] = (
    ("Без ограничения", 0),
    ("30 кадров/с", 30),
    ("15 кадров/с", 15),
    ("5 кадров/с", 5),
)

class VncControlPanel(QFrame):
    """Панель управления окном VNC с перемещаемой кнопкой вызова."""

    mode_changed = Signal(str)  # "view" | "control"
    screen_selected = Signal(object)  # QRect | None
    fit_changed = Signal(bool)
    combo_requested = Signal(object)  # tuple[int, ...]
    clipboard_toggled = Signal(bool)
    screenshot_requested = Signal()
    fullscreen_toggled = Signal(bool)
    keyboard_mode_changed = Signal(str)
    low_color_changed = Signal(bool)
    quality_changed = Signal(object)  # int 0–9 | None — без потерь
    codec_changed = Signal(str)  # "tight" | "zlib" | "raw"
    resolution_changed = Signal(object)  # "auto" | делитель экрана
    fps_changed = Signal(int)  # 0 — без ограничения
    reconnect_requested = Signal()
    close_requested = Signal()

    def __init__(self, container: QWidget) -> None:
        super().__init__(container)
        self.setObjectName("vncPanel")
        self.setStyleSheet(_STYLE)
        self.setAutoFillBackground(True)
        self._container = container
        self._shown = False
        self._sticky = True  # пока нет соединения - не прятать
        self._compact = False
        self._buttons: list[QToolButton] = []
        self._anchor_x: float | None = None
        self._drag_start: QPoint | None = None
        self._drag_anchor = 0.0
        self._dragging = False
        self._suppress_handle_click = False
        self._away_ticks = 0
        self._build()

        self.handle = QToolButton(container)
        self.handle.setObjectName("vncHandle")
        self.handle.setStyleSheet(_STYLE)
        self.handle.setText("▾ VNC")
        self.handle.setToolTip("Щелчок: открыть меню. Перетаскивание: переместить вдоль верхней кромки")
        self.handle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.handle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.handle.clicked.connect(self._handle_clicked)
        self.handle.installEventFilter(self)
        self.installEventFilter(self)
        self.handle.adjustSize()

        self._animation = QPropertyAnimation(self, b"pos", self)
        self._animation.setDuration(ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.finished.connect(self._on_animation_finished)

        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._tick)
        self._poll.start()
        self._intro = QTimer(self)
        self._intro.setSingleShot(True)

        self.relayout()
        self.move(self._panel_x(), 0)
        self._shown = True
        self.handle.hide()

    # ---------- Построение ----------

    def _button(
        self, icon_key: str, text: str, tooltip: str, *, checkable: bool = False
    ) -> QToolButton:
        button = QToolButton()
        button.setIcon(_icon_from_key(icon_key))
        button.setIconSize(QSize(24, 24))
        button.setText(text)
        button.setToolTip(tooltip)
        button.setCheckable(checkable)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setAutoRaise(True)
        self._buttons.append(button)
        return button

    def _menu_button(self, icon_key: str, text: str, tooltip: str, menu: QMenu) -> QToolButton:
        button = self._button(icon_key, text + " ▾", tooltip)
        button.setMenu(menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        return button

    def _build(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 8, 6)
        layout.setSpacing(2)

        info = QVBoxLayout()
        info.setSpacing(0)
        self.title_label = QLabel()
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.user_label = QLabel("Пользователь: получение сведений…")
        self.user_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        small = self.user_label.font()
        small.setPointSizeF(max(7.0, small.pointSizeF() * 0.9))
        self.user_label.setFont(small)
        info.addWidget(self.title_label)
        info.addWidget(self.user_label)
        info_widget = QWidget()
        info_widget.setLayout(info)
        info_widget.setMinimumWidth(150)
        info_widget.setMaximumWidth(INFO_USER_MAX_WIDTH)
        self._info_widget = info_widget
        for widget in (info_widget, self.title_label, self.user_label):
            widget.installEventFilter(self)
        layout.addWidget(info_widget)
        layout.addWidget(_separator())

        # Режим: две взаимоисключающие кнопки понятнее одного переключателя.
        self.view_button = self._button(
            "menu_veyon_view", "Просмотр", "Только смотреть: мышь и клавиатура не передаются", checkable=True
        )
        self.control_button = self._button(
            "menu_veyon_control", "Управление", "Управлять мышью и клавиатурой", checkable=True
        )
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.view_button)
        self._mode_group.addButton(self.control_button)
        self.view_button.clicked.connect(lambda: self.mode_changed.emit("view"))
        self.control_button.clicked.connect(lambda: self.mode_changed.emit("control"))
        layout.addWidget(self.view_button)
        layout.addWidget(self.control_button)
        layout.addWidget(_separator())

        self.screen_menu = QMenu(self)
        self._screen_group = QActionGroup(self)
        self.screen_button = self._menu_button(
            "info_computer", "Экран", "Какой монитор удалённого компьютера показывать", self.screen_menu
        )
        layout.addWidget(self.screen_button)

        scale_menu = QMenu(self)
        scale_group = QActionGroup(self)
        self.fit_action = QAction("Вписать в окно", self)
        self.actual_action = QAction("Исходный размер (1:1), с прокруткой", self)
        for action, fit in ((self.fit_action, True), (self.actual_action, False)):
            action.setCheckable(True)
            scale_group.addAction(action)
            scale_menu.addAction(action)
            action.triggered.connect(lambda _=False, v=fit: self.fit_changed.emit(v))
        self.scale_button = self._menu_button(
            "ve_fit_project", "Масштаб", "Вписать экран в окно или показать в исходном размере", scale_menu
        )
        layout.addWidget(self.scale_button)

        keys_menu = QMenu(self)
        for label, keysyms in KEY_COMBOS:
            action = keys_menu.addAction(label)
            action.triggered.connect(lambda _=False, k=keysyms: self.combo_requested.emit(k))
        self.keys_button = self._menu_button(
            "veyon_unlock_input",
            "Клавиши",
            "Отправить сочетание клавиш, которое этот компьютер перехватывает сам",
            keys_menu,
        )
        layout.addWidget(self.keys_button)

        self.clipboard_button = self._button(
            "menu_sync",
            "Буфер обмена",
            "Общий буфер обмена с удалённым компьютером (текст)",
            checkable=True,
        )
        self.clipboard_button.toggled.connect(self.clipboard_toggled.emit)
        layout.addWidget(self.clipboard_button)

        self.screenshot_button = self._button("camera", "Снимок", "Сохранить снимок экрана в файл")
        self.screenshot_button.clicked.connect(self.screenshot_requested.emit)
        layout.addWidget(self.screenshot_button)

        self.fullscreen_button = self._button(
            "camera_view_1", "Во весь экран", "Развернуть окно на весь экран", checkable=True
        )
        self.fullscreen_button.toggled.connect(self._on_fullscreen_button)
        layout.addWidget(self.fullscreen_button)
        layout.addWidget(_separator())

        settings_menu = QMenu(self)
        settings_menu.addSection("Ввод с клавиатуры")
        keyboard_group = QActionGroup(self)
        self.physical_action = QAction("По клавишам — раскладка удалённого компьютера", self)
        self.symbol_action = QAction("По символам — раскладка этого компьютера", self)
        for action, mode in ((self.physical_action, KEYBOARD_PHYSICAL), (self.symbol_action, KEYBOARD_SYMBOL)):
            action.setCheckable(True)
            keyboard_group.addAction(action)
            settings_menu.addAction(action)
            action.triggered.connect(lambda _=False, v=mode: self.keyboard_mode_changed.emit(v))
        self._build_image_menu()
        layout.addWidget(self.image_button)
        self.settings_button = self._menu_button(
            "menu_settings", "Настройки", "Раскладка клавиатуры", settings_menu
        )
        layout.addWidget(self.settings_button)

        self.reconnect_button = self._button("menu_refresh", "Переподключить", "Подключиться заново")
        self.reconnect_button.clicked.connect(self.reconnect_requested.emit)
        layout.addWidget(self.reconnect_button)

        self.pin_button = self._button(
            "menu_list_toolbar", "Закрепить", "Не прятать панель", checkable=True
        )
        self.pin_button.toggled.connect(lambda checked: checked and self.show_panel())
        layout.addWidget(self.pin_button)

        self.close_button = self._button("menu_abort", "Закрыть", "Закрыть окно")
        self.close_button.clicked.connect(self.close_requested.emit)
        layout.addWidget(self.close_button)

    # ---------- Состояние кнопок ----------

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def set_status(self, text: str, state: str) -> None:
        sticky = state != STATE_CONNECTED
        if sticky:
            self._sticky = True
            self.show_panel()
        elif self._sticky:
            # Подключились: показать панель ещё немного и дать ей спрятаться.
            self._sticky = False
            self.show_panel()
            self._intro.start(INTRO_MS)
        self.relayout()

    def set_user(self, login: str, full_name: str = "", login_time: str = "") -> None:
        name = f"{login} ({full_name})" if full_name and full_name != login else login
        text = f"Пользователь: {name or 'нет входа'}"
        self.user_label.setText(text)
        self.user_label.setToolTip(text + (f"\nВремя входа: {login_time}" if login_time else ""))
        self.relayout()

    def set_mode(self, mode: str) -> None:
        (self.view_button if mode == "view" else self.control_button).setChecked(True)
        self.keys_button.setEnabled(mode != "view")

    def set_fit(self, fit: bool) -> None:
        (self.fit_action if fit else self.actual_action).setChecked(True)

    def set_keyboard_mode(self, mode: str) -> None:
        (self.symbol_action if mode == KEYBOARD_SYMBOL else self.physical_action).setChecked(True)

    def set_low_color(self, low: bool) -> None:
        (self.low_color_action if low else self.full_color_action).setChecked(True)

    # ---------- Меню «Изображение» ----------

    def _choice_menu(self, parent: QMenu, title: str) -> tuple[QMenu, QActionGroup]:
        menu = parent.addMenu(title)
        menu.setToolTipsVisible(True)
        group = QActionGroup(self)
        group.setExclusive(True)
        return menu, group

    def _choice(self, menu: QMenu, group: QActionGroup, label: str, signal, value) -> QAction:
        action = QAction(label, self)
        action.setCheckable(True)
        group.addAction(action)
        menu.addAction(action)
        action.triggered.connect(lambda _=False, v=value: signal.emit(v))
        return action

    def _build_image_menu(self) -> None:
        """Качество, кодек, разрешение, частота кадров и цвет — как в RustDesk."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        self.quality_menu, group = self._choice_menu(menu, "Качество")
        self.quality_actions: dict[object, QAction] = {}
        for label, value in QUALITY_PRESETS:
            self.quality_actions[value] = self._choice(self.quality_menu, group, label, self.quality_changed, value)
        custom = self.quality_menu.addMenu("Своё качество JPEG")
        self.custom_quality_actions: dict[int, QAction] = {}
        for level in range(9, -1, -1):
            label = f"{level}" + (" — лучше" if level == 9 else " — меньше трафика" if level == 0 else "")
            self.custom_quality_actions[level] = self._choice(custom, group, label, self.quality_changed, level)

        self.codec_menu, group = self._choice_menu(menu, "Кодек")
        self.codec_actions: dict[str, QAction] = {}
        for label, value in CODEC_CHOICES:
            self.codec_actions[value] = self._choice(self.codec_menu, group, label, self.codec_changed, value)

        self.resolution_menu, self._resolution_group = self._choice_menu(menu, "Разрешение")
        self.resolution_actions: dict[object, QAction] = {}
        self._resolution_label = ""
        self.set_resolution_choices([], None)

        self.fps_menu, group = self._choice_menu(menu, "Частота кадров")
        self.fps_actions: dict[int, QAction] = {}
        for label, value in FPS_CHOICES:
            self.fps_actions[value] = self._choice(self.fps_menu, group, label, self.fps_changed, value)

        self.color_menu, group = self._choice_menu(menu, "Цвет")
        self.full_color_action = self._choice(self.color_menu, group, "Полный цвет", self.low_color_changed, False)
        self.low_color_action = self._choice(
            self.color_menu, group, "Экономия трафика (16 бит)", self.low_color_changed, True
        )
        self.image_button = self._menu_button(
            "menu_veyon_view", "Изображение", "Качество, кодек, разрешение и частота кадров", menu
        )

    def set_quality(self, quality: int | None) -> None:
        action = self.quality_actions.get(quality) or self.custom_quality_actions.get(quality)
        if action is not None:
            action.setChecked(True)
        name = next((label for label, value in QUALITY_PRESETS if value == quality), None)
        self.quality_menu.setTitle(f"Качество: {name.lower() if name else f'JPEG {quality}'}")

    def set_codec(self, codec: str) -> None:
        action = self.codec_actions.get(codec)
        if action is not None:
            action.setChecked(True)
        self.codec_menu.setTitle(f"Кодек: {CODEC_NAMES.get(codec, codec)}")
        # Качество (JPEG) есть только у Tight.
        tight = codec == "tight"
        self.quality_menu.setEnabled(tight)
        self.quality_menu.menuAction().setToolTip("" if tight else "Качество JPEG есть только у кодека Tight")

    def set_fps(self, fps: int) -> None:
        action = self.fps_actions.get(fps)
        if action is not None:
            action.setChecked(True)
        self.fps_menu.setTitle("Частота кадров: " + (f"{fps} к/с" if fps else "без ограничения"))

    def set_resolution_choices(self, choices: list[tuple[str, object]], current, note: str = "") -> None:
        """Пункты разрешения (подпись, значение); пустой список — сервер не уменьшает кадр."""
        for action in self.resolution_actions.values():
            self._resolution_group.removeAction(action)
        self.resolution_menu.clear()
        self.resolution_actions = {}
        if not choices:
            action = self.resolution_menu.addAction(note or "Исходное")
            action.setEnabled(False)
            if note:
                action.setToolTip("Сервер VNC этого хоста не умеет уменьшать кадр")
            self.resolution_menu.setTitle("Разрешение")
            return
        for label, value in choices:
            self.resolution_actions[value] = self._choice(
                self.resolution_menu, self._resolution_group, label, self.resolution_changed, value
            )
        self.set_resolution(current)

    def set_resolution(self, value) -> None:
        action = self.resolution_actions.get(value)
        if action is None:
            return
        action.setChecked(True)
        label = action.text().replace(" — ", ", ")
        self.resolution_menu.setTitle(f"Разрешение: {label}")

    def set_clipboard(self, enabled: bool) -> None:
        self.clipboard_button.blockSignals(True)
        self.clipboard_button.setChecked(enabled)
        self.clipboard_button.blockSignals(False)

    def set_fullscreen(self, full: bool) -> None:
        self.fullscreen_button.blockSignals(True)
        self.fullscreen_button.setChecked(full)
        self.fullscreen_button.blockSignals(False)
        self._update_fullscreen_text()

    def _on_fullscreen_button(self, checked: bool) -> None:
        self._update_fullscreen_text()
        self.fullscreen_toggled.emit(checked)

    def _update_fullscreen_text(self) -> None:
        full = self.fullscreen_button.isChecked()
        text = "Обычный размер" if full else "Во весь экран"
        self.fullscreen_button.setText("" if self._compact else text)
        self.fullscreen_button.setToolTip(
            "Вернуть обычное окно" if full else "Развернуть окно на весь экран"
        )

    def set_screens(self, screens: list[QRect], current: QRect | None) -> None:
        """Пункты меню «Экран»; кнопка видна, только если мониторов больше одного."""
        self.screen_menu.clear()
        for action in self._screen_group.actions():
            self._screen_group.removeAction(action)
        entries: list[tuple[str, QRect | None]] = [("Все экраны", None)]
        entries += [
            (f"Экран {number} — {rect.width()}×{rect.height()}", rect)
            for number, rect in enumerate(screens, 1)
        ]
        for text, rect in entries:
            action = QAction(text, self)
            action.setCheckable(True)
            action.setData(rect)
            action.setChecked(rect == current if rect is not None else current is None)
            action.triggered.connect(lambda _=False, r=rect: self.screen_selected.emit(r))
            self._screen_group.addAction(action)
            self.screen_menu.addAction(action)
        self.screen_button.setVisible(len(screens) > 1)
        self.relayout()

    def screen_actions(self) -> list[QAction]:
        return list(self._screen_group.actions())

    # ---------- Размещение и показ ----------

    def relayout(self) -> None:
        """Подогнать размер под окно; узкое окно - кнопки без подписей."""
        available = max(200, self._container.width())
        self._info_widget.updateGeometry()
        self.layout().invalidate()
        self._set_compact(False)
        if self.sizeHint().width() > available:
            self._set_compact(True)
        hint = self.sizeHint()
        self.resize(min(hint.width(), available), hint.height())
        self._animation.stop()
        self.move(self._panel_x(), 0 if self._shown else -self.height())
        if not self._shown:
            self._on_animation_finished()
        self.handle.move(round(self.x() + (self.width() - self.handle.width()) / 2), 0)
        self.raise_()
        self.handle.raise_()

    def _panel_x(self) -> int:
        center = self._container.width() / 2 if self._anchor_x is None else self._anchor_x
        return round(max(0, min(center - self.width() / 2, self._container.width() - self.width())))

    def _handle_clicked(self) -> None:
        if not self._suppress_handle_click:
            self.show_panel()

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.globalPosition().toPoint()
            self._drag_anchor = self.x() + self.width() / 2
            self._dragging = False
            self._suppress_handle_click = False
        elif kind == QEvent.Type.MouseMove and self._drag_start is not None:
            delta = event.globalPosition().toPoint() - self._drag_start
            if delta.manhattanLength() >= DRAG_THRESHOLD_PX:
                self._dragging = True
            if self._dragging:
                self._anchor_x = self._drag_anchor + delta.x()
                self.relayout()
                self._anchor_x = self.x() + self.width() / 2
                return True
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            dragged = self._dragging
            self._drag_start = None
            self._dragging = False
            if dragged:
                self._suppress_handle_click = True
                if watched is self.handle:
                    self.handle.setDown(False)
                return True
        return super().eventFilter(watched, event)

    def _set_compact(self, compact: bool) -> None:
        self._compact = compact
        style = (
            Qt.ToolButtonStyle.ToolButtonIconOnly if compact else Qt.ToolButtonStyle.ToolButtonTextUnderIcon
        )
        for button in self._buttons:
            button.setToolButtonStyle(style)
        self._update_fullscreen_text()

    def is_shown(self) -> bool:
        return self._shown

    def show_panel(self) -> None:
        self._away_ticks = 0
        self.setVisible(True)
        self.handle.hide()
        self.raise_()
        running = self._animation.state() == QPropertyAnimation.State.Running
        if self._shown and not running and self.pos() == QPoint(self._panel_x(), 0):
            return
        self._shown = True
        self._animate_to(QPoint(self._panel_x(), 0))

    def hide_panel(self) -> None:
        if not self._shown or self._sticky or self.pin_button.isChecked():
            return
        self._shown = False
        self._animate_to(QPoint(self._panel_x(), -self.height()))

    def _animate_to(self, point: QPoint) -> None:
        self._animation.stop()
        self._animation.setStartValue(self.pos())
        self._animation.setEndValue(point)
        self._animation.start()

    def _on_animation_finished(self) -> None:
        if not self._shown:
            self.setVisible(False)
            self.handle.show()
            self.handle.raise_()

    def _menu_open(self) -> bool:
        return QApplication.activePopupWidget() is not None

    def _tick(self) -> None:
        window = self._container.window()
        if not window.isVisible() or self._menu_open():
            return
        pos = self._container.mapFromGlobal(QCursor.pos())
        inside_window = self._container.rect().contains(pos)
        if not self._shown:
            return
        if self._sticky or self.pin_button.isChecked() or self._intro.isActive() or self._drag_start is not None:
            self._away_ticks = 0
            return
        zone = self.geometry().adjusted(0, 0, HIDE_MARGIN, HIDE_MARGIN)
        if inside_window and zone.contains(pos):
            self._away_ticks = 0
            return
        self._away_ticks += 1
        if self._away_ticks * POLL_MS >= HIDE_DELAY_MS:
            self._away_ticks = 0
            self.hide_panel()
