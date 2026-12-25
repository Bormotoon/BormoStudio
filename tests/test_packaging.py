import ast
from importlib.resources import files
from pathlib import Path

from studio.app import main, packaged_resources

ROOT = Path(__file__).resolve().parents[1]


def test_packaged_resources_exist() -> None:
    resources = packaged_resources()
    assert all(resources)


def test_resource_directories_are_importable() -> None:
    root = files("studio.resources")
    assert root.joinpath("prompts", "en", "article_default.txt").is_file()
    assert root.joinpath("fonts", "licenses", "OFL-montserrat.txt").is_file()
    assert root.joinpath("subtitle_editor", "assets", "editor.js").is_file()
    # Forge's MIT notice travels with the code taken from it.
    assert root.joinpath("subtitle_editor", "LICENSE-Forge.txt").is_file()
    assert root.joinpath("presets", "roughcut-balanced.yaml").is_file()


def test_resource_smoke_command(capsys) -> None:  # type: ignore[no-untyped-def]
    assert main(["--check-resources"]) == 0
    assert "resources: OK" in capsys.readouterr().out


def test_pyinstaller_spec_datas_exist_and_no_pyqt() -> None:
    spec_path = ROOT / "packaging" / "pyinstaller" / "studio.spec"
    spec_text = spec_path.read_text(encoding="utf-8")
    assert "PyQt6" not in spec_text
    assert "studio/gui" not in spec_text
    assert "studio.gui" not in spec_text
    assert "slint" in spec_text
    assert "studio/slint_gui/ui" in spec_text

    # Evaluate the static datas list by executing the spec header with a dummy Analysis.
    tree = ast.parse(spec_text)
    analysis_calls = [
        node for node in ast.walk(tree)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Analysis"
        )
    ]
    assert analysis_calls, "studio.spec must call Analysis(...)"
    captured: dict[str, object] = {}

    def _fake_analysis(*_args: object, **kwargs: object) -> object:
        import types

        captured.update(kwargs)
        return types.SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

    namespace: dict[str, object] = {
        "SPEC": str(spec_path),
        "Analysis": _fake_analysis,
        "PYZ": lambda *_a, **_k: object(),
        "EXE": lambda *_a, **_k: object(),
    }
    exec(compile(spec_text, str(spec_path), "exec"), namespace)
    datas = captured.get("datas")
    assert isinstance(datas, list) and datas
    for src, _dst in datas:
        assert Path(str(src)).exists(), f"missing PyInstaller data source: {src}"


def test_no_pyqt_or_old_gui_references_in_studio() -> None:
    for py_file in (ROOT / "studio").rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "PyQt6" not in text, f"PyQt6 reference in {py_file}"
        assert "studio/gui" not in text, f"studio/gui reference in {py_file}"
        assert "studio.gui." not in text, f"studio.gui reference in {py_file}"


def test_subtitle_editor_is_standalone_and_clean() -> None:
    import re

    ed_dir = ROOT / "studio" / "resources" / "subtitle_editor"
    html = (ed_dir / "subtitles.html").read_text(encoding="utf-8")
    css = (ed_dir / "assets" / "editor.css").read_text(encoding="utf-8")
    js = (ed_dir / "assets" / "editor.js").read_text(encoding="utf-8")
    presets = (ed_dir / "assets" / "subtitle-presets.js").read_text(encoding="utf-8")

    for name, content in (
        ("subtitles.html", html),
        ("editor.css", css),
        ("editor.js", js),
        ("presets", presets),
    ):
        assert "bignoodletoooblique" not in content.lower(), f"removed font in {name}"
        assert "fonts.googleapis.com" not in content, f"external font CDN in {name}"
    dead_refs = (
        "index.html", "transcribe.html", "analyze.html", "cut.html",
        "settings.html", "logs.html", "app.css", "app.js",
    )
    for dead_ref in dead_refs:
        assert dead_ref not in html, f"dead Forge reference {dead_ref} in subtitles.html"
    assert "btnEditorNewTab" not in html

    used_tokens = set(re.findall(r"var\((--md-[a-z0-9-]+)", css + html))
    defined_tokens = set(re.findall(r"(--md-[a-z0-9-]+)\s*:", css))
    missing = used_tokens - defined_tokens
    assert not missing, f"undefined CSS tokens in subtitle_editor: {sorted(missing)}"

    # Every fontPath declared in subtitle-presets.js must exist in studio/resources/fonts/
    # and editor.js must map assets/fonts/ -> ../fonts/ relative to subtitles.html.
    assert "../fonts/" in js and "fonts\\/" in js
    fonts_dir = ROOT / "studio" / "resources" / "fonts"
    font_paths = set(re.findall(r'"fontPath"\s*:\s*"([^"]+)"', presets))
    assert font_paths, "subtitle-presets.js must declare fontPath entries"
    for fp in sorted(font_paths):
        font_name = Path(fp).name
        assert (fonts_dir / font_name).is_file(), f"missing packaged font {font_name} for {fp}"
