"""Publish review-program captions separately from the clean master."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from studio.core.project import Project, stable_fingerprint
from studio.core.subtitles import edit_path, load_edits, to_ass
from studio.core.transcript import Segment, Transcript, to_srt
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput
from studio.stages.reel_render import _digest, burn_subtitles


class ProgramSubtitlesStage:
    id = "program_subtitles"
    title = "Review master captions"
    after: tuple[str, ...] = ("program",)
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = ("program.burn_subtitles", "program.subtitle_translate_to")
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        prog = settings.get("program") or {}
        if prog.get("burn_subtitles", False) and str(prog.get("encoder", "auto")).lower() not in {
            "cpu", "libx264", "videotoolbox",
        }:
            return GpuUse.NVENC
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        return []

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        if not settings.get("program", {}).get("burn_subtitles", False):
            return Decision.skip("program captions are disabled")
        if not project.outputs.get("program") or not project.transcripts.get("edited"):
            return Decision.blocked(
                "review master and edited transcript are required", "run program"
            )
        return Decision.run()

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        paths = [*project.outputs.get("program", []), edit_path(project.work_dir, "program")]
        if project.transcripts.get("edited"):
            paths.append(project.transcripts["edited"])
        tr_to = str((settings.get("program") or {}).get("subtitle_translate_to", "") or "").strip()
        return stable_fingerprint(
            "program-captions-v2",
            tr_to,
            [(str(path), _digest(path, project.work_dir)) for path in paths if path.is_file()],
        )

    def run(self, context: StageContext) -> StageOutput:
        transcript = Transcript.load(context.project.transcripts["edited"])
        cues, style = load_edits(context.project.work_dir, "program", transcript)
        directory = context.work_dir / "stages" / self.id
        directory.mkdir(parents=True, exist_ok=True)
        ass, srt, video = (
            directory / name for name in ("program.ass", "program.srt", "program-captioned.mp4")
        )
        ass.write_text(to_ass(cues, style), encoding="utf-8")
        local = Transcript(
            transcript.source_audio,
            transcript.language,
            transcript.duration,
            [Segment(cue.start, cue.end, text_override=cue.text) for cue in cues],
        )
        srt.write_text(to_srt(local), encoding="utf-8")
        burn_subtitles(context.project.outputs["program"][0], ass, video)
        extra_artifacts: list[Path] = []
        tr_to = str(
            (context.settings.get("program") or {}).get("subtitle_translate_to", "") or ""
        ).strip()
        if tr_to and cues:
            from studio.core.translate import SourceCue, make_llm_translator, translate_cues

            src_cues = [
                SourceCue(idx, float(c.start), float(c.end), c.text)
                for idx, c in enumerate(cues, 1)
            ]
            translated = translate_cues(
                src_cues,
                tr_to,
                translator=make_llm_translator(context.settings, context.project.work_dir),
                cache_path=context.project.work_dir / "cache" / "translations.json",
            )
            tr_local = Transcript(
                transcript.source_audio,
                tr_to,
                transcript.duration,
                [
                    Segment(tc.start_s, tc.end_s, text_override=tc.translated)
                    for tc in translated
                ],
            )
            tr_srt = directory / f"program.{tr_to}.srt"
            tr_srt.write_text(to_srt(tr_local), encoding="utf-8")
            extra_artifacts.append(tr_srt)
        artifacts: tuple[Path, ...] = (video, srt, ass, *extra_artifacts)
        return StageOutput(
            artifacts,
            {
                "outputs": {
                    **context.project.outputs,
                    self.id: list(artifacts),
                }
            },
        )
