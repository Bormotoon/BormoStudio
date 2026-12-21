"""Tests for third-party licensing hygiene, attributions, and packaging contents."""

from __future__ import annotations

from pathlib import Path

import tomllib
from PyQt6.QtWidgets import QApplication

from studio.gui.about import CREDITS_HTML, AboutDialog
from studio.gui.modules import ModulesPage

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


def test_about_dialog_has_required_attributions() -> None:
    _app = QApplication.instance() or QApplication([])
    dialog = AboutDialog()
    assert "GPL-3.0-or-later" in CREDITS_HTML
    assert "WeSpeaker" in CREDITS_HTML and "CC BY 4.0" in CREDITS_HTML
    assert "Podcast Reels Forge" in CREDITS_HTML and "MIT" in CREDITS_HTML
    assert "Light-ASD" in CREDITS_HTML and "Liao Junhua" in CREDITS_HTML
    assert "Gemma 4" in CREDITS_HTML and "Apache License 2.0" in CREDITS_HTML
    assert "SIL Open Font License 1.1" in CREDITS_HTML
    dialog.close()


def test_modules_page_shows_model_license_link() -> None:
    _app = QApplication.instance() or QApplication([])
    page = ModulesPage()
    index = page.model.findData("gguf-gemma-4-e4b-it-q4")
    assert index >= 0
    page.model.setCurrentIndex(index)
    text = page.license_label.text()
    assert "Apache 2.0" in text
    assert "https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF" in text
    asd_index = page.model.findData("light-asd")
    assert asd_index >= 0
    page.model.setCurrentIndex(asd_index)
    assert "MIT" in page.license_label.text()
    assert "Junhua-Liao/Light-ASD" in page.license_label.text()
    yunet_index = page.model.findData("yunet")
    assert yunet_index >= 0
    page.model.setCurrentIndex(yunet_index)
    assert "MIT" in page.license_label.text()
    page.close()
