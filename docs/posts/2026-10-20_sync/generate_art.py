#!/usr/bin/env python3
"""ЮН — обложка поста про синхрон BormoStudio.

Модель, LoRA, стиль и негатив — из комплекта PedObraz (docs/vk/launch_2026-09-29/generate_art.py),
здесь только свои сюжеты. Запуск из корня PedObraz, вне app.slice:
    systemd-run --user --slice=ml.slice --unit=bstudio-art --collect -p MemoryMax=20G \\
      --working-directory=/home/borm/VibeCoding/PedObraz \\
      .venv/bin/python -u /srv/storage/docs/BormoStudio/docs/posts/2026-10-20_sync/generate_art.py
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent
PEDOBRAZ = Path("/home/borm/VibeCoding/PedObraz")
_spec = importlib.util.spec_from_file_location("kit", PEDOBRAZ / "docs/vk/launch_2026-09-29/generate_art.py")
kit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kit)
kit.OUT, kit.SOURCE = OUT, OUT / "source"  # после отбора: generations/<дата>/ (прод) и generations/<дата>/rejected/

CONCEPTS = {
    "studio": "upper body, wearing big studio headphones, video editing desk, monitors with audio waveforms, "
              "confident grin, sharp teeth" + kit.NEON,
    "clapper": "upper body, holding film clapperboard, headphones around neck, audio waveforms on screen behind, "
               "proud smirk, sharp teeth" + kit.NEON,
}


def main() -> int:
    import torch
    from diffusers import StableDiffusionXLPipeline

    from stable_diffusion.cover_generate import _local_files_only_for_single_file
    from stable_diffusion.lora.train_lora_sdxl import apply_lora

    pipe = StableDiffusionXLPipeline.from_single_file(
        str(kit.MODEL), torch_dtype=torch.bfloat16, use_safetensors=True,
        local_files_only=_local_files_only_for_single_file(),
    ).to("cuda")
    pipe.set_progress_bar_config(disable=True)
    apply_lora(pipe.unet, kit.LORA)
    print("model + lora loaded", flush=True)
    log: list = []
    for n, (concept, prompt) in enumerate(CONCEPTS.items()):
        kit._gen(pipe, concept, prompt, 1024, 1024, 10200 + n * 10, log)
    (OUT / "generation.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
