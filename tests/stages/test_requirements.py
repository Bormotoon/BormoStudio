from pathlib import Path

from studio.stages.base import Requirement
from studio.stages.requirements import missing_requirements


def test_missing_requirements_name_install_targets(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BSTUDIO_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setattr("studio.modules.manager.user_data_path", lambda name: tmp_path)
    found = missing_requirements([
        Requirement("binary", "definitely-not-a-binary-uvf", "test"),
        Requirement("binary", "definitely-not-a-binary-uvf", "duplicate"),
        Requirement("package", "json", "stdlib is present"),
        Requirement("module", "vision", "tracking", optional=True),
        Requirement("model", "yunet", "faces"),
        Requirement("llama", "local", "external endpoints are not probed"),
    ], {})
    assert [(item.kind, item.install) for item in found] == [
        ("binary", None), ("module", ("module", "vision")), ("model", ("model", "yunet")),
    ]
    assert found[1].optional
    managed = missing_requirements(
        [Requirement("llama", "local", "text")],
        {"llm": {"managed": True, "executable": "python3", "model_path": "/missing.gguf"}},
    )
    assert managed[0].install == ("model", "gguf-gemma-4-e4b-it-q4")


def test_reel_render_requires_light_asd_when_active_speaker_enabled() -> None:
    from studio.modules.models import ModelManager
    from studio.stages.reel_render import ReelRenderStage

    reqs_on = ReelRenderStage().requirements(
        {"reels": {"tracking": True, "active_speaker": True}}
    )
    light_asd_reqs = [r for r in reqs_on if r.kind == "model" and r.value == "light-asd"]
    assert light_asd_reqs and light_asd_reqs[0].optional
    known_models = ModelManager().names()
    for req in reqs_on:
        if req.kind == "model":
            assert req.value in known_models

    reqs_off = ReelRenderStage().requirements(
        {"reels": {"tracking": True, "active_speaker": False}}
    )
    assert not any(r.kind == "model" and r.value == "light-asd" for r in reqs_off)
