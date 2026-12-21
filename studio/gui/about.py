"""About and third-party license attribution dialog for BormoStudio."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

CREDITS_HTML = """
<h2>BormoStudio</h2>
<p>Licensed under <b>GPL-3.0-or-later</b> (see <code>LICENSE</code>).</p>
<h3>Third-party components and model attributions</h3>
<ul>
  <li><b>Podcast Reels Forge</b> (subtitle editor, prompts, presets):
      MIT License — Podcast Reels Forge Contributors
      (<code>subtitle_editor/LICENSE-Forge.txt</code>).</li>
  <li><b>WeSpeaker ResNet34</b> (speaker embeddings used by pyannote pipeline):
      <b>CC BY 4.0</b> attribution.</li>
  <li><b>Light-ASD</b> (<code>Junhua-Liao/Light-ASD</code>, active-speaker detection):
      MIT License — Copyright (c) 2023 Liao Junhua.</li>
  <li><b>Gemma 4 GGUF</b> (<code>ggml-org/gemma-4-*-GGUF</code>, downloaded on demand):
      Apache License 2.0.</li>
  <li><b>Whisper</b> (CTranslate2 / MLX) and <b>pyannote.audio</b>: MIT License.</li>
  <li><b>YuNet</b> (OpenCV Zoo): MIT License.</li>
  <li><b>Caption fonts</b> (Montserrat, Oswald, Unbounded, Russo One,
      Press Start 2P, Rubik Mono One): <b>SIL Open Font License 1.1</b>.</li>
  <li><b>PyQt6</b>: GPL v3; <b>Qt 6</b>: LGPL v3; <b>NumPy</b>: BSD-3-Clause;
      <b>PyYAML</b> &amp; <b>platformdirs</b>: MIT.</li>
</ul>
<p>Full inventory: <code>docs/THIRD_PARTY.md</code>.</p>
"""


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About BormoStudio")
        self.resize(560, 420)
        view = QTextBrowser(self)
        view.setOpenExternalLinks(True)
        view.setHtml(CREDITS_HTML)
        view.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.addWidget(view)
        layout.addWidget(buttons)
