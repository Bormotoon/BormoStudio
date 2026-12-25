"""Tests for third-party licensing hygiene, attributions, and packaging contents."""

from __future__ import annotations

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[2]


def test_bignoodle_font_is_removed() -> None:
    font_dir = ROOT / "studio" / "resources" / "fonts"
    assert not (font_dir / "bignoodletoooblique.ttf").exists()
    assert (font_dir / "OswaldBold.ttf").is_file()


def test_packaging_includes_licenses_and_excludes_legacy() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    license_files = pyproject["project"]["license-files"]
    assert "LICENSE" in license_files
    assert "docs/THIRD_PARTY.md" in license_files

    packages = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "studio*" in packages
    assert not any("legacy" in entry for entry in packages)

    spec_text = (ROOT / "packaging" / "pyinstaller" / "studio.spec").read_text(encoding="utf-8")
    assert 'root / "LICENSE"' in spec_text
    assert 'root / "docs" / "THIRD_PARTY.md"' in spec_text
    assert "legacy" not in spec_text


def test_third_party_doc_has_no_open_verify_or_unknown_entries() -> None:
    text = (ROOT / "docs" / "THIRD_PARTY.md").read_text(encoding="utf-8")
    lower = text.lower()
    assert "unknown" not in lower
    assert "**verify**" not in lower
    assert "bignoodletoooblique.ttf` has no license file" in text
    assert "Apache 2.0" in text
    assert "Light-ASD" in text and "MIT" in text


def test_pyproject_excludes_legacy_and_docs_posts() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    packages = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    assert packages == ["studio*"]
    assert not any("legacy" in p or "docs" in p for p in packages)
