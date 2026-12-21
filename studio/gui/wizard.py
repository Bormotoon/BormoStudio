"""Dual-mode macOS-style workflow wizard for BormoStudio.

Guides the user through two distinct workflows:
- ``reels`` (Reels Forge mode): a single finished video/podcast -> vertical
  reels, face tracking, styled captions, and optional proofread/article.
- ``sync`` (WhisperSync mode): a shoot folder with cameras and recorder ->
  audio synchronization, rough cut, speaker attribution, and NLE export.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDragEnterEvent, QDragLeaveEvent, QDropEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from studio.core import caption_styles
from studio.core.settings import load_settings
from studio.core.settings_store import save_settings
from studio.gui.settings_page import BasicOptions
from studio.gui.settings_schema import LANGUAGES

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"})
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS

VIDEO_FILE_FILTER = (
    "Видео и аудио (*.mp4 *.mov *.mkv *.webm *.m4v *.avi *.mts *.wav *.mp3 *.m4a *.flac);;"
    "Все файлы (*)"
)


def _apply_shadow(widget: QWidget, *, blur: int = 24, y_offset: int = 6, alpha: int = 65) -> None:
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur)
    shadow.setOffset(0, y_offset)
    shadow.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(shadow)


def prepare_single_video_source(media_file: Path) -> Path:
    """Return a BormoStudio source folder for a single video/audio file.

    If ``media_file`` is the only media file in its parent directory, that
    directory is returned directly. Otherwise a dedicated sibling folder
    ``<stem>_bormostudio`` is created with a symlink (or copy fallback on
    filesystems without symlinks) so original files stay untouched and other
    files in the parent directory are never scanned.
    """
    media_file = media_file.resolve()
    parent = media_file.parent
    siblings = [
        item
        for item in parent.iterdir()
        if item.is_file() and item.suffix.lower() in MEDIA_EXTENSIONS
    ]
    if len(siblings) == 1 and siblings[0].resolve() == media_file:
        return parent
    workspace = parent / f"{media_file.stem}_bormostudio"
    workspace.mkdir(parents=True, exist_ok=True)
    target = workspace / media_file.name
    if not target.exists():
        try:
            os.symlink(media_file, target)
        except OSError:
            target.write_bytes(media_file.read_bytes())
    return workspace


def _count_media(folder: Path) -> tuple[int, int]:
    """Quick non-blocking count of (video_files, audio_files) up to depth 2."""
    videos = audios = 0
    if not folder.is_dir():
        return 0, 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "_studio"]
        rel = Path(root).relative_to(folder)
        if len(rel.parts) > 2:
            dirs.clear()
            continue
        for name in files:
            ext = Path(name).suffix.lower()
            if ext in VIDEO_EXTENSIONS:
                videos += 1
            elif ext in AUDIO_EXTENSIONS:
                audios += 1
    return videos, audios


class ModeCard(QFrame):
    """Selectable macOS-style workflow card."""

    clicked = pyqtSignal(str)
    double_clicked = pyqtSignal(str)

    def __init__(
        self,
        mode_id: str,
        icon: str,
        badge: str,
        badge_style: str,
        title: str,
        subtitle: str,
        bullets: tuple[str, ...],
        accent: str = "blue",
    ) -> None:
        super().__init__()
        self.mode_id = mode_id
        self.setObjectName("modeCard")
        self.setProperty("selected", False)
        self.setProperty("accent", accent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(230)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        top = QHBoxLayout()
        icon_label = QLabel(icon)
        icon_label.setObjectName("cardIcon")
        icon_label.setFixedSize(48, 48)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(icon_label)
        top.addStretch()
        badge_label = QLabel(badge)
        badge_label.setObjectName(badge_style)
        top.addWidget(badge_label)
        layout.addLayout(top)

        title_label = QLabel(title)
        title_label.setObjectName("cardTitle")
        title_label.setWordWrap(True)
        layout.addWidget(title_label)

        sub_label = QLabel(subtitle)
        sub_label.setObjectName("cardDesc")
        sub_label.setWordWrap(True)
        layout.addWidget(sub_label)

        bullet_text = "\n".join(f"•  {item}" for item in bullets)
        bullets_label = QLabel(bullet_text)
        bullets_label.setObjectName("cardBullets")
        bullets_label.setWordWrap(True)
        layout.addWidget(bullets_label)
        layout.addStretch()

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def mousePressEvent(self, event: QMouseEvent | None) -> None:  # noqa: N802
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.mode_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent | None) -> None:  # noqa: N802
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.mode_id)
        super().mouseDoubleClickEvent(event)


class DropZone(QFrame):
    """Drag-and-drop surface accepting a media file or folder."""

    path_dropped = pyqtSignal(Path)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("dropZone")
        self.setProperty("dragActive", False)
        self.setAcceptDrops(True)
        self.setMinimumHeight(148)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.icon_label = QLabel("📂")
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setStyleSheet("font-size: 32px;")
        layout.addWidget(self.icon_label)

        self.title_label = QLabel("Перетащите файл или папку сюда")
        self.title_label.setObjectName("sectionTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title_label)

        self.hint_label = QLabel("Исходные файлы не изменяются и не перезаписываются")
        self.hint_label.setObjectName("mutedLabel")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.hint_label)

    def _set_active(self, active: bool) -> None:
        self.setProperty("dragActive", active)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:  # noqa: N802
        if event is None:
            return
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            urls = mime.urls()
            if urls and urls[0].isLocalFile():
                self._set_active(True)
                event.acceptProposedAction()
                return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent | None) -> None:  # noqa: N802
        self._set_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent | None) -> None:  # noqa: N802
        self._set_active(False)
        if event is None:
            return
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            urls = mime.urls()
            if urls and urls[0].isLocalFile():
                self.path_dropped.emit(Path(urls[0].toLocalFile()))
                event.acceptProposedAction()
                return
        event.ignore()


class WorkflowWizard(QWidget):
    """4-step dual-mode wizard: Mode -> Source -> Parameters -> Launch."""

    source_selected = pyqtSignal(Path)
    process_requested = pyqtSignal()

    STEP_TITLES = ("1. Режим", "2. Материал", "3. Параметры", "4. Запуск")

    def __init__(self) -> None:
        super().__init__()
        self.mode: str = "sync"  # "reels" | "sync"
        self.source: Path | None = None
        self._selected_file: Path | None = None
        self._animate_steps = False
        self._fade_anim: QPropertyAnimation | None = None

        # Exposed for MainWindow & backward compatibility with existing tests.
        self.basic_options = BasicOptions()
        self.basic_options.setEnabled(False)
        self.folder_label = QLabel("Источник ещё не выбран.")
        self.folder_label.setObjectName("mutedLabel")
        self.folder_label.setWordWrap(True)
        self.basic_status = QLabel("")
        self.basic_status.setObjectName("mutedLabel")
        self.basic_status.setWordWrap(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(14)

        # Top stepper pill bar
        stepper = QFrame()
        stepper.setObjectName("stepperBar")
        step_layout = QHBoxLayout(stepper)
        step_layout.setContentsMargins(6, 6, 6, 6)
        step_layout.setSpacing(6)
        self.step_pills: list[QPushButton] = []
        for idx, label in enumerate(self.STEP_TITLES):
            pill = QPushButton(label)
            pill.setObjectName("stepPill")
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.clicked.connect(lambda _checked=False, step=idx: self._jump_to_step(step))
            step_layout.addWidget(pill, 1)
            self.step_pills.append(pill)
        root.addWidget(stepper)

        # Animated step stack (opacity effect attached only during transitions
        # to avoid nested QGraphicsEffect painter conflicts).
        self.stack = QStackedWidget()

        self.stack.addWidget(self._build_mode_step())
        self.stack.addWidget(self._build_source_step())
        self.stack.addWidget(self._build_params_step())
        self.stack.addWidget(self._build_launch_step())
        root.addWidget(self.stack, 1)

        # Bottom navigation bar
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.back_button = QPushButton("← Назад")
        self.back_button.setObjectName("ghostBtn")
        self.back_button.clicked.connect(self.go_back)
        footer.addWidget(self.back_button)
        footer.addWidget(self.basic_status, 1)
        self.next_button = QPushButton("Далее →")
        self.next_button.setObjectName("primaryBtn")
        self.next_button.clicked.connect(self.go_next)
        footer.addWidget(self.next_button)

        self.process_button = QPushButton("Запустить обработку")
        self.process_button.setObjectName("forgeBtn")
        self.process_button.setEnabled(False)
        _apply_shadow(self.process_button, blur=18, y_offset=4, alpha=80)
        self.process_button.clicked.connect(self.process_requested.emit)
        footer.addWidget(self.process_button)
        root.addLayout(footer)

        # Wire compatibility checkboxes in BasicOptions -> sync step widgets.
        self._sync_guard = False
        self._wire_basic_options_sync()

        self.set_mode("sync")
        self._set_step(0, animate=False)
        self._animate_steps = True

    # ------------------------------------------------------------------
    # Step 0: Mode selection
    # ------------------------------------------------------------------

    def _build_mode_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(14)

        hero = QLabel("Что будем обрабатывать?")
        hero.setObjectName("hero")
        layout.addWidget(hero)

        sub = QLabel(
            "Выберите сценарий работы — мастер сам подберёт нужные шаги и настройки."
        )
        sub.setObjectName("subtitle")
        layout.addWidget(sub)

        cards = QHBoxLayout()
        cards.setSpacing(16)

        self.reels_card = ModeCard(
            mode_id="reels",
            icon="🎬",
            badge="REELS FORGE",
            badge_style="badgePurple",
            title="Нарезка рилсов из готового видео",
            subtitle="Один готовый выпуск, интервью или подкаст → готовые короткие ролики.",
            bullets=(
                "Поиск лучших моментов с помощью локальной LLM",
                "Вертикальный кадр 9:16 + AI-трекинг лиц и раскладки",
                "Стильные субтитры, -14 LUFS, обложки, вычитка и статья",
            ),
            accent="purple",
        )
        self.sync_card = ModeCard(
            mode_id="sync",
            icon="🎛️",
            badge="WHISPERSYNC",
            badge_style="badgeBlue",
            title="Синхронизация и монтаж съёмки",
            subtitle="Папка с исходниками камер и рекордера → готовый проект для монтажки.",
            bullets=(
                "Автопоиск камер и рекордеров + коррекция дрейфа часов",
                "Удаление пауз и дублей, определение спикеров (каскад / петлички)",
                "Мультикам-экспорт в Final Cut Pro, Premiere Pro и Resolve",
            ),
            accent="blue",
        )
        for card in (self.reels_card, self.sync_card):
            card.clicked.connect(self.set_mode)
            card.double_clicked.connect(self._mode_double_clicked)
            cards.addWidget(card, 1)

        layout.addLayout(cards)
        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # Step 1: Source selection
    # ------------------------------------------------------------------

    def _build_source_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(14)

        self.source_hero = QLabel("Выберите материал")
        self.source_hero.setObjectName("hero")
        layout.addWidget(self.source_hero)

        self.source_sub = QLabel("")
        self.source_sub.setObjectName("subtitle")
        self.source_sub.setWordWrap(True)
        layout.addWidget(self.source_sub)

        self.drop_zone = DropZone()
        self.drop_zone.path_dropped.connect(self._handle_dropped_path)
        layout.addWidget(self.drop_zone)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.choose_file_btn = QPushButton("Выбрать видеофайл…")
        self.choose_file_btn.setObjectName("primaryBtn")
        self.choose_file_btn.clicked.connect(self.choose_video_file)
        buttons.addWidget(self.choose_file_btn)

        self.choose_folder_btn = QPushButton("Выбрать папку со съёмкой…")
        self.choose_folder_btn.setObjectName("primaryBtn")
        self.choose_folder_btn.clicked.connect(self.choose_folder)
        buttons.addWidget(self.choose_folder_btn)
        buttons.addStretch()
        layout.addLayout(buttons)

        info_card = QFrame()
        info_card.setObjectName("sectionCard")
        info_layout = QVBoxLayout(info_card)
        info_layout.setContentsMargins(16, 14, 16, 14)
        info_layout.setSpacing(4)
        info_title = QLabel("Выбранный источник")
        info_title.setObjectName("sectionTitle")
        info_layout.addWidget(info_title)
        info_layout.addWidget(self.folder_label)
        self.source_meta_label = QLabel("")
        self.source_meta_label.setObjectName("badgeGreen")
        self.source_meta_label.hide()
        info_layout.addWidget(self.source_meta_label, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(info_card)

        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # Step 2: Mode-specific parameters
    # ------------------------------------------------------------------

    def _build_params_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        self.params_hero = QLabel("Настройка параметров")
        self.params_hero.setObjectName("hero")
        layout.addWidget(self.params_hero)

        self.params_sub = QLabel("")
        self.params_sub.setObjectName("subtitle")
        layout.addWidget(self.params_sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.params_stack = QStackedWidget()
        self.params_stack.addWidget(self._build_reels_params())
        self.params_stack.addWidget(self._build_sync_params())
        scroll.setWidget(self.params_stack)
        layout.addWidget(scroll, 1)
        return page

    def _build_reels_params(self) -> QWidget:
        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(0, 4, 6, 4)
        grid.setSpacing(14)

        # Card 1: Quantity & duration
        qty_card = QFrame()
        qty_card.setObjectName("sectionCard")
        qty_layout = QVBoxLayout(qty_card)
        qty_layout.setContentsMargins(18, 16, 18, 16)
        qty_layout.setSpacing(10)
        t1 = QLabel("Количество и хронометраж")
        t1.setObjectName("sectionTitle")
        qty_layout.addWidget(t1)
        f1 = QFormLayout()
        f1.setSpacing(10)

        self.reels_language = QComboBox()
        for title, code in LANGUAGES:
            self.reels_language.addItem(title, code)
        f1.addRow("Язык речи", self.reels_language)

        self.reels_count = QSpinBox()
        self.reels_count.setRange(1, 30)
        self.reels_count.setValue(5)
        f1.addRow("Количество рилсов", self.reels_count)

        self.stories_count = QSpinBox()
        self.stories_count.setRange(0, 15)
        self.stories_count.setValue(2)
        f1.addRow("Коротких сторис (до 15 с)", self.stories_count)

        dur_row = QHBoxLayout()
        self.reel_min_s = QSpinBox()
        self.reel_min_s.setRange(10, 120)
        self.reel_min_s.setValue(30)
        self.reel_min_s.setSuffix(" с")
        self.reel_max_s = QSpinBox()
        self.reel_max_s.setRange(15, 240)
        self.reel_max_s.setValue(60)
        self.reel_max_s.setSuffix(" с")
        dur_row.addWidget(self.reel_min_s)
        dur_row.addWidget(QLabel("—"))
        dur_row.addWidget(self.reel_max_s)
        f1.addRow("Длительность рилса", dur_row)
        qty_layout.addLayout(f1)
        qty_layout.addStretch()
        grid.addWidget(qty_card, 0, 0)

        # Card 2: Framing & layout
        frame_card = QFrame()
        frame_card.setObjectName("sectionCard")
        frame_layout = QVBoxLayout(frame_card)
        frame_layout.setContentsMargins(18, 16, 18, 16)
        frame_layout.setSpacing(10)
        t2 = QLabel("Кадр, трекинг и звук")
        t2.setObjectName("sectionTitle")
        frame_layout.addWidget(t2)
        f2 = QFormLayout()
        f2.setSpacing(10)

        self.reels_layout = QComboBox()
        self.reels_layout.addItem("Видео 9:16 (во весь экран)", "video")
        self.reels_layout.addItem("С плашкой заголовка (Title)", "title")
        self.reels_layout.addItem("Аудиограмма (волна + заголовок)", "audiogram")
        f2.addRow("Раскладка", self.reels_layout)

        self.reels_tracking = QCheckBox("AI-трекинг лиц и активного спикера")
        self.reels_tracking.setChecked(True)
        f2.addRow(self.reels_tracking)

        self.reels_faceless_fit = QCheckBox("Кадры без лиц (слайды) вписывать с размытием")
        self.reels_faceless_fit.setChecked(True)
        f2.addRow(self.reels_faceless_fit)

        self.reels_loudnorm = QCheckBox("Нормализация громкости (-14 LUFS) + обложки")
        self.reels_loudnorm.setChecked(True)
        f2.addRow(self.reels_loudnorm)
        frame_layout.addLayout(f2)
        frame_layout.addStretch()
        grid.addWidget(frame_card, 0, 1)

        # Card 3: Subtitles & text
        sub_card = QFrame()
        sub_card.setObjectName("sectionCard")
        sub_layout = QVBoxLayout(sub_card)
        sub_layout.setContentsMargins(18, 16, 18, 16)
        sub_layout.setSpacing(10)
        t3 = QLabel("Субтитры и текстовые материалы")
        t3.setObjectName("sectionTitle")
        sub_layout.addWidget(t3)
        f3 = QFormLayout()
        f3.setSpacing(10)

        self.reels_burn_subs = QCheckBox("Вшивать субтитры в видео")
        self.reels_burn_subs.setChecked(True)
        f3.addRow(self.reels_burn_subs)

        self.reels_caption_preset = QComboBox()
        self.reels_caption_preset.addItem("По умолчанию (Oswald Bold)", "")
        for preset in caption_styles.preset_names():
            self.reels_caption_preset.addItem(preset, preset)
        f3.addRow("Стиль субтитров", self.reels_caption_preset)

        self.reels_caption_highlight = QComboBox()
        self.reels_caption_highlight.addItem("Как в стиле", "")
        for hl in sorted(caption_styles.HIGHLIGHTS):
            self.reels_caption_highlight.addItem(hl, hl)
        f3.addRow("Подсветка слов", self.reels_caption_highlight)

        self.reels_proofread = QCheckBox("Вычитка транскрипта (LLM)")
        self.reels_proofread.setChecked(False)
        self.reels_article = QCheckBox("Сгенерировать статью по выпуску")
        self.reels_article.setChecked(False)
        text_row = QHBoxLayout()
        text_row.addWidget(self.reels_proofread)
        text_row.addWidget(self.reels_article)
        text_row.addStretch()
        f3.addRow("Тексты", text_row)

        sub_layout.addLayout(f3)
        grid.addWidget(sub_card, 1, 0, 1, 2)

        self.reels_burn_subs.toggled.connect(self.reels_caption_preset.setEnabled)
        self.reels_burn_subs.toggled.connect(self.reels_caption_highlight.setEnabled)
        return container

    def _build_sync_params(self) -> QWidget:
        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(0, 4, 6, 4)
        grid.setSpacing(14)

        # Card 1: Sync & Audio
        sync_card = QFrame()
        sync_card.setObjectName("sectionCard")
        s_layout = QVBoxLayout(sync_card)
        s_layout.setContentsMargins(18, 16, 18, 16)
        s_layout.setSpacing(10)
        t1 = QLabel("Синхронизация и звук")
        t1.setObjectName("sectionTitle")
        s_layout.addWidget(t1)
        f1 = QFormLayout()
        f1.setSpacing(10)

        self.sync_language = QComboBox()
        for title, code in LANGUAGES:
            self.sync_language.addItem(title, code)
        f1.addRow("Язык речи", self.sync_language)

        self.sync_mode = QComboBox()
        self.sync_mode.addItem("Авто (рекомендуется)", "auto")
        self.sync_mode.addItem("Сложная (коррекция дрейфа часов)", "complex")
        self.sync_mode.addItem("Простая (только сдвиг)", "simple")
        self.sync_mode.addItem("Только звук камер (без рекордера)", "camera")
        f1.addRow("Режим синхронизации", self.sync_mode)

        self.sync_enhance = QComboBox()
        self.sync_enhance.addItem("Выключено (оригинал)", "off")
        self.sync_enhance.addItem("Шумоподавление (denoise)", "denoise")
        self.sync_enhance.addItem("Шум + эхо (denoise_dereverb)", "denoise_dereverb")
        f1.addRow("Улучшение голоса", self.sync_enhance)

        self.sync_pause_duck = QCheckBox("Приглушать фон в паузах (pause ducking)")
        self.sync_pause_duck.setChecked(False)
        f1.addRow(self.sync_pause_duck)
        s_layout.addLayout(f1)
        s_layout.addStretch()
        grid.addWidget(sync_card, 0, 0)

        # Card 2: Rough cut & Speakers
        cut_card = QFrame()
        cut_card.setObjectName("sectionCard")
        c_layout = QVBoxLayout(cut_card)
        c_layout.setContentsMargins(18, 16, 18, 16)
        c_layout.setSpacing(10)
        t2 = QLabel("Черновой монтаж и спикеры")
        t2.setObjectName("sectionTitle")
        c_layout.addWidget(t2)
        f2 = QFormLayout()
        f2.setSpacing(10)

        self.sync_roughcut = QCheckBox("Удалять паузы и неудачные дубли")
        self.sync_roughcut.setChecked(True)
        f2.addRow(self.sync_roughcut)

        self.sync_roughcut_llm = QCheckBox("Искать оговорки и слова-паразиты (LLM)")
        self.sync_roughcut_llm.setChecked(False)
        f2.addRow(self.sync_roughcut_llm)

        self.sync_speakers = QComboBox()
        self.sync_speakers.addItem("Авто (петлички, если размечены)", "auto")
        self.sync_speakers.addItem("По петличным микрофонам (mics)", "mics")
        self.sync_speakers.addItem("Pyannote AI (диаризация)", "pyannote")
        self.sync_speakers.addItem("Каскад (audio + Light-ASD + LLM)", "cascade")
        self.sync_speakers.addItem("Выключено", "off")
        f2.addRow("Определение спикеров", self.sync_speakers)
        c_layout.addLayout(f2)
        c_layout.addStretch()
        grid.addWidget(cut_card, 0, 1)

        # Card 3: Export targets
        exp_card = QFrame()
        exp_card.setObjectName("sectionCard")
        e_layout = QVBoxLayout(exp_card)
        e_layout.setContentsMargins(18, 16, 18, 16)
        e_layout.setSpacing(10)
        t3 = QLabel("Экспорт в монтажные программы")
        t3.setObjectName("sectionTitle")
        e_layout.addWidget(t3)

        targets_row = QHBoxLayout()
        self.exp_fcpxml = QCheckBox("Final Cut Pro (Multicam FCPXML)")
        self.exp_fcpxml.setChecked(True)
        self.exp_xmeml = QCheckBox("Adobe Premiere Pro (XMEML)")
        self.exp_xmeml.setChecked(True)
        self.exp_otio = QCheckBox("DaVinci Resolve (OTIO)")
        self.exp_otio.setChecked(False)
        for box in (self.exp_fcpxml, self.exp_xmeml, self.exp_otio):
            targets_row.addWidget(box)
        targets_row.addStretch()
        e_layout.addLayout(targets_row)

        opts_row = QHBoxLayout()
        self.sync_markers = QCheckBox("Ставить маркеры вырезок в проекте")
        self.sync_markers.setChecked(True)
        self.sync_review = QCheckBox("Собрать черновой мастер-файл MP4")
        self.sync_review.setChecked(False)
        opts_row.addWidget(self.sync_markers)
        opts_row.addWidget(self.sync_review)
        opts_row.addStretch()
        e_layout.addLayout(opts_row)

        grid.addWidget(exp_card, 1, 0, 1, 2)
        return container

    # ------------------------------------------------------------------
    # Step 3: Summary & Launch
    # ------------------------------------------------------------------

    def _build_launch_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(14)

        hero = QLabel("Всё готово к запуску")
        hero.setObjectName("hero")
        layout.addWidget(hero)

        sub = QLabel(
            "Проверьте сводку ниже. Все параметры сохранятся в _studio/settings.yaml "
            "внутри папки проекта; исходные файлы не изменяются."
        )
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        layout.addWidget(sub)

        card = QFrame()
        card.setObjectName("summaryCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(10)

        self.summary_badge = QLabel("")
        self.summary_badge.setObjectName("badgeBlue")
        card_layout.addWidget(self.summary_badge, alignment=Qt.AlignmentFlag.AlignLeft)

        self.summary_text = QLabel("")
        self.summary_text.setWordWrap(True)
        self.summary_text.setTextFormat(Qt.TextFormat.RichText)
        self.summary_text.setStyleSheet("font-size: 13.5px; line-height: 1.6;")
        card_layout.addWidget(self.summary_text)
        layout.addWidget(card)
        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # Mode & Navigation Logic
    # ------------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        if mode not in {"reels", "sync"}:
            return
        self.mode = mode
        self.reels_card.set_selected(mode == "reels")
        self.sync_card.set_selected(mode == "sync")
        is_reels = mode == "reels"
        self.params_stack.setCurrentIndex(0 if is_reels else 1)

        if is_reels:
            self.source_hero.setText("Выберите готовый ролик")
            self.source_sub.setText(
                "Укажите один видеофайл (подкаст, интервью, выпуск) или папку с эпизодом. "
                "Если рядом в папке лежат другие файлы, BormoStudio создаст отдельную рабочую "
                "папку с ссылкой на ваш ролик."
            )
            self.drop_zone.icon_label.setText("🎬")
            self.drop_zone.title_label.setText("Перетащите видеофайл или папку с выпуском сюда")
            self.choose_file_btn.show()
            self.choose_folder_btn.setText("Или выбрать папку…")
            self.choose_folder_btn.setObjectName("ghostBtn")
            self.params_hero.setText("Параметры нарезки рилсов")
            self.params_sub.setText(
                "Задайте количество рилсов, формат кадра, трекинг и стиль субтитров."
            )
        else:
            self.source_hero.setText("Выберите папку со съёмкой")
            self.source_sub.setText(
                "Укажите директорию с файлами камер и рекордера. Подпапки камер "
                "распознаются автоматически."
            )
            self.drop_zone.icon_label.setText("📂")
            self.drop_zone.title_label.setText("Перетащите папку со съёмкой сюда")
            self.choose_file_btn.hide()
            self.choose_folder_btn.setText("Выбрать папку со съёмкой…")
            self.choose_folder_btn.setObjectName("primaryBtn")
            self.params_hero.setText("Параметры синхронизации и монтажа")
            self.params_sub.setText(
                "Настройте синхронизацию звука, удаление пауз, спикеров и целевые монтажки."
            )

        style = self.choose_folder_btn.style()
        if style is not None:
            style.unpolish(self.choose_folder_btn)
            style.polish(self.choose_folder_btn)
        self._update_summary()
        self._update_nav_buttons()

    def _mode_double_clicked(self, mode: str) -> None:
        self.set_mode(mode)
        self._set_step(1)

    def _jump_to_step(self, step: int) -> None:
        if step > 1 and self.source is None:
            return
        self._set_step(step)

    def go_back(self) -> None:
        current = self.stack.currentIndex()
        if current > 0:
            self._set_step(current - 1)

    def go_next(self) -> None:
        current = self.stack.currentIndex()
        if current == 1 and self.source is None:
            return
        if current < self.stack.count() - 1:
            self._set_step(current + 1)

    def _set_step(self, index: int, *, animate: bool | None = None) -> None:
        do_anim = self._animate_steps if animate is None else animate
        self.stack.setCurrentIndex(index)
        if index == 3:
            self._update_summary()
        for idx, pill in enumerate(self.step_pills):
            if idx == index:
                state = "active"
            elif idx < index:
                state = "done"
            else:
                state = "pending"
            pill.setProperty("stepState", state)
            pill.setEnabled(idx <= 1 or self.source is not None)
            style = pill.style()
            if style is not None:
                style.unpolish(pill)
                style.polish(pill)
        self._update_nav_buttons()
        if do_anim:
            self._play_fade_in()

    def _play_fade_in(self) -> None:
        if self._fade_anim is not None:
            self._fade_anim.stop()
        effect = QGraphicsOpacityEffect(self.stack)
        effect.setOpacity(0.35)
        self.stack.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(190)
        anim.setStartValue(0.35)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: self.stack.setGraphicsEffect(None))
        self._fade_anim = anim
        anim.start()

    def _update_nav_buttons(self) -> None:
        idx = self.stack.currentIndex()
        self.back_button.setVisible(idx > 0)
        is_last = idx == self.stack.count() - 1
        self.next_button.setVisible(not is_last)
        self.next_button.setEnabled(idx != 1 or self.source is not None)
        self.process_button.setVisible(is_last)
        self.process_button.setEnabled(self.source is not None)

    # ------------------------------------------------------------------
    # Source Selection & Loading
    # ------------------------------------------------------------------

    def choose_video_file(self) -> None:
        selected, _flt = QFileDialog.getOpenFileName(
            self, "Выберите готовый видеофайл", "", VIDEO_FILE_FILTER
        )
        if not selected:
            return
        self._apply_single_file(Path(selected))

    def choose_folder(self) -> None:
        title = "Выберите папку с эпизодом" if self.mode == "reels" else "Выберите папку со съёмкой"
        selected = QFileDialog.getExistingDirectory(self, title)
        if not selected:
            return
        self._selected_file = None
        self.set_source(Path(selected))

    def _handle_dropped_path(self, path: Path) -> None:
        if path.is_file():
            if self.mode == "sync":
                self.set_mode("reels")
            self._apply_single_file(path)
        elif path.is_dir():
            self._selected_file = None
            self.set_source(path)

    def _apply_single_file(self, media_file: Path) -> None:
        self._selected_file = media_file.resolve()
        folder = prepare_single_video_source(media_file)
        self.set_source(folder)

    def set_source(self, folder: Path) -> None:
        self.source = folder
        self.load_from_project(folder / "_studio")
        self.source_selected.emit(folder)

    def load_from_project(self, work_dir: Path) -> None:
        if self.source is None:
            return
        if self._selected_file is not None:
            self.folder_label.setText(
                f"Файл: {self._selected_file.name}\nРабочая папка: {self.source}"
            )
        else:
            self.folder_label.setText(f"Material: {self.source}")

        videos, audios = _count_media(self.source)
        if videos or audios:
            self.source_meta_label.setText(f"Найдено: видео {videos}, аудио {audios}")
            self.source_meta_label.show()
        else:
            self.source_meta_label.hide()

        try:
            self.basic_options.load(work_dir)
            settings = load_settings([work_dir / "settings.yaml"])
        except (ValueError, OSError) as exc:
            self.basic_options.setEnabled(False)
            self.process_button.setEnabled(False)
            self.basic_status.setText(f"{exc}\nИсправьте настройки в расширенном режиме.")
            self._update_nav_buttons()
            return

        self.basic_options.setEnabled(True)
        self.basic_status.setText("")
        self._populate_controls(settings)
        self._update_summary()
        self._update_nav_buttons()

    def _populate_controls(self, settings: Any) -> None:
        self._sync_guard = True
        try:
            # Language in both tabs
            lang = settings.transcribe.language
            for combo in (self.reels_language, self.sync_language):
                idx = combo.findData(lang)
                if idx < 0:
                    combo.addItem(str(lang), lang)
                    idx = combo.count() - 1
                combo.setCurrentIndex(idx)

            # Reels Forge controls
            self.reels_count.setValue(max(1, int(settings.reels.reel_count or 5)))
            self.stories_count.setValue(int(settings.reels.story_count))
            self.reel_min_s.setValue(int(round(settings.reels.target_min_s)))
            self.reel_max_s.setValue(int(round(settings.reels.reel_max_s)))
            self._select_combo(self.reels_layout, settings.reels.layout)
            self.reels_tracking.setChecked(bool(settings.reels.tracking))
            self.reels_faceless_fit.setChecked(settings.reels.faceless_shots == "fit")
            self.reels_loudnorm.setChecked(float(settings.reels.loudness_lufs) < 0)
            self.reels_burn_subs.setChecked(bool(settings.reels.burn_subtitles))
            self._select_combo(self.reels_caption_preset, settings.reels.caption_preset)
            self._select_combo(self.reels_caption_highlight, settings.reels.caption_highlight)
            self.reels_proofread.setChecked(bool(settings.text.proofread))
            self.reels_article.setChecked(bool(settings.text.article))

            # WhisperSync controls
            self._select_combo(self.sync_mode, settings.sync.mode)
            self._select_combo(self.sync_enhance, settings.sync.voice_enhance)
            self.sync_pause_duck.setChecked(bool(settings.sync.pause_duck_enabled))
            self.sync_roughcut.setChecked(bool(settings.roughcut.enabled))
            self.sync_roughcut_llm.setChecked(bool(settings.roughcut.llm))
            self._select_combo(self.sync_speakers, settings.speakers.method)
            targets = set(settings.export.targets)
            self.exp_fcpxml.setChecked("multicam" in targets or "fcpxml" in targets)
            self.exp_xmeml.setChecked("xmeml" in targets)
            self.exp_otio.setChecked("otio" in targets)
            self.sync_markers.setChecked(settings.export.markers != "none")
            self.sync_review.setChecked(bool(settings.program.enabled))
        finally:
            self._sync_guard = False

    @staticmethod
    def _select_combo(combo: QComboBox, value: object) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    # ------------------------------------------------------------------
    # Two-way sync with BasicOptions (keeps existing tests green)
    # ------------------------------------------------------------------

    def _wire_basic_options_sync(self) -> None:
        self.basic_options.language.currentIndexChanged.connect(self._from_basic_options)
        self.basic_options.roughcut.toggled.connect(self._from_basic_options)
        self.basic_options.markers.toggled.connect(self._from_basic_options)
        self.basic_options.review.toggled.connect(self._from_basic_options)

        self.sync_language.currentIndexChanged.connect(self._to_basic_options)
        self.sync_roughcut.toggled.connect(self._to_basic_options)
        self.sync_markers.toggled.connect(self._to_basic_options)
        self.sync_review.toggled.connect(self._to_basic_options)

    def _from_basic_options(self) -> None:
        if self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._select_combo(self.sync_language, self.basic_options.language.currentData())
            self.sync_roughcut.setChecked(self.basic_options.roughcut.isChecked())
            self.sync_markers.setChecked(self.basic_options.markers.isChecked())
            self.sync_review.setChecked(self.basic_options.review.isChecked())
        finally:
            self._sync_guard = False

    def _to_basic_options(self) -> None:
        if self._sync_guard:
            return
        self._sync_guard = True
        try:
            self._select_combo(self.basic_options.language, self.sync_language.currentData())
            self.basic_options.roughcut.setChecked(self.sync_roughcut.isChecked())
            self.basic_options.markers.setChecked(self.sync_markers.isChecked())
            self.basic_options.review.setChecked(self.sync_review.isChecked())
        finally:
            self._sync_guard = False

    # ------------------------------------------------------------------
    # Summary & Save
    # ------------------------------------------------------------------

    def _update_summary(self) -> None:
        src = str(self._selected_file or self.source or "не выбран")
        if self.mode == "reels":
            self.summary_badge.setText("REELS FORGE — НАРЕЗКА РИЛСОВ")
            self.summary_badge.setObjectName("badgePurple")
            subs = (
                f"Да ({self.reels_caption_preset.currentText()})"
                if self.reels_burn_subs.isChecked()
                else "Нет"
            )
            extras = [
                name
                for flag, name in (
                    (self.reels_tracking.isChecked(), "AI-трекинг лиц"),
                    (self.reels_loudnorm.isChecked(), "-14 LUFS + обложки"),
                    (self.reels_proofread.isChecked(), "Вычитка"),
                    (self.reels_article.isChecked(), "Статья"),
                )
                if flag
            ]
            self.summary_text.setText(
                f"<b>Источник:</b> {src}<br>"
                f"<b>Язык:</b> {self.reels_language.currentText()}<br>"
                f"<b>Нарезка:</b> {self.reels_count.value()} рилсов "
                f"({self.reel_min_s.value()}–{self.reel_max_s.value()} с), "
                f"сторис: {self.stories_count.value()}<br>"
                f"<b>Раскладка:</b> {self.reels_layout.currentText()}<br>"
                f"<b>Субтитры:</b> {subs}<br>"
                f"<b>Дополнительно:</b> {', '.join(extras) if extras else 'стандартный рендер'}"
            )
        else:
            self.summary_badge.setText("WHISPERSYNC — СИНХРОНИЗАЦИЯ И МОНТАЖ")
            self.summary_badge.setObjectName("badgeBlue")
            targets = [
                name
                for flag, name in (
                    (self.exp_fcpxml.isChecked(), "Final Cut Pro"),
                    (self.exp_xmeml.isChecked(), "Premiere Pro"),
                    (self.exp_otio.isChecked(), "DaVinci Resolve"),
                )
                if flag
            ]
            self.summary_text.setText(
                f"<b>Папка:</b> {src}<br>"
                f"<b>Язык:</b> {self.sync_language.currentText()}<br>"
                f"<b>Синхронизация:</b> {self.sync_mode.currentText()} · "
                f"Звук: {self.sync_enhance.currentText()}<br>"
                f"<b>Черновой монтаж:</b> "
                f"{'Удаление пауз и дублей' if self.sync_roughcut.isChecked() else 'Без вырезок'}"
                f"{' + LLM-оговорки' if self.sync_roughcut_llm.isChecked() else ''}<br>"
                f"<b>Спикеры:</b> {self.sync_speakers.currentText()}<br>"
                f"<b>Экспорт:</b> {', '.join(targets) if targets else 'по умолчанию'}"
                f"{' · Мастер MP4' if self.sync_review.isChecked() else ''}"
            )
        style = self.summary_badge.style()
        if style is not None:
            style.unpolish(self.summary_badge)
            style.polish(self.summary_badge)

    def build_changes(self) -> dict[str, dict[str, object]]:
        """Return validated settings overlay for the active wizard mode."""
        if self.mode == "reels":
            min_s = float(self.reel_min_s.value())
            max_s = float(max(self.reel_max_s.value(), self.reel_min_s.value() + 5))
            return {
                "transcribe": {"language": self.reels_language.currentData()},
                "sync": {"mode": "camera"},
                "roughcut": {"enabled": False},
                "program": {"enabled": False},
                "reels": {
                    "enabled": True,
                    "render": True,
                    "framing": "crop",
                    "reel_count": self.reels_count.value(),
                    "story_count": self.stories_count.value(),
                    "target_min_s": min_s,
                    "reel_max_s": max_s,
                    "layout": self.reels_layout.currentData(),
                    "tracking": self.reels_tracking.isChecked(),
                    "faceless_shots": "fit" if self.reels_faceless_fit.isChecked() else "crop",
                    "loudness_lufs": -14.0 if self.reels_loudnorm.isChecked() else 0.0,
                    "covers": self.reels_loudnorm.isChecked(),
                    "burn_subtitles": self.reels_burn_subs.isChecked(),
                    "caption_preset": self.reels_caption_preset.currentData(),
                    "caption_highlight": self.reels_caption_highlight.currentData(),
                },
                "text": {
                    "proofread": self.reels_proofread.isChecked(),
                    "article": self.reels_article.isChecked(),
                },
            }

        targets: list[str] = []
        if self.exp_fcpxml.isChecked():
            targets.append("multicam")
        if self.exp_xmeml.isChecked():
            targets.append("xmeml")
        if self.exp_otio.isChecked():
            targets.append("otio")
        if not targets:
            targets = ["multicam", "xmeml"]
        base = self.basic_options.changes()
        return {
            "transcribe": {"language": self.sync_language.currentData()},
            "sync": {
                "mode": self.sync_mode.currentData(),
                "voice_enhance": self.sync_enhance.currentData(),
                "pause_duck_enabled": self.sync_pause_duck.isChecked(),
            },
            "roughcut": {
                "enabled": self.sync_roughcut.isChecked(),
                "llm": self.sync_roughcut_llm.isChecked(),
            },
            "speakers": {"method": self.sync_speakers.currentData()},
            "export": {
                "targets": targets,
                "markers": base["export"]["markers"],
            },
            "program": {"enabled": self.sync_review.isChecked()},
        }

    def save(self, work_dir: Path) -> None:
        save_settings(work_dir, self.build_changes())
        self.basic_options.load(work_dir)
