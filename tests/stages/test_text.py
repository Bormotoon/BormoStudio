import json
from pathlib import Path

import studio.stages.text as text
from studio.core.project import Project
from studio.core.timeline import TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.text import TextStage, faithfulness_report, is_correction_safe


class FakeProvider:
    def __init__(self, responses: list[str]) -> None:
        self.responses = responses

    def complete(self, prompt: str, *, grammar: str | None = None) -> str:
        return self.responses.pop(0)


def _transcript(path: Path) -> Transcript:
    return Transcript(
        path,
        "ru",
        3.0,
        [Segment(0.0, 3.0, (Word("privet", 0.0, 1.0), Word("mir", 1.0, 3.0)))],
        time_domain=TimeDomain.TIMELINE,
    )


def test_text_stage_proofreads_and_writes_article(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    project = Project(tmp_path, tmp_path / "_studio")
    transcript_path = project.work_dir / "stages" / "timeline" / "transcript.json"
    transcript_path.parent.mkdir(parents=True)
    _transcript(tmp_path / "audio.wav").save(transcript_path)
    project.transcripts["timeline"] = transcript_path
    provider = FakeProvider([
        json.dumps({"segments": [{"id": 0, "text": "Privet, mir."}]}),
        "## Greeting\n\nPrivet, mir.",
    ])
    monkeypatch.setattr(text, "LlamaProvider", lambda *args: provider)
    settings = {"text": {"proofread": True, "article": True, "model": "fake"}}

    output = TextStage().run(StageContext(project, settings, project.work_dir))

    proofread = Transcript.load(project.work_dir / "stages" / "text" / "proofread.json")
    assert proofread.segments[0].text == "Privet, mir."
    assert proofread.segments[0].words[0].text == "Privet,"
    assert proofread.segments[0].raw_words is not None
    assert "## Greeting" in (project.work_dir / "stages" / "text" / "article.md").read_text()
    assert len(output.artifacts) == 5


def test_text_guardrails_reject_content_changes() -> None:
    assert is_correction_safe("hello world", "Hello, world.")
    assert not is_correction_safe("hello world", "Hello world and goodbye everyone.")
    assert not faithfulness_report("source words", "unrelated invented vocabulary") ["ok"]


def test_faithfulness_report_stems_russian_case_forms() -> None:
    source = "Мы обсуждаем автоматическую синхронизацию подкастов и программу монтажа."
    edited = "Мы обсуждаем автоматическую синхронизацию подкаста и программы монтажа."
    report = faithfulness_report(source, edited)
    assert report["ok"] is True
    assert report["novel_word_ratio"] == 0.0


def test_parallel_proofread_and_article_preserve_order(tmp_path: Path) -> None:
    import time

    from studio.stages.text import build_article, proofread_transcript

    pad = "alpha " * 60
    segs = [
        Segment(
            float(i * 10),
            float(i * 10 + 5),
            (Word(f"word{i} {pad}".strip(), float(i * 10), float(i * 10 + 5)),),
        )
        for i in range(3)
    ]
    tx = Transcript(tmp_path / "a.wav", "en", 30.0, segs)

    class _OrderedProvider:
        def complete(self, prompt: str, **_kwargs: object) -> str:
            if "segments_json" in prompt or '"id":' in prompt:
                for idx in range(3):
                    if f"word{idx}" in prompt:
                        time.sleep(0.02 * (3 - idx))
                        return json.dumps({
                            "segments": [{"id": idx, "text": f"Word{idx} {pad}".strip() + "."}]
                        })
            for idx in range(3):
                if f"word{idx}" in prompt:
                    time.sleep(0.02 * (3 - idx))
                    return f"## Section {idx}\n\nword{idx} {pad}".strip()
            return "## Default\n\ntext"

    provider = _OrderedProvider()
    corrected, _rep = proofread_transcript(
        tx, provider,  # type: ignore[arg-type]
        {"prompt_language": "en", "max_chars_chunk": 500, "min_similarity": 0.5, "model": "fake"},
        parallel=3,
    )
    assert [s.text.split()[0] for s in corrected.segments] == ["Word0", "Word1", "Word2"]

    sections, _art_rep = build_article(
        tx, provider,  # type: ignore[arg-type]
        {
            "prompt_language": "en",
            "article_max_chars_chunk": 500,
            "article_chunk_seconds": 1.0,
            "model": "fake",
        },
        parallel=3,
    )
    assert [s.title for s in sections] == ["Section 0", "Section 1", "Section 2"]