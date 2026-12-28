<div align="center">

<img src="docs/images/logo.png" alt="BormoStudio Logo" width="144" height="144">

# BormoStudio

**Local end-to-end desktop studio for multicam podcast production, video editing, audio mastering, and short-form reels (YouTube Shorts / Instagram Reels / TikTok).**<br>
Precision multicamera sync with clock drift correction, local AI transcription & speaker diarization, automated rough cut, Broadcast Sound mastering, contextual Auto B-Roll, stylized vertical reels with captions, YouTube SEO, and native export to **Final Cut Pro (FCPXML)**, **Adobe Premiere Pro (XMEML)**, and **DaVinci Resolve (OTIO)** — **100% locally on your machine, with zero cloud uploads or subscriptions.**

[![CI](https://github.com/Bormotoon/BormoStudio/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoStudio/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Bormotoon/BormoStudio?label=release&color=0E7490)](https://github.com/Bormotoon/BormoStudio/releases/latest)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-059669.svg)](LICENSE)
[![Tests: 1054 passed](https://img.shields.io/badge/tests-1054_passed-10B981.svg)](tests/)
[![Last Commit](https://img.shields.io/github/last-commit/Bormotoon/BormoStudio?color=6366F1)](https://github.com/Bormotoon/BormoStudio/commits/main)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)
<br>
[![Python 3.10–3.13](https://img.shields.io/badge/Python-3.10%20--%203.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Slint Native UI](https://img.shields.io/badge/GUI-Slint_Native_UI-4F46E5)](studio/slint_gui/)
[![Whisper & MLX](https://img.shields.io/badge/ASR-faster--whisper_%7C_MLX-7C3AED)](studio/stages/transcribe.py)
[![FFmpeg HW Encoders](https://img.shields.io/badge/FFmpeg-NVENC_%7C_VAAPI_%7C_QSV_%7C_AMF_%7C_VT-007808?logo=ffmpeg&logoColor=white)](studio/stages/program_encoder.py)
[![MCP Server](https://img.shields.io/badge/AI_Agents-MCP_Server_(10_tools)-0EA5E9)](studio/mcp/server.py)
<br>
[![Support the Project](https://img.shields.io/badge/%E2%9D%A4-Support%20Project-E53935)](https://www.donationalerts.com/r/bormotoon)
[![BormoFactory](https://img.shields.io/badge/Ecosystem-BormoFactory-4F46E5)](https://github.com/Bormotoon)

**English** · [Русский](README.ru.md)

[Why BormoStudio](#-why-bormostudio) ·
[How It Works](#-how-it-works) ·
[Features](#-features) ·
[Screenshots](#-screenshots) ·
[Quick Start](#-quick-start-3-minutes) ·
[Recipes](#-popular-workflows) ·
[Power Users & CLI](#-for-power-users) ·
[MCP Server](#-built-in-mcp-server-for-ai-agents) ·
[FAQ](#-faq) ·
[Support](#-support-the-project)

</div>

<br>

<p align="center">
  <img src="docs/screenshots/en/gui_start_dark.png" alt="BormoStudio Slint Desktop UI: unified workflow mode selector, Drop Anything folder input, hardware profile indicator, and Soft Dark theme" width="100%">
</p>

> [!NOTE]
> Screenshots show the real native **BormoStudio** desktop app built on **Slint** (with Light & Dark themes and EN/RU localization) running on a fictional demo episode (*"Episode 42 — Local AI Production"*). Screenshots are reproducibly generated via [`tools/generate_readme_screenshots.py`](tools/generate_readme_screenshots.py).

---

## 💡 Why BormoStudio

After shooting a podcast, interview, or tutorial across multiple cameras and an external audio recorder, the tedious post-production grind begins:
- syncing 3 cameras and dozens of Zoom/Tascam WAV files whose internal clocks drifted apart over a two-hour shoot;
- cutting dead air, retakes, slips of the tongue, and filler words;
- cleaning microphone bleed between hosts and mastering loudness to broadcast/YouTube standards (`-14 LUFS`);
- slicing vertical 9:16 reels with face tracking and punchy animated captions;
- writing YouTube SEO titles, descriptions, chapter timestamps, an article, and pulling sharp thumbnails.

That usually costs **6–12 hours of manual editing** — or forces you to upload tens of gigabytes of private raw footage to expensive cloud AI tools with monthly minute caps.

**BormoStudio** unites two battle-tested open-source tools — **[WhisperSync](https://github.com/Bormotoon/WhisperSync)** (sample-accurate sync & clock drift repair) and **[Podcast Reels Forge](https://github.com/Bormotoon/Podcast-Reels-Forge)** (reels, captions, proofreading & articles) — into a single local studio. Drop your raw shoot folder, click one button, and get a clean `READY/` delivery folder plus editable NLE projects.

| Criterion | Manual Editing / Cloud AI SaaS | **BormoStudio** |
|---|---|---|
| **Footage Privacy** | Uploading 20–100 GB to third-party servers | **100% local** on your PC/Mac (Zero Cloud) |
| **Cost & Limits** | \$30–\$150/mo subscriptions, minute quotas | **Free & Open Source (GPL-3.0)**, unlimited hours |
| **Clock Drift Sync** | Manual nudging in NLE or audio drift on 2h+ shoots | **Automatic clock drift repair** + BWF + SMPTE LTC |
| **Pro NLE Handoff** | Often flattened MP4s with no editable timeline | Native **Final Cut Pro (.fcpxml)**, **Premiere (XMEML)**, **OTIO** |
| **Re-runs & Tweaks** | Re-render everything from scratch | **Fingerprint caching** — only modified stages re-run |
| **Workflow Flexibility** | Rigid web UI | **Slint GUI + CLI (`bstudio`) + Watch Folder + MCP Server** |

---

## 🗺️ How It Works

<p align="center">
  <img src="docs/images/pipeline_infographic_en.png" alt="BormoStudio local video production pipeline infographic: from raw cameras and recorders to a verified READY/ delivery folder with FCPXML, master episode, reels, and Publish Pack" width="100%">
</p>

### 4 Core Principles

1. **Source files are strictly untouched.** BormoStudio opens your original media read-only. All working caches live in `<project>/_studio/` and final deliverables are assembled in `READY/`.
2. **100% local execution.** Whisper, pyannote, Light-ASD, DeepFilterNet3, MossFormer2, and `llama.cpp` run on your own GPU or CPU — no cloud APIs required.
3. **Zero wasted recomputation.** Every one of the 17 stages computes a cryptographic fingerprint of its inputs and settings. Tweak caption styling or silence thresholds and upstream sync/transcription are reused instantaneously.
4. **One-click simple, studio-grade deep.** Beginners use the visual desktop wizard (*drop folder → click Start*), while studios can automate with `bstudio watch`, reusable Show Profiles, or AI agents over the built-in **MCP server**.

---

## ✨ Features

<table>
<tr>
<td width="50%" valign="top">

### 🎙️ Multicam Sync, Color & Broadcast Sound

- **4 sync modes**: `auto`, camera audio, simple offset, and full clock-drift correction for multi-hour recordings
- **Smart hardware grouping**: automatic camera-body detection (QuickTime tags, Sony XML sidecars), BWF split-take stitching (Zoom/Tascam), and **SMPTE / LTC** timecode decoding
- **Lip-sync calibration**: per-camera A/V offset tuning (`camera_av_offset_ms`) without re-running sync
- **Broadcast Sound mastering**: target LUFS loudness, sample-exact peak limiter, profanity censor beep/mute, and sidechain music ducking
- **Clean multitrack voices**: multitrack **Crossgate** bleed suppression, mouth-noise/de-click cleanup, and optional neural speech enhancement (**DeepFilterNet3** / **MossFormer2**)
- **Automated color & stability**: automatic **HDR (HLG / PQ / BT.2020) → SDR Rec.709** tone-mapping, **CIELAB Auto Shot Match** (17³ `.cube` LUT generation across angles), and `vidstab` stabilization

</td>
<td width="50%" valign="top">

### ✂️ AI Transcription, Speakers & Rough Cut

- **Fast local ASR**: `faster-whisper` (CTranslate2 CUDA/CPU) and **MLX-Whisper** on Apple Silicon with word-level timestamps and custom glossary fixes (`term_fixes`)
- **Speaker Cascade (`cascade-v4`)**: combines `pyannote` across all tracks → visual **Light-ASD** active-speaker detection → local LLM with Dawid–Skene source reliability calibration
- **Show Profiles & Voice Memory**: persist intro/outro branding and enrolled host voice prints across episodes (`bstudio profile`)
- **Smart Rough Cut (`roughcut`)**: automatically removes long pauses, retakes, slips, and filler words
- **Edit-by-Text & Semantic Search**: hybrid **BM25 + embeddings** transcript search, click-to-cut/keep overrides, and one-click reel creation from any paragraph
- **Episode Polish**: automatic **Cold Open** teaser (with synchronized chapter & subtitle shifting), **Auto Punch-In Zoom**, `.ass` Lower Thirds, and watermark overlays

</td>
</tr>
<tr>
<td valign="top">

### 📱 Vertical Reels, Auto B-Roll, Captions & Localization

- **AI Moment Selection**: local LLM identifies high-retention hooks and segments for YouTube Shorts, Instagram Reels, and TikTok
- **Flexible Layouts & Framing**: `9:16`, `4:5`, `1:1`, `16:9`, **65/35 screencast split**, face tracking, `faceless_shots: fit` for slides/screens, **Ken Burns** motion, emoji accents, and procedural **hook SFX**
- **Contextual Auto B-Roll**: local B-roll library indexing, BM25 semantic clip matching (plus opt-in stock media), and timed overlay rendering
- **Custom `.ass` Captions**: preset selector, pixel-accurate text wrapping (`TextMeasurer`), and a built-in **web subtitle editor** with live preview
- **Publish Pack**: YouTube SEO titles & descriptions, chapter timestamps, social promo posts, proofread article, and sharp keyframe thumbnails
- **Translation & AI Dubbing**: cached subtitle translation, **bilingual `.ass` tracks**, and optional local dubbing (`dub`)

</td>
<td valign="top">

### ⚡ NLE Export, Automation & AI Agents

- **Pro NLE Exports**: **Final Cut Pro (`.fcpxml`)**, **Adobe Premiere Pro (XMEML `.xml`)**, and **OpenTimelineIO (`.otio`)** with multicam clips, 24-bit PCM WAV audio, and chapter/reel range markers
- **Clean `READY/` Delivery Folder**: human-readable filenames with automatic NLE media-reference verification
- **Drop Anything (`bstudio auto`)**: detects media recipes automatically from any folder, single file, or YouTube URL
- **Watch Folder Daemon (`bstudio watch`)**: monitors an inbox directory with a file settle gate and persistent state tracking
- **Multi-Vendor HW Encoders & Preflight v2**: auto-detects **NVENC / VideoToolbox / QSV / AMF / VAAPI**, checks VRAM/RAM/disk upfront, and supports `--auto-fallback` & adaptive OOM-retry
- **Built-in MCP Server (`bstudio mcp`)**: stdio JSON-RPC 2.0 server with path-traversal guard exposing 10 tools for Claude, Cursor, and other AI agents

</td>
</tr>
</table>

---

## 📸 Screenshots

<table>
<tr>
<td width="50%"><img src="docs/screenshots/en/gui_start_light.png" alt="BormoStudio Light Theme: mode selector (All-in-One, Short Clips, Multicam Sync) and drag-and-drop source panel"><br><sub><b>Light Theme & All-in-One Mode</b> — intuitive wizard for All-in-One, Short Clips (Reels Forge), or Multicam Sync (WhisperSync) with instant Light/Dark toggle and reactive UI scaling</sub></td>
<td width="50%"><img src="docs/screenshots/en/gui_result_timeline.png" alt="BormoStudio Result Tab: multicam sync timeline, per-camera drift metrics, transcript search, and Edit-by-Text controls"><br><sub><b>Result Timeline & Edit-by-Text</b> — visual map of synced cameras and recorder, millisecond drift metrics, semantic transcript search, manual cut/keep toggles, and one-click reel creation</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/en/gui_modules_llm.png" alt="BormoStudio AI & Modules Tab: managed isolated environments for Whisper, pyannote, Light-ASD, DeepFilterNet3, MossFormer2, Dubbing, and local GGUF LLM recommender"><br><sub><b>AI Models & Isolated Modules</b> — built-in manager for heavy ML modules (Whisper, pyannote, Light-ASD, DeepFilterNet3, MossFormer2, Dubbing) and hardware-aware GGUF model recommendations</sub></td>
<td><img src="docs/screenshots/en/gui_settings.png" alt="BormoStudio Settings Tab: Show Profiles, branding, hardware encoders, and pipeline configuration"><br><sub><b>Settings & Show Profiles</b> — save and apply per-show presets, configure hardware encoders, model directories, and mastering targets</sub></td>
</tr>
</table>

---

## 🚀 Quick Start (3 Minutes)

### Prerequisites

- **OS:** Linux, Windows 10/11, or macOS (including Apple Silicon)
- **Python:** **Python 3.12** recommended (Slint desktop GUI requires `>=3.12`; CLI supports `3.10–3.13`)
- **FFmpeg:** system install or automatic SHA-256 verified install via `bstudio setup`
- **GPU:** NVIDIA GPU (CUDA + NVENC) or Apple Silicon (MLX + VideoToolbox) recommended — **also runs on CPU-only machines**

### Step 1. Install

```bash
git clone https://github.com/Bormotoon/BormoStudio.git
cd BormoStudio

# Create a virtual environment (Python 3.12 recommended)
python3.12 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1

# Install BormoStudio with local Whisper support
pip install -e ".[whisper]"      # On Apple Silicon you can also add: pip install -e ".[mlx]"
```

> Or install directly from a release wheel on the [Releases](https://github.com/Bormotoon/BormoStudio/releases/latest) page:
> `pip install bormostudio-1.0.0-py3-none-any.whl`

### Step 2. Verify Environment & Binaries

```bash
# Verifies/downloads FFmpeg and managed binaries with SHA-256 checksums
bstudio setup

# Checks GPU, VRAM, hardware encoders, Python, and installed ML modules
bstudio doctor
```

### Step 3. Run — Pick Your Style

**Option A — Native Desktop GUI (recommended for beginners):**

```bash
bstudio-gui
```
1. Choose a mode: **All-in-One**, **Audio Only (Podcast / Interview)**, **Short Clips (Reels)**, or **Multicam Sync (WhisperSync)**.
2. Drop your shoot folder (or paste a YouTube URL).
3. Click **Start** — then inspect the timeline and open `READY/` from the **Result** tab.

**Option B — One-Button CLI ("Drop Anything"):**

```bash
# Automatically detects cameras, recorders, or a single video and runs the optimal recipe
bstudio auto /path/to/my_episode
```

### Step 4. Collect Your Deliverables

Your original files remain untouched. Everything ready for publishing or final polish appears in **`READY/`**:

```text
my_episode/
├── ... (your original raw files — untouched)
├── _studio/                  # stage caches, logs, sync reports, settings.yaml
└── READY/                    # clean, human-named deliverables
    ├── 01_Episode_Master.mp4 # finished episode (Cold Open, LUFS audio, color match, lower thirds)
    ├── 02_Master_Audio.wav   # synced 24-bit PCM master audio
    ├── 03_NLE_Projects/
    │   ├── Studio.fcpxml     # multicam project for Final Cut Pro (+ markers)
    │   ├── Studio.xml        # project for Adobe Premiere Pro (XMEML)
    │   └── Studio.otio       # universal OpenTimelineIO timeline (DaVinci Resolve, etc.)
    ├── 04_Reels/             # vertical 9:16 reels with captions, face tracking & Auto B-Roll
    ├── 05_Subtitles/         # .ass / .srt subtitles (including bilingual tracks)
    └── 06_Publish_Pack/      # YouTube SEO, chapter timestamps, article, promo posts & thumbnails
```

---

## 🎯 Popular Workflows

### 1. Multicam Podcast → Final Cut / Premiere + Master + Reels
```bash
bstudio run ./podcast_ep42 --auto-fallback
```

### 2. Audio-Only Podcast / Interview (No Video) → Transcript, Diarization, Proofread, Article, Moments & Posts
```bash
# Apply the audio-only preset (Whisper + Pyannote + LLM proofread/article + moments + publish pack)
bstudio preset apply ./audio_episode audio-only
bstudio run ./audio_episode --auto-fallback
# Or simply drop an MP3/WAV/FLAC/M4A into the Audio Only mode in bstudio-gui
```

### 3. YouTube Video → Vertical Reels, Article & SEO Pack
```bash
bstudio fetch "https://www.youtube.com/watch?v=VIDEO_ID" -o ./yt_episode
bstudio auto ./yt_episode
```

### 4. Show Profiles & Cross-Episode Host Voice Memory
```bash
# Create a reusable profile from a configured episode
bstudio profile create podcast-weekly --from ./podcast_ep42

# Enroll speaker voice prints for future episodes
bstudio profile enroll-voices podcast-weekly ./podcast_ep42

# Apply the profile to a brand-new shoot in one command
bstudio profile apply podcast-weekly ./podcast_ep43
```

### 5. Automated Watch Folder Pipeline
```bash
# Watches ./inbox, waits for file copies to settle, and processes each new episode automatically
bstudio watch ./inbox
```

### 6. Semantic Search Across an Episode Transcript
```bash
bstudio search ./podcast_ep42 "clock drift correction"
```

---

## 🔧 For Power Users

Deep technical references live in collapsible sections below so newcomers stay focused while engineers and editors have every detail on hand.

<details>
<summary><b>📋 All 17 Pipeline Stages (<code>stage_registry</code>)</b></summary>
<br>

Any stage can be selectively run (`--only`) or skipped (`--skip`) without breaking downstream stages.

| # | Stage ID | Purpose | Key Technologies / Outputs |
|---|---|---|---|
| 1 | `scan` | Media inventory, camera body grouping (QuickTime/Sony XML) & recorder detection | `ffprobe`, BWF metadata |
| 2 | `locate` | Clip ordering and rough overlap estimation | Audio fingerprints, BWF timecode, SMPTE LTC |
| 3 | `prepare` | Working audio/proxy preparation & HDR detection | `ffmpeg`, stream normalization |
| 4 | `transcribe` | Word-level speech transcription | `faster-whisper` (CTranslate2) / `mlx-whisper` |
| 5 | `sync` | Audio/video alignment and clock drift correction | Cross-correlation + piecewise drift tracking + `verify.json` |
| 6 | `timeline` | Unified master timeline & merged transcript | `voice_fill`, `term_fixes`, `transcript.json` |
| 7 | `speakers` | Per-phrase speaker attribution | `cascade-v4`: `pyannote` → `Light-ASD` → LLM (Dawid–Skene) |
| 8 | `roughcut` | Automated rough cut (pauses, retakes, slips, fillers) | Heuristics + LLM detector + `edit-overrides.json` |
| 9 | `text` | Transcript proofreading, long-form article & notes | Local LLM (`llama.cpp` / OpenAI-compatible API) |
| 10 | `reels` | High-retention clip & hook selection | LLM ranking + `custom_moments.json` |
| 11 | `reel_render` | Single-pass parallel vertical reel rendering | Face tracking, 65/35, Ken Burns, Auto B-Roll, `.ass`, SFX |
| 12 | `export` | Multicam NLE project generation | Final Cut `.fcpxml`, Premiere `XMEML`, `.otio`, 24-bit WAV |
| 13 | `program` | Full master episode assembly | Crossgate, DeepFilterNet3/MossFormer2, LUFS, Cold Open, LUT, Punch-In |
| 14 | `program_subtitles` | Full-episode captions & translation | `.srt` / `.ass`, cached translation, bilingual tracks |
| 15 | `publish_pack` | Publishing & SEO assets | YouTube SEO, chapters, promo posts, sharp thumbnails |
| 16 | `deliver` | Clean `READY/` delivery assembly | Human-named files + NLE media reference verification |
| 17 | `dub` | Optional localized AI dubbing | Isolated subprocess (`DubStage`) |

</details>

<details>
<summary><b>🏗️ Pipeline Architecture (Mermaid Diagram)</b></summary>
<br>

```mermaid
flowchart LR
    IN["📥 Raw Inputs<br/>Cameras · Recorders · YouTube"] --> SCAN["1. scan → locate → prepare"]
    SCAN --> ASR["2. transcribe<br/>Whisper / MLX"]
    SCAN --> SYNC["3. sync → timeline<br/>Clock Drift + LTC"]
    ASR --> SYNC
    SYNC --> SPK["4. speakers<br/>Cascade: pyannote → Light-ASD → LLM"]
    SPK --> RC["5. roughcut<br/>Pauses · Retakes · Edit-by-Text"]

    RC --> EXP["🎞️ export<br/>FCPXML · XMEML · OTIO"]
    RC --> PROG["🎬 program + program_subtitles<br/>Crossgate · LUFS · LUT · Cold Open"]
    RC --> REELS["📱 reels → reel_render<br/>9:16 · Face Track · B-Roll · ASS"]
    RC --> TXT["📝 text → publish_pack<br/>Article · SEO · Chapters · Thumbnails"]
    PROG --> DUB["🌐 dub (optional)<br/>Translation & AI Dubbing"]

    EXP --> DEL["📦 deliver → READY/<br/>Verified Release Folder"]
    PROG --> DEL
    REELS --> DEL
    TXT --> DEL
    DUB --> DEL
```

</details>

<details>
<summary><b>⌨️ CLI Reference (<code>bstudio</code>)</b></summary>
<br>

| Command | Purpose | Example |
|---|---|---|
| `bstudio auto <path>` | One-button Drop Anything run | `bstudio auto ./ep42` |
| `bstudio run <path>` | Full pipeline with stage & settings overrides | `bstudio run ./ep42 --skip dub --auto-fallback` |
| `bstudio plan <path>` | Dry-run execution plan & cache hit inspection | `bstudio plan ./ep42` |
| `bstudio watch <dir>` | Background Watch Folder daemon with settle gate | `bstudio watch ./inbox` |
| `bstudio setup` | SHA-256 verified binary installer (FFmpeg, etc.) | `bstudio setup` |
| `bstudio doctor` | Environment, GPU, codec & module diagnostics | `bstudio doctor` |
| `bstudio compute` | Display `MachineProfile` and VRAM/RAM resource budget | `bstudio compute` |
| `bstudio modules` | Manage isolated ML module venvs (`whisper`, `diarize`, `denoise_fast`, `mossformer`, `dub`, etc.) | `bstudio modules list` |
| `bstudio models` | Recommend & manage local GGUF LLM models | `bstudio models recommend` |
| `bstudio profile` | Show profiles & host voice memory (`list`, `create`, `apply`, `enroll-voices`) | `bstudio profile list` |
| `bstudio search <path> <q>` | Hybrid semantic transcript search (BM25 + embeddings) | `bstudio search ./ep42 "drift"` |
| `bstudio mcp` | Start built-in stdio JSON-RPC 2.0 MCP server | `bstudio mcp --root /media/projects` |
| `bstudio fetch <url>` | Download a YouTube video/episode for processing | `bstudio fetch https://youtu.be/...` |
| `bstudio batch` / `channel` | Batch-process multiple episodes or a channel | `bstudio batch ./season_02` |
| `bstudio review` / `verify` | Inspect sync drift reports & quality checks | `bstudio verify ./ep42` |
| `bstudio reel` / `preset` | Targeted reel & `.ass` caption preset management | `bstudio preset list` |
| `bstudio tune` | Auto-tune local `llama.cpp` inference parameters | `bstudio tune` |

> Full YAML settings (`settings.yaml`) and stage documentation: [docs/USAGE.md](docs/USAGE.md).

</details>

<details>
<summary><b>🖥️ Hardware Acceleration, Preflight v2 & System Requirements</b></summary>
<br>

**Supported Hardware Video Encoders (auto-detected with probe caching):**

| Platform / GPU | Encoder | Notes |
|---|---|---|
| **NVIDIA** (Linux / Windows) | `h264_nvenc` / `hevc_nvenc` | Fastest throughput; CUDA acceleration for Whisper, pyannote & Light-ASD |
| **Apple Silicon** (macOS M1–M4) | `h264_videotoolbox` / `hevc_videotoolbox` | Native hardware encode + `mlx-whisper` |
| **Intel** (iGPU / Arc) | `h264_qsv` / `hevc_qsv` | Quick Sync hardware encoding |
| **AMD** (Windows / Linux) | `h264_amf` / `h264_vaapi` | OS-native hardware acceleration |
| **Any CPU** | `libx264` / `libx265` | Automatic software fallback |

**Hardware Recommendations:**
- **Minimum (CPU-only):** 4+ cores, 16 GB RAM, 20+ GB free disk space.
- **Recommended (1–2h podcasts + reels):** NVIDIA GPU 8–12 GB VRAM (RTX 3060/4060+), 32 GB RAM, NVMe SSD.
- **Studio Production (4K multicam + local LLM + speaker cascade):** NVIDIA GPU 16–24 GB VRAM (RTX 3090/4090) or Apple Silicon 32+ GB Unified Memory.

**Preflight v2 & OOM Safety:** Before running heavy stages, BormoStudio checks free VRAM, RAM, and disk space. Passing `--auto-fallback` automatically steps down model size or offloads to CPU instead of crashing out of memory.

</details>

<details>
<summary><b>🛠️ Development, Testing & Packaging</b></summary>
<br>

```bash
# Install dev environment
pip install -e ".[dev,whisper]"

# Lint & formatting
ruff check studio tests tools

# Strict type checking (CI runs Python 3.12)
mypy studio tools

# Full test suite (1054 passed)
SLINT_BACKEND=winit-software python -m pytest -q

# Generate a synthetic test shoot for manual end-to-end testing
python tools/make_fixtures.py

# Build wheel/sdist and standalone PyInstaller binary
python -m build
pyinstaller packaging/pyinstaller/studio.spec
```

</details>

---

## 🤖 Built-in MCP Server for AI Agents

**BormoStudio** ships with a built-in **Model Context Protocol (MCP)** server (`stdio`, JSON-RPC 2.0) protected by a strict path-traversal guard. Connect it to **Claude Desktop**, **Cursor**, **Antigravity**, or any MCP-compatible client to drive your video pipeline in natural language.

<details>
<summary><b>Client Configuration & All 10 MCP Tools</b></summary>
<br>

Example MCP client configuration:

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

| Tool | Description |
|---|---|
| `studio_doctor` | Inspect system readiness, GPU, FFmpeg, and installed modules |
| `studio_scan` | Scan a shoot directory and inventory cameras/recorders |
| `studio_plan` | Build execution plan and show cached vs. pending stages |
| `studio_run` | Run the full pipeline or selected stages |
| `studio_get_transcript` | Fetch structured word/segment transcript with speaker labels |
| `studio_search` | Run hybrid semantic search across the episode transcript |
| `studio_review_cut` | Inspect and adjust rough-cut overrides (Edit-by-Text) |
| `studio_set_cameras` | Bind camera angles to speakers |
| `studio_create_reel` | Create a custom vertical reel from a chosen segment |
| `studio_get_publish_pack` | Retrieve generated YouTube SEO metadata, chapters, posts, and article |

</details>

---

## ❓ FAQ

- **Does BormoStudio require an internet connection?**
  No. Internet access is only needed once to download your chosen local models (Whisper, LLM, optional modules). After that, the entire production workflow runs 100% offline.
- **Can I run it without an NVIDIA GPU?**
  Yes. Apple Silicon Macs use `mlx-whisper` and `VideoToolbox`, Intel/AMD systems use `QSV`/`AMF`/`VAAPI`, and any CPU-only machine works via automatic fallback.
- **Will it modify or overwrite my original footage?**
  Never. Source immutability is a core invariant: original files are strictly read-only, caches stay in `_studio/`, and final outputs go to `READY/`.
- **Can I use only multicam sync (like WhisperSync) or only reels (like Reels Forge)?**
  Yes! The desktop GUI offers three modes (*All-in-One*, *Multicam Sync*, *Short Clips*), and the CLI lets you control stages with `--only` and `--skip`.
- **How do I open the project in DaVinci Resolve, Final Cut Pro, or Premiere Pro?**
  Open `READY/03_NLE_Projects/` — BormoStudio exports `.fcpxml` (Final Cut Pro & DaVinci Resolve), `.xml` (Adobe Premiere Pro XMEML), and `.otio` (OpenTimelineIO) with verified media paths and chapter/reel markers.

---

## 📚 Documentation

| Area | Documents |
|---|---|
| Usage & Releases | [Full Usage Guide (USAGE.md)](docs/USAGE.md) · [Changelog (CHANGELOG.md)](CHANGELOG.md) · [Russian README (README.ru.md)](README.ru.md) |
| Architecture & Design | [Unified Platform Plan](docs/UNIFIED_APP_PLAN.md) · [Implementation Status](docs/IMPLEMENTATION_STATUS.md) · [Project Decisions](docs/PROJECT_DECISIONS.md) |
| Licenses & Acceptance | [Third-Party Licenses](docs/THIRD_PARTY.md) · [Owner Hardware Acceptance Pack](docs/acceptance/OWNER_ACCEPTANCE_PACK.md) |
| Community | [Contributing Guide (CONTRIBUTING.md)](CONTRIBUTING.md) · [Security Policy (SECURITY.md)](SECURITY.md) · [Code of Conduct (CODE_OF_CONDUCT.md)](CODE_OF_CONDUCT.md) |

---

## 🤝 Contributing

Pull requests, bug reports, caption presets, and feature ideas are warmly welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) before getting started. All participants agree to abide by our [Code of Conduct](CODE_OF_CONDUCT.md). Please report security vulnerabilities privately following [SECURITY.md](SECURITY.md).

---

## ❤️ Support the Project

**BormoStudio** is 100% free and open source, developed and maintained in the author's spare time with no paywalled features or cloud lock-in. If BormoStudio saves you hours of syncing and editing, consider supporting its development:

[![Support BormoStudio](docs/images/donate_banner_en.png)](https://www.donationalerts.com/r/bormotoon)

Leaving a ⭐ star on GitHub also helps more creators, podcasters, and editors discover a free local alternative to cloud editing tools.

---

## 📜 License

Copyright © 2026 **Bormotoon**.

**BormoStudio** is free software: you can redistribute it and/or modify it under the terms of the [GNU General Public License v3.0 or later (`GPL-3.0-or-later`)](LICENSE). This program is distributed without any warranty.

- Code derived from [Podcast Reels Forge](https://github.com/Bormotoon/Podcast-Reels-Forge) retains its **MIT** license notice ([`studio/resources/subtitle_editor/LICENSE-Forge.txt`](studio/resources/subtitle_editor/LICENSE-Forge.txt)).
- Full third-party model, font (Oswald Bold — SIL OFL 1.1), and library licenses are listed in [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md).

*Final Cut Pro, Adobe Premiere Pro, DaVinci Resolve, YouTube, Instagram, and TikTok are trademarks of their respective owners. BormoStudio is an independent open-source project.*

---

<div align="center">

Made with ❤️ as part of **BormoFactory** for creators, podcasters, and studios who value their time and privacy.

[📦 BormoSklad (ERP)](https://github.com/Bormotoon/BormoSklad) ·
[📊 BormoStats (Analytics)](https://github.com/Bormotoon/BormoStats) ·
[🐛 Report a Bug](https://github.com/Bormotoon/BormoStudio/issues/new/choose) ·
[💬 Request a Feature](https://github.com/Bormotoon/BormoStudio/issues/new/choose) ·
[☕ Support](https://www.donationalerts.com/r/bormotoon)

</div>
