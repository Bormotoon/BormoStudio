import json
import subprocess
from pathlib import Path

import pytest

from studio.core.audio_spans import Span, detect_silence, unknown_sound_spans, word_gaps
from studio.core.project import ArtifactStatus, Project, StageManifest, describe_artifact
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.retake_models import RetakeSettings
from studio.stages.roughcut import build_edit_list, review_cut


def test_roughcut_trims_head_tail_and_long_pause_but_marks_fillers() -> None:
    transcript = Transcript(
        Path("audio.wav"),
        "en",
        10,
        [
            Segment(1, 2, (Word("hello", 1, 2),)),
            Segment(5, 6, (Word("um", 5, 5.2), Word("world", 5.3, 6))),
        ],
    )
    edit = build_edit_list(
        transcript,
        mode="cut",
        minimum_pause_s=1,
        keep_pause_s=0.4,
        edge_pad_s=0.2,
    )
    assert [cut.reason for cut in edit.cuts] == ["head", "pause", "tail"]
    assert edit.markers[0].kind == "filler"
    assert all(end > start for start, end in edit.keep)


def test_audible_word_gap_is_not_cut() -> None:
    transcript = Transcript(Path("audio.wav"), "en", 5, [
        Segment(0, 5, (Word("before", 0, 1), Word("after", 4, 5))),
    ])
    options = dict(mode="cut", minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2)
    assert not build_edit_list(transcript, silence=[], **options).cuts
    partial = build_edit_list(transcript, silence=[Span(1, 2)], **options)
    assert not partial.cuts
    quiet = build_edit_list(transcript, silence=[Span(1, 4)], **options)
    assert [cut.reason for cut in quiet.cuts] == ["pause"]


def test_silence_gate_preserves_audible_untranscribed_audio(tmp_path: Path) -> None:
    source = tmp_path / "sound.wav"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=4", "-af", "volume=enable='between(t,1,3)':volume=0",
        str(source),
    ], check=True)
    spans = detect_silence(source, duration_s=4)
    assert len(spans) == 1
    assert 0.9 < spans[0].start_s < 1.1
    assert 2.9 < spans[0].end_s < 3.1


def test_retake_removes_failed_attempts_without_cutting_words() -> None:
    words = [Word(token, start + index * 0.2, start + index * 0.2 + 0.15)
             for start in (0, 3, 6)
             for index, token in enumerate("one two three four five".split())]
    transcript = Transcript(Path("audio.wav"), "en", 7, [Segment(0, 7, tuple(words))])
    edit = build_edit_list(
        transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2,
        silence=[], retakes=RetakeSettings(detect_retakes=True),
    )
    assert [(cut.start, cut.end) for cut in edit.cuts if cut.reason == "retake"] == [(0, 6)]
    assert edit.keep == ((6, 7),)
    assert not any(word.start < cut.end < word.end for word in words for cut in edit.cuts)


def test_review_rejects_cut_without_invalidating_detector_manifest(tmp_path: Path) -> None:
    project = Project(tmp_path, tmp_path / "_studio")
    transcript = Transcript(Path("audio.wav"), "en", 5, [
        Segment(0, 5, (Word("before", 0, 1), Word("after", 4, 5))),
    ])
    transcript_path = project.work_dir / "transcript.json"
    transcript.save(transcript_path)
    project.transcripts["timeline"] = transcript_path
    edit = build_edit_list(
        transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2,
        silence=[Span(1, 4)],
    )
    edit_path = project.work_dir / "stages" / "roughcut" / "edit.json"
    edit.save(edit_path)
    project.outputs["roughcut"] = [edit_path]
    manifest_path = project.work_dir / "manifests" / "roughcut.json"
    StageManifest("roughcut", "original-fingerprint", {},
                  [describe_artifact(project.work_dir, edit_path)],
                  ArtifactStatus.OK, "test").save(manifest_path)
    review_cut(project, edit.cuts[0].id, accepted=False)
    data = json.loads(edit_path.read_text())
    assert data["keep"] == [{"start": 0, "end": 5, "camera_id": None}]
    assert not data["cuts"][0]["accepted"]
    assert StageManifest.load(manifest_path).reusable(project.work_dir, "original-fingerprint")
    assert json.loads((project.work_dir / "edit-overrides.json").read_text()) == {
        edit.cuts[0].id: False,
    }
    review_cut(project, edit.cuts[0].id, accepted=True)
    assert json.loads(edit_path.read_text())["cuts"][0]["accepted"]


def test_overlapping_words_cannot_create_false_pause_or_boundary_cut() -> None:
    words = [Word("long", 0, 5), Word("short", 1, 2), Word("next", 4, 6)]
    assert word_gaps(words, minimum_s=1) == []
    edit = build_edit_list(
        Transcript(Path("audio.wav"), "en", 6, [Segment(0, 6, tuple(words))]),
        mode="cut", minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2,
    )
    assert not edit.cuts


def test_unknown_sounds_exclude_silence_words_and_absent_source() -> None:
    words = [Word("speech", 2, 3)]
    assert unknown_sound_spans(
        words, [Span(1, 1.5), Span(3, 4)], duration_s=6,
        coverage=Span(1, 5),
    ) == [Span(1.5, 2), Span(4, 5)]
    transcript = Transcript(Path("audio.wav"), "en", 6, [Segment(2, 3, tuple(words))])
    edit = build_edit_list(
        transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4,
        edge_pad_s=0.2, silence=[Span(1, 1.5), Span(3, 4)], audio_coverage=Span(1, 5),
        head_tail_sound="keep",
    )
    assert [marker.at for marker in edit.markers] == [1.5, 4]
    assert not edit.cuts


def test_empty_transcript_preserves_unrecognized_audio() -> None:
    edit = build_edit_list(
        Transcript(Path("audio.wav"), "en", 5, []), mode="cut",
        minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2, silence=[],
    )
    assert edit.keep == ((0, 5),)
    assert edit.markers[0].kind == "unknown-sound"


def _noisy_head(sound: str = "cut"):
    words = [Word("Здравствуйте,", 186.3, 186.9), Word("коллеги.", 187.0, 187.6),
             Word("Начнём.", 190.0, 190.5)]
    transcript = Transcript(Path("audio.wav"), "ru", 200, [Segment(186.3, 190.5, tuple(words))])
    # Preparation: steps and handling noise louder than -40 dB among silences.
    silence = [Span(0, 20), Span(22, 60), Span(61, 120), Span(121.5, 179), Span(187.6, 190)]
    return build_edit_list(
        transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4, edge_pad_s=0.2,
        silence=silence, head_tail_sound=sound,
    )


def test_noisy_head_before_first_word_is_cut_with_lower_confidence() -> None:
    edit = _noisy_head()
    head = next(cut for cut in edit.cuts if cut.reason == "head")
    assert head.start == 0.0 and head.end == pytest.approx(186.1)
    assert head.confidence == 0.7 and head.accepted
    assert "186.3 s" in head.note and "fragment" in head.note
    sounds = [marker.at for marker in edit.markers if marker.kind == "unknown-sound"]
    assert sounds and all(at < 186.3 for at in sounds[:3])  # markers stay for listening
    assert edit.keep[0][0] == pytest.approx(186.1)


def test_suggested_head_is_not_applied() -> None:
    head = next(cut for cut in _noisy_head("suggest").cuts if cut.reason == "head")
    assert not head.accepted
    assert not any(cut.reason == "head" for cut in _noisy_head("keep").cuts)


def test_inner_unknown_sound_pause_is_not_cut() -> None:
    edit = _noisy_head()
    assert not any(cut.reason == "pause" and cut.start < 190 < cut.end for cut in edit.cuts)


def test_quiet_head_keeps_full_confidence() -> None:
    transcript = Transcript(Path("audio.wav"), "ru", 20, [
        Segment(5, 6, (Word("Привет.", 5, 6),))])
    edit = build_edit_list(transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4,
                           edge_pad_s=0.2, silence=[Span(0, 5), Span(6, 20)])
    head = next(cut for cut in edit.cuts if cut.reason == "head")
    assert head.confidence == 1.0 and head.end == pytest.approx(4.8)


def test_suspect_word_does_not_end_the_head() -> None:
    words = [Word("По", 14.8, 15.0, 0.1), Word("новой,", 141.7, 142.0)]
    transcript = Transcript(Path("audio.wav"), "ru", 150, [Segment(14.8, 142, tuple(words))])
    edit = build_edit_list(transcript, mode="cut", minimum_pause_s=1, keep_pause_s=0.4,
                           edge_pad_s=0.2, silence=[Span(0, 14), Span(16, 140)])
    head = next(cut for cut in edit.cuts if cut.reason == "head")
    assert head.end == pytest.approx(141.5)


def test_apply_cut_overrides_fuzzy_window_fallback() -> None:
    from studio.stages.roughcut import Cut, EditList, apply_cut_overrides

    cut = Cut(start=10.1, end=12.0, reason="filler", confidence=0.9, note="um")
    edit = EditList("cut", ((0.0, 20.0),), (cut,), ())
    hints = [{"reason": "filler", "start": 10.0, "end": 12.15, "accepted": False}]
    updated = apply_cut_overrides(edit, 20.0, {}, tolerance_s=0.25, hints=hints)
    assert updated.cuts[0].accepted is False

    far_hints = [{"reason": "filler", "start": 11.0, "end": 13.0, "accepted": False}]
    kept = apply_cut_overrides(edit, 20.0, {}, tolerance_s=0.25, hints=far_hints)
    assert kept.cuts[0].accepted is True


def test_quick_roughcut_options_cut_pauses_fillers_and_disable_mode() -> None:
    words = [
        Word("Hello", 0.0, 0.5),
        Word("um", 0.6, 0.9),
        Word("world", 3.5, 4.0),
        Word("ээ", 4.2, 4.5),
        Word("done", 4.6, 5.0),
    ]
    transcript = Transcript(Path("audio.wav"), "ru", 5.2, [Segment(0.0, 5.0, words)])

    # cut_pauses=False skips the 2.6s gap, while cut_fillers=True cuts "um" and "ээ"
    edit = build_edit_list(
        transcript,
        mode="disable",
        minimum_pause_s=1.0,
        keep_pause_s=0.4,
        edge_pad_s=0.2,
        cut_pauses=False,
        cut_fillers=True,
        silence=None,
    )
    assert edit.mode == "disable"
    reasons = [cut.reason for cut in edit.cuts]
    assert "pause" not in reasons
    assert reasons.count("filler") == 2
    assert edit.keep != ((0.0, 5.2),)
