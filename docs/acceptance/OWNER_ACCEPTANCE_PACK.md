# Пакет приёмки владельца (Owner Acceptance Pack — BormoStudio v1.0)

Этот документ собирает **все** пункты `MASTER_PLAN.md`, которые физически требуют участия владельца (прослушивание, визуальная оценка, живой NLE) или отдельного железа (macOS Apple Silicon, Windows 10/11). Все автономные кодовые, тестовые, лицензионные и Linux-сборочные работы уже закрыты.

---

## 1. B4 — Прослушивание каскада спикеров (`cascade-v4`) и включение в `auto`

**Статус:** `BLOCKED_OWNER`

Что изменилось:
- Light-ASD (`studio/vision/camera_evidence.py`) переведён на группировку смежных окон, однократный аудио-декод и ffmpeg-даунскейл до 720p (замеренное ускорение на 4K: **4.50×**, трафик сырых кадров снижен в **10.59×**).
- `speaker_cascade.py` обновлён до **`cascade-v4`**: автоматическое отключение голосов LLM (`gated: true`, `reliability.llm: 0.0`), если точность на контрольных фразах `<= majority_baseline`.

Команда повторного прогона (например, `POS - furry`):
```bash
bstudio run "/path/to/POS - furry" --only speakers --skip program program_subtitles reels reel_render
```

Чек-лист приёмки:
- [ ] Проверить `_studio/stages/speakers/report.json`: `confident_share` после `audio`, `vision`, `llm`; поле `gated` и `control.accuracy` vs `majority_baseline`.
- [ ] Прослушать 10–15 спорных фраз из `_studio/stages/speakers/cascade.json` (особенно с минимальным `confidence` и стыки с камерой «гость 2»).
- [ ] Подтвердить, можно ли включить `cascade` по умолчанию в `speakers.method: auto` для многокамерных проектов без раздельных петличек.

---

## 2. C1–C2, C4 — Эталонная запись 20–40 мин, `check_program.py` и петлички + `@wide`

**Статус:** `BLOCKED_OWNER`

Что подготовлено:
- Добавлен настраиваемый порог `roughcut.llm_slips_min_confidence` (пусто = `llm_min_confidence`), обновлены RU/EN-промпты `slips` (исключены осознанные противопоставления «не X, а Y»).
- Добавлена поддержка `float | None` в GUI (`SettingsPage`).

Команды приёмки (на приватном материале 20–40 мин вне git):
```bash
# 1. Прогон конвейера
bstudio run "/path/to/reference_episode" --events

# 2. Проверка целостности слов (нужен установленный faster-whisper)
python tools/check_program.py "/path/to/reference_episode" --model large-v3-turbo --device auto --output "/path/to/check_program_report.json"

# 3. Проверка переэкспорта после ручного accept/reject (пересобирает ТОЛЬКО export/program)
bstudio review "/path/to/reference_episode"
bstudio review "/path/to/reference_episode" --cut <CUT_ID> --reject
bstudio run "/path/to/reference_episode" --events
```

Чек-лист приёмки:
- [ ] Зафиксировать пути/хэши приватного эталона 20–40 мин (2+ камеры разных производителей + внешний рекордер с дрейфом).
- [ ] В отчёте `check_program.py` нет съеденных согласных/слов на стыках.
- [ ] Прослушать стыки (10 мс кроссфейды `program.crossfade_ms`) — нет щелчков и A/V-рассинхрона.
- [ ] Проверить пресеты `roughcut-gentle` / `balanced` / `tight` и `llm_slips_min_confidence: 0.85` на осознанных противопоставлениях.
- [ ] На записи с раздельными петличками (`speakers.method: mics`) + `@wide` (`CameraPolicy`) оценить естественность переключений.
- [ ] После `review --reject` и повторного `bstudio run` стадии `transcribe`/`sync`/`roughcut` взяты из кэша.

---

## 3. D1–D3 — Импорт в NLE (Premiere Pro, Final Cut Pro, DaVinci Resolve)

**Статус:** `BLOCKED_OWNER`

> **Заметка из архива (`var/import_archive_2026-10-21/import_err.txt`):** при предыдущей попытке импорта `Studio.fcpxml` Final Cut вернул `Invalid edit with no respective media` для `mc-angle[12..16,18,22..25,30..31,36]/asset-clip[1]`. Обязательно перепроверить этот кейс на свежей сборке с `export.recorder_angles` и 24-bit PCM!

### D1. Adobe Premiere Pro (`Studio.xml` / XMEML)
- [ ] Все медиафайлы релинкованы (нет offline-клипов и ошибок длительности).
- [ ] Связанные аудиодорожки камер отключены при замене звуком рекордера.
- [ ] Постоянный `timeremap` (100/k) корректно компенсирует дрейф.
- [ ] Липсинк проверен в начале, середине и конце.
- [ ] Маркеры вырезок и слов-паразитов на верных таймкодах; мультикамера и роли корректны.

### D2. Final Cut Pro (`Studio.fcpxml`)
- [ ] Нет ошибок `Invalid edit with no respective media` (проверка кейса из `var/import_archive_2026-10-21/import_err.txt`).
- [ ] Группировка камер по корпусу устройства (`scan.grouping: auto`).
- [ ] Ракурсы рекордера в 24-bit PCM (`export.recorder_angles`, включая стереопару).
- [ ] Sony-прокси отсутствуют в эвенте; `sync.camera_av_offset_ms*` сдвигает только картинку.
- [ ] Режимы `cut` и `markers` (disable/видимость в NLE) работают корректно.

### D3. DaVinci Resolve (OTIO — опционально)
- [ ] Сборка с `export.targets: otio` открывается в Resolve; проверены дорожки, `LinearTimeWarp` и маркеры.

---

## 4. D4 — Живая приёмка десктопного GUI (`bstudio-gui`)

**Статус:** `BLOCKED_OWNER`

- [ ] **Базовый режим:** выбор папки → 4 опции → Обработать → готовый результат.
- [ ] **Материал:** drag-and-drop перегруппировка, `RecorderTrack`, привязка спикеров к камерам и `@wide`, `cameras --suggest`.
- [ ] **Монтаж / Review:** прослушивание «с резом / оригинал», 360p-прокси с синхронным курсором.
- [ ] **Субтитры и рилсы:** шрифт по умолчанию `Oswald Bold` (без BigNoodle), превью кропа и раскладок `video` / `title` / `audiogram`.
- [ ] **Setup Wizard & Modules:** видны ссылки на лицензии (`Apache 2.0` для Gemma 4, `MIT` для Whisper/YuNet/Light-ASD).
- [ ] **About / Licenses:** кнопка в боковой панели открывает диалог с `GPL-3.0-or-later`, `WeSpeaker ResNet34 (CC BY 4.0)`, `Podcast Reels Forge (MIT)`, `Light-ASD (MIT)`, `Gemma 4 (Apache 2.0)`.
- [ ] **Паритет GUI/CLI:** сравнить выходные файлы (`Studio.fcpxml` / `Studio.xml` / `program`) из GUI и `bstudio run`.

---

## 5. F3–F4 — Проверка на реальных macOS и Windows

**Статус:** `BLOCKED_HW`

### F3. macOS (Apple Silicon)
- [ ] `transcribe.device=mlx` (`mlx-whisper`) и аппаратный энкодер `VideoToolbox` (`program` + `reels`).
- [ ] Автовыбор `ffmpeg` с поддержкой `libass` (Homebrew vs системный).
- [ ] Сборка и запуск `.app` на чистом профиле macOS.

### F4. Windows 10/11
- [ ] Отмена дерева процессов при Cancel (worker + `ffmpeg` + `llama-server` + `yt-dlp`, без «сиротских» процессов).
- [ ] Пути с кириллицей и пробелами, UTF-8 в логах и FCPXML/XMEML.
- [ ] Установка и запуск на чистой Windows.

---

## 6. G2 — Выпуск `v1.0.0`

**Статус:** `BLOCKED_OWNER` (после закрытия разделов 1–4)

- [ ] Поднять версию в `pyproject.toml` с `0.1.0.dev0` до `1.0.0`.
- [ ] Создать git-тег `v1.0.0` и GitHub Release с бинарниками, `SHA256SUMS` и ссылкой на исходный код (GPL-3.0-or-later).
- [ ] Принять решение о переводе отдельных `WhisperSync` и `Podcast Reels Forge` в архивный режим.
