#!/usr/bin/env python3
# ruff: noqa: E501
"""Generate crisp SVG/PNG visual assets for BormoStudio README.

Generates:
  - docs/images/logo.svg
  - docs/images/logo.png (512x512)
  - docs/images/donate_banner_ru.png (1120x156)
  - docs/images/pipeline_infographic.png (1280x580)
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGES_DIR = ROOT / "docs" / "images"

LOGO_SVG = """<svg width="512" height="512" viewBox="0 0 512 512" fill="none" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="bg" x1="32" y1="24" x2="480" y2="488" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#1E1B4B"/>
      <stop offset="48%" stop-color="#111827"/>
      <stop offset="100%" stop-color="#0B1120"/>
    </linearGradient>
    <linearGradient id="borderGrad" x1="24" y1="24" x2="488" y2="488" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#818CF8" stop-opacity="0.85"/>
      <stop offset="50%" stop-color="#7C3AED" stop-opacity="0.55"/>
      <stop offset="100%" stop-color="#34D399" stop-opacity="0.75"/>
    </linearGradient>
    <radialGradient id="ambient" cx="0" cy="0" r="1" gradientUnits="userSpaceOnUse"
      gradientTransform="translate(256 230) rotate(90) scale(210)">
      <stop offset="0%" stop-color="#6366F1" stop-opacity="0.34"/>
      <stop offset="60%" stop-color="#7C3AED" stop-opacity="0.12"/>
      <stop offset="100%" stop-color="#0F141F" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="waveGrad" x1="96" y1="160" x2="416" y2="352" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#60A5FA"/>
      <stop offset="45%" stop-color="#6366F1"/>
      <stop offset="100%" stop-color="#A855F7"/>
    </linearGradient>
    <linearGradient id="playGrad" x1="204" y1="176" x2="342" y2="336" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#F8FAFC"/>
      <stop offset="100%" stop-color="#E0E7FF"/>
    </linearGradient>
    <linearGradient id="pulseGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#34D399"/>
      <stop offset="100%" stop-color="#10B981"/>
    </linearGradient>
    <filter id="glow" x="-20%" y="-20%" width="140%" height="140%">
      <feGaussianBlur stdDeviation="8" result="blur"/>
      <feMerge>
        <feMergeNode in="blur"/>
        <feMergeNode in="SourceGraphic"/>
      </feMerge>
    </filter>
  </defs>

  <!-- Squircle App Base -->
  <rect x="20" y="20" width="472" height="472" rx="112" fill="url(#bg)" stroke="url(#borderGrad)" stroke-width="6"/>
  <rect x="20" y="20" width="472" height="472" rx="112" fill="url(#ambient)"/>

  <!-- Subtle top sheen -->
  <path d="M132 26H380C438 26 486 74 486 132V156C392 110 120 110 26 156V132C26 74 74 26 132 26Z"
        fill="#FFFFFF" fill-opacity="0.045"/>

  <!-- Outer Cinema/Lens Ring -->
  <circle cx="256" cy="256" r="158" stroke="url(#waveGrad)" stroke-width="10" stroke-opacity="0.32" stroke-dasharray="18 14"/>
  <circle cx="256" cy="256" r="134" fill="#0F172A" fill-opacity="0.72" stroke="url(#waveGrad)" stroke-width="4.5"/>

  <!-- Synchronized Audio Waveform Bars (Left & Right) -->
  <g filter="url(#glow)">
    <!-- Left waveform -->
    <rect x="86" y="226" width="18" height="60" rx="9" fill="url(#waveGrad)"/>
    <rect x="116" y="190" width="18" height="132" rx="9" fill="url(#waveGrad)"/>
    <rect x="146" y="212" width="18" height="88" rx="9" fill="#818CF8"/>

    <!-- Right waveform -->
    <rect x="348" y="212" width="18" height="88" rx="9" fill="#A78BFA"/>
    <rect x="378" y="190" width="18" height="132" rx="9" fill="url(#waveGrad)"/>
    <rect x="408" y="226" width="18" height="60" rx="9" fill="url(#waveGrad)"/>
  </g>

  <!-- Central Play / Studio Cut Triangle -->
  <path d="M218 184.5C218 175.2 228.1 169.4 236.2 174.1L332.8 230.6C340.8 235.3 340.8 246.7 332.8 251.4L236.2 307.9C228.1 312.6 218 306.8 218 297.5V184.5Z"
        fill="url(#playGrad)" transform="translate(0, 15)"/>

  <!-- Sync Lock Timeline Track Bar at Bottom -->
  <rect x="164" y="346" width="184" height="12" rx="6" fill="#1E293B"/>
  <rect x="164" y="346" width="118" height="12" rx="6" fill="url(#pulseGrad)"/>
  <circle cx="282" cy="352" r="9" fill="#ECFDF5" stroke="#10B981" stroke-width="4"/>

  <!-- Live Sync Emerald Indicator Dot -->
  <circle cx="388" cy="124" r="14" fill="url(#pulseGrad)" filter="url(#glow)"/>
  <circle cx="388" cy="124" r="24" stroke="#34D399" stroke-opacity="0.35" stroke-width="3"/>
</svg>
"""


def render_html_to_png(html: str, out_path: Path, width: int, height: int) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tmp:
        tmp.write(html)
        tmp_path = Path(tmp.name)
    try:
        cmd = [
            "google-chrome",
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--force-device-scale-factor=2",
            "--default-background-color=00000000",
            f"--window-size={width},{height}",
            f"--screenshot={out_path}",
            tmp_path.as_uri(),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        tmp_path.unlink(missing_ok=True)


def generate_logo() -> None:
    svg_path = IMAGES_DIR / "logo.svg"
    png_path = IMAGES_DIR / "logo.png"
    svg_path.write_text(LOGO_SVG.strip() + "\n", encoding="utf-8")
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html, body {{ width: 256px; height: 256px; background: transparent; overflow: hidden; }}
svg {{ width: 256px; height: 256px; display: block; }}
</style></head><body>{LOGO_SVG}</body></html>"""
    render_html_to_png(html, png_path, 256, 256)
    print(f"Generated {svg_path.relative_to(ROOT)} and {png_path.relative_to(ROOT)}")


def generate_donate_banners() -> None:
    specs = [
        (
            "donate_banner_ru.png",
            "Поддержать BormoStudio",
            "Свободная локальная студия мультикамерного монтажа, звука и рилсов без облаков.",
            "Если проект экономит часы работы — угостите автора кофе → donationalerts.com/r/bormotoon",
            "☕ Поддержать",
        ),
        (
            "donate_banner_en.png",
            "Support BormoStudio",
            "Free local multicam editing, audio mastering & short-form reels studio — zero cloud.",
            "If it saves you hours of editing — buy the author a coffee → donationalerts.com/r/bormotoon",
            "☕ Support",
        ),
    ]
    for filename, title, subtitle, cta, btn_text in specs:
        html = f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1120px;
    height: 156px;
    background: transparent;
    font-family: "Liberation Sans", "DejaVu Sans", system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }}
  .card {{
    width: 1120px;
    height: 156px;
    border-radius: 18px;
    background: linear-gradient(135deg, #0B1120 0%, #131B33 52%, #1D153A 100%);
    border: 2.5px solid #6366F1;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 42px;
    position: relative;
    overflow: hidden;
  }}
  .glow-left {{
    position: absolute;
    left: -50px;
    bottom: -80px;
    width: 260px;
    height: 260px;
    background: radial-gradient(circle, rgba(99,102,241,0.28) 0%, rgba(99,102,241,0) 70%);
  }}
  .glow-right {{
    position: absolute;
    right: -40px;
    top: -60px;
    width: 280px;
    height: 280px;
    background: radial-gradient(circle, rgba(139,92,246,0.32) 0%, rgba(52,211,153,0.08) 45%, rgba(139,92,246,0) 72%);
  }}
  .left {{
    display: flex;
    align-items: center;
    gap: 28px;
    z-index: 1;
  }}
  .heart-wrap {{
    width: 72px;
    height: 72px;
    border-radius: 18px;
    background: rgba(99, 102, 241, 0.14);
    border: 1.5px solid rgba(129, 140, 248, 0.35);
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }}
  .title {{
    color: #F8FAFC;
    font-size: 34px;
    font-weight: 800;
    letter-spacing: -0.02em;
    line-height: 1.12;
  }}
  .subtitle {{
    color: #94A3B8;
    font-size: 16.5px;
    margin-top: 6px;
  }}
  .cta {{
    color: #34D399;
    font-size: 19px;
    font-weight: 700;
    margin-top: 6px;
  }}
  .right {{
    z-index: 1;
    flex-shrink: 0;
  }}
  .btn {{
    display: inline-flex;
    align-items: center;
    gap: 10px;
    padding: 15px 28px;
    border-radius: 14px;
    background: linear-gradient(135deg, #4F46E5 0%, #7C3AED 100%);
    color: #FFFFFF;
    font-size: 20px;
    font-weight: 700;
    border: 1.5px solid rgba(255,255,255,0.22);
    box-shadow: 0 8px 24px rgba(79,70,229,0.45);
  }}
</style>
</head>
<body>
  <div class="card">
    <div class="glow-left"></div>
    <div class="glow-right"></div>
    <div class="left">
      <div class="heart-wrap">
        <svg width="44" height="44" viewBox="0 0 64 64" fill="none">
          <defs>
            <linearGradient id="hg" x1="6" y1="8" x2="58" y2="58" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stop-color="#F97316"/>
              <stop offset="52%" stop-color="#EF4444"/>
              <stop offset="100%" stop-color="#EC4899"/>
            </linearGradient>
          </defs>
          <path d="M32 55.2C32 55.2 8 40.6 8 22.8C8 14.4 14.5 8 22.5 8C27.2 8 30.8 10.4 32 13.8C33.2 10.4 36.8 8 41.5 8C49.5 8 56 14.4 56 22.8C56 40.6 32 55.2 32 55.2Z" fill="url(#hg)"/>
        </svg>
      </div>
      <div>
        <div class="title">{title}</div>
        <div class="subtitle">{subtitle}</div>
        <div class="cta">{cta}</div>
      </div>
    </div>
    <div class="right">
      <div class="btn">{btn_text}</div>
    </div>
  </div>
</body>
</html>"""
        out = IMAGES_DIR / filename
        render_html_to_png(html, out, 1120, 156)
        print(f"Generated {out.relative_to(ROOT)}")


def generate_pipeline_infographic() -> None:
    html = """<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1280px;
    height: 600px;
    background: transparent;
    font-family: "Liberation Sans", "DejaVu Sans", system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }
  .canvas {
    width: 1280px;
    height: 600px;
    border-radius: 20px;
    background: linear-gradient(145deg, #0B1120 0%, #111827 55%, #13152A 100%);
    border: 1.5px solid #263147;
    padding: 28px 32px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    position: relative;
    overflow: hidden;
  }
  .bg-glow {
    position: absolute;
    inset: 0;
    background:
      radial-gradient(circle at 15% 20%, rgba(99,102,241,0.16), transparent 42%),
      radial-gradient(circle at 85% 80%, rgba(52,211,153,0.12), transparent 40%),
      radial-gradient(circle at 52% 50%, rgba(124,58,237,0.12), transparent 50%);
    pointer-events: none;
  }
  .header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    z-index: 1;
  }
  .header-title {
    color: #F8FAFC;
    font-size: 23px;
    font-weight: 800;
    letter-spacing: -0.02em;
  }
  .header-sub {
    color: #94A3B8;
    font-size: 13.5px;
    margin-top: 3px;
  }
  .pill {
    padding: 7px 14px;
    border-radius: 999px;
    background: rgba(52, 211, 153, 0.12);
    border: 1px solid rgba(52, 211, 153, 0.35);
    color: #34D399;
    font-size: 12.5px;
    font-weight: 700;
  }
  .flow {
    display: grid;
    grid-template-columns: 235px 28px 1fr 28px 255px;
    align-items: stretch;
    gap: 0;
    z-index: 1;
    flex: 1;
    margin: 18px 0 14px 0;
  }
  .col {
    background: rgba(20, 27, 41, 0.85);
    border: 1px solid #263147;
    border-radius: 16px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .col-in { border-color: rgba(96, 165, 250, 0.45); }
  .col-core {
    border-color: rgba(99, 102, 241, 0.55);
    background: rgba(17, 23, 42, 0.92);
  }
  .col-out { border-color: rgba(52, 211, 153, 0.5); }
  .col-label {
    font-size: 11.5px;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    display: flex;
    align-items: center;
    gap: 7px;
  }
  .lbl-in { color: #60A5FA; }
  .lbl-core { color: #A5B4FC; }
  .lbl-out { color: #34D399; }
  .item {
    background: rgba(15, 23, 42, 0.9);
    border: 1px solid #263147;
    border-radius: 11px;
    padding: 10px 12px;
  }
  .item-title {
    color: #F1F5F9;
    font-size: 13px;
    font-weight: 700;
  }
  .item-desc {
    color: #94A3B8;
    font-size: 11.5px;
    margin-top: 3px;
    line-height: 1.35;
  }
  .core-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    flex: 1;
  }
  .stage-card {
    background: linear-gradient(180deg, rgba(26,34,51,0.95) 0%, rgba(18,24,38,0.95) 100%);
    border: 1px solid #2E3B59;
    border-radius: 12px;
    padding: 12px 13px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }
  .stage-num {
    display: inline-block;
    font-size: 10.5px;
    font-weight: 800;
    padding: 2px 8px;
    border-radius: 6px;
    margin-bottom: 6px;
    width: fit-content;
  }
  .n1 { background: rgba(99,102,241,0.2); color: #818CF8; }
  .n2 { background: rgba(139,92,246,0.2); color: #C4B5FD; }
  .n3 { background: rgba(14,165,233,0.2); color: #7DD3FC; }
  .n4 { background: rgba(245,158,11,0.2); color: #FCD34D; }
  .stage-title {
    color: #F8FAFC;
    font-size: 13.5px;
    font-weight: 700;
  }
  .stage-list {
    color: #94A3B8;
    font-size: 11.5px;
    margin-top: 6px;
    line-height: 1.45;
  }
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-top: 8px;
  }
  .tag {
    font-size: 10px;
    font-weight: 700;
    color: #CBD5E1;
    background: rgba(99,102,241,0.14);
    border: 1px solid rgba(99,102,241,0.28);
    padding: 2px 7px;
    border-radius: 5px;
  }
  .arrow {
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    z-index: 1;
    padding-top: 10px;
    border-top: 1px solid rgba(38,49,71,0.85);
    color: #94A3B8;
    font-size: 12px;
  }
  .footer b { color: #E2E8F0; }
  .badges { display: flex; gap: 10px; }
  .fbadge {
    background: rgba(26,34,51,0.9);
    border: 1px solid #2E3B59;
    padding: 4px 10px;
    border-radius: 7px;
    color: #CBD5E1;
    font-size: 11px;
    font-weight: 600;
  }
</style>
</head>
<body>
  <div class="canvas">
    <div class="bg-glow"></div>
    <div class="header">
      <div>
        <div class="header-title">BormoStudio — Локальный конвейер видеопроизводства «от сырой папки до готового релиза»</div>
        <div class="header-sub">17 детерминированных стадий · кэширование по fingerprint · исходники неприкосновенны · 100% на вашем ПК</div>
      </div>
      <div class="pill">● Zero Cloud · GPU &amp; CPU</div>
    </div>

    <div class="flow">
      <!-- INPUT -->
      <div class="col col-in">
        <div class="col-label lbl-in">📥 Вход (Drop Anything)</div>
        <div class="item">
          <div class="item-title">🎥 Камеры (1–N ракурсов)</div>
          <div class="item-desc">4K/HDR (HLG/PQ), Sony XML, DJI, iPhone, веб-камеры, скринкасты</div>
        </div>
        <div class="item">
          <div class="item-title">🎙️ Рекордеры и петлички</div>
          <div class="item-desc">Zoom / Tascam / BWF WAV, мультиканальные дорожки, SMPTE LTC</div>
        </div>
        <div class="item">
          <div class="item-title">🌐 YouTube / Watch Folder</div>
          <div class="item-desc">Автозагрузка по ссылке или фоновый демон <code style="color:#93C5FD">bstudio watch</code></div>
        </div>
        <div class="item">
          <div class="item-title">🎚️ Профили шоу</div>
          <div class="item-desc">Интро/аутро, брендинг, голоса постоянных ведущих</div>
        </div>
      </div>

      <!-- ARROW 1 -->
      <div class="arrow">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
          <path d="M5 12H19M19 12L13 6M19 12L13 18" stroke="#6366F1" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>

      <!-- CORE -->
      <div class="col col-core">
        <div class="col-label lbl-core">⚙️ Локальное ядро обработки (Slint GUI · CLI · MCP Server)</div>
        <div class="core-grid">
          <div class="stage-card">
            <div>
              <span class="stage-num n1">ШАГ 1 · СКАН И СИНХРОНИЗАЦИЯ</span>
              <div class="stage-title">Точная синхронизация и коррекция дрейфа</div>
              <div class="stage-list">• Группировка камер и BWF-частей рекордера<br>• Коррекция дрейфа часов + калибровка lip-sync<br>• Авто HDR (HLG/PQ) → SDR Rec.709 &amp; Auto Shot Match</div>
            </div>
            <div class="tags"><span class="tag">scan</span><span class="tag">sync</span><span class="tag">timeline</span><span class="tag">LTC</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n2">ШАГ 2 · РЕЧЬ, СПИКЕРЫ И МОНТАЖ</span>
              <div class="stage-title">Транскрипция, каскад спикеров и черновой рез</div>
              <div class="stage-list">• faster-whisper / MLX + пословные таймкоды<br>• Каскад спикеров: pyannote → Light-ASD → LLM<br>• Удаление пауз, дублей, оговорок + Edit-by-Text</div>
            </div>
            <div class="tags"><span class="tag">transcribe</span><span class="tag">speakers</span><span class="tag">roughcut</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n3">ШАГ 3 · ЗВУК И ПРОГРАММА</span>
              <div class="stage-title">Broadcast Sound и мультикамерный мастер</div>
              <div class="stage-list">• Crossgate (подавление протечек) + DeepFilterNet3<br>• Мастеринг LUFS, цензор-бип, music ducking<br>• Cold Open тизер, punch-in зум, титры и водяной знак</div>
            </div>
            <div class="tags"><span class="tag">program</span><span class="tag">NVENC/VAAPI/VT</span><span class="tag">LUFS</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n4">ШАГ 4 · РИЛСЫ, ПУБЛИКАЦИЯ И ПЕРЕВОД</span>
              <div class="stage-title">Короткие видео, B-Roll, SEO и дубляж</div>
              <div class="stage-list">• Умная нарезка рилсов (9:16, 4:5, 1:1, 65/35)<br>• Авто B-Roll (BM25), трекинг лиц, ASS-субтитры<br>• YouTube SEO, главы, статья, обложки и AI-дубляж</div>
            </div>
            <div class="tags"><span class="tag">reels</span><span class="tag">publish_pack</span><span class="tag">dub</span></div>
          </div>
        </div>
      </div>

      <!-- ARROW 2 -->
      <div class="arrow">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
          <path d="M5 12H19M19 12L13 6M19 12L13 18" stroke="#34D399" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>

      <!-- OUTPUT -->
      <div class="col col-out">
        <div class="col-label lbl-out">📦 Выход (папка READY/)</div>
        <div class="item">
          <div class="item-title">🎞️ Проекты для NLE</div>
          <div class="item-desc">Final Cut Pro (<b>.fcpxml</b>), Premiere Pro (<b>XMEML</b>), DaVinci / <b>OTIO</b> + маркеры</div>
        </div>
        <div class="item">
          <div class="item-title">🎬 Готовый мастер-выпуск</div>
          <div class="item-desc">Собранный эпизод + Cold Open, 24-bit WAV звук, двуязычные .ass/.srt</div>
        </div>
        <div class="item">
          <div class="item-title">📱 Пакет рилсов и шортсов</div>
          <div class="item-desc">Готовые ролики с субтитрами, трекингом лиц, B-Roll и хук-SFX</div>
        </div>
        <div class="item">
          <div class="item-title">📝 Publish Pack</div>
          <div class="item-desc">Статья, вычитанный транскрипт, YouTube SEO, таймкоды глав, обложки</div>
        </div>
      </div>
    </div>

    <div class="footer">
      <div><b>Адаптивность к железу:</b> Preflight v2 (VRAM/RAM/диск) · Авто-fallback на CPU · Изолированные ML-модули</div>
      <div class="badges">
        <span class="fbadge">Slint GUI (RU / EN)</span>
        <span class="fbadge">CLI: bstudio auto</span>
        <span class="fbadge">MCP Server (10 tools)</span>
        <span class="fbadge">GPL-3.0-or-later</span>
      </div>
    </div>
  </div>
</body>
</html>"""
    out = IMAGES_DIR / "pipeline_infographic.png"
    render_html_to_png(html, out, 1280, 600)
    print(f"Generated {out.relative_to(ROOT)}")


def generate_pipeline_infographic_en() -> None:
    html = """<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1280px;
    height: 600px;
    background: transparent;
    font-family: "Liberation Sans", "DejaVu Sans", system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }
  .canvas {
    width: 1280px;
    height: 600px;
    border-radius: 20px;
    background: linear-gradient(145deg, #0B1120 0%, #111827 55%, #13152A 100%);
    border: 1.5px solid #263147;
    padding: 28px 32px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    position: relative;
    overflow: hidden;
  }
  .bg-glow {
    position: absolute;
    inset: 0;
    background:
      radial-gradient(circle at 15% 20%, rgba(99,102,241,0.16), transparent 42%),
      radial-gradient(circle at 85% 80%, rgba(52,211,153,0.12), transparent 40%),
      radial-gradient(circle at 52% 50%, rgba(124,58,237,0.12), transparent 50%);
    pointer-events: none;
  }
  .header { display: flex; justify-content: space-between; align-items: center; z-index: 1; }
  .header-title { color: #F8FAFC; font-size: 23px; font-weight: 800; letter-spacing: -0.02em; }
  .header-sub { color: #94A3B8; font-size: 13.5px; margin-top: 3px; }
  .pill {
    padding: 7px 14px; border-radius: 999px;
    background: rgba(52, 211, 153, 0.12); border: 1px solid rgba(52, 211, 153, 0.35);
    color: #34D399; font-size: 12.5px; font-weight: 700;
  }
  .flow {
    display: grid; grid-template-columns: 235px 28px 1fr 28px 255px;
    align-items: stretch; z-index: 1; flex: 1; margin: 18px 0 14px 0;
  }
  .col {
    background: rgba(20, 27, 41, 0.85); border: 1px solid #263147;
    border-radius: 16px; padding: 16px; display: flex; flex-direction: column; gap: 10px;
  }
  .col-in { border-color: rgba(96, 165, 250, 0.45); }
  .col-core { border-color: rgba(99, 102, 241, 0.55); background: rgba(17, 23, 42, 0.92); }
  .col-out { border-color: rgba(52, 211, 153, 0.5); }
  .col-label {
    font-size: 11.5px; font-weight: 800; text-transform: uppercase;
    letter-spacing: 0.08em; display: flex; align-items: center; gap: 7px;
  }
  .lbl-in { color: #60A5FA; }
  .lbl-core { color: #A5B4FC; }
  .lbl-out { color: #34D399; }
  .item {
    background: rgba(15, 23, 42, 0.9); border: 1px solid #263147;
    border-radius: 11px; padding: 10px 12px;
  }
  .item-title { color: #F1F5F9; font-size: 13px; font-weight: 700; }
  .item-desc { color: #94A3B8; font-size: 11.5px; margin-top: 3px; line-height: 1.35; }
  .core-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; flex: 1; }
  .stage-card {
    background: linear-gradient(180deg, rgba(26,34,51,0.95) 0%, rgba(18,24,38,0.95) 100%);
    border: 1px solid #2E3B59; border-radius: 12px; padding: 12px 13px;
    display: flex; flex-direction: column; justify-content: space-between;
  }
  .stage-num {
    display: inline-block; font-size: 10.5px; font-weight: 800;
    padding: 2px 8px; border-radius: 6px; margin-bottom: 6px; width: fit-content;
  }
  .n1 { background: rgba(99,102,241,0.2); color: #818CF8; }
  .n2 { background: rgba(139,92,246,0.2); color: #C4B5FD; }
  .n3 { background: rgba(14,165,233,0.2); color: #7DD3FC; }
  .n4 { background: rgba(245,158,11,0.2); color: #FCD34D; }
  .stage-title { color: #F8FAFC; font-size: 13.5px; font-weight: 700; }
  .stage-list { color: #94A3B8; font-size: 11.5px; margin-top: 6px; line-height: 1.45; }
  .tags { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .tag {
    font-size: 10px; font-weight: 700; color: #CBD5E1;
    background: rgba(99,102,241,0.14); border: 1px solid rgba(99,102,241,0.28);
    padding: 2px 7px; border-radius: 5px;
  }
  .arrow { display: flex; align-items: center; justify-content: center; }
  .footer {
    display: flex; justify-content: space-between; align-items: center; z-index: 1;
    padding-top: 10px; border-top: 1px solid rgba(38,49,71,0.85); color: #94A3B8; font-size: 12px;
  }
  .footer b { color: #E2E8F0; }
  .badges { display: flex; gap: 10px; }
  .fbadge {
    background: rgba(26,34,51,0.9); border: 1px solid #2E3B59;
    padding: 4px 10px; border-radius: 7px; color: #CBD5E1; font-size: 11px; font-weight: 600;
  }
</style>
</head>
<body>
  <div class="canvas">
    <div class="bg-glow"></div>
    <div class="header">
      <div>
        <div class="header-title">BormoStudio — Local End-to-End Video Production Pipeline (Raw Folder → Ready Release)</div>
        <div class="header-sub">17 deterministic stages · fingerprint caching · source files untouched · 100% on your machine</div>
      </div>
      <div class="pill">● Zero Cloud · GPU &amp; CPU</div>
    </div>

    <div class="flow">
      <div class="col col-in">
        <div class="col-label lbl-in">📥 Input (Drop Anything)</div>
        <div class="item">
          <div class="item-title">🎥 Cameras (1–N angles)</div>
          <div class="item-desc">4K/HDR (HLG/PQ), Sony XML, DJI, iPhone, webcams, screencasts</div>
        </div>
        <div class="item">
          <div class="item-title">🎙️ Recorders &amp; Lavaliers</div>
          <div class="item-desc">Zoom / Tascam / BWF WAV, multitrack lanes, SMPTE LTC timecode</div>
        </div>
        <div class="item">
          <div class="item-title">🌐 YouTube / Watch Folder</div>
          <div class="item-desc">URL fetch or background daemon <code style="color:#93C5FD">bstudio watch</code></div>
        </div>
        <div class="item">
          <div class="item-title">🎚️ Show Profiles</div>
          <div class="item-desc">Intro/outro branding &amp; cross-episode host voice memory</div>
        </div>
      </div>

      <div class="arrow">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
          <path d="M5 12H19M19 12L13 6M19 12L13 18" stroke="#6366F1" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>

      <div class="col col-core">
        <div class="col-label lbl-core">⚙️ Local Processing Core (Slint GUI · CLI · MCP Server)</div>
        <div class="core-grid">
          <div class="stage-card">
            <div>
              <span class="stage-num n1">STAGE 1 · SCAN &amp; SYNC</span>
              <div class="stage-title">Precision Sync &amp; Clock Drift Correction</div>
              <div class="stage-list">• Auto camera-body grouping &amp; BWF take stitching<br>• Clock drift repair + per-camera lip-sync offset<br>• Auto HDR (HLG/PQ) → SDR Rec.709 &amp; Auto Shot Match</div>
            </div>
            <div class="tags"><span class="tag">scan</span><span class="tag">sync</span><span class="tag">timeline</span><span class="tag">LTC</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n2">STAGE 2 · SPEECH, SPEAKERS &amp; CUT</span>
              <div class="stage-title">Transcription, Speaker Cascade &amp; Rough Cut</div>
              <div class="stage-list">• faster-whisper / MLX with word-level timestamps<br>• Cascade: pyannote → Light-ASD → LLM (Dawid–Skene)<br>• Silence, retake &amp; filler removal + Edit-by-Text</div>
            </div>
            <div class="tags"><span class="tag">transcribe</span><span class="tag">speakers</span><span class="tag">roughcut</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n3">STAGE 3 · SOUND &amp; MASTER</span>
              <div class="stage-title">Broadcast Sound &amp; Multicam Program</div>
              <div class="stage-list">• Multitrack Crossgate bleed gate + DeepFilterNet3<br>• LUFS mastering, censor beep, sidechain music ducking<br>• Cold Open teaser, punch-in zoom, lower thirds &amp; logo</div>
            </div>
            <div class="tags"><span class="tag">program</span><span class="tag">NVENC/VAAPI/VT</span><span class="tag">LUFS</span></div>
          </div>

          <div class="stage-card">
            <div>
              <span class="stage-num n4">STAGE 4 · REELS, SEO &amp; DUBBING</span>
              <div class="stage-title">Short-Form Reels, Auto B-Roll &amp; Localization</div>
              <div class="stage-list">• Smart vertical reels (9:16, 4:5, 1:1, 65/35 split)<br>• Contextual Auto B-Roll (BM25), face track, ASS captions<br>• YouTube SEO, chapters, article, thumbnails &amp; AI dub</div>
            </div>
            <div class="tags"><span class="tag">reels</span><span class="tag">publish_pack</span><span class="tag">dub</span></div>
          </div>
        </div>
      </div>

      <div class="arrow">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
          <path d="M5 12H19M19 12L13 6M19 12L13 18" stroke="#34D399" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>

      <div class="col col-out">
        <div class="col-label lbl-out">📦 Output (READY/ Folder)</div>
        <div class="item">
          <div class="item-title">🎞️ NLE Projects</div>
          <div class="item-desc">Final Cut Pro (<b>.fcpxml</b>), Premiere Pro (<b>XMEML</b>), DaVinci / <b>OTIO</b> + markers</div>
        </div>
        <div class="item">
          <div class="item-title">🎬 Master Episode</div>
          <div class="item-desc">Full edit + Cold Open, 24-bit PCM WAV audio, bilingual .ass/.srt</div>
        </div>
        <div class="item">
          <div class="item-title">📱 Vertical Reels Pack</div>
          <div class="item-desc">Ready-to-post Shorts/Reels with captions, face tracking, B-Roll &amp; SFX</div>
        </div>
        <div class="item">
          <div class="item-title">📝 Publish Pack</div>
          <div class="item-desc">Article, cleaned transcript, YouTube SEO, chapter timestamps, thumbnails</div>
        </div>
      </div>
    </div>

    <div class="footer">
      <div><b>Hardware-Aware:</b> Preflight v2 (VRAM/RAM/Disk) · Auto CPU Fallback · Isolated ML Module Envs</div>
      <div class="badges">
        <span class="fbadge">Slint GUI (EN / RU)</span>
        <span class="fbadge">CLI: bstudio auto</span>
        <span class="fbadge">MCP Server (10 tools)</span>
        <span class="fbadge">GPL-3.0-or-later</span>
      </div>
    </div>
  </div>
</body>
</html>"""
    out = IMAGES_DIR / "pipeline_infographic_en.png"
    render_html_to_png(html, out, 1280, 600)
    print(f"Generated {out.relative_to(ROOT)}")


def main() -> None:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    generate_logo()
    generate_donate_banners()
    generate_pipeline_infographic()
    generate_pipeline_infographic_en()


if __name__ == "__main__":
    main()
