#!/bin/bash
# render slides.html ?s=1..10 -> graphics/NN.png (1200x1200)
set -e
cd "$1"
for i in $(seq 1 10); do
  google-chrome --headless=new --disable-gpu --hide-scrollbars --virtual-time-budget=8000 \
    --window-size=1200,1400 --screenshot=graphics/raw_$i.png "file://$PWD/slides.html?s=$i" >/dev/null 2>&1
done
PYTHON_BIN="${ART_PYTHON:-python3}"
"$PYTHON_BIN" -I - "$PWD/graphics" <<'PY'
import sys
from pathlib import Path
from PIL import Image
g = Path(sys.argv[1])
names = ["01_hook","02_material","03_first_try","04_culprit","05_repair","06_text_first","07_llm","08_clocks","09_result","10_fcp"]
for i, n in enumerate(names, 1):
    raw = g / f"raw_{i}.png"
    Image.open(raw).convert("RGB").crop((0, 0, 1200, 1200)).save(g / f"{n}.png")
    raw.unlink()
print("ok")
PY
