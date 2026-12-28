<div align="center">

<img src="docs/images/logo.png" alt="Логотип BormoStudio" width="144" height="144">

# BormoStudio

**Локальная десктопная студия полного цикла для производства видео, подкастов, интервью и коротких роликов (Reels / Shorts / TikTok).**<br>
Синхронизация мультикамерной съёмки с коррекцией дрейфа часов, ИИ-транскрипция и определение спикеров, черновой монтаж, студийный звук (Broadcast Sound), автоподбор B-Roll, вертикальные рилсы с субтитрами, YouTube SEO и экспорт в **Final Cut Pro (FCPXML)**, **Adobe Premiere Pro (XMEML)** и **DaVinci Resolve (OTIO)** — **100% локально на вашем ПК, без облаков и подписок.**

[![CI](https://github.com/Bormotoon/BormoStudio/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoStudio/actions/workflows/ci.yml)
[![Релиз](https://img.shields.io/github/v/release/Bormotoon/BormoStudio?label=%D1%80%D0%B5%D0%BB%D0%B8%D0%B7&color=0E7490)](https://github.com/Bormotoon/BormoStudio/releases/latest)
[![Лицензия: GPL-3.0-or-later](https://img.shields.io/badge/%D0%BB%D0%B8%D1%86%D0%B5%D0%BD%D0%B7%D0%B8%D1%8F-GPL--3.0--or--later-059669.svg)](LICENSE)
[![Тесты: 1054 passed](https://img.shields.io/badge/%D1%82%D0%B5%D1%81%D1%82%D1%8B-1054_passed-10B981.svg)](tests/)
[![Последний коммит](https://img.shields.io/github/last-commit/Bormotoon/BormoStudio?label=%D0%BF%D0%BE%D1%81%D0%BB%D0%B5%D0%B4%D0%BD%D0%B8%D0%B9%20%D0%BA%D0%BE%D0%BC%D0%BC%D0%B8%D1%82&color=6366F1)](https://github.com/Bormotoon/BormoStudio/commits/main)
[![PR приветствуются](https://img.shields.io/badge/PR-%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82%D1%81%D1%82%D0%B2%D1%83%D1%8E%D1%82%D1%81%D1%8F-brightgreen.svg)](CONTRIBUTING.md)
<br>
[![Python 3.10–3.13](https://img.shields.io/badge/Python-3.10%20--%203.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Slint Native UI](https://img.shields.io/badge/GUI-Slint_Native_UI-4F46E5)](studio/slint_gui/)
[![Whisper & MLX](https://img.shields.io/badge/ASR-faster--whisper_%7C_MLX-7C3AED)](studio/stages/transcribe.py)
[![FFmpeg HW Encoders](https://img.shields.io/badge/FFmpeg-NVENC_%7C_VAAPI_%7C_QSV_%7C_AMF_%7C_VT-007808?logo=ffmpeg&logoColor=white)](studio/stages/program_encoder.py)
[![MCP Server](https://img.shields.io/badge/AI_Agents-MCP_Server_(10_tools)-0EA5E9)](studio/mcp/server.py)
<br>
[![Поддержать проект](https://img.shields.io/badge/%E2%9D%A4-%D0%9F%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-E53935)](https://www.donationalerts.com/r/bormotoon)
[![BormoFactory](https://img.shields.io/badge/Ecosystem-BormoFactory-4F46E5)](https://github.com/Bormotoon)

[English](README.md) · **Русский**

[Зачем BormoStudio](#-зачем-bormostudio) ·
[Как это работает](#-как-это-работает) ·
[Возможности](#-возможности) ·
[Скриншоты](#-скриншоты) ·
[Быстрый старт](#-быстрый-старт-за-3-минуты) ·
[Сценарии](#-популярные-сценарии) ·
[Для профи и CLI](#-для-опытных-пользователей) ·
[MCP-сервер](#-встроенный-mcp-сервер-для-ии-агентов) ·
[FAQ](#-частые-вопросы-faq) ·
[Поддержать](#-поддержать-проект)

</div>

<br>

<p align="center">
  <img src="docs/screenshots/gui_start_dark.png" alt="Главное окно BormoStudio на Slint: выбор режима работы, Drop Anything, профиль железа и тёмная тема" width="100%">
</p>

> [!NOTE]
> На скриншотах показан реальный десктопный интерфейс **BormoStudio** (нативный UI на **Slint** с поддержкой тёмной/светлой тем и русского/английского языков) на вымышленном демо-выпуске *«Episode 42 — Local AI Production»*. Скриншоты воспроизводимо генерируются скриптом [`tools/generate_readme_screenshots.py`](tools/generate_readme_screenshots.py).

---

## 💡 Зачем BormoStudio

После съёмки подкаста, интервью или обучающего видео на несколько камер и внешний рекордер начинается самая рутинная часть:
- свести 3 камеры и 30 файлов с Zoom/Tascam, у которых за два часа «уплыли» часы;
- вырезать тишину, неудачные дубли и слова-паразиты;
- очистить звук от протечек в соседние микрофоны и выровнять громкость по стандарту YouTube (`-14 LUFS`);
- нарезать вертикальные рилсы (9:16) с трекингом лиц и красивыми субтитрами;
- написать описание, таймкоды глав, статью и сделать обложки.

Обычно на это уходит **6–12 часов ручного монтажа** — либо приходится загружать гигабайты приватных исходников в дорогие облачные сервисы с лимитами по минутам.

**BormoStudio** объединяет мощь двух проверенных проектов — **[WhisperSync](https://github.com/Bormotoon/WhisperSync)** (сверхточная синхронизация и коррекция дрейфа) и **[Podcast Reels Forge](https://github.com/Bormotoon/Podcast-Reels-Forge)** (рилсы, субтитры, вычитка и статьи) — в единую локальную студию. Вы просто перетаскиваете папку с сырыми файлами, нажимаете одну кнопку и получаете готовую папку `READY/` и проекты для монтажёра.

| Критерий | Ручной монтаж / Облачные AI-сервисы | **BormoStudio** |
|---|---|---|
| **Приватность исходников** | Загрузка 20–100 ГБ в стороннее облако | **100% локально** на вашем ПК (Zero Cloud) |
| **Стоимость и лимиты** | Подписки \$30–\$150/мес, лимит минут | **Бесплатно (GPL-3.0)**, без ограничений по длительности |
| **Синхронизация дрейфа часов** | Ручная подгонка в NLE или рассинхрон на 2+ часах | **Автоматическая коррекция дрейфа** + BWF + SMPTE LTC |
| **Связка с профессиональными NLE** | Часто только готовый MP4 без исходного таймлайна | Нативный экспорт **Final Cut Pro (.fcpxml)**, **Premiere (XMEML)**, **OTIO** |
| **Повторные запуски** | Пересчёт с нуля при любой правке | **Умное кэширование (fingerprint)** — пересчитывается только изменённый этап |
| **Гибкость для профи** | «Чёрный ящик» | **Slint GUI + CLI (`bstudio`) + Watch Folder + MCP-сервер** |

---

## 🗺️ Как это работает

<p align="center">
  <img src="docs/images/pipeline_infographic.png" alt="Инфографика локального конвейера BormoStudio: от сырых файлов камер и рекордеров до папки READY с FCPXML, мастер-эпизодом, рилсами и Publish Pack" width="100%">
</p>

### 4 базовых принципа BormoStudio

1. **Исходники неприкосновенны.** Приложение никогда не изменяет и не удаляет ваши оригинальные записи. Вся служебная работа идёт в `<папка>/_studio/`, а готовые файлы складываются в чистую папку `READY/`.
2. **Всё работает локально.** Whisper, pyannote, Light-ASD, DeepFilterNet3, MossFormer2 и `llama.cpp` выполняются на вашей видеокарте или процессоре — без облачных API.
3. **Ничего не пересчитывается зря.** Каждый из 17 этапов вычисляет криптографический отпечаток входных данных и настроек (`fingerprint`). Поменяли шрифт субтитров или порог вырезки пауз? Синхронизация и транскрипция возьмутся из кэша мгновенно.
4. **От одного клика до полной автоматизации.** Новичок работает в нативном визуальном мастере («перетащил папку → нажал Старт»), а продакшн-студия может подключить `bstudio watch`, профили шоу или ИИ-агента через встроенный **MCP-сервер**.

---

## ✨ Возможности

<table>
<tr>
<td width="50%" valign="top">

### 🎙️ Синхронизация, мультикамера и студийный звук

- **4 режима синхронизации**: `auto`, «звук камеры», простая (сдвиг) и сложная (коррекция дрейфа часов на многочасовых записях)
- **Умная группировка техники**: автоматическое распознавание корпусов камер (QuickTime-теги, Sony XML sidecar), склейка разбитых BWF-файлов рекордера (Zoom/Tascam) и декодирование таймкода **SMPTE / LTC**
- **Калибровка lip-sync**: тонкая коррекция сдвига видео/аудио по камерам (`camera_av_offset_ms`) без повторной синхронизации
- **Broadcast Sound мастеринг**: целевая громкость (LUFS), sample-exact лимитер пиков, авто-цензура (бип/мьют) и sidechain music ducking
- **Чистый голос без протечек**: мультиканальный **Crossgate** (подавление протечек соседних микрофонов), удаление щелчков рта и нейросетевое шумоподавление (**DeepFilterNet3** / **MossFormer2**)
- **Автоматика цвета и картинки**: авто-тонмаппинг **HDR (HLG / PQ / BT.2020) → SDR Rec.709**, **Auto Shot Match** (генерация 17³ `.cube` LUT по CIELAB между камерами) и стабилизация `vidstab`

</td>
<td width="50%" valign="top">

### ✂️ ИИ-транскрипция, спикеры и черновой монтаж

- **Быстрое распознавание речи**: `faster-whisper` (CTranslate2 CUDA/CPU) и **MLX-Whisper** на Apple Silicon с пословными таймкодами и глоссарием терминов (`term_fixes`)
- **Каскад определения спикеров (`cascade-v4`)**: комбинирует `pyannote` на всех дорожках → визуальный **Light-ASD** (кто реально говорит в кадре) → локальную LLM с автокалибровкой надёжности источников (Dawid–Skene)
- **Память голосов и Профили шоу**: сохраняйте настройки интро/аутро, брендинга и образцы голосов постоянных ведущих между выпусками (`bstudio profile`)
- **Умный черновой монтаж (`roughcut`)**: автоматическое удаление пауз, неудачных дублей, оговорок и слов-паразитов
- **Редактирование через текст (Edit-by-Text)**: семантический поиск по транскрипту (**BM25 + embeddings**), отметка фраз к вырезке/сохранению и создание рилса из любого абзаца прямо в интерфейсе
- **Динамика выпуска**: авто-тизер **Cold Open** в начале эпизода (с автоматическим сдвигом глав и субтитров), **Auto Punch-In Zoom**, титры-плашки (Lower Thirds) и водяной знак

</td>
</tr>
<tr>
<td valign="top">

### 📱 Рилсы, B-Roll, субтитры и мультиязычность

- **Умная нарезка коротких видео**: локальная LLM выбирает самые сильные фрагменты и хуки для YouTube Shorts, Instagram Reels и TikTok
- **Гибкие раскладки и форматы**: `9:16`, `4:5`, `1:1`, `16:9`, скринкаст-режим **65/35**, трекинг лиц, авто-адаптация слайдов/экранов без лиц (`faceless_shots: fit`), **Ken Burns** зум, эмодзи-акценты и процедурные **хук-SFX**
- **Контекстный Auto B-Roll**: индексация локальной библиотеки перебивок, семантический подбор по BM25 (и опциональный сток) с автоматическим наложением
- **Фирменные `.ass` субтитры**: выбор пресетов, точное измерение ширины текста (`TextMeasurer`) и встроенный **веб-редактор субтитров** с живым предпросмотром
- **Publish Pack**: готовые заголовки и SEO-описание для YouTube, таймкоды глав, посты для соцсетей, вычитанная статья и резкие обложки-превью
- **Перевод и ИИ-дубляж**: кэшируемый перевод субтитров, **двуязычные `.ass` дорожки** и опциональный локальный дубляж (`dub`)

</td>
<td valign="top">

### ⚡ Экспорт в NLE, автоматизация и ИИ-агенты

- **Профессиональный экспорт**: **Final Cut Pro (`.fcpxml`)**, **Adobe Premiere Pro (XMEML `.xml`)**, **OpenTimelineIO (`.otio`)** с мультикамерными клипами, 24-bit PCM WAV звуком и маркерами глав/рилсов
- **Чистая папка доставки `READY/`**: человекочитаемые имена файлов и автоматическая проверка целостности ссылок в NLE-проектах
- **Drop Anything & One-Button (`bstudio auto`)**: автоподбор рецепта под любые входные файлы (одно видео, папка камер, ссылка на YouTube)
- **Фоновый Watch Folder (`bstudio watch`)**: следит за папкой, ждёт завершения копирования файлов (settle gate) и запускает конвейер автоматически
- **Аппаратные кодеки и Preflight v2**: автовыбор **NVENC / VideoToolbox / QSV / AMF / VAAPI**, проверка VRAM/RAM/диска до старта, `--auto-fallback` и адаптивный OOM-retry
- **Встроенный MCP-сервер (`bstudio mcp`)**: 10 инструментов по протоколу JSON-RPC 2.0 с защитой от path-traversal для управления студией из Claude, Cursor и других ИИ-агентов

</td>
</tr>
</table>

---

## 📸 Скриншоты

<table>
<tr>
<td width="50%"><img src="docs/screenshots/gui_start_light.png" alt="Светлая тема BormoStudio: выбор режима (Всё сразу, Рилсы, Синхронизация) и загрузка материалов"><br><sub><b>Светлая тема и режим «Всё сразу»</b> — интуитивный мастер выбора режима (Всё сразу / Короткие клипы / Мультикамерный синк) с мгновенным переключением Light/Dark и масштабированием UI</sub></td>
<td width="50%"><img src="docs/screenshots/gui_result_timeline.png" alt="Экран «Результат»: таймлайн синхронизации камер, метрики дрейфа, поиск по транскрипту и Edit-by-Text"><br><sub><b>Результат, таймлайн и Edit-by-Text</b> — визуальная карта синхронизированных камер и рекордера, точность дрейфа в миллисекундах, поиск по тексту, ручная пометка вырезов и создание рилса из фразы</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/gui_modules_llm.png" alt="Раздел «ИИ и модули»: управление локальными моделями GGUF, Whisper, DeepFilterNet3, MossFormer2 и дубляжом"><br><sub><b>ИИ-модели и изолированные модули</b> — встроенный менеджер тяжёлых ML-модулей (Whisper, pyannote, Light-ASD, DeepFilterNet3, MossFormer2, Dubbing) и автоподбор GGUF-модели под вашу видеокарту</sub></td>
<td><img src="docs/screenshots/gui_settings.png" alt="Раздел «Настройки»: профили шоу, брендинг, кодеки и параметры конвейера"><br><sub><b>Настройки и профили шоу</b> — сохранение и применение пресетов для разных шоу, управление кодеками, папкой моделей и параметрами звука</sub></td>
</tr>
</table>

---

## 🚀 Быстрый старт (за 3 минуты)

### Что понадобится

- **ОС:** Linux, Windows 10/11 или macOS (включая Apple Silicon)
- **Python:** рекомендуется **Python 3.12** (для графического интерфейса Slint требуется `>=3.12`; CLI поддерживает `3.10–3.13`)
- **FFmpeg:** можно установить системно или одной командой через встроенный установщик `bstudio setup`
- **Видеокарта:** рекомендуется NVIDIA GPU (CUDA + NVENC) или Apple Silicon (MLX + VideoToolbox), но **всё работает и на обычном CPU**

### Шаг 1. Установка

```bash
git clone https://github.com/Bormotoon/BormoStudio.git
cd BormoStudio

# Создаём виртуальное окружение (рекомендуется Python 3.12)
python3.12 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1

# Устанавливаем BormoStudio и локальный Whisper
pip install -e ".[whisper]"      # на Apple Silicon также можно добавить: pip install -e ".[mlx]"
```

### Шаг 2. Проверка системы и установка бинарников

```bash
# Автоматически проверит и при необходимости скачает FFmpeg и базовые утилиты (с проверкой SHA-256)
bstudio setup

# Диагностика системы: GPU, VRAM, доступные кодеки, Python, модули
bstudio doctor
```

### Шаг 3. Запуск — выберите удобный способ

**Вариант А — Графический интерфейс (рекомендуется новичкам):**

```bash
bstudio-gui
```
1. Выберите режим: **«Всё сразу»**, **«Обработка аудио (без видео)»**, **«Короткие клипы (Reels)»** или **«Синхронизация (WhisperSync)»**.
2. Перетащите папку со съёмкой (или вставьте ссылку на YouTube).
3. Нажмите **«Запустить»** — и заберите готовые файлы на вкладке **«Результат»**.

**Вариант Б — Одна команда в терминале («Drop Anything»):**

```bash
# Автоматически определит состав папки (камеры, рекордер, одно видео) и соберёт всё нужное
bstudio auto /path/to/my_episode
```

### Шаг 4. Что вы получите на выходе

Внутри папки проекта появится аккуратная папка **`READY/`** (оригинальные файлы при этом останутся нетронутыми):

```text
my_episode/
├── ... (ваши исходные файлы — не изменены)
├── _studio/                  # кэш стадий, логи, отчёты синхронизации и настройки
└── READY/                    # всё готовое к публикации и монтажу
    ├── 01_Episode_Master.mp4 # готовый выпуск (Cold Open, звук LUFS, цвет, титры)
    ├── 02_Master_Audio.wav   # синхронизированный 24-bit PCM мастер-звук
    ├── 03_NLE_Projects/
    │   ├── Studio.fcpxml     # мультикамерный проект для Final Cut Pro (+ маркеры)
    │   ├── Studio.xml        # проект для Adobe Premiere Pro (XMEML)
    │   └── Studio.otio       # универсальный таймлайн OpenTimelineIO (DaVinci и др.)
    ├── 04_Reels/             # вертикальные рилсы 9:16 с субтитрами, B-Roll и трекингом
    ├── 05_Subtitles/         # субтитры .ass / .srt (включая двуязычные)
    └── 06_Publish_Pack/      # YouTube SEO, таймкоды глав, статья, посты и обложки
```

---

## 🎯 Популярные сценарии

### 1. Мультикамерный подкаст → проект в Final Cut / Premiere + рилсы
```bash
# Полный прогон с автоподбором настроек под ваше железо
bstudio run ./podcast_ep42 --auto-fallback
```

### 2. Обработка аудио без видео (подкаст / интервью) → транскрипт, диаризация, вычитка, статья, моменты и посты
```bash
# Применить пресет audio-only (Whisper + Pyannote + вычитка/статья + моменты + пакет публикации)
bstudio preset apply ./audio_episode audio-only
bstudio run ./audio_episode --auto-fallback
# Или выберите режим «Обработка аудио (подкаст / интервью)» в bstudio-gui
```

### 3. Видео с YouTube → короткие рилсы, статья и SEO-пакет
```bash
bstudio fetch "https://www.youtube.com/watch?v=VIDEO_ID" -o ./yt_episode
bstudio auto ./yt_episode
```

### 4. Профили шоу и память голосов постоянных ведущих
```bash
# Создать профиль для еженедельного шоу
bstudio profile create podcast-weekly --from ./podcast_ep42

# Запомнить голоса ведущих из уже разобранного выпуска
bstudio profile enroll-voices podcast-weekly ./podcast_ep42

# Применить профиль к новому выпуску в 1 команду
bstudio profile apply podcast-weekly ./podcast_ep43
```

### 5. Автоматическая обработка новых съёмок (Watch Folder)
```bash
# Следит за папкой ./inbox, ждёт окончания копирования файлов и запускает обработку
bstudio watch ./inbox
```

### 6. Семантический поиск цитат по всему выпуску
```bash
bstudio search ./podcast_ep42 "коррекция дрейфа часов"
```

---

## 🔧 Для опытных пользователей

Всё, что нужно инженерам, монтажёрам и интеграторам, скрыто в раскрывающихся блоках ниже, чтобы не перегружать основной экран.

<details>
<summary><b>📋 Полная таблица 17 стадий конвейера (stage_registry)</b></summary>
<br>

Любую стадию можно выборочно запустить (`--only`) или пропустить (`--skip`) — пропуск необязательной стадии не ломает остальной конвейер.

| # | Stage ID | Назначение | Ключевые технологии / артефакты |
|---|---|---|---|
| 1 | `scan` | Инвентаризация медиа, определение камер (QuickTime/Sony XML) и рекордеров | `ffprobe`, группировка корпусов камер, BWF-метаданные |
| 2 | `locate` | Определение порядка и предварительных перекрытий клипов | Audio fingerprints, BWF timecode, SMPTE LTC |
| 3 | `prepare` | Подготовка прокси/аудиодорожек для анализа, HDR-детект | `ffmpeg`, нормализация рабочих потоков |
| 4 | `transcribe` | Пословная транскрипция речи | `faster-whisper` (CTranslate2) / `mlx-whisper` |
| 5 | `sync` | Синхронизация звука и видео, коррекция дрейфа часов | Cross-correlation + piecewise drift tracking + `verify.json` |
| 6 | `timeline` | Построение единого мастер-таймлайна и склейка транскрипта | `voice_fill`, `term_fixes`, `transcript.json` |
| 7 | `speakers` | Определение спикеров на каждой фразе | `cascade-v4`: `pyannote` → `Light-ASD` → LLM (Dawid–Skene) |
| 8 | `roughcut` | Черновой монтаж: вырезка пауз, дублей, оговорок и слов-паразитов | Правила + LLM-детектор + `edit-overrides.json` |
| 9 | `text` | Вычитка транскрипта, генерация статьи и структурированных заметок | Локальная LLM (`llama.cpp` / OpenAI-совместимый API) |
| 10 | `reels` | Поиск и отбор лучших моментов для коротких роликов | LLM-отбор + `custom_moments.json` |
| 11 | `reel_render` | Однопроходный параллельный рендер рилсов с субтитрами и B-Roll | Face tracking, 65/35, Ken Burns, Auto B-Roll, `.ass`, SFX |
| 12 | `export` | Экспорт мультикамерных проектов для видеоредакторов | Final Cut `.fcpxml`, Premiere `XMEML`, `.otio`, 24-bit WAV |
| 13 | `program` | Сборка готового мастер-эпизода | Crossgate, DeepFilterNet3/MossFormer2, LUFS, Cold Open, LUT, Punch-In |
| 14 | `program_subtitles` | Генерация и перевод субтитров для полного выпуска | `.srt` / `.ass`, кэшируемый перевод, двуязычные дорожки |
| 15 | `publish_pack` | Генерация пакета публикации | YouTube SEO, таймкоды глав, соцпосты, резкие обложки |
| 16 | `deliver` | Сборка чистой папки доставки `READY/` | Человекочитаемые имена + верификация ссылок NLE |
| 17 | `dub` | Опциональный ИИ-дубляж на целевой язык | Изолированный субпроцесс (`DubStage`) |

</details>

<details>
<summary><b>🏗️ Архитектура конвейера (Mermaid-диаграмма)</b></summary>
<br>

```mermaid
flowchart LR
    IN["📥 Входные файлы<br/>Камеры · Рекордеры · YouTube"] --> SCAN["1. scan → locate → prepare"]
    SCAN --> ASR["2. transcribe<br/>Whisper / MLX"]
    SCAN --> SYNC["3. sync → timeline<br/>Clock Drift + LTC"]
    ASR --> SYNC
    SYNC --> SPK["4. speakers<br/>Cascade: pyannote → Light-ASD → LLM"]
    SPK --> RC["5. roughcut<br/>Паузы · Дубли · Edit-by-Text"]

    RC --> EXP["🎞️ export<br/>FCPXML · XMEML · OTIO"]
    RC --> PROG["🎬 program + program_subtitles<br/>Crossgate · LUFS · LUT · Cold Open"]
    RC --> REELS["📱 reels → reel_render<br/>9:16 · Face Track · B-Roll · ASS"]
    RC --> TXT["📝 text → publish_pack<br/>Статья · SEO · Главы · Обложки"]
    PROG --> DUB["🌐 dub (опц.)<br/>Перевод и дубляж"]

    EXP --> DEL["📦 deliver → READY/<br/>Верифицированный релиз"]
    PROG --> DEL
    REELS --> DEL
    TXT --> DEL
    DUB --> DEL
```

</details>

<details>
<summary><b>⌨️ Справочник CLI-команд (<code>bstudio</code>)</b></summary>
<br>

| Команда | Назначение | Пример |
|---|---|---|
| `bstudio auto <path>` | Умный запуск в 1 команду (Drop Anything) | `bstudio auto ./ep42` |
| `bstudio run <path>` | Запуск конвейера с тонким контролем стадий и оверрайдов | `bstudio run ./ep42 --skip dub --auto-fallback` |
| `bstudio plan <path>` | Сухой прогон: показать план стадий и что возьмётся из кэша | `bstudio plan ./ep42` |
| `bstudio watch <dir>` | Фоновый демон Watch Folder с settle gate | `bstudio watch ./inbox` |
| `bstudio setup` | Установка/проверка FFmpeg и бинарников с SHA-256 | `bstudio setup` |
| `bstudio doctor` | Полная диагностика среды, GPU, кодеков и модулей | `bstudio doctor` |
| `bstudio compute` | Показать профиль железа (`MachineProfile`) и бюджет VRAM/RAM | `bstudio compute` |
| `bstudio modules` | Управление изолированными ML-модулями (`whisper`, `diarize`, `denoise_fast`, `mossformer`, `dub` и др.) | `bstudio modules list` |
| `bstudio models` | Рекомендация и управление локальными GGUF LLM-моделями | `bstudio models recommend` |
| `bstudio profile` | Управление профилями шоу и памятью голосов (`list`, `create`, `apply`, `enroll-voices`) | `bstudio profile list` |
| `bstudio search <path> <q>` | Гибридный семантический поиск (BM25 + embeddings) по транскрипту | `bstudio search ./ep42 "монтаж"` |
| `bstudio mcp` | Запуск встроенного stdio JSON-RPC 2.0 MCP-сервера | `bstudio mcp --root /media/projects` |
| `bstudio fetch <url>` | Скачивание видео/эпизода с YouTube для обработки | `bstudio fetch https://youtu.be/...` |
| `bstudio batch` / `channel` | Пакетная обработка нескольких проектов или канала | `bstudio batch ./season_02` |
| `bstudio review` / `verify` | Просмотр отчёта синхронизации, дрейфа и контроль качества | `bstudio verify ./ep42` |
| `bstudio reel` / `preset` | Точечная работа с рилсами и пресетами субтитров `.ass` | `bstudio preset list` |
| `bstudio tune` | Автотюнинг параметров локальной LLM (`llama.cpp`) | `bstudio tune` |

> Подробное описание всех флагов и YAML-настроек (`settings.yaml`) — в [docs/USAGE.md](docs/USAGE.md).

</details>

<details>
<summary><b>🖥️ Аппаратное ускорение, Preflight v2 и требования к железу</b></summary>
<br>

**Поддерживаемые аппаратные видеокодеки (автодетект + кэш проверок):**

| Платформа / GPU | Кодек | Примечание |
|---|---|---|
| **NVIDIA** (Linux / Windows) | `h264_nvenc` / `hevc_nvenc` | Максимальная скорость, CUDA для Whisper / pyannote / Light-ASD |
| **Apple Silicon** (macOS M1–M4) | `h264_videotoolbox` / `hevc_videotoolbox` | Нативное ускорение + `mlx-whisper` |
| **Intel** (iGPU / Arc) | `h264_qsv` / `hevc_qsv` | Аппаратное кодирование Quick Sync |
| **AMD** (Windows / Linux) | `h264_amf` / `h264_vaapi` | Автоматический выбор под ОС |
| **Любой ПК (CPU)** | `libx264` / `libx265` | Автоматический fallback при отсутствии GPU |

**Рекомендации по железу:**
- **Минимум (CPU-only):** 4+ ядра, 16 ГБ ОЗУ, 20+ ГБ свободного места на диске.
- **Комфорт (подкасты 1–2 часа + рилсы):** NVIDIA GPU 8–12 ГБ VRAM (RTX 3060/4060+), 32 ГБ ОЗУ, NVMe SSD.
- **Продакшн (4K мультикамера + локальная LLM + каскад спикеров):** NVIDIA GPU 16–24 ГБ VRAM (RTX 3090/4090) или Apple Silicon 32+ ГБ Unified Memory.

**Preflight v2 и защита от OOM:** перед запуском каждой ресурсоёмкой стадии BormoStudio проверяет доступную VRAM, RAM и место на диске. Флаг `--auto-fallback` автоматически подбирает безопасный профиль (например, снижает размер модели или переводит стадию на CPU) вместо аварийного падения.

</details>

<details>
<summary><b>🛠️ Разработка, тесты и сборка бинарников</b></summary>
<br>

```bash
# Установка dev-окружения
pip install -e ".[dev,whisper]"

# Линтер и форматтер
ruff check studio tests tools

# Строгая проверка типов (обязательно в CI, Python 3.12)
mypy studio tools

# Полный прогон тестов (1054 passed)
SLINT_BACKEND=winit-software python -m pytest -q

# Генерация синтетического тестового проекта для ручных проверок
python tools/make_fixtures.py

# Сборка wheel и standalone-бинарника (PyInstaller)
python -m build --wheel
pyinstaller packaging/pyinstaller/studio.spec
```

</details>

---

## 🤖 Встроенный MCP-сервер для ИИ-агентов

**BormoStudio** включает встроенный **Model Context Protocol (MCP)** сервер (`stdio`, JSON-RPC 2.0) с защитой от выхода за пределы рабочей директории (`path-traversal guard`). Вы можете подключить студию к **Claude Desktop**, **Cursor**, **Antigravity** или любому MCP-совместимому агенту и управлять монтажом естественным языком.

<details>
<summary><b>Конфигурация подключения и список 10 MCP-инструментов</b></summary>
<br>

Пример добавления в конфиг MCP-клиента:

```json
{
  "mcpServers": {
    "bormostudio": {
      "command": "bstudio",
      "args": ["mcp", "--root", "/path/to/your/video_projects"]
    }
  }
}
```

| Инструмент | Описание |
|---|---|
| `studio_doctor` | Проверка готовности системы, GPU, FFmpeg и модулей |
| `studio_scan` | Сканирование папки съёмки и инвентаризация камер/рекордеров |
| `studio_plan` | Построение плана выполнения и проверка кэшированных стадий |
| `studio_run` | Запуск конвейера (целиком или выборочных стадий) |
| `studio_get_transcript` | Получение структурированного транскрипта с таймкодами и спикерами |
| `studio_search` | Семантический поиск по транскрипту выпуска |
| `studio_review_cut` | Просмотр и правка чернового монтажа (Edit-by-Text) |
| `studio_set_cameras` | Настройка привязки камер к спикерам |
| `studio_create_reel` | Создание пользовательского рилса по выбранному фрагменту |
| `studio_get_publish_pack` | Получение готовых YouTube SEO-текстов, глав, постов и статьи |

</details>

---

## ❓ Частые вопросы (FAQ)

- **Нужен ли интернет для работы?**
  Нет. Интернет нужен только один раз — чтобы скачать нужные модели (Whisper, LLM и опциональные модули). После этого весь цикл обработки работает полностью офлайн.
- **У меня нет видеокарты NVIDIA — BormoStudio заработает?**
  Да. На Mac с Apple Silicon поддерживается `mlx-whisper` и `VideoToolbox`, на Intel/AMD работают `QSV`/`AMF`/`VAAPI`, а на любом ПК без GPU система автоматически переключается на CPU.
- **Испортит ли программа мои исходные видеофайлы?**
  Нет. Это жёсткий архитектурный инвариант: исходники открываются строго на чтение. Все временные файлы лежат в `_studio/`, а результаты — в `READY/`.
- **Можно ли использовать только синхронизацию (как WhisperSync) или только рилсы (как Reels Forge)?**
  Да! В графическом интерфейсе есть три отдельных режима («Всё сразу», «Синхронизация», «Короткие клипы»), а в CLI можно управлять стадиями через `--only` и `--skip`.
- **Как открыть проект в DaVinci Resolve, Final Cut Pro или Premiere Pro?**
  В папке `READY/03_NLE_Projects/` автоматически создаются `.fcpxml` (Final Cut Pro и DaVinci Resolve), `.xml` (Adobe Premiere Pro XMEML) и `.otio` (OpenTimelineIO) с уже проверенными ссылками на медиа и маркерами глав.

---

## 📚 Документация

| Раздел | Документы |
|---|---|
| Использование и настройки | [Подробное руководство (USAGE.md)](docs/USAGE.md) · [Журнал изменений (CHANGELOG.md)](CHANGELOG.md) |
| Архитектура и планы | [План объединённой платформы](docs/UNIFIED_APP_PLAN.md) · [Статус реализации](docs/IMPLEMENTATION_STATUS.md) · [Принятые решения](docs/PROJECT_DECISIONS.md) |
| Лицензии и приёмка | [Лицензии сторонних компонентов](docs/THIRD_PARTY.md) · [Чеклист приёмки на железе](docs/acceptance/OWNER_ACCEPTANCE_PACK.md) |
| Сообщество | [Участие в разработке (CONTRIBUTING.md)](CONTRIBUTING.md) · [Политика безопасности (SECURITY.md)](SECURITY.md) · [Кодекс поведения (CODE_OF_CONDUCT.md)](CODE_OF_CONDUCT.md) |

---

## 🤝 Участие в разработке

Мы приветствуем pull request'ы, баг-репорты, новые пресеты субтитров и предложения по развитию! Перед началом работы ознакомьтесь с [CONTRIBUTING.md](CONTRIBUTING.md). Участвуя в проекте, вы соглашаетесь соблюдать [Кодекс поведения](CODE_OF_CONDUCT.md). О проблемах безопасности сообщайте приватно согласно [SECURITY.md](SECURITY.md).

---

## ❤️ Поддержать проект

**BormoStudio** — полностью бесплатный проект с открытым исходным кодом, который создаётся и развивается в свободное время автора без закрытых платных версий и облачных ограничений. Если BormoStudio экономит вам часы монтажа и синхронизации, поддержите дальнейшую разработку:

[![Поддержать BormoStudio](docs/images/donate_banner_ru.png)](https://www.donationalerts.com/r/bormotoon)

Звезда ⭐ на GitHub тоже очень помогает — благодаря ей больше авторов, подкастеров и монтажёров узнают о свободной локальной альтернативе облачным сервисам.

---

## 📜 Лицензия

Copyright © 2026 **Bormotoon**.

**BormoStudio** — свободное программное обеспечение: его можно распространять и изменять на условиях [GNU General Public License v3.0 или более поздней версии (`GPL-3.0-or-later`)](LICENSE). Программа распространяется «как есть», без каких-либо гарантий.

- Код из [Podcast Reels Forge](https://github.com/Bormotoon/Podcast-Reels-Forge) сохраняет своё уведомление **MIT** ([`studio/resources/subtitle_editor/LICENSE-Forge.txt`](studio/resources/subtitle_editor/LICENSE-Forge.txt)).
- Полный перечень лицензий сторонних моделей, шрифтов (Oswald Bold — SIL OFL 1.1) и библиотек — в [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md).

*Final Cut Pro, Adobe Premiere Pro, DaVinci Resolve, YouTube, Instagram и TikTok являются товарными знаками соответствующих правообладателей. BormoStudio — независимый open-source проект.*

---

<div align="center">

Сделано с ❤️ в рамках **BormoFactory** для авторов, подкастеров и студий, которые ценят своё время и приватность.

[📦 BormoSklad (ERP)](https://github.com/Bormotoon/BormoSklad) ·
[📊 BormoStats (Аналитика)](https://github.com/Bormotoon/BormoStats) ·
[🐛 Сообщить об ошибке](https://github.com/Bormotoon/BormoStudio/issues/new/choose) ·
[💬 Предложить идею](https://github.com/Bormotoon/BormoStudio/issues/new/choose) ·
[☕ Поддержать](https://www.donationalerts.com/r/bormotoon)

</div>
