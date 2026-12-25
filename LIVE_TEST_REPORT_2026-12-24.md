# BormoStudio — Отчёт о боевом прогоне и доработках (24–25.12.2026)

Боевое тестирование проводилось на реальном многокамерном выпуске (`231226`: 25 файлов, ~96 ГБ, 7.3 часа аудио/видео суммарно: 2 рекордера Zoom H2e, 1 длинная камера Sony `C0014.MP4` 40 ГБ / 103 мин, 7 клипов DJI, 11 клипов Canon `MVI_*.MOV`).

---

## 1. Реализованные доработки и исправленные баги

### 1.1. Валидация настроек и экспорт
- **`export.markers` (`chapter` → `cuts`):** исправлена ошибка валидации при переходе со шага «Параметры» (`export.markers must be one of ['all', 'cuts', 'none']`) в `studio/slint_gui/controller.py`. Добавлен регрессионный тест `test_slint_sync_mode_markers_are_valid_enum`.
- **Выбор разрешения чернового MP4 (`360p` / `540p` / `720p` / `1080p`):** добавлен `ProgramSettings.max_height` (`studio/core/settings.py`, `studio/core/settings_schema.py`, `studio/stages/program.py`) и выбор чипами в Slint GUI.

### 1.2. Улучшение голоса (Voice Enhancement)
- В UI (`studio/slint_gui/ui/app.slint`, `components.slint`, `i18n.py`, `controller.py`) выведены все 7 режимов: `off`, `denoise`, `denoise_dereverb`, `resemble`, `sgmse_denoise`, `sgmse_dereverb`, `reuse` с проверкой доступности (`sync_enhance.is_available`) и понятным статусом.
- В `studio/stages/sync_separation.py` и `studio/stages/sync_enhance.py` добавлен fallback поиска `.sep-venv` (`audio-separator` + `resemble-enhance`) и моделей Mel-Roformer в соседнем каталоге `../WhisperSync/`.
- `sgmse_denoise`, `sgmse_dereverb`, `reuse` честно остаются неактивными (их бэкендов и весов пока нет в проекте).

### 1.3. Предварительная расстановка на таймлайне (Multicam)
- Создан модуль `studio/slint_gui/preview_timeline.py`:
  - быстрый анализ папки-источника с разделением на камеры и рекордеры, группировкой по папкам/префиксам и сортировкой по имени (natural sort) или дате/времени (`recorded_at`/`mtime`);
  - явная подпись **«ПРЕДВАРИТЕЛЬНАЯ РАССТАНОВКА»**;
  - нативный drag-and-drop Slint 1.19 (`DragArea` + `DropArea` + `DataTransfer`) — перетаскивание клипов внутри дорожки, между дорожками и между камерами/рекордерами;
  - кнопки-иконки добавления дорожки камеры/рекордера, цветовое дифференцирование дорожек, инлайн-переименование дорожек;
  - асинхронное определение длительностей через `ffprobe` с кэшем `_studio/preview_probe_cache.json` и автоматическое масштабирование клипов пропорционально длительности с линейкой времени;
  - сохранение ручного порядка в `_studio/preliminary_order.json` как мягкой подсказки для `studio/stages/locate.py` (оригиналы не трогаются).
- Исправлена гонка таймера опроса событий при выборе папки (`_pending_jobs` в `controller.py`, тест `test_polling_stays_alive_while_pending_jobs_exist`).

### 1.4. Прогресс-бар, ETA, preflight-check и надёжность процессов
- **Живой прогресс и ошибки:**
  - добавлен анимированный индикатор активности на `0%`, расчёт `Прошло / осталось ~ETA`, вывод последних строк ошибки CLI на экран результатов;
  - в `studio/stages/scan.py` добавлен пофайловый `progress` (`probe` + `channel_analysis`), в `studio/stages/worker.py` интервал `PROGRESS_INTERVAL_S` снижен с `10.0` до `1.0` с.
- **Мгновенный preflight-check:** добавлена функция `preflight_requirements()` в `studio/stages/planner.py` (вызывается в начале `studio/cli/main.py` и в GUI `_start_processing()`), чтобы нехватка зависимостей (например, `faster-whisper`, `ffmpeg`) ловилась за <1 сек до старта `scan`/`locate`/`prepare`.
- **Защита от осиротевших процессов и `BrokenPipeError`:**
  - в `studio/core/proc.py` добавлены `child_death_and_nice_preexec()` (`PR_SET_PDEATHSIG(SIGTERM)` на Linux + `os.nice(10)`), `low_io_priority_command()` (`ionice -c 2 -n 7`), `terminate_process_tree()` (`os.killpg` `SIGTERM` → `SIGKILL`), `cpu_quota_command()` (`systemd-run --user --scope` с `CPUQuota`, `CPUWeight=20`, `IOWeight=20`, `MemoryHigh=6G`);
  - в `studio/cli/main.py` и `studio/stages/worker.py` добавлена обработка `SIGTERM` и `BrokenPipeError` для штатного освобождения ресурсов;
  - в `studio/core/parallel.py` авто-лимит `cpu_workers` выставлен в 75% ядер (`(cores * 3) // 4`).

### 1.5. Перевод вычислений на GPU 0 (RTX 5060 Ti)
- **Найден критический баг мульти-GPU нумерации:** без `CUDA_DEVICE_ORDER=PCI_BUS_ID` CUDA нумеровала видеокарты в обратном порядке (`CUDA:0` попадал на занятую RTX 3070 8 ГБ вместо свободной RTX 5060 Ti 16 ГБ), из-за чего загрузка 3 ГБ модели `Whisper large-v3` уводила систему в swap-thrashing.
  - Исправлено в `studio/core/proc.py` (`gpu_device_env()` выставляет `CUDA_DEVICE_ORDER=PCI_BUS_ID`, `CUDA_VISIBLE_DEVICES=0` и подхватывает `nvidia/*/lib` в `LD_LIBRARY_PATH`), подключено в `runner.py` и `controller.py`.
- **Поддержка `BSTUDIO_WHISPER_DIR`:** в `studio/modules/models.py` (`whisper_model_source()`) добавлена возможность указывать каталог Whisper-моделей на быстром SSD через переменную окружения `BSTUDIO_WHISPER_DIR`.
- **Диаризация (`speakers.device`):** дефолт изменён с `"cpu"` на `"auto"` (`cuda` при наличии GPU) в `studio/core/settings.py`, `studio/stages/speakers.py`, `studio/stages/speaker_backend.py`.
- **Локальное окружение `.venv`:** собран нативный `CTranslate2` (`libctranslate2.so.4.6.0`) под CUDA 12.8 + cuDNN 9 с нативными архитектурами **`sm_120` (Blackwell RTX 5060 Ti)** и `sm_86` (проверено `cuobjdump`). Модель `faster-whisper-large-v3` (3.0 ГБ) скопирована на SSD `/home/borm/.cache/whisper-ssd/large-v3`.

---

## 2. Результаты боевого прогона эпизода `231226`

- **`scan`**: **ok** (кэш в `_studio/manifests/scan.json`)
- **`locate`**: **ok** (кэш в `_studio/manifests/locate.json`)
- **`prepare`**: **ok** (кэш в `_studio/manifests/prepare.json`)
- **`transcribe`**: **ok** — **все 21 файл (7.3 часа аудио) успешно расшифрованы на RTX 5060 Ti** за ~21 минуту (`96–100%` GPU, `loadavg ~3.2–3.8`, `1.4–2.0 GiB` RAM), результат сохранён в `_studio/manifests/transcribe.json` и не требует пересчёта.
- **`sync` (с `voice_enhance: resemble`)**:
  - **1-й прогон (24.12):** матчинг 38/38, трекинг часов и рендер голосов 19/19 прошли успешно (до 88–90%), но на `resemble-enhance` процесс раздулся до `12+ GiB` VRAM и `4.14 GiB` RAM (в `D`-state) → зависание хоста.
  - **2-й прогон (25.12, после фиксов памяти и `MemoryMax`):** выявлен также пик RAM в `repair_recorders` (12 параллельных `spawn`-воркеров `ffmpeg` пробили `MemoryHigh=6G` → `systemd-oomd` штатно убил только scope, хост не завис). После ограничения `repair_recorders` до ≤4 воркеров и поднятия `MemoryHigh=10G` / `MemoryMax=12G`:
  - **Финальный прогон (25.12):** **ok** — все 19 файлов прошли потоковый `resemble-enhance` (`CHUNK_S=15.0`, пик VRAM на RTX 5060 Ti **2.7 GiB / 16.3 GiB**, пик RAM всего scope за 2 часа **3.4 GiB**, swap **0 B**).
- **`timeline`**: **ok** (`_studio/manifests/timeline.json`)
- **`speakers`**: **ok** (`_studio/manifests/speakers.json`)
- **`roughcut`**: **ok** (`_studio/manifests/roughcut.json`)
- **`program`**: **ok** — `program.mp4` (**1.67 ГБ**, H.264 `640×360` + AAC `48 kHz stereo`, длительность **110 мин / 6609.7 с**), `program.transcript.json` (2.5 МБ), `render.json`.
- **`export`**: **ok** — валидный `Studio.fcpxml` (FCPXML 1.9, 22.5 КБ), `recorder/recorder-recorder-1.wav` (1.54 ГБ), `recorder/recorder-recorder-2.wav` (203.2 МБ).

---

## 3. Доработки финальной сессии (25.12.2026)

1. **Потоковый `resemble-enhance` и снижение VRAM (`studio/stages/sync_enhance.py`):**
   - `CHUNK_S` уменьшен с `60.0` до **`15.0`**, добавлен `torch.inference_mode()`.
   - Чтение и запись переведены на потоковый `sf.SoundFile` (в памяти держится только 15-секундный чанк + 1-секундный хвост кроссфейда, запись атомарная через `.tmp`), в `_resemble_batch` явно передаётся `env=gpu_device_env()`.
   - Добавлены тесты в `tests/stages/test_enhance.py` (включая прогон потокового `_RESEMBLE_RUNNER` через `.sep-venv`).
2. **Жёсткие лимиты памяти и управление scope (`studio/core/proc.py`, `studio/slint_gui/controller.py`):**
   - В `cpu_quota_command` добавлены `MemoryHigh=10G`, `MemoryMax=12G`, `MemorySwapMax=0` и именованный `--unit=...`.
   - Добавлен `stop_systemd_scope()`, вызываемый в `StudioController._cancel_processing()` и `cleanup()`, и тесты в `tests/core/test_proc.py`.
3. **Ограничение параллелизма декодирования в трекинге часов (`studio/stages/sync_recorder_clock.py`):**
   - `ProcessPoolExecutor` в `repair_recorders` ограничен до `min(workers, len(jobs), 4)`, что убрало пик RAM при одновременном декодировании длинных камерных файлов.
4. **Боевой прогон `231226` полностью завершён (`exit 0`)**, `ruff check` и `mypy` — 0 ошибок.
