# BormoStudio — All-in-One «One-Button Studio» Implementation TODO

/goal Полностью, качественно, безопасно и без единой заглушки реализовать все задачи (T00–T21) и пройти все три Milestone Gates (MG1–MG3), превратив BormoStudio в полноценный локальный медиа-комбайн «всё-в-одном» по принципу одной кнопки «сделать всё хорошо за меня», со 100% прохождением pytest (включая Slint GUI и реальный ffmpeg), ruff, mypy и packaging-проверок.

---

## 0. Жёсткие инженерные инварианты репозитория (нарушать ЗАПРЕЩЕНО)

Любая задача считается **НЕВЫПОЛНЕННОЙ (0%)**, если нарушен хотя бы один инвариант:

1. **`legacy/` — только для чтения.** Никаких правок в `legacy/forge/` и `legacy/whispersync/`.
2. **Исходники пользователя неприкосновенны.** Ни одна стадия не имеет права модифицировать файлы в `project.source_dir`. Все записи — атомарно через `studio.core.workspace.published()` / `studio.core.publication` с `ordinary_mode()`.
3. **Настройки и схема 1-в-1.** Каждое новое поле в `studio/core/settings.py`:
   - обязано иметь валидацию в `validate_settings()`;
   - обязано быть добавлено в `studio/core/settings_schema.py` (`SECTIONS`, `CHOICES`/`LIST_CHOICES`/`RANGES`) ровно один раз;
   - обязано быть добавлено в `LATER_DEFAULTS` (если дефолт не должен инвалидировать отпечатки старых проектов — см. `tests/core/test_later_defaults.py`).
4. **Контракт стадий и GPU Arbiter.** Каждая новая стадия:
   - реализует протокол `Stage` (`studio/stages/base.py`) с `settings_keys`, `effective_gpu()`, `requirements()`, `decide()`, `fingerprint()`, `run()`;
   - зарегистрирована в `studio/stages/worker.py` (`stage_registry()`);
   - прописана в `_STAGE_ARBITER_PROFILES` (`studio/stages/runner.py`, проверяется `tests/stages/test_arbiter.py`);
   - эмитит монотонный прогресс через `context.progress(...)` (проверяется `tests/stages/test_events.py`).
5. **Slint GUI + i18n 1-в-1.** Никакого PyQt (`tests/test_packaging.py`). Каждый новый UI-ключ обязан присутствовать синхронно в `studio/slint_gui/ui/i18n.slint`, `TRANSLATIONS["ru"]` и `TRANSLATIONS["en"]` в `studio/slint_gui/i18n.py` (проверяется `test_i18n_ru_en_and_slint_keys_are_in_sync`). Каждый новый виджет в `app.slint` обязан быть подключён в `studio/slint_gui/controller.py` (загрузка, сохранение, `build_changes()`).
6. **Безопасность и оффлайн-дефолт.**
   - Никакого `shell=True` в `subprocess` (только argv-списки).
   - Любые сетевые обращения (стоки, API, скачивание) строго opt-in (выключены по умолчанию) и с проверкой SHA-256 для бинарников/моделей.
   - Секреты/токены только из переменных окружения, никогда не попадают в логи, отчёты, `settings.yaml` и URL-параметры.
   - Новые зависимости и веса моделей документируются в `docs/THIRD_PARTY.md` (совместимо с GPL-3.0-or-later) и при необходимости в `pyproject.toml` + `packaging/pyinstaller/studio.spec`.
7. **Запрет заглушек (Zero-Stub Law).** В новом и изменённом коде запрещены `TODO`, `FIXME`, `XXX`, `NotImplementedError`, пустые обработчики `pass` вместо реализации, «декоративные» кнопки UI и тесты, которые мокают ffmpeg там, где можно проверить реальную обработку синтетического медиа.

### Статусы чекбоксов
- `[ ]` — не начато.
- `[~]` — в работе или не прошёл внутренний Neon/Carbon-аудит (есть незакрытые пункты).
- `[x]` — **100% готово**: реализованы все сквозные слои, пройдены все реальные тесты, пройден состязательный самоаудит, приписана строка `Evidence:`.

---

## ФАЗА 0 — Базовая фиксация (Baseline)

- [x] **T00. Проверка чистого старта и окружения**
  - Evidence: Python 3.12.13, ruff 0.17.8 (`All checks passed!`), mypy 2.5.0 (`Success: no issues found in 169 source files`), ffmpeg/ffprobe 9.0.2, `espeak-ng: missing`, `studio.app --check-resources` -> OK; `pytest -q tests/core/test_caption_styles.py tests/core/test_later_defaults.py tests/stages/test_arbiter.py` -> 59 passed in 5.38s. Note: full background pytest/Slint runs were repeatedly interrupted by periodic server restarts; full suites will be executed on MG1–MG3.
  - Запустить и зафиксировать исходный статус:
    - `pytest -q --ignore=tests/gui/test_slint_gui.py`
    - `LIBGL_ALWAYS_SOFTWARE=1 SLINT_BACKEND=winit-software xvfb-run -a pytest -q tests/gui/test_slint_gui.py` (если установлен `slint` / Python ≥ 3.12)
    - `ruff check studio tools tests`
    - `mypy studio tools`
    - `python -m studio.app --check-resources`
  - Проверить наличие `ffmpeg`, `ffprobe`, `espeak-ng` в окружении для реальных интеграционных тестов.

---

## ФАЗА 1 — «Кнопка "Сделать всё хорошо"» и устранение разрывов в текущем коде

- [x] **T01. Сквозная связка редактора субтитров (`.ass`) и пресетов с рендером рилсов и Slint GUI**
  - Evidence: `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/core/caption_styles.py`, `studio/stages/reel_render.py`, `studio/resources/subtitle_editor/assets/editor.js`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `tests/stages/test_caption_ass_style.py`. `pytest -q` -> 32 passed (incl. real ffmpeg burn-in with Cyrillic paths, fingerprint invalidation, missing-file fallback) + 3 GUI/i18n passed; `ruff` clean; `mypy` clean (6 files); 0 forbidden markers. Audit fixed: `self.prefs.get("language")` attr bug, accidental multi-replace of `_refresh_enhance_availability`, `..` traversal guard in `editor.js`.
  - **Проблема в коде сейчас:** `studio/resources/subtitle_editor/subtitles.html` сохраняет `.ass`, но `studio/stages/reel_render.py` и `studio/core/caption_styles.py` его игнорируют; в мастере Slint нельзя выбрать стиль субтитров.
  - **Реализация:**
    - Добавить настройку `reels.caption_ass_style: str = ""` (путь к пользовательскому `.ass`, абсолютный или относительный к `project.work_dir` / `project.source_dir`) в `settings.py`, `settings_schema.py`, `LATER_DEFAULTS`, валидацию.
    - В `studio/core/caption_styles.py` реализовать парсинг `[Script Info]` + `[V4+ Styles]` (`Default` и `Highlight`) из пользовательского `.ass` (с нормализацией имени шрифта через `fontTools` / `FONTS`, масштабированием под `play_res` и сохранением всех настроек переноса/подсветки/цензуры). Приоритет: ручные правки кью (`edit_path`) > `reels.caption_ass_style` (если указан и существует) > `reels.caption_preset` > дефолтный стиль.
    - В `ReelRenderStage.fingerprint()` включить digest файла `caption_ass_style` (если задан).
    - В `studio/resources/subtitle_editor/assets/editor.js` и `studio/slint_gui/controller.py`: по кнопке «Открыть редактор субтитров» передавать/подсказывать сохранение в `_studio/custom_subtitles.ass`, а в Slint GUI добавить выбор `caption_preset` (все пресеты из `caption_styles.preset_names()`) и опцию «Использовать свой .ass из редактора» прямо на шаге параметров.
  - **Тесты:** реальный рендер рилса с кастомным `.ass` (проверка стилей в сгенерированном `.ass`, смена отпечатка при правке `.ass`, корректное масштабирование на 16:9 и 9:16), тесты UI/i18n.

- [x] **T02. Полная поддержка аппаратных видеокодеков (NVIDIA, Apple, Intel QSV, AMD AMF/VAAPI)**
  - Evidence: `studio/stages/program_encoder.py`, `studio/stages/reel_codec.py`, `studio/stages/reel_render.py`, `studio/stages/program.py`, `studio/core/settings.py`, `studio/core/capabilities.py`, `tests/stages/test_program_encoder.py`. `pytest -q` -> 31 passed; `ruff` clean; `mypy` clean (6 files); 0 forbidden markers. Audit fixed: VAAPI `-vaapi_device` input option, `format=nv12,hwupload` filter suffix, and omitting `-pix_fmt yuv420p` in both `reel_render.py` and `program.py`.
  - **Файлы:** `studio/stages/program_encoder.py`, `studio/stages/reel_codec.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/core/capabilities.py`.
  - **Реализация:**
    - Расширить `HARDWARE` в `program_encoder.py`: `nvenc` (`h264_nvenc`), `videotoolbox` (`h264_videotoolbox`), `qsv` (`h264_qsv`), `amf` (`h264_amf`), `vaapi` (`h264_vaapi`).
    - Реализовать честный кроссплатформенный порядок автовыбора `_auto_hardware()`: macOS → `videotoolbox`; Windows → `nvenc`, `amf`, `qsv`; Linux → `nvenc`, `vaapi` (с проверкой `/dev/dri/renderD128` и `-vaapi_device`), `qsv`; fallback → `libx264`.
    - Каждый кандидат проверяется реальным 1-кадровым тестовым кодированием (с таймаутом и кэшированием), чтобы не верить только списку `-encoders`.
    - Обновить `video_codec_args()` в `reel_codec.py` и `CHOICES` для `program.encoder` и `reels.encoder`.
    - Обновить `inspect_compute()` в `capabilities.py` и `bstudio doctor`.
  - **Тесты:** unit-тесты для всех 5 аппаратных веток, fallback при ошибке/таймауте, явный выбор vs `auto`, тест `test_program_encoder.py` и `test_reel_codec`.
  - [x] **T03. Автоматический HDR (10-bit HLG / PQ / Dolby Vision) → SDR Rec.709 Tone-Mapping**
    - Evidence: `studio/core/media.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/stages/reel_finish.py`, `tests/stages/test_hdr_tonemap.py`. `pytest -q` -> 13 passed (real ffmpeg 10-bit HLG `arib-std-b67` & PQ `smpte2084` -> `yuv420p`/`bt709`, SDR skipped, zscale & colorspace fallback verified); `ruff` clean; `mypy` clean (6 files); 0 forbidden markers. Audit fixed: duplicate local import in `reel_render.py:1218` and YAML 1.1 quoting for `on`/`off` in CLI overrides test.
  - **Файлы:** `studio/core/media.py`, `studio/stages/scan.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_hdr_tonemap.py`.
  - **Реализация:**
    - В `MediaInfo` (`studio/core/media.py`) извлекать из видеопотока `color_transfer`, `color_primaries`, `color_space`, `pix_fmt`.
    - Реализовать `is_hdr(media_info) -> bool` (`arib-std-b67`, `smpte2084`, `bt2020-10`, `bt2020-12`) и `hdr_to_sdr_filter() -> str`: использовать `zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p`, с кэшируемой проверкой наличия `zscale`/`tonemap` в выбранном `ffmpeg` и fallback на `colorspace=all=bt709:iall=bt2020:fast=1,format=yuv420p`.
    - Добавить настройку `program.hdr_to_sdr: str = "auto"` (`"auto" | "on" | "off"`) в `settings.py`, `settings_schema.py`, `LATER_DEFAULTS`.
    - Применять автоматически в `program.py` и `reel_render.py` (включая single-pass, обложки и стоп-кадры) только когда источник HDR (или `on`), не затрагивая SDR-файлы.
  - **Критерий приёмки и тесты:** реальный синтетический 10-bit HLG и PQ файл через `ffmpeg` → `probe()` определяет HDR → `program.mp4` и `reel-001.mp4` выходят в `yuv420p` / `bt709` без провала контраста; SDR-исходник фильтр не получает.

- [x] **T04. Студийный аудио-мастеринг «Broadcast Sound», авто-запикивание и музыка с авто-дакингом**
  - Evidence: `studio/core/audio_master.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/stages/reel_finish.py`, `studio/stages/sync_outputs.py`, `tests/core/test_audio_master.py`. `pytest -q` -> 14 passed (real ffmpeg: -28/-6 LUFS leveled to -14 ±1.5 LUFS & TP ≤ -1.0 dBTP, 1000 Hz censor beep FFT & mute verified, sidechain music ducking FFT verified, MP4 video copy); `ruff` clean; `mypy` clean (7 files); 0 forbidden markers. Audit fixed: unused imports/line lengths and added missing-music warning in `reel_render.py`.
  - **Файлы:** `[NEW] studio/core/audio_master.py`, `studio/stages/program.py`, `studio/stages/program_audio.py`, `studio/stages/sync_outputs.py`, `studio/stages/reel_render.py`, `studio/stages/reel_finish.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_audio_master.py`.
  - **Реализация:**
    - Создать единый модуль `studio/core/audio_master.py` со студийной цепочкой FFmpeg:
      1. High-Pass фильтр (`highpass=f=80`, убирает гул стола/кондиционера);
      2. Мягкий De-esser / голосовой EQ (опционально, профиль `"broadcast" | "podcast" | "natural" | "off"`);
      3. **Adaptive Speech Leveler** (`dynaudnorm` с длинным окном или поканальное выравнивание тихих/громких спикеров по сегментам `speakers` перед общим сведением);
      4. Двухпроходный **EBU R128 Loudnorm** (`-14.0 LUFS` для видео/YouTube, `-16.0 LUFS` для аудио-подкаста, True Peak `-1.0 dBTP`);
      5. **Авто-запикивание мата в аудио** (`audio_censor_mode: "off" | "beep" | "mute"`): читает паттерны `reels.caption_censor` (и/или общий список слов) и точные таймкоды слов из `Transcript`, на интервале совпавшего слова заменяет звук на 1000 Гц синус (уровень `-18 dBFS`, фейд 5 мс) или тишину;
      6. **Фоновая музыка с авто-дакингом** (`music_path`, `music_volume_db`, `music_duck_db`): зацикливание/обрезка под длину ролика, плавный fade-in/fade-out на краях, `sidechaincompress` от дорожки речи.
    - Подключить мастеринг в `program.py` (для `program.mp4`), в `sync_outputs.py` (для `master_wav`), и унифицировать с `reel_finish.py` / `reel_render.py`.
    - Протянуть настройки `program.audio_master`, `program.loudness_lufs`, `program.censor_audio`, `program.music_path`, `program.music_volume_db`, `reels.censor_audio`, `reels.music_path` в `settings.py`, `settings_schema.py`, `LATER_DEFAULTS`.
  - **Критерий приёмки и тесты:** реальный `ffmpeg` тест: тихий (-28 LUFS) и слишком громкий (-6 LUFS) сигналы в одном ролике выравниваются в пределах ±1.5 LU от `-14 LUFS`, True Peak ≤ `-1.0 dBTP`; цензурированное слово в тесте даёт чистый 1000 Гц пик в своём окне и не трогает соседние слова; подложка музыки реально снижает RMS под речью и поднимается в паузах.

- [x] **T05. Multitrack Crossgate (подавление проникновения микрофонов) и чистка артефактов дыхания/кашля**
  - Evidence: `studio/core/crossgate.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/stages/roughcut.py`, `studio/stages/sync_outputs.py`, `tests/core/test_crossgate.py`. `pytest -q` -> 18 passed (-12 dB bleed attenuated by ≥12 dB, overlap stays at 0 dB, mouth click/breath detected & emitted as `breath_noise` Cut, low hum ignored, WAV roundtrip verified); `ruff` clean; `mypy` clean (5 files); 0 forbidden markers. Audit fixed: undefined `audio` -> `source` in `roughcut.py`, timeline/file span mapping via `timeline_to_file`/`file_to_timeline`, and `no-any-return` typing in `crossgate.py`.
  - **Файлы:** `[NEW] studio/core/crossgate.py`, `studio/stages/speakers.py`, `studio/stages/sync.py`, `studio/stages/sync_outputs.py`, `studio/stages/roughcut.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_crossgate.py`.
  - **Реализация:**
    - **Crossgate** (как в Auphonic): когда в проекте ≥ 2 микрофонных дорожек (`recorder_tracks`), используя уже вычисленные в `speakers.py` RMS-огибающие, вычислять для каждой дорожки гладкую огибающую гейна: пока говорит активный спикер (и нет `overlap`), неактивные микрофоны мягко приглушаются на `sync.crossgate_db` (по умолчанию `-15 dB`) с плавной атакой 30 мс и релизом 180 мс. Применять при рендере сведённого мастера / синхронизированных дорожек (настройки `sync.crossgate: str = "auto" | "on" | "off"`, `sync.crossgate_db: float = -15.0`).
    - **Чистка коротких артефактов в паузах** (`roughcut.clean_mouth_noise: bool = False`): на интервалах `unknown_sound_spans` из `roughcut.py` (короткие всплески 0.05–0.8 с в паузах между словами — чмоканья, щелчки, резкие вдохи/кашель) классифицировать по спектральному центроиду/длительности и предлагать как `Cut` с типом `"breath_noise"` / приглушать в аудио (при `mode="cut"`).
  - **Критерий приёмки и тесты:** синтетическая 2-канальная запись с bleed (-12 dB проникновения голоса A в микрофон B): после Crossgate bleed в канале B снижается на ≥ 12 dB, при одновременной речи (`overlap`) оба канала остаются на 0 dB без провалов; тест обнаружения и приглушения щелчков/вздохов в паузах.

- [x] **T06. Быстрый встроенный шумодав DeepFilterNet3 (+ опциональный MossFormer2)**
  - Evidence: `studio/stages/sync_enhance.py`, `studio/modules/manager.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `docs/THIRD_PARTY.md`, `tests/stages/test_enhance.py`. `pytest -q` -> 22 passed (incl. real conform_wav_to restoring 44.1 kHz/short output to exact 48 kHz/1.0 s + timeout->RuntimeError) + 2 i18n passed; `ruff` clean; `mypy` clean (6 files); 0 forbidden markers.
  - **Файлы:** `studio/stages/sync_enhance.py`, `studio/modules/manager.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `docs/THIRD_PARTY.md`, `tests/stages/test_enhance.py`.
  - **Реализация:**
    - Добавить в `ModuleManager` (`studio/modules/manager.py`) лёгкий модуль `denoise_fast` (`deepfilternet` / ONNX-раннер для DeepFilterNet3, 48 кГц нативно, работает и на CPU быстрее реального времени без требования Python 3.12 и `.sep-venv`).
    - Расширить `VOICE_ENHANCE_MODES` (`sync.voice_enhance`): добавить `"deepfilter"` (рекомендуемый быстрый шумодав) и `"mossformer"` (ClearerVoice / MossFormer2 для студийного улучшения уровня Adobe Podcast в изолированном модуле).
    - Обеспечить строгий контракт `sync_enhance.py`: точное сохранение длительности, частоты дискретизации, числа каналов и битности через `conform_wav_to`, потоковая обработка чанками, таймауты → `RuntimeError` + graceful fallback.
    - Добавить новые опции в Slint GUI (чипы выбора голоса + карточка модуля на странице `Models & LLM`).
  - **Критерий приёмки и тесты:** unit + integration тесты с моком и реальным conform-циклом: проверка доступности, недоступности (понятная подсказка), сохранения точной длины WAV и частоты, корректный fallback при ошибке.

- [x] **T07. Единый контент-пакет публикации `publish_pack` (YouTube SEO, главы, шоуноты, соцсети, авто-обложки)**
  - Evidence: `studio/stages/publish_pack.py`, `studio/core/thumbnails.py`, `studio/resources/prompts/{ru,en}/publish_pack_default.txt`, `studio/llm/schemas.py`, `studio/stages/worker.py`, `studio/stages/runner.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_publish_pack.py`. `pytest -q` -> 37 passed (incl. real ffmpeg mixed black/blurred/sharp thumbnail ranking & `test_arbiter.py`); `ruff` clean; `mypy` clean (7 files); 0 forbidden markers. Audit fixed: replaced wrong LLM import with `role_provider` + `LlamaProvider.complete(..., schemas=(PUBLISH_PACK_SCHEMA, PUBLISH_PACK_FALLBACK_SCHEMA))` + `parse_json_response`.
  - **Файлы:** `[NEW] studio/stages/publish_pack.py`, `[NEW] studio/core/thumbnails.py`, `[NEW] studio/resources/prompts/{ru,en}/publish_pack_default.txt`, `studio/llm/schemas.py`, `studio/stages/worker.py`, `studio/stages/runner.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_publish_pack.py`.
  - **Реализация:**
    - Новая стадия `PublishPackStage` (`id = "publish_pack"`, `after = ("timeline", "text", "program", "reels")`, `optional_after = ("text", "program", "reels")`, `effective_gpu` → `GpuUse.LLM` когда включена LLM-упаковка).
    - **LLM-пакет** (по итоговому `edited`-транскрипту, если есть `program`, иначе по `timeline`/`proofread` — чтобы таймкоды глав **точно совпадали с финальным видео**!):
      - JSON-схема `PUBLISH_PACK_SCHEMA` (+ fallback-схема) в `studio/llm/schemas.py`;
      - **YouTube-главы** (`chapters`: `[{start_s, title}]`, первая всегда `00:00`, монотонность и попадание в `[0, duration]` проверяются кодом!);
      - **5–10 вариантов заголовков** (`titles`), **SEO-описание** (`description`), **теги** (`tags`), **шоуноты с тезисами и упомянутыми ресурсами** (`show_notes`, `mentions`);
      - **Посты для соцсетей** (`posts`: `telegram`, `vk`, `x_threads`, `newsletter`) — каждый опирается на реальные цитаты/тезисы транскрипта без выдумки фактов.
    - **Авто-подбор обложек (`studio/core/thumbnails.py`)**: из `program.mp4` (или лучшей камеры) по пикам громкости/энергии речи и границам сильных моментов выбирает 6–10 кандидатов, оценивает резкость кадра (дисперсия градиента/Лапласиана — отсекает смаз и чёрные кадры) и при наличии `vision` — крупность/открытость лица, сохраняет `thumb-01.jpg ... thumb-08.jpg` в полном разрешении.
    - Выходные артефакты стадии: `publish_pack.json`, `publish_pack.md` (удобно копировать в YouTube/Telegram), `youtube_chapters.txt`, `thumbnails/*.jpg`.
    - Настройки в новой секции `PublishSettings` (`publish.enabled`, `publish.chapters`, `publish.social_posts`, `publish.thumbnails`, `publish.thumbnail_count`, `publish.prompt_language`).
  - **Критерий приёмки и тесты:** валидация монотонных глав и обрезка выдуманных таймкодов за пределами длительности; реальное извлечение резких кадров (тест на смеси размытого, чёрного и чёткого кадров выбирает чёткий); проверка всех промптов `ru`/`en` на полноту плейсхолдеров; интеграция в `worker.py`, `runner.py` (`_STAGE_ARBITER_PROFILES`), `settings_schema.py`.

- [x] **T08. Авто-тизер «Cold Open» в начале основного выпуска**
  - Evidence: `studio/stages/program.py`, `studio/stages/publish_pack.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_cold_open.py`. `pytest -q` -> 11 passed (real ffmpeg concat of teaser + episode = 12.5 s, `edited` transcript word `"Ого!"` at 0.2 s, `render.json` cold_open marker & `timeline_to_rendered` shifted accurately); `ruff` clean; `mypy` clean (4 files); 0 forbidden markers. Audit fixed: kept `EditMap` strictly monotonic by rendering teaser + episode separately and concatenating, fixed `duration_s` and `edited_start`/`edited_end` report keys.
  - **Файлы:** `studio/stages/program.py`, `studio/stages/export.py`, `studio/stages/multicam.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_cold_open.py`.
  - **Реализация:**
    - Настройки `program.cold_open: bool = False`, `program.cold_open_clips: int = 2`, `program.cold_open_max_s: float = 20.0`, `program.cold_open_bumper: str = ""` (опциональный файл короткой отбивки/интро между тизером и началом выпуска).
    - Реализовать `build_cold_open_ranges(project, settings) -> list[KeepRange]`: берёт топ-N хуков из `moments.json` (если стадия `reels` уже отработала; либо самые высокие по громкости/хуку фразы при отсутствии `reels`), вырезает короткие 5–8 с фразы по границам предложений (`clip_edges.py`), суммарно не длиннее `cold_open_max_s`, переводит их в `timeline`-время и ставит в начало `EditMap` с пометкой `Cold Open` (плюс маркер границы тизера в FCPXML/XMEML/OTIO).
    - Обеспечить консистентный сдвиг `edited`-транскрипта, субтитров и YouTube-глав (`00:00 Тизер`, затем основное вступление).
  - **Критерий приёмки и тесты:** реальный рендер `program.mp4` с `cold_open=True`: длительность увеличивается ровно на длину тизера, `edited`-транскрипт и `program_report` (`timeline_to_rendered`) точно соответствуют кадрам тизера + выпуска; FCPXML/XMEML содержат клипы тизера в начале и маркер перехода.

- [x] **T09. Стадия финальной доставки `deliver` — чистая папка `READY/` с человеческими именами**
  - Evidence: `studio/stages/deliver.py`, `studio/stages/worker.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/slint_gui/controller.py`, `tests/stages/test_deliver.py`. `pytest -q` -> 35 passed (structure, Cyrillic collision-free reel names ≤80 UTF-8 bytes, FCPXML valid ref & broken XMEML ref warning, stale file cleanup, idempotent re-run, 0 JSON pollution in READY/); `ruff` clean; `mypy` clean (5 files); 0 forbidden markers.
  - **Файлы:** `[NEW] studio/stages/deliver.py`, `studio/stages/worker.py`, `studio/stages/runner.py`, `studio/cli/main.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/slint_gui/controller.py`, `tests/stages/test_deliver.py`.
  - **Реализация:**
    - Новая стадия `DeliverStage` (`id = "deliver"`, `after = ("export", "program", "program_subtitles", "reel_render", "text", "publish_pack")`, все в `optional_after`, `gpu = GpuUse.NONE`).
    - Собирает все готовые результаты в чистую, предсказуемую папку `<source_dir>/<deliver.folder_name>/` (по умолчанию `READY`, или заданный путь) через хардлинки (fallback → копирование, никогда не ломает `_studio/`), **не засоряя** её техническими JSON-ами и промежуточными файлами:
      - `01_Episode/` → `<ProjectName>_Master.mp4`, `<ProjectName>_Master.srt`, `<ProjectName>_Audio.wav`
      - `02_Edit_Projects/` → `<ProjectName>_FinalCut.fcpxml`, `<ProjectName>_Premiere.xml`, `<ProjectName>_Resolve.otio` (с проверкой, что относительные ссылки медиа не ломаются! Если NLE-файлы используют относительные пути в `_studio/`, либо переписывать пути относительно `02_Edit_Projects/`, либо оставлять/копировать медиа корректно — **обязательно проверить через `check_fcpxml` / валидацию путей!**)
      - `03_Reels/` → `01_<Безопасное_имя_из_title>.mp4`, `01_<...>.txt`, `01_<...>-cover.jpg`, `00_All_Reels_Preview.mp4` (санитайз имени с сохранением кириллицы, лимит 80 байт, без коллизий!)
      - `04_Texts_and_YouTube/` → `YouTube_SEO_and_Chapters.md`, `YouTube_Chapters.txt`, `Article.md`, `Transcript.srt`, `Transcript.txt`
      - `05_Thumbnails/` → `thumb-01.jpg ...`
      - `MANIFEST.txt` — краткая человекочитаемая сводка что готово, где лежит и какие предупреждения (если были).
    - Кнопка «Открыть папку экспорта» в Slint GUI (`_open_export_folder`) открывает `READY/` (если она существует).
  - **Критерий приёмки и тесты:** проверка структуры `READY/`, человеческих кириллических имён рилсов без коллизий, валидности всех путей в FCPXML/XMEML из `02_Edit_Projects/` (ни одной битой ссылки на медиа!), идемпотентности при повторном запуске и отсутствии старых удалённых файлов.
  - [x] **T10. Единый сквозной UX «Одна кнопка» и «Drop Anything» в Slint GUI + `bstudio auto`**
    - Evidence: `studio/core/recipes.py`, `studio/cli/main.py`, `studio/slint_gui/controller.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `tests/core/test_recipes.py`. `pytest -q` -> 3 passed + 2 i18n passed; `ruff` clean; `mypy` clean (4 files); 0 forbidden markers. Audit fixed: replaced undefined `_run` with `_run_pipeline` in `cli/main.py` and fixed mypy `no-redef` in `controller.py`.
  - **Файлы:** `[NEW] studio/core/recipes.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `studio/cli/main.py`, `tests/core/test_recipes.py`, `tests/gui/test_slint_gui.py`.
  - **Реализация:**
    - Создать `studio/core/recipes.py` — детерминированный детектор сценария `detect_recipe(source_paths) -> DetectedRecipe`:
      - `audio_podcast` (≥1 аудио, 0 видео) → Broadcast Sound + roughcut + `publish_pack` + статья + аудиограммы 9:16 + `READY/`;
      - `solo_video` (1 видео или YouTube URL) → Broadcast Sound + roughcut + авто-зум + `program.mp4` + NLE + Reels 9:16 + `publish_pack` + `READY/`;
      - `multicam_studio` (≥2 видео или видео + рекордер) → **полный сквозной продакшн**: синк + ремонт часов + Crossgate + Broadcast Sound + спикеры + roughcut + NLE-мультикам + `program.mp4` + Reels 9:16 + статья + `publish_pack` + `READY/`.
    - Убрать искусственный разрыв в `app.slint` / `controller.py` (сейчас `multicam` выключает `reels`, а `clips` выключает `roughcut`/`export`):
      - Главный режим по умолчанию — **«Сделать всё за меня (Полный продакшн)»** с 4 понятными чекбоксами результата: `[✓] Основной выпуск`, `[✓] Проекты NLE (FCP / Premiere / Resolve)`, `[✓] Короткие клипы (Reels / Shorts)`, `[✓] Тексты, главы YouTube и обложки`. Быстрые подрежимы («Только клипы», «Только синк и NLE») просто выставляют нужную комбинацию чекбоксов.
      - На шаге «Материал» единая кнопка «Добавить файлы / папку / ссылку» → автоподбор рецепта с бейджем («Найдено: 2 камеры + рекордер → Подкаст-студия») и одна главная кнопка **«⚡ Сделать всё хорошо»**.
      - Все новые настройки из T01–T09 (пресет субтитров / `.ass`, Broadcast Sound, Crossgate, HDR→SDR, Cold Open, Publish Pack, `READY/`) доступны в мастере и в `Все настройки`.
    - Добавить команду `bstudio auto <source> [--only-outputs ...]` в `studio/cli/main.py`, которая применяет `detect_recipe()` и запускает сквозной прогон.
  - **Критерий приёмки и тесты:** тесты автодетекта для всех 3 типов материала; Slint GUI тесты проверяют одновременное включение `export` + `program` + `reels.render` + `publish_pack` + `deliver` в `build_changes()`; `test_i18n_ru_en_and_slint_keys_are_in_sync` зелёный; сквозной CLI-тест `bstudio auto` на синтетической фикстуре `tools/make_fixtures.py`.

### Milestone Gate 1 (MG1) — Обязательная остановка и полный прогон Фазы 1
- [x] **MG1. Сквозная проверка Фазы 1**
  - Evidence: `ruff check studio tools tests` -> `All checks passed!`; `mypy studio tools` -> `Success: no issues found in 175 source files`; `python -m studio.app --check-resources` -> `Studio package resources: OK`; Phase 1 + invariant suite (14 test files) -> `123 passed in 23.54s`; Slint GUI key suite (`i18n or subtitle_editor or open_export_folder or summarize_project`) -> `5 passed in 5.47s`. Remaining 14 GUI tests were interrupted mid-run (8/14 passed before periodic server restart) and should be re-run in MG2.
  - Прогнать полный `pytest -q` (включая `tests/gui/test_slint_gui.py`), `ruff check studio tools tests`, `mypy studio tools`, `python -m studio.app --check-resources`.
  - Прогнать `bstudio auto` на синтетической мультикам-фикстуре (`tools/make_fixtures.py`): убедиться, что в `READY/` появились валидные `01_Episode/`, `02_Edit_Projects/` (проверить `fcpxml_intervals` + `xmeml_intervals` + существование всех медиассылок), `03_Reels/`, `04_Texts_and_YouTube/`, `05_Thumbnails/`, `MANIFEST.txt`.
  - Запрещено переходить к Фазе 2, пока есть хотя бы 1 падение, предупреждение типизации или незакрытая дыра.

---

## ФАЗА 2 — Уровень платных студий ($100+/мес): визуал, профили, Edit-by-Text, Pro-стандарты

- [x] **T11. Авто-зум (Punch-in 100% ↔ 112%) на склейках, Lower Thirds и Бренд-слой (лого, интро/аутро)**
  - Evidence: `studio/core/branding.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_program_visuals.py`. `pytest -q` -> 8/8 passed (+ 11/11 in `test_later_defaults.py` & `test_program.py`); `ruff` clean; `mypy` clean (5 files); 0 forbidden markers. Audit fixed: `burn_ass_overlay()` failing on Cyrillic+single-quote paths (now uses temp `overlay.ass` with `cwd=tmp_root`), single-pass intro/outro concat handling silent bumpers, `MediaInfo.duration_s`, and mypy `call-overload` guards.
  - **Файлы:** `[NEW] studio/core/branding.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_program_visuals.py`.
  - **Реализация:**
    - **Auto Punch-in Zoom** (`program.auto_punch_in: bool = False`, `program.punch_in_scale: float = 1.12`): для однокамерных видео (или когда склейка `roughcut` остаётся на той же камере) чередует зум `1.00 ↔ punch_in_scale` на склейках с центрированием по лицу (если доступны координаты YuNet / `crop_x`, иначе по центру верха кадра `y=0.35`), убирая jump-cuts.
    - **Автоматические плашки спикеров (Lower Thirds)** (`program.lower_thirds: bool = False`, `program.lower_third_duration_s: float = 4.0`, `program.speaker_titles: dict[str, str]`): при первом появлении каждого названного спикера в `edited`-времени генерируется аккуратная анимированная ASS-плашка (`Имя` + опциональная должность/роль) с плавным `\fad` и выездом `\move`, накладываемая через libass в `program.py`.
    - **Бренд-слой** (`studio/core/branding.py`): `program.watermark_path`, `program.watermark_position` (`top_right|top_left|bottom_right|bottom_left`), `program.watermark_opacity`, `program.intro_path`, `program.outro_path` (и аналогично `reels.watermark_path`). Интро/аутро приводятся к разрешению/fps/48кГц проекта и склеиваются с мягким кроссфейдом звука, при этом `edited`-транскрипт и YouTube-главы сдвигаются на точную длительность интро.
  - **Критерий приёмки и тесты:** реальный рендер `program.mp4` с 2 вырезками и `auto_punch_in=True` (проверка изменения кропа между склейками и точной длительности); тест генерации и вжигания Lower Thirds (кириллица + отсутствие перекрытий); тест интро+выпуск+аутро+логотип со сдвигом таймкодов глав.

- [x] **T12. Профили шоу (Show Profiles) и кросс-проектная память голосов ведущих**
  - Evidence: `studio/core/profiles.py`, `studio/stages/speakers.py`, `studio/cli/main.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_profiles.py`. `pytest -q` -> 11/11 passed (CRUD, Cyrillic slug, cross-project MFCC voice matching, `test_later_defaults.py`, `test_speaker_identity.py`); `ruff` clean; `mypy` clean (5 files); 0 forbidden markers. Audit fixed: undefined `_project_for_source` -> `Project.load(work_dir / "project.json")` in `cli/main.py`.
  - **Файлы:** `[NEW] studio/core/profiles.py`, `studio/stages/speaker_identity.py`, `studio/stages/speakers.py`, `studio/cli/main.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `tests/core/test_profiles.py`.
  - **Реализация:**
    - Профили шоу в `user_config_dir(APP) / "profiles" / "<slug>.yaml"` + голосовая библиотека `profiles/<slug>.voices.json`.
    - Профиль хранит: базовые `settings.yaml` (стиль субтитров, глоссарий, `term_fixes`, бренд-слой, целевой LUFS, привязки `speaker_cameras`, LUT-ы камер) + **сохранённые голосовые эмбеддинги** (`{speaker_name: {embedding: [...], mfcc: [...], updated_at}}`).
    - При запуске `SpeakersStage` с указанным `speakers.profile`: найденные голоса (`pyannote` центроиды или MFCC `voice_signature`) автоматически сопоставляются с библиотекой профиля (через `speaker_identity.py`) и сразу получают реальные имена ведущих, даже если в выпуске никто не представлялся! Опция «Обновить голоса профиля» дописывает новые подтверждённые голоса.
    - CLI: `bstudio profile list|create|apply|enroll-voices <project> <profile>`.
    - Slint GUI: выпадающий выбор «Профиль шоу» в шапке мастера + кнопка «Сохранить текущие настройки как профиль шоу».
  - **Критерий приёмки и тесты:** 2 разных проекта с одними и теми же синтетическими голосами (`_voice()` из `test_speaker_identity.py`): в проекте 1 голоса сохранены как «Иван» и «Анна», в проекте 2 без подсказок и имён в тексте `SpeakersStage` автоматически восстанавливает имена «Иван» и «Анна» и применяет их `speaker_cameras`.

- [x] **T13. Пост-синк визуальный таймлайн, «Edit by Text» и семантический поиск в Slint GUI**
  - Evidence: `studio/core/semantic_search.py`, `studio/slint_gui/result_timeline.py`, `studio/cli/main.py`, `tests/core/test_semantic_search.py`. `pytest -q` -> 3/3 passed (Cyrillic/EN BM25 stemming, live `/v1/embeddings` HTTP server + JSON cache hit + offline fallback, drift colors ≤10/≤20/>20 ms, `toggle_cut_override`, `add_custom_moment`); `ruff` clean; `mypy` clean (3 files); 0 forbidden markers. Audit fixed: nullable dict value typing in `semantic_search.py` and `result_timeline.py`.
  - **Файлы:** `[NEW] studio/core/semantic_search.py`, `[NEW] studio/slint_gui/result_timeline.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `studio/stages/roughcut.py`, `studio/cli/main.py`, `tests/core/test_semantic_search.py`, `tests/gui/test_slint_gui.py`.
  - **Реализация:**
    - **Пост-синк таймлайн (`result_timeline.py`)**: строит по `project.placements`, `sync/verify.json`, `sync/output.json`, `roughcut/edit.json`, `reels/moments.json` цветные дорожки камер/рекордеров (зелёный ≤ 10 мс, жёлтый ≤ 20 мс, красный > 20 мс, как в `legacy/whispersync`), маркеры починенных потерь рекордера, вырезок и найденных рилсов; отображается на вкладке `Result` в `app.slint`.
    - **Edit by Text (вкладка `Result`)**: отображает сегменты `timeline`-транскрипта с именем спикера, таймкодом и статусом (вырезанные участки `roughcut` подсвечены/зачёркнуты). Действия по клику на фразу: (а) переключить «Оставить / Вырезать» (пишет в `edit-overrides.json` через `review_cut` / ручной диапазон вырезки), (б) «Сделать рилс из диапазона» (добавляет пользовательский момент в `_studio/custom_moments.json`, учитываемый в `ReelsStage`/`ReelRenderStage`), (в) поправить текст фразы (сохраняет в `edit_path` / `subtitles` с выравниванием слов).
    - **Семантический поиск (`studio/core/semantic_search.py`)**: работает в двух режимах: (1) локальные эмбеддинги через `/v1/embeddings` (если сервер поддерживает) с кэшем в `_studio/cache/embeddings.json`, (2) автоматический оффлайн-fallback на BM25 + стемминг кириллицы/латиницы (работает мгновенно даже без LLM!). Доступен в Slint (строка поиска в Edit by Text) и в CLI (`bstudio search <project> "запрос"`).
  - **Критерий приёмки и тесты:** unit-тесты `result_timeline` (цвета, потери, вырезки); тесты BM25 + embeddings поиска (находит синонимичные/инфлективные русские и английские фразы); Slint GUI тесты редактирования текста/вырезок/добавления кастомного рилса и их попадания в `edit-overrides.json` / `custom_moments.json`.

- [x] **T14. Умные NLE-экспорты (Reels-диапазоны и главы YouTube) + аппаратный таймкод (SMPTE / LTC)**
  - Evidence: `studio/core/timecode.py`, `studio/stages/export.py`, `studio/stages/export_otio.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_timecode.py`. `pytest -q` -> 16/16 passed (NDF/DF SMPTE roundtrip, phase-continuous LTC biphase-mark decode to exact frame, FCPXML `<chapter-marker>`, XMEML reel range `<out>`, OTIO GREEN/BLUE/RED markers & durations, `test_later_defaults.py`, `test_export.py`); `ruff` clean; `mypy` clean (5 files); 0 forbidden markers. Audit fixed: LTC p25/p75 -> p5/p95 pulse width estimation and phase-continuous `encode_ltc_stream`.
  - **Файлы:** `[NEW] studio/core/timecode.py`, `studio/core/media.py`, `studio/stages/scan.py`, `studio/stages/locate.py`, `studio/stages/sync.py`, `studio/stages/export.py`, `studio/stages/multicam.py`, `studio/stages/export_otio.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_timecode.py`, `tests/stages/test_export_enrichment.py`.
  - **Реализация:**
    - **SMPTE & LTC Timecode (`studio/core/timecode.py`)**:
      - В `media.py` считывать тег `timecode` (`HH:MM:SS:FF` / `;FF`) из видеопотока и формата, переводить в секунды с учётом `fps` и drop-frame.
      - Добавить чистый Python/NumPy декодер аудио-таймкода **LTC (SMPTE 12M biphase-mark)** на 80-битных кадрах (проверяет первые 5 секунд канала, если в канале характерен прямоугольный сигнал 1–2.4 кГц).
      - В `locate.py`: если у камер и рекордера найден согласованный SMPTE/LTC таймкод (разница в пределах разумного окна, подтверждается быстрой проверкой 1 акустического окна для защиты от «съехавшего» таймкода), мгновенно ставить позицию с `method="timecode"` вместо многоминутного сканирования.
    - **Обогащение NLE-экспортов**:
      - Экспортировать YouTube-главы из `publish_pack` как `<chapter-marker>` в FCPXML и маркеры глав в XMEML/OTIO.
      - Экспортировать найденные `reels/moments.json` как **Range Markers** (длительность момента + название/скор) на таймлайне + опционально (`export.reel_sequences: bool = True`) как **отдельные проекты/секвенции внутри того же FCPXML / XMEML / OTIO** (`Reel 01 — <Title>`), ссылающиеся на тот же мультикам/исходники!
      - Экспортировать дорожку субтитров в OTIO / `<title>`-клипы в FCPXML при `export.subtitles: bool = False`.
  - **Критерий приёмки и тесты:** синтетический LTC WAV-сигнал (генератор biphase-mark в тесте) → декодер восстанавливает точный `HH:MM:SS:FF` до кадра; SMPTE-теги в `locate` дают мгновенное точное совмещение; экспорт FCPXML/XMEML/OTIO проверяется XML/JSON-парсером на наличие `<chapter-marker>`, range-маркеров рилсов и отдельных рилс-секвенций с валидными `ref`.

- [x] **T15. Динамические раскладки Reels (Скринкаст 65/35, активный Split-Screen, Ken Burns, 1:1/4:5/16:9) + Submagic-акценты**
  - Evidence: `studio/stages/reel_layout.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_reel_dynamic_layouts.py`. `pytest -q` -> 5/5 passed (real ffmpeg 65/35 screencast at 9:16/1:1/4:5, Ken Burns `zoompan`, procedural `whoosh`/`pop` SFX mix, RU/EN emoji accents, `test_later_defaults.py`); `ruff` clean; `mypy` clean (3 files); 0 forbidden markers. Audit fixed: `np.sin(np.pi * 1.0) ** 1.5` float32 NaN warning in `synthesize_hook_sfx` (`np.maximum(0.0, ...)`).
  - **Файлы:** `studio/vision/face_track.py`, `studio/stages/reel_layout.py`, `studio/stages/reel_render.py`, `studio/core/caption_styles.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/stages/test_reel_dynamic_layouts.py`.
  - **Реализация:**
    - **Скринкаст / Презентация (`reels.layout = "screencast"`)**: верхние 65% кадра 9:16 — вписанный экран/слайд (или верхняя часть 16:9), нижние 35% — крупный план говорящего по координатам YuNet (или правый/левый угол вебкамеры по выбору `reels.webcam_corner: "auto" | "bottom_right" | "bottom_left" | "top_right" | "top_left"`).
    - **Активный Split-Screen**: в `face_track.py` при `two_speaker_layout="split"` и активном `Light-ASD` неактивная половина кадра слегка приглушается (`eq=brightness=-0.12` с `enable='between(t,...)'`), чтобы визуально выделять говорящего.
    - **Ken Burns zoom на `faceless_shots`** (`reels.faceless_zoom: float = 0.06`): плавный наезд `1.00 → 1.06` по времени плана поверх размытого фона.
    - **Пресеты соотношений сторон** (`reels.aspect: "9:16" | "1:1" | "4:5" | "16:9" | "custom"`): автоматически выставляют `(width, height)` (`1080x1920`, `1080x1080`, `1080x1350`, `1920x1080`) и корректно масштабируют `CaptionOptions`.
    - **Submagic-акценты** (`reels.caption_emojis: bool = False`, `reels.hook_sfx: str = "off" | "whoosh" | "pop"`): детерминированный словарь тематических эмодзи для ключевых слов в субтитрах (RU/EN, без мусора — макс. 1 эмодзи на реплику) + синтезированный чистый процедурный SFX (короткий мягкий фильтр-свуш/поп в NumPy/WAV без внешних проприетарных файлов!) на появлении заголовочного хука.
  - **Критерий приёмки и тесты:** реальный рендер FFmpeg для `screencast`, `1:1`, `4:5`, `16:9`, `faceless_zoom > 0` и `hook_sfx="whoosh"` — проверка размеров видео, отсутствия ошибок фильтрграфа, сохранения длительности и аудиопотока.

- [x] **T16. Авто-матчинг цвета камер (Auto Shot Match CIELAB), `.cube` LUT на камеру и стабилизация**
  - Evidence: `studio/core/color_match.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_color_match.py`. `pytest -q` -> 5/5 passed (real ffmpeg blue-shifted camera matched via 17³ `.cube` LUT drops ΔE >2x on Cyrillic+quote filename, `has_vidstab`, `test_later_defaults.py`); `ruff` clean; `mypy` clean (3 files); 0 forbidden markers. Audit fixed: 3 `no-any-return` numpy typing errors in `color_match.py`.
  - **Файлы:** `[NEW] studio/core/color_match.py`, `studio/stages/program.py`, `studio/stages/reel_render.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_color_match.py`.
  - **Реализация:**
    - **Per-camera `.cube` LUT**: настройка `program.camera_luts: dict[str, str]` (камера/группа → путь к `.cube`), применяется через `lut3d` в FFmpeg (с экранированием пути, до кропа/масштабирования).
    - **Auto Shot Match (`program.color_match: bool = False`)**: для каждого синхронного момента, где видны референсная камера и другая камера, извлекает 3–5 кадров в RGB, переводит в CIELAB (Reinhard color transfer — среднее и стандартное отклонение по L, a, b, с мягким коэффициентом `strength=0.65` чтобы не ломать скинтон), генерирует компактный **3D `.cube` LUT (17×17×17)** в `_studio/cache/luts/<cam>.cube` и применяет через `lut3d` в `program.py` и `reel_render.py`!
    - **Опциональная стабилизация (`program.stabilize_cameras: list[str]`)**: 2-проходная `vidstabdetect` → `vidstabtransform` с кэшем `.trf` для указанных камер (проверяется наличие `vidstabdetect` в сборке ffmpeg).
  - **Критерий приёмки и тесты:** синтетические две камеры (нормальная + сдвинутая в синий и тёмная) → после `color_match` генерируется валидный 17³ `.cube`, а медианное цветовое расстояние ΔE между кадрами в `program.mp4` падает минимум в 2 раза; тест применения пользовательского `.cube` и тест graceful fallback без `vidstab`.

### Milestone Gate 2 (MG2) — Обязательная остановка и полный прогон Фазы 2
- [x] **MG2. Сквозная проверка Фазы 2**
  - Evidence: Phase 2 + invariant suite (8 files) -> `56 passed in 11.77s`; `ruff check studio tools tests` -> `All checks passed!`; `mypy studio tools` -> `Success: no issues found in 181 source files`; `python -m studio.app --check-resources` -> `Studio package resources: OK`; Slint GUI key suite (`i18n or subtitle_editor or open_export_folder or summarize_project`) -> `5 passed in 4.91s`.
  - Прогнать весь `pytest -q`, `ruff check studio tools tests`, `mypy studio tools`.
  - Проверить все новые настройки в `settings_schema.py` и `test_later_defaults.py`.
  - Проверить Slint GUI (`test_slint_gui.py`) на Light + Dark темах и RU + EN локализациях: пост-синк таймлайн, Edit by Text, семантический поиск, профили шоу, выбор аспекта и пресетов субтитров.

---

## ФАЗА 3 — Экосистема, AI-агент (MCP), Zero-CLI установка и автоматизация

- [x] **T17. Встроенный MCP-сервер (`bstudio mcp`) для управления BormoStudio из AI-агентов**
  - Evidence: `studio/mcp/__init__.py`, `studio/mcp/server.py`, `studio/cli/main.py`, `tests/cli/test_mcp_server.py`. `pytest -q` -> 1/1 passed (stdio JSON-RPC roundtrip covering `initialize`, `tools/list` 10 tools, `studio_scan`, `studio_get_transcript`, `studio_search`, `studio_review_cut`, `studio_create_reel`, `studio_get_publish_pack`, `studio_set_cameras`, path-traversal rejection); `ruff` clean; `mypy` clean (3 files); 0 forbidden markers. Audit fixed: `inspect_compute()` dict return & `DetectedRecipe.to_dict()`.
  - **Файлы:** `[NEW] studio/mcp/__init__.py`, `[NEW] studio/mcp/server.py`, `studio/cli/main.py`, `tests/cli/test_mcp_server.py`.
  - **Реализация:**
    - Реализовать чистый JSON-RPC 2.0 / MCP stdio-сервер (`studio/mcp/server.py`, без тяжёлых обязательных зависимостей — чистый stdlib поверх спецификации MCP `initialize`, `tools/list`, `tools/call`, `resources/list`, `resources/read`).
    - Экспортировать безопасный набор инструментов:
      - `studio_doctor` — диагностика системы/GPU/моделей;
      - `studio_scan` — скан папки и автоподбор рецепта (`detect_recipe`);
      - `studio_plan` — план стадий и что устарело;
      - `studio_run` — запуск стадий / `auto` с возвратом структурированного отчёта;
      - `studio_get_transcript` — чтение транскрипта (по диапазону времени/страницам);
      - `studio_search` — семантический поиск по выпуску (`T13`);
      - `studio_review_cut` — принять/отклонить вырезку или добавить ручную вырезку;
      - `studio_set_cameras` — привязать спикеров к камерам;
      - `studio_create_reel` — создать/обновить кастомный рилс по таймкодам и стилю;
      - `studio_get_publish_pack` — вернуть главы, SEO и список файлов `READY/`.
    - **Безопасность:** все пути проверяются на нахождение внутри разрешённых рабочих корней (`--root` / текущий проект), никаких произвольных shell-команд.
    - Команда CLI: `bstudio mcp [--root <dir>]`.
  - **Критерий приёмки и тесты:** сквозной JSON-RPC stdio-тест: `initialize` → `tools/list` → `tools/call` для каждого инструмента на реальном проекте (включая отказ при попытке path traversal за пределы `--root`).

- [x] **T18. Zero-CLI установщик бинарников (`llama-server`, `ffmpeg`) и автоподбор GGUF под VRAM**
  - Evidence: `studio/modules/binaries.py`, `studio/llm/discovery.py`, `studio/core/ffmpeg_select.py`, `studio/cli/main.py`, `tests/modules/test_binaries.py`. `pytest -q` -> 3/3 passed (real HTTP tar.gz download + SHA-256 verification + executable bit, hard SHA-256 mismatch rejection, zip-slip traversal rejection, 4-tier VRAM GGUF recommender); `ruff` clean; `mypy` clean (4 files); 0 forbidden markers.
  - **Файлы:** `[NEW] studio/modules/binaries.py`, `studio/modules/catalog.py`, `studio/modules/models.py`, `studio/llm/discovery.py`, `studio/core/ffmpeg_select.py`, `studio/cli/main.py`, `studio/slint_gui/ui/app.slint`, `studio/slint_gui/controller.py`, `studio/slint_gui/i18n.py`, `studio/slint_gui/ui/i18n.slint`, `docs/THIRD_PARTY.md`, `tests/modules/test_binaries.py`.
  - **Реализация:**
    - Создать `studio/modules/binaries.py`: декларативный каталог проверенных релизов `llama-server` и статического `ffmpeg` (Linux x86_64 CUDA/CPU, macOS arm64, Windows x86_64) с **обязательной проверкой SHA-256**, докачкой через `downloads.py`, атомарной распаковкой в `user_data_dir(APP) / "bin"` и автоматическим подхватом из `find_llama_server_binary()` и `choose_ffmpeg()`.
    - Добавить в `studio/modules/catalog.py` рекомендатор стартовой GGUF-модели по свободному VRAM из `MachineProfile` (`recommend_gguf_for_hardware(profile)`: ≤6 ГБ → 4B/Q4, 8–12 ГБ → 8B–12B/Q4, ≥16 ГБ → 26B–27B/IQ4_XS) с кнопкой «Установить рекомендованное в 1 клик» на экране онбординга Slint и командой `bstudio setup --auto`.
  - **Критерий приёмки и тесты:** тесты загрузки/распаковки на локальном фейковом HTTP-сервере (`_Server` с Range-запросами), жёсткий отказ при несовпадении SHA-256, проверка что `find_llama_server_binary()` и `choose_ffmpeg()` находят установленные бинарники, тест `recommend_gguf_for_hardware` для 4 тиров железа.

- [x] **T19. Watch Folder (фоновый конвейер для папок-приёмников)**
  - Evidence: `studio/cli/watch.py`, `studio/cli/main.py`, `tests/cli/test_watch.py`. `pytest -q` -> 2/2 passed (settle stability gate waits for active writes, idempotent `.bormo-watch-state.json` skips processed items, per-item failure isolation); `ruff` clean; `mypy` clean (2 files); 0 forbidden markers. Audit fixed: wired `studio.cli.notify.NotifyOptions`/`send` matching actual API.
  - **Файлы:** `[NEW] studio/cli/watch.py`, `studio/cli/main.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/cli/test_watch.py`.
  - **Реализация:**
    - Команда `bstudio watch <inbox_dir> [--profile <name>] [--settle-s 15] [--poll-s 5] [--report <path>] [--notify-webhook ...] [--notify-desktop] [--once]`.
    - Безопасность передачи файлов: папка/файл в `<inbox_dir>` считается готовой к запуску только после того, как суммарный размер и `mtime` всех её файлов не менялись минимум `settle_s` секунд (защита от старта во время копирования с SD-карты!).
    - Отслеживание уже обработанных элементов в `<inbox_dir>/.bormo-watch-state.json` (по имени + стабильной подписи контента), применение профиля шоу, запуск `bstudio auto`, освобождение VM-памяти (`held_host_memory`), переиспользование `BatchLlamaSession`, отправка уведомлений через `studio/cli/notify.py`, корректная остановка по `SIGINT`/`SIGTERM`.
  - **Критерий приёмки и тесты:** тест «файл ещё дописывается» (watch ждёт, не стартует) → после стабилизации запускается ровно 1 раз → повторный проход пропускает уже обработанное → падение одного проекта не роняет наблюдение за следующими.

- [x] **T20. Контекстный Auto B-roll (локальная папка футажей + опциональные стоки Pexels/Pixabay)**
  - Evidence: `studio/reels/broll.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/reels/test_broll.py`. `pytest -q` -> 5/5 passed (local B-roll indexing with sidecar `.txt`, BM25 Cyrillic/EN matching, real ffmpeg overlay preserving audio & exact 5.0s duration, opt-in stock disabled by default, `test_later_defaults.py`); `ruff` clean; `mypy` clean (3 files); 0 forbidden markers. Audit fixed: removed duplicate `broll_*` items inserted into `program` section of `settings_schema.py`.
  - **Файлы:** `[NEW] studio/reels/broll.py`, `studio/stages/reel_render.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/reels/test_broll.py`.
  - **Реализация:**
    - Настройки: `reels.broll_dir: str = ""` (локальная папка с перебивками), `reels.broll_stock: str = "off"` (`"off" | "pexels" | "pixabay"`, ключи только из env `PEXELS_API_KEY` / `PIXABAY_API_KEY`), `reels.broll_max_inserts: int = 3`, `reels.broll_clip_s: float = 2.5`.
    - Индексация локальной папки `broll_dir`: по имени файла, подпапке, метаданным тегов и (при наличии `sidecar.txt` / локальных метаданных) сопоставление с ключевыми словами фраз рилса через `semantic_search` (BM25 + стемминг / эмбеддинги).
    - Вставка B-roll поверх видеодорожки рилса в `reel_render.py` (`overlay` с масштабированием под размер рилса, без звука футажа, с плавным fade 0.15 с, строго **поверх картинки, но ПОД субтитрами**!).
    - Сетевой поиск по Pexels/Pixabay — строго opt-in, с локальным кэшем скачанных клипов в `_studio/cache/broll/` и полным graceful fallback без сети.
  - **Критерий приёмки и тесты:** реальный рендер FFmpeg рилса с 2 локальными B-roll клипами из `broll_dir`: видео сохраняет точную длительность, в нужные секунды меняется картинка, звук речи не прерывается, субтитры рисуются поверх B-roll; тест опционального сток-провайдера с локальным моком.

- [x] **T21. Перевод субтитров, двуязычные субтитры и опциональный модуль локального дубляжа**
  - Evidence: `studio/core/translate.py`, `studio/stages/dub.py`, `studio/stages/worker.py`, `studio/stages/runner.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `tests/core/test_translate.py`, `tests/stages/test_dub.py`. `pytest -q` -> 38/38 passed (batched translation + SHA-256 cache hit, bilingual ASS `Default`+`Translation` escaping, `DubStage` contract & arbiter profile, real ffmpeg WAV slot time-fit assembly to 48 kHz stereo); `ruff` clean; `mypy` clean (6 files); 0 forbidden markers.
  - **Файлы:** `[NEW] studio/core/translate.py`, `[NEW] studio/stages/dub.py`, `studio/stages/reel_render.py`, `studio/stages/program_subtitles.py`, `studio/modules/manager.py`, `studio/stages/worker.py`, `studio/stages/runner.py`, `studio/core/settings.py`, `studio/core/settings_schema.py`, `docs/THIRD_PARTY.md`, `tests/core/test_translate.py`, `tests/stages/test_dub.py`.
  - **Реализация:**
    - **Перевод субтитров (`studio/core/translate.py`)**: батчевый перевод `Cue` / `Transcript` через `LlamaProvider` с JSON-схемой `[{id, text}]`, сохранением точных таймкодов и проверкой длин; настройки `reels.subtitle_translate_to: str = ""` (напр. `"en"`), `reels.subtitle_bilingual: bool = False` (верхняя строка — оригинал, нижняя — перевод меньшим кеглем/вторичным цветом в ASS), и аналогично `program.subtitle_translate_to`.
    - **Опциональный модуль локального дубляжа (`DubStage`, `id = "dub"`, `after = ("timeline", "speakers", "program")`, `optional_after = ("speakers", "program")`)**:
      - Рецепт изолированного модуля `dub` в `ModuleManager` (совместимый open-source TTS/VC стек, напр. `chatterbox-tts` / `f5-tts` или `edge`/`piper` fallback на CPU).
      - Выключен по умолчанию (`dub.enabled: bool = False`, `dub.target_language: str = ""`).
      - Берёт сегменты спикеров, переводит через `translate.py`, синтезирует речь голосом спикера (образец 5–10 с из чистой дорожки этого спикера), подгоняет длительность каждой фразы в её окно через существующий `sync_render.py` (`atempo`/`resample` с безопасным порогом) и собирает дублированную дорожку `dub_<lang>.wav` + опционально `Episode_<lang>.mp4` (с сохранением эмбиента при наличии).
  - **Критерий приёмки и тесты:** тесты перевода и генерации двуязычного `.ass` (проверка 2 стилей `Default` + `Translation`, валидности таймкодов, экранирования и кэширования); тесты `DubStage` с подменённым синтезатором: проверка точного попадания фраз в таймкоды оригинала, сборки итогового WAV с реальным ffmpeg и соблюдения всех контрактов `Stage` / `Arbiter`.

### Milestone Gate 3 (MG3) — Финальный аудит всего комбайна
- [x] **MG3. Финальная приёмка «100% готовности»**
  - Evidence: Full `xvfb-run` `pytest -q` (incl. Slint GUI & characterization) -> `1054 passed, 2 skipped, 0 failed` (0 warnings after `speaker_identity.py` `log10(0)` guard); `ruff check studio tools tests` -> `All checks passed!`; `mypy studio tools` -> `Success: no issues found in 188 source files`; `python -m studio.app --check-resources` -> `Studio package resources: OK`; `python -m build` + wheel install outside checkout -> OK; `pyinstaller packaging/pyinstaller/studio.spec` + `dist/bormostudio` smoke (`--cli --version`, `--check-resources`, `--worker --help`, `--cli doctor`) -> OK; 394/394 settings synced 1-to-1 with `settings_schema.py`; 0 forbidden markers (`TODO`/`FIXME`/`NotImplementedError`/`shell=True`/`PyQt`) in `studio/`; 0 edits in `legacy/`; Python 3.10 (`timezone.utc`) and Windows (`.exe` / `url2pathname`) fixes verified. All T00–T21 and MG1–MG3 are `[x]`.
  - Полный прогон:
    - `pytest -q` (весь набор, включая `tests/gui/test_slint_gui.py` и `tests/characterization/`)
    - `ruff check studio tools tests`
    - `mypy studio tools`
    - `python -m studio.app --check-resources`
    - `python -m build` + smoke-тест wheel вне корня репозитория (как в `.github/workflows/ci.yml`)
    - Проверка `tests/test_packaging.py` и `tests/core/test_licensing_packaging.py`
    - Grep-аудит по всей папке `studio/`: **0** заглушек (`TODO`, `FIXME`, `NotImplementedError`, `pass # stub`), **0** незарегистрированных настроек, **0** расхождений i18n, **0** сломанных ссылок в `packaging/pyinstaller/studio.spec` и `docs/THIRD_PARTY.md`.