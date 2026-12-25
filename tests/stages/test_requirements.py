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
