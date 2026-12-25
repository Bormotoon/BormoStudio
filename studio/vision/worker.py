"""Vision-only subprocess executed by the managed module interpreter."""

import argparse
import json
from pathlib import Path


def resolve_vision_device(requested: str) -> str:
    """Resolve ``auto`` / ``mps`` / ``cuda`` / ``cpu`` for the vision worker."""
    import logging

    req = (requested or "auto").strip().lower()
    if req == "cpu":
        return "cpu"
    try:
        import torch  # type: ignore[import-not-found]
    except ImportError:
        if req != "cpu":
            logging.getLogger(__name__).warning(
                "PyTorch unavailable; falling back from %r to cpu", req
            )
        return "cpu"
    has_cuda = bool(torch.cuda.is_available())
    mps_backend = getattr(getattr(torch, "backends", None), "mps", None)
    has_mps = bool(mps_backend is not None and mps_backend.is_available())
    if req == "auto":
        if has_cuda:
            return "cuda"
        if has_mps:
            return "mps"
        return "cpu"
    if req == "mps":
        if has_mps:
            return "mps"
        logging.getLogger(__name__).warning("MPS unavailable; falling back to cpu")
        return "cpu"
    if req == "cuda":
        if has_cuda:
            return "cuda"
        logging.getLogger(__name__).warning("CUDA unavailable; falling back to cpu")
        return "cpu"
    return "cpu"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    request = json.loads(args.request.read_text(encoding="utf-8"))
    from studio.modules.models import ModelManager
    from studio.vision.face_track import TrackingSettings, analyze_clip, build_framing_filter

    manager = ModelManager()
    if not manager.installed("yunet"):
        raise ValueError("verified YuNet model is missing; install it through models install")
    settings = TrackingSettings(
        device=resolve_vision_device(str(request.get("device", "auto"))),
        active_speaker=request["active_speaker"] and manager.installed("light-asd"),
        min_face_size=int(request.get("min_face_size", 40)),
        follow=bool(request.get("follow", True)),
        layout=str(request.get("layout", "speaker")),
        switch=str(request.get("switch", "cut")),
        faceless=str(request.get("faceless", "fit")),
    )
    if request.get("mode") == "camera_evidence":
        from studio.vision.camera_evidence import window_evidence

        evidence = window_evidence(
            Path(request["video"]),
            [(float(start), float(end)) for start, end in request["windows"]],
            settings,
        )
        args.result.write_text(json.dumps(evidence), encoding="utf-8")
        return
    if request.get("mode") == "camera_evidence_batch":
        from studio.vision.camera_evidence import window_evidence

        batch_out = {}
        for item in request.get("items", ()):
            key = str(item.get("id", item["video"]))
            batch_out[key] = window_evidence(
                Path(item["video"]),
                [(float(start), float(end)) for start, end in item["windows"]],
                settings,
            )
        args.result.write_text(json.dumps({"items": batch_out}), encoding="utf-8")
        return
    if request.get("mode") == "track_batch":
        batch_results = {}
        for item in request.get("items", ()):
            key = str(item.get("id", item["video"]))
            item_w = int(item.get("width", request.get("width", 1080)))
            item_h = int(item.get("height", request.get("height", 1920)))
            plan = analyze_clip(
                Path(item["video"]),
                float(item.get("start", 0.0)),
                float(item["duration"]),
                settings,
                out_w=item_w,
                out_h=item_h,
            )
            batch_results[key] = {
                "filter": None
                if plan is None
                else build_framing_filter(plan, out_w=item_w, out_h=item_h),
                "active_speaker_available": settings.active_speaker,
                "face_rate": None if plan is None else plan.rate,
                "plan": None if plan is None else plan.as_dict(),
            }
        args.result.write_text(json.dumps({"items": batch_results}), encoding="utf-8")
        return
    plan = analyze_clip(
        Path(request["video"]),
        0,
        request["duration"],
        settings,
        out_w=request["width"],
        out_h=request["height"],
    )
    value = {
        "filter": None
        if plan is None
        else build_framing_filter(plan, out_w=request["width"], out_h=request["height"]),
        "active_speaker_available": settings.active_speaker,
        # Share of samples with a followed face, for the face-ratio filter.
        "face_rate": None if plan is None else plan.rate,
        "plan": None if plan is None else plan.as_dict(),
    }
    args.result.write_text(json.dumps(value), encoding="utf-8")


if __name__ == "__main__":
    main()
