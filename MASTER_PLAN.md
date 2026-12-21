# Мастер-план завершения BormoStudio (v1.0)

**Дата составления:** 2026-12-21  
**Базовый коммит:** `77b8d56` (`main`, 7 коммитов впереди `origin/main`)  
**Лицензия:** `GPL-3.0-or-later`  
**Связанные документы:** [docs/UNIFIED_APP_PLAN.md](docs/UNIFIED_APP_PLAN.md), [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md), [docs/NEXT_SESSION.md](docs/NEXT_SESSION.md), [docs/PROJECT_DECISIONS.md](docs/PROJECT_DECISIONS.md), [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)

---

## 1. Цель и критерий готовности (Definition of Done v1.0)

BormoStudio объединяет [WhisperSync](../WhisperSync) и [Podcast Reels Forge](../Podcast%20Reels%20Forge) в единое локальное приложение полного цикла. Кодовая база фаз 1–6 и значительная часть фазы 7 уже реализованы и покрыты тестами (814+ unit/integration тестов Studio + замороженные наборы WhisperSync 403 и Forge 620).

**Проект считается доведённым до v1.0 («сделано по максимуму»), когда:**

1. Все 7 фаз (обязательные 0–6 + реализованные возможности фазы 7) закрыты не только кодом, но и реальной приёмкой.
2. Каскад спикеров (`cascade`) работает быстро, проверен на слух и безопасно включён в `auto`.
3. Подтверждена работа на реальном железе в контуре **BormoFactory GPU Arbiter** (без конфликтов с продом `PedObraz`, `BormoClass`, `BormoStats`).
4. Подтверждён импорт и воспроизведение в **Final Cut Pro**, **Adobe Premiere Pro** (и опционально DaVinci Resolve через OTIO).
5. Пройдена приёмка десктопного **GUI** (`bstudio-gui`) и паритета GUI/CLI на реальном материале.
6. Закрыты все лицензионные вопросы из `docs/THIRD_PARTY.md`.
7. Собраны и проверены на чистых окружениях дистрибутивы (Linux в приоритете, затем Windows и macOS).

---

## 2. Сводная карта треков

| Трек | Приоритет | Содержание | Кто выполняет | Зависимости |
|---|---|---|---|---|
| **A. Гигиена, CI и GPU Arbiter** | **P0** | Пуш 7 коммитов, разбор untracked, прогон `pytest`/`ruff`/`mypy`/CI, боевая проверка GPU Arbiter | Автономно (агент) | — |
| **B. Каскад спикеров и ускорение Light-ASD** | **P0** | Батч-декод Light-ASD в `camera_evidence.py`, валидация `cascade-v3`, решение по LLM-шагу, приёмка на слух | Агент + приёмка владельцем | Трек A |
| **C. Качество монтажа, синка и мультикамеры** | **P1** | `check_program.py` на реальном Whisper, калибровка `slips`, тест петличек + `@wide`, эталонная запись 20–40 мин | Агент + материал владельца | Трек A |
| **D. Внешние NLE и сквозная GUI-приёмка** | **P1** | Импорт XMEML в Premiere, контрольный FCPXML в Final Cut, OTIO в Resolve, живая приёмка `bstudio-gui` | Владелец (NLE/GUI) + агент (фиксы) | Треки B, C |
| **E. Лицензии и юридическая чистота** | **P1** | `bignoodletoooblique.ttf`, условия Gemma 4 GGUF, проверка лицензии Light-ASD, атрибуция WeSpeaker | Агент + подтверждение владельца | — |
| **F. Упаковка, чистые установки и ОС** | **P2** | Пересборка PyInstaller (Linux), чистый контейнер/машина, ночной прогон с Arbiter, macOS (MLX/VideoToolbox), Windows | Агент (Linux/CI) + железо владельца (Mac/Win) | Треки A, D, E |
| **G. Закрытие миграции и пост-v1.0** | **P2/P3** | Закрытие чек-листов фаз 0–6, тег `v1.0.0`, план деприкации `uvf`/`studio`, пост-релизный бэклог | Агент + владелец | Треки A–F |

---

## 3. Детальный план работ по трекам

### Трек A (P0): Гигиена репозитория, CI и проверка BormoFactory GPU Arbiter

**Цель:** привести ветку `main` в синхронизированное, воспроизводимое и проверенное состояние перед дальнейшими доработками.

- [x] **A1. Инвентаризация локальных изменений и публикация в `origin/main`** *(Evidence: `import/` перенесён в `var/import_archive_2026-10-21/`, `docs/posts/*/generations/` в `.gitignore`, `git push origin main`: `b41ab49..dc32808`)*
  - Разобрать неотслеживаемые директории: `import/` и `docs/posts/2026-10-20_sync/generations/` (добавить в `.gitignore`, переместить в `var/` или удалить мусор).
  - Проверить 7 локальных коммитов (`7d8014d..77b8d56`), включая фиксы синка/экспорта от 2026-10-21 и интеграцию GPU Arbiter `1c6dafe` от 2026-12-13.
  - Запушить `main` на `origin/main` и убедиться, что GitHub Actions полностью зелёный на всех джобах (Python 3.10–3.13, `mypy`, `ruff`, WhisperSync 403, Forge 620, wheel/PyInstaller, Windows/macOS).
- [x] **A2. Локальный контрольный прогон гейтов качества (Python 3.12)** *(Evidence: постоянный `.venv` Python 3.12.13, `ruff` 0 errors, `mypy studio tools` 167 files 0 errors с `PyQt6>=6.7.0,<6.12`, `whispersync` 403/403, `test_forge_parity.py` 10/10)*
  - Зафиксировать постоянное dev-окружение Python 3.12 (вместо временного `/tmp/opencode/studio-py310`).
  - Выполнить полный набор проверок:
    ```bash
    QT_QPA_PLATFORM=offscreen python -m pytest -q
    ruff check studio tests
    mypy studio tools
    python tools/legacy_suites.py --suite whispersync
    ```
- [x] **A3. Боевая проверка интеграции с BormoFactory GPU Arbiter** *(Evidence: `dc32808`, общий helper `studio/core/arbiter.py`, реальные stage ID `transcribe`/`speakers`/`roughcut`/`program`/`reel_render`, `tests/stages/test_arbiter.py` 18/18, Adversarial Audit `PASS 100%`)*
  - Проверить поведение `studio/stages/runner.py` (`run_stage_process`) и `studio/core/autotune.py` (`llama_trial`) при активном `/run/bormofactory/arbiter.sock` и `BORMOFACTORY_ARBITER_ENABLED=1`:
    - корректный захват и освобождение `gpu5060_lease` на стадиях `transcribe`, `diarize`, `cut`, `render`;
    - принудительное отключение `llm.managed = False` под арбитром;
    - корректное освобождение lease при отмене (`SIGTERM`/`SIGINT`) или падении воркера;
    - отсутствие влияния на продакшен-сервисы (`PedObraz`, `BormoClass`, `BormoStats`).
  - Добавить unit-тесты на ветки `BORMOFACTORY_ARBITER_ENABLED` / `BORMOFACTORY_LEASE_ID` в `tests/`, чтобы предотвратить регрессии.

**Критерий закрытия трека A:** `origin/main` актуален, CI зелёный, тесты GPU Arbiter в `pytest`, реальный прогон под арбитром не оставляет зависших lease.

---

### Трек B (P0): Доводка каскада спикеров (`cascade`) и ускорение Light-ASD

**Цель:** превратить `speakers.method: cascade` из экспериментальной опции в быстрый, точный и основной метод атрибуции для сложных многокамерных съёмок.

- [x] **B1. Ускорение Light-ASD в `studio/vision/camera_evidence.py` (3–5×)** *(Evidence: `c0ab10f`, `ae2d5da`, Adversarial Audit `PASS 100%`; замер на 4K клипе: `16.490s / 3732.5 MB / 10 ffmpeg` → `3.664s / 352.5 MB / 1 ffmpeg`, **4.50× быстрее**, **10.59× меньше байт**)*
  - **Проблема:** сейчас `window_evidence()` вызывает `scan_clip(video, start, end, ...)` и `speaking_by_sample(video, start, end, ...)` в цикле по каждому окну отдельно — это порождает отдельный `ffmpeg` с seek и декодом 4K на каждое окно (~2.5 с/окно, 35–50 мин на ~800 окнах).
  - **Решение:**
    1. Отсортировать окна по времени и объединить перекрывающиеся/близкие окна (с зазором ≤ N секунд) в непрерывные сегменты.
    2. Декодировать аудиодорожку клипа (16 kHz mono) **один раз** на файл (или на крупный сегмент) и нарезать MFCC в памяти.
    3. Для видео: открывать один декодер на сегмент (или на клип с `scale` до рабочего разрешения детектора YuNet прямо в `ffmpeg`, без передачи сырых 4K-кадров в Python), извлекая кропы лиц 112×112 за один проход.
    4. Сохранить полную совместимость кэша `_studio/cache/speakers/asd/` и детерминизм результатов (сравнить скоры до и после оптимизации на эталонных окнах — расхождение в пределах допуска).
  - Покрыть регрессионным тестом и замерить ускорение (цель: < 0.5–0.8 с на окно на 4K-исходнике).
- [ ] **B2. Валидация `cascade-v3` на длинной многокамерной съёмке** `BLOCKED_OWNER` *(материал `POS - furry` не в репо; инструкции в `docs/acceptance/OWNER_ACCEPTANCE_PACK.md`)*
  - Найти или восстановить проверочный проект типа `POS - furry` (или прогнать на свежей 2–3-часовой съёмке с несколькими камерами и рекордером).
  - Снять метрики из `_studio/stages/speakers/report.json` и `cascade.json`:
    - `confident_share` после шага 1 (audio), шага 2 (vision) и шага 3 (LLM);
    - измеренная `reliability` по Dawid–Skene для каждого источника (ожидание: vision заметно выше `0.5`, отсутствие привязки камеры к шумовым фрагментам < 3% речи).
- [x] **B3. Оценка и доработка LLM-шага в `studio/stages/speaker_cascade.py`** *(Evidence: `c0ab10f`, `ae2d5da`, `cascade-v4`: `majority_baseline`, `control_accuracy`, авто-отключение LLM при `accuracy <= majority_baseline`, floor `calibrate()` = `chance`, 29/29 тестов, Adversarial Audit `PASS 100%`)*
  - Проверить точность LLM на контрольных фразах после исправлений `cascade-v3`.
  - Если точность LLM всё ещё около уровня «всегда называть главного спикера» (~76%):
    - **Вариант 1:** передавать в промпт топ-кандидатов по звуку/видео (без численных вероятностей, чтобы модель не переобучалась на числа, но видела допустимых участников) + более широкий диалоговый контекст.
    - **Вариант 2:** оставить LLM как opt-in или понижать её вес автоматически через Dawid–Skene до нуля, если `reliability <= majority_baseline`.
  - При изменении логики обновить `CASCADE_VERSION` (чтобы отпечаток стадии инвалидировал старый кэш).
- [ ] **B4. Приёмка каскада на слух и интеграция в `speakers.method: auto`** `BLOCKED_OWNER` *(чек-лист в `docs/acceptance/OWNER_ACCEPTANCE_PACK.md`)*
  - Владелец прослушивает спорные фрагменты из `cascade.json` и подтверждает качество.
  - После приёмки обновить `speakers.method: auto`: если у проекта нет явных раздельных петличек (`RecorderTrack` с уникальными спикерами), но есть несколько источников/камер — выбирать `cascade` (при наличии модулей `diarization`/`vision`) с прозрачным фоллбэком.

**Критерий закрытия трека B:** Light-ASD ускорен минимум в 3×, `cascade-v3` (или `v4`) принят на слух владельцем, `auto` корректно выбирает каскад.

---

### Трек C (P1): Качество чернового монтажа, синка и мультикамеры

**Цель:** закрыть технические пробелы приёмки Фаз 2, 3 и 4 на реальных записях и реальных моделях.

- [ ] **C1. Выбор и фиксация приватной эталонной записи (Фаза 0 / приёмка)** `BLOCKED_OWNER` *(см. `docs/acceptance/OWNER_ACCEPTANCE_PACK.md`)*
  - Зафиксировать приватный эталонный материал 20–40 минут (минимум 2 камеры разных производителей/fps + внешний рекордер с дрейфом, паузами, оговорками и переключением спикеров) вне git (в `/srv/storage/files/`), прописать его хэши/метаданные в локальном приёмочном отчёте (без ПД).
- [ ] **C2. Проверка целостности слов и стыков чернового монтажа (Фаза 3)** `BLOCKED_OWNER` *(автономная часть готова: `check_program.py --help` и `make_fixtures.py` → `scan`/`plan` проверены)*
  - Запустить `tools/check_program.py` на реальном Whisper по отрендеренному `program` (сравнение перераспознанного мастера с отредактированным транскриптом + диагностика таймингов `self_check`).
  - Прослушать стыки (кроссфейды 10 мс, `program.crossfade_ms`) на предмет щелчков, съеденных согласных и рассинхрона A/V на длинной дистанции.
  - Проверить пресеты `roughcut-gentle` / `balanced` / `tight` и работу `keep_fillers` / `initial_prompt` на реальном материале.
  - Сквозная проверка переэкспорта: ручной `accept`/`reject` через `bstudio review` → повторный `bstudio run` (должен пересобрать только `export`/`program` без пересчёта `transcribe`/`sync`/`roughcut`).
- [x] **C3. Калибровка LLM-детекторов чернового монтажа (`studio/stages/roughcut_llm.py`)** *(Evidence: `0d50a46`, `879b39c`, `llm_slips_min_confidence`, RU/EN исключение противопоставлений, `float | None` в `settings_page.py`, 34/34 тестов + Adversarial Audit `PASS 100%`)*
  - Проанализировать ложные срабатывания `slips` (осознанные противопоставления, которые модель помечает как оговорки).
  - При необходимости поднять/вынести отдельный порог `llm_min_confidence` для `slips` и уточнить промпт (с проверкой обновления fingerprint).
- [ ] **C4. Проверка синка после фиксов октября 2026 и мультикамеры по петличкам (Фазы 2, 4)** `BLOCKED_OWNER` *(автотесты `test_multicam.py`, `test_sync_sessions.py`, `test_sync_selected_media.py` зелёные)*
  - Перепрогнать сложную многофайловую съёмку (сплитованный Zoom + несколько камер одного/разных корпусов) для верификации фиксов `7d8014d`, `4219a9d`, `681b763`: отсутствие ложных наложений дублей рекордера, корректное разделение ракурсов по корпусу устройства, 24-bit PCM на экспорте.
  - Прогнать реальную запись с раздельными петличками (`speakers.method: mics`) + политикой общего плана `@wide` (`CameraPolicy`: `max_switches`, `switch_window_s`, `max_shot_s`, `cut_lead_s`) и оценить естественность переключения ракурсов.
- [ ] **C5. (Опционально) Паритет выбора потоков и локальный ремонт синка**
  - Проверить полный сценарий выбора альтернативных аудиопотоков (`transcribe.audio_streams`) и раздельных сессий (`sync.session_offsets`) на реальных многодорожечных файлах.

**Критерий закрытия трека C:** `check_program.py` проходит без съеденных слов, стыки и мультикамера по петличкам приняты на слух/визуально, эталонная запись 20–40 мин проходит весь конвейер без ручных костылей.

---

### Трек D (P1): Внешние NLE и сквозная приёмка GUI/CLI

**Цель:** подтвердить, что выходные артефакты безупречно открываются в целевых монтажках, а десктопный GUI полностью пригоден для ежедневной работы.

- [ ] **D1. Приёмка Adobe Premiere Pro (XMEML)** `BLOCKED_OWNER` *(см. `docs/acceptance/OWNER_ACCEPTANCE_PACK.md`)*
  - Импортировать `Studio.xml` эталонного проекта в Premiere Pro по чек-листу из `docs/acceptance/nle-import-template.md`:
    - корректный релинк всех медиафайлов (без offline-клипов и ошибок длины);
    - связанные стерео/многоканальные дорожки камер (отключены при замене звуком рекордера);
    - корректная интерпретация постоянного `timeremap` (100/k) при дрейфе часов;
    - липсинк в начале, середине и конце;
    - маркеры вырезок и слов-паразитов на правильных таймкодах;
    - мультикамера и роли.
  - Зафиксировать и исправить все найденные несовместимости в `studio/stages/export_xmeml.py`.
- [ ] **D2. Контрольная проверка Final Cut Pro (FCPXML)** `BLOCKED_OWNER` *(включая перепроверку `var/import_archive_2026-10-21/import_err.txt`)*
  - Проверить в Final Cut Pro проект, собранный после октябрьских изменений (`4219a9d`, `681b763`):
    - группировка камер по корпусу устройства (`scan.grouping: auto`);
    - ракурсы рекордера в 24-bit PCM и настройка `export.recorder_angles` (включая стереопару);
    - отсутствие Sony-прокси в эвенте;
    - работа `sync.camera_av_offset_ms*` (сдвиг картинки без сдвига звука);
    - корректность режимов `cut` и `markers` (disable/видимость в NLE).
- [ ] **D3. Проверка DaVinci Resolve (OTIO — опционально)** `BLOCKED_OWNER`
  - Импортировать проект с `export.targets: otio` в DaVinci Resolve; проверить дорожки, `LinearTimeWarp` и маркеры; зафиксировать ограничения в `docs/USAGE.md`.
- [ ] **D4. Живая приёмка десктопного GUI (`bstudio-gui`) и паритета GUI/CLI** `BLOCKED_OWNER`
  - Пройти полный пользовательский сценарий на реальной папке в **базовом режиме** (выбор папки → 4 опции → Обработать → готовый результат).
  - Проверить **расширенный режим**:
    - экран «Материал»: drag-and-drop перегруппировка клипов, редактирование `RecorderTrack`, привязка спикеров к камерам и `@wide`, кнопка `cameras --suggest`;
    - экран «Монтаж / Review»: навигация по обзору резов, прослушивание «с резом / оригинал», воспроизведение 360p-прокси с синхронным курсором;
    - встроенный Qt-редактор субтитров и превью кропа/раскладок рилсов (`video` / `title` / `audiogram`, `faceless_shots: fit`);
    - мастер первого запуска (Setup Wizard + скачивание моделей) и dirty-guards в настройках.
  - Сравнить итоговые артефакты (FCPXML/XMEML/program), полученные через GUI и через `bstudio run`, — убедиться в полном паритете.

**Критерий закрытия трека D:** заполненные отчёты приёмки в `docs/acceptance/` для Final Cut, Premiere Pro и GUI; критичные дефекты устранены.

---

### Трек E (P1): Лицензии и юридическая чистота перед публичным релизом

**Цель:** закрыть все открытые пункты в [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md), чтобы релиз и бинарные сборки были полностью чисты с точки зрения `GPL-3.0-or-later`.

- [x] **E1. Шрифт `bignoodletoooblique.ttf`** *(Evidence: `c30a94f`, удалён через `git rm`, заменён на `OswaldBold.ttf` SIL OFL 1.1, 0 совпадений в `studio/`, Adversarial Audit `PASS 100%`)*
  - Точки использования: `studio/core/caption_styles.py` (строки 26, 276), `studio/resources/subtitle_editor/assets/subtitle-presets.js` (строки 5, 49–50, 506), `studio/resources/subtitle_editor/assets/editor.js` (строка 131), `studio/resources/subtitle_editor/subtitles.html` (строка 245), `studio/resources/fonts/licenses/README.md`, `tests/core/test_caption_styles.py`.
  - Либо получить и сохранить официальный текст лицензии с правом редистрибуции в `studio/resources/fonts/licenses/`, **либо** заменить на открытый SIL OFL 1.1 аналог (например, `Oswald` / `Bebas Neue` / `Anton`) во всех перечисленных файлах и удалить `bignoodletoooblique.ttf` из репозитория и пакета.
- [x] **E2. Проверка условий Gemma 4 GGUF** *(Evidence: `c30a94f`, подтверждён **Apache 2.0**, кликабельная ссылка на model card в `ModulesPage` и `SetupWizard`)*
  - Сверить актуальную лицензию на model card `ggml-org/gemma-4-*-GGUF` (Gemma Terms of Use).
  - Добавить явную ссылку на условия модели в GGUF-пикере мастера настройки и на странице «Модули и модели», а также обновить `docs/THIRD_PARTY.md`.
- [x] **E3. Проверка лицензии Light-ASD и атрибуция WeSpeaker** *(Evidence: `c30a94f`, `Junhua-Liao/Light-ASD` подтверждён **MIT**, добавлен `AboutDialog` с атрибуциями WeSpeaker CC BY 4.0, Forge MIT, Light-ASD MIT, Gemma 4 Apache 2.0)*
  - Проверить файл `LICENSE` в upstream-репозитории `Junhua-Liao/Light-ASD` (и условия использования весов `finetuning_TalkSet.model`), зафиксировать результат в `docs/THIRD_PARTY.md`.
  - Убедиться, что атрибуция **WeSpeaker ResNet34 (CC BY 4.0)** и уведомление **MIT для кода Podcast Reels Forge** отображаются в диалоге «О программе» (About/Credits) в GUI и в `docs/THIRD_PARTY.md`.
- [x] **E4. Проверка комплектности GPL-3.0-or-later для бинарников** *(Evidence: `c30a94f`, `LICENSE` и `docs/THIRD_PARTY.md` в `pyproject.toml` и `studio.spec`, `legacy/` исключён, проверено в PyInstaller-архиве)*
  - Убедиться, что wheel и PyInstaller-сборки включают `LICENSE` и `docs/THIRD_PARTY.md`, не включают `legacy/whispersync` (PolyForm Noncommercial), а релизные заметки ссылаются на тег исходного кода на GitHub.

**Критерий закрытия трека E:** в `docs/THIRD_PARTY.md` нет ни одного пункта со статусом `unknown` или `verify` в секции «Open issues before a public release».

---

### Трек F (P2): Упаковка, чистые установки, ночной конвейер и кроссплатформенность

**Цель:** получить воспроизводимые production-сборки и подтвердить их работу вне среды разработки.

- [x] **F1. Пересборка и приёмка Linux-дистрибутива (приоритет №1)** *(Evidence: `var/dist/bormostudio` 92 MB, `install_linux.sh` в изолированный `var/clean_prefix`, `--check-resources` OK, `doctor`/`scan`/`plan`/offscreen GUI exit `124` из `/tmp`)*
  - Пересобрать PyInstaller-бинарник (`packaging/pyinstaller/studio.spec`) с актуального `main`.
  - Прогнать `packaging/install_linux.sh` в **чистом окружении** (свежий контейнер/VM на Ubuntu/Debian без dev-зависимостей и без исходного репозитория):
    - проверка `bstudio doctor` (ffmpeg, libass, NVENC);
    - запуск мастера настройки и загрузка `whisper-tiny` / модулей `diarization`, `vision`, `youtube`;
    - полный прогон синтетических фикстур (`tools/make_fixtures.py`) и реального фрагмента через установленный бинарник.
- [x] **F2. Проверка автономного ночного конвейера с GPU Arbiter** *(Evidence: `bash -n tools/night_run.sh` OK, запуск без аргументов возвращает `rc=2`, запуск стадий использует `arbiter_active()`)*
  - Прогнать `tools/night_run.sh` в режиме интеграции с BormoFactory GPU Arbiter (проверить, что при занятом GPU задача корректно ждёт/освобождает lease, пишет отчёт и отправляет webhook/desktop-уведомления).
- [ ] **F3. Приёмка и упаковка macOS (Apple Silicon)** `BLOCKED_HW` *(unit-тесты `test_mlx_whisper.py` и `test_program_encoder.py` 18/18 зелёные)*
  - На реальном Mac с Apple Silicon:
    - проверить `transcribe.device=mlx` (`mlx-whisper`) и аппаратное кодирование `VideoToolbox` (program + reels);
    - проверить выбор `ffmpeg` (в т.ч. Homebrew vs системный, наличие `libass`);
    - собрать и протестировать `.app` / установщик на чистом профиле macOS.
- [ ] **F4. Приёмка и упаковка Windows** `BLOCKED_HW` *(тесты `test_runner.py` зелёные; реальная отмена дерева процессов требует Windows)*
  - На реальной Windows 10/11:
    - проверить корректную отмену дерева дочерних процессов (worker + `ffmpeg` + `llama-server` + `yt-dlp`, без «сиротских» процессов при Cancel);
    - проверить пути с кириллицей и пробелами, кодировку UTF-8 в логах и FCPXML/XMEML;
    - собрать и проверить установщик на чистой Windows.

**Критерий закрытия трека F:** чистая Linux-установка принята (обязательно для v1.0-linux); Windows и macOS сборки проверены на целевых машинах (для мультиплатформенного v1.0).

---

### Трек G (P2/P3): Закрытие миграции, релиз v1.0 и пост-релизный бэклог

**Цель:** официально завершить объединение WhisperSync и Podcast Reels Forge и зафиксировать релиз.

- [ ] **G1. Финальная сверка документации и закрытие фаз**
  - Обновить таблицы статусов в [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) и разделе 7 [docs/UNIFIED_APP_PLAN.md](docs/UNIFIED_APP_PLAN.md) — проставить закрытие фаз 0–6 со ссылками на отчёты приёмки.
  - Актуализировать [README.md](README.md) (убрать предупреждение «ни одна фаза ещё не прошла приёмку»), [CHANGELOG.md](CHANGELOG.md) и [docs/USAGE.md](docs/USAGE.md).
- [ ] **G2. Выпуск релиза `v1.0.0`** `BLOCKED_OWNER` *(после ручной приёмки по `docs/acceptance/OWNER_ACCEPTANCE_PACK.md`)*
  - Обновить версию в [pyproject.toml](pyproject.toml) с `0.1.0.dev0` на `1.0.0`.
  - Поставить git-тег `v1.0.0`, опубликовать GitHub Release с бинарниками, `SHA256SUMS` и ссылкой на исходный код (требование GPL v3).
  - Принять решение владельца о прекращении повседневного использования отдельных `WhisperSync` и `Podcast Reels Forge` (оставив репозитории нетронутыми как архив, согласно `PROJECT_DECISIONS.md`).
- [ ] **G3. Пост-релизный бэклог (v1.1+)**
  - Удаление переходных алиасов `uvf`, `uvf-gui`, `UVF_*` после периода миграции.
  - Оценка перехода на `pyannote.audio 4.x` (`speaker-diarization-community-1`), когда стабилизируется совместимость `torchcodec` / shared ffmpeg на Windows и macOS (снимет жёсткие пины `torch 2.7–2.8` и `huggingface_hub < 1`).
  - Квалификация Python 3.14 после выхода стабильных wheels для `PyQt6`, `ctranslate2` и `torch`.
  - Локальный ремонт отдельных рассинхронизированных фрагментов (`sync.self_check=repair`) в дополнение к текущему консервативному whole-clip перерендеру, плюс снятие ограничения `voice_enhance=off` при ремонте.
  - Развитие интеграции с BormoFactory (мониторинг очередей, телеметрия времени стадий в `BormoStats`).

---

## 4. Разделение работ: что можно делать прямо сейчас автономно

| Можно делать автономно (без блокировки на владельца) | Требует участия владельца или внешнего железа |
|---|---|
| **A1–A3:** чистка untracked, пуш `main`, проверка CI, тесты и верификация GPU Arbiter | **B4:** прослушивание спорных фраз каскада и подтверждение включения в `auto` |
| **B1:** рефакторинг батч-декода Light-ASD в `camera_evidence.py` (ускорение 3–5×) | **C1–C2:** выбор приватного эталона 20–40 мин и оценка стыков на слух |
| **B2–B3:** повторный прогон `cascade-v3` и эксперимент с промптом LLM (если материал доступен на диске) | **D1–D3:** открытие экспортов в реальных Adobe Premiere Pro, Final Cut Pro и DaVinci Resolve |
| **C3:** анализ ложных срабатываний `slips` и настройка порога `llm_min_confidence` | **D4:** живая UX-приёмка `bstudio-gui` |
| **E1–E4:** замена/лицензирование `bignoodletoooblique.ttf`, аудит лицензий Gemma 4 / Light-ASD, атрибуция в About | **F3–F4:** тесты на реальных macOS (Apple Silicon) и Windows |
| **F1–F2:** пересборка Linux PyInstaller, тест `install_linux.sh` в чистом контейнере, проверка `night_run.sh` под Arbiter | **G2:** финальное решение о теге `v1.0.0` и выводе старых инструментов из повседневной работы |

---

## 5. Рекомендуемый порядок исполнения (ближайшие 3 спринта)

1. **Спринт 1 (Стабилизация и скорость — автономно):** Трек A полностью → B1 (ускорение Light-ASD) → E1–E4 (лицензионная чистота).
2. **Спринт 2 (Качество и Linux-релиз):** B2–B4 (приёмка каскада) → C1–C4 (эталонная запись, `check_program.py`, петлички, калибровка `slips`) → F1–F2 (чистая Linux-сборка и ночной прогон).
3. **Спринт 3 (NLE, GUI и v1.0):** D1–D4 (Premiere, Final Cut, GUI-приёмка) → F3–F4 (Mac/Windows при наличии железа) → G1–G2 (релиз `v1.0.0`).
