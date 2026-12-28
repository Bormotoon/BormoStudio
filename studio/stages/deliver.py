"""Final delivery stage: assemble a clean, human-named ``READY/`` output folder."""

from __future__ import annotations

import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from studio.core.project import Project, stable_fingerprint
from studio.core.settings import fingerprint_view
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput

SUBDIRS = (
    "01_Episode",
    "02_Edit_Projects",
    "03_Reels",
    "04_Texts_and_YouTube",
    "05_Thumbnails",
)


def safe_filename(text: str, *, max_bytes: int = 80, fallback: str = "item") -> str:
    """Sanitize a title into a filesystem-safe name preserving Cyrillic & Latin letters."""
    cleaned = re.sub(r"[^\w\-]+", "_", text.strip(), flags=re.UNICODE)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._-")
    if not cleaned:
        cleaned = fallback
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= max_bytes:
        return cleaned
    # Trim on a valid UTF-8 character boundary.
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip("._-")
    return truncated or fallback


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _check_file_url(raw_url: str, base_dir: Path) -> tuple[str | None, bool]:
    """Return ``(fixed_url_or_None, exists)`` for a media URL in an NLE export."""
    text = raw_url.strip()
    if not text:
        return None, True
    if text.startswith("file://"):
        parsed = urlparse(text)
        local = Path(url2pathname(unquote(parsed.path)))
        return None, local.exists()
    if "://" in text:
        return None, True
    candidate = (base_dir / text).resolve()
    if candidate.exists():
        return candidate.as_uri(), True
    return None, False


def _copy_and_verify_nle(src: Path, dst: Path) -> list[str]:
    """Copy an NLE project file (FCPXML/XMEML/OTIO) and verify all local media refs exist."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    broken: list[str] = []
    suffix = src.suffix.lower()
    if suffix in {".fcpxml", ".xml"}:
        content = src.read_text(encoding="utf-8")
        try:
            root = ET.fromstring(content)
            changed = False
            for elem in root.iter():
                if "src" in elem.attrib:
                    fixed, ok = _check_file_url(elem.attrib["src"], src.parent)
                    if fixed is not None:
                        elem.attrib["src"] = fixed
                        changed = True
                    if not ok:
                        broken.append(elem.attrib["src"])
                if elem.tag.lower().endswith("pathurl") and elem.text:
                    fixed, ok = _check_file_url(elem.text, src.parent)
                    if fixed is not None:
                        elem.text = fixed
                        changed = True
                    if not ok:
                        broken.append(elem.text.strip())
            if changed:
                dst.write_text(
                    ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n",
                    encoding="utf-8",
                )
            else:
                shutil.copy2(src, dst)
        except ET.ParseError:
            shutil.copy2(src, dst)
            broken.append(f"invalid XML in {src.name}")
    elif suffix == ".otio":
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            changed = False

            def _walk(node: Any) -> None:
                nonlocal changed
                if isinstance(node, dict):
                    if "target_url" in node and isinstance(node["target_url"], str):
                        fixed, ok = _check_file_url(node["target_url"], src.parent)
                        if fixed is not None:
                            node["target_url"] = fixed
                            changed = True
                        if not ok:
                            broken.append(node["target_url"])
                    for val in node.values():
                        _walk(val)
                elif isinstance(node, list):
                    for item in node:
                        _walk(item)

            _walk(data)
            if changed:
                dst.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
            else:
                shutil.copy2(src, dst)
        except (OSError, ValueError):
            shutil.copy2(src, dst)
            broken.append(f"invalid OTIO JSON in {src.name}")
    else:
        _link_or_copy(src, dst)
    return broken


def _deliver_dir(project: Project, settings: dict[str, Any]) -> Path:
    conf = settings.get("deliver", {})
    raw = str(conf.get("folder_name", "READY") if isinstance(conf, dict) else "READY").strip()
    target = Path(raw or "READY").expanduser()
    if target.is_absolute():
        return target
    return project.source_dir / target


def _project_label(project: Project, settings: dict[str, Any]) -> str:
    export_cfg = settings.get("export", {})
    name = str(export_cfg.get("name", "") if isinstance(export_cfg, dict) else "").strip()
    return safe_filename(name or project.source_dir.name or "Project", max_bytes=48,
                         fallback="Project")


def _clean_directory_keep_subdirs(target_dir: Path, expected_files: set[Path]) -> None:
    """Remove stale files inside ``target_dir`` that are no longer part of delivery."""
    if not target_dir.is_dir():
        return
    resolved_expected = {p.resolve() for p in expected_files}
    for path in sorted(target_dir.rglob("*"), reverse=True):
        if path.is_file() or path.is_symlink():
            if path.resolve() not in resolved_expected:
                path.unlink(missing_ok=True)
        elif path.is_dir() and path != target_dir:
            try:
                path.rmdir()
            except OSError:
                pass


class DeliverStage:
    id = "deliver"
    title = "Deliver READY folder"
    after: tuple[str, ...] = (
        "export",
        "program",
        "program_subtitles",
        "speakers",
        "reels",
        "reel_render",
        "text",
        "publish_pack",
    )
    optional_after: tuple[str, ...] = (
        "export",
        "program",
        "program_subtitles",
        "speakers",
        "reels",
        "reel_render",
        "text",
        "publish_pack",
    )
    settings_keys: tuple[str, ...] = ("deliver", "export.name")
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        return []

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        conf = settings.get("deliver", {})
        if isinstance(conf, dict) and not conf.get("enabled", True):
            return Decision.skip("delivery folder assembly is disabled")
        has_any = any(
            project.outputs.get(key)
            for key in (
                "export",
                "program",
                "program_subtitles",
                "speakers",
                "reels",
                "reel_render",
                "text",
                "publish_pack",
            )
        ) or ("timeline" in project.transcripts)
        if not has_any:
            return Decision.skip("no finished outputs to deliver yet")
        return Decision.run({})

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        from studio.core.digest import file_digest

        outputs: dict[str, list[list[Any]]] = {}
        for key in (
            "export",
            "program",
            "program_subtitles",
            "speakers",
            "reels",
            "reel_render",
            "text",
            "publish_pack",
        ):
            entries: list[list[Any]] = []
            for p in project.outputs.get(key, ()):
                if p.is_file():
                    st = p.stat()
                    entries.append([str(p), st.st_size, st.st_mtime_ns, file_digest(p)])
                else:
                    entries.append([str(p), None, None, None])
            outputs[key] = entries
        tl_path = project.transcripts.get("timeline")
        tl_entry = (
            [str(tl_path), tl_path.stat().st_size, tl_path.stat().st_mtime_ns, file_digest(tl_path)]
            if tl_path is not None and tl_path.is_file()
            else None
        )
        return stable_fingerprint(
            "deliver-v4",
            fingerprint_view("deliver", settings.get("deliver", {})),
            _project_label(project, settings),
            outputs,
            tl_entry,
        )

    def run(self, context: StageContext) -> StageOutput:
        project = context.project
        target = _deliver_dir(project, context.settings)
        target.mkdir(parents=True, exist_ok=True)
        label = _project_label(project, context.settings)
        warnings: list[str] = []
        delivered: dict[str, list[str]] = {sub: [] for sub in SUBDIRS}
        expected: set[Path] = set()

        def _place(src: Path, subdir: str, filename: str) -> Path:
            dst = target / subdir / filename
            _link_or_copy(src, dst)
            expected.add(dst)
            delivered[subdir].append(filename)
            return dst

        context.progress(0.1, "collecting episode outputs")
        # 01_Episode
        for path in project.outputs.get("program", ()):
            if path.is_file() and path.suffix.lower() == ".mp4":
                _place(path, "01_Episode", f"{label}_Master.mp4")
        for path in project.outputs.get("program_subtitles", ()):
            if path.is_file() and path.suffix.lower() == ".srt":
                _place(path, "01_Episode", f"{label}_Master.srt")
        for key, paths in project.outputs.items():
            if key.startswith("sync"):
                for path in paths:
                    if path.is_file() and path.name == "master.wav":
                        _place(path, "01_Episode", f"{label}_Audio.wav")

        context.progress(0.3, "collecting and verifying NLE projects")
        # 02_Edit_Projects
        used_nle_names: set[str] = set()
        for path in project.outputs.get("export", ()):
            if not path.is_file():
                continue
            suf = path.suffix.lower()
            stem_lower = path.stem.lower()
            if suf == ".fcpxml":
                if "multicam" in stem_lower:
                    name = f"{label}_FinalCut_Multicam.fcpxml"
                else:
                    name = f"{label}_FinalCut.fcpxml"
            elif suf == ".xml":
                if "multicam" in stem_lower:
                    name = f"{label}_Premiere_Multicam.xml"
                else:
                    name = f"{label}_Premiere.xml"
            elif suf == ".otio":
                name = f"{label}_Resolve.otio"
            else:
                continue
            if name in used_nle_names:
                name = f"{label}_{safe_filename(path.stem, max_bytes=40)}{suf}"
            used_nle_names.add(name)
            dst = target / "02_Edit_Projects" / name
            broken = _copy_and_verify_nle(path, dst)
            expected.add(dst)
            delivered["02_Edit_Projects"].append(name)
            for ref in broken:
                warnings.append(f"NLE {name} has missing media ref: {ref}")

        context.progress(0.55, "collecting reels with readable names")
        # 03_Reels
        reel_paths = [p for p in project.outputs.get("reel_render", ()) if p.is_file()]
        render_json = next((p for p in reel_paths if p.name == "render.json"), None)
        if render_json is not None:
            try:
                data = json.loads(render_json.read_text(encoding="utf-8"))
                rows = data.get("reels", []) if isinstance(data, dict) else []
            except (OSError, ValueError):
                rows = []
            used_names: set[str] = set()
            reel_dir = render_json.parent
            ok_idx = 0
            for row in rows:
                if not isinstance(row, dict) or row.get("outcome") != "ok":
                    continue
                ok_idx += 1
                raw_title = str(row.get("title") or row.get("reel_key") or f"reel_{ok_idx}")
                slug = safe_filename(raw_title, max_bytes=68, fallback=f"reel_{ok_idx}")
                stem = f"{ok_idx:02d}_{slug}"
                counter = 2
                while stem in used_names:
                    stem = f"{ok_idx:02d}_{slug}_{counter}"
                    counter += 1
                used_names.add(stem)

                video_name = str(row.get("captioned") or row.get("video") or "")
                video_src = reel_dir / video_name
                if video_src.is_file():
                    _place(video_src, "03_Reels", f"{stem}.mp4")
                cover_name = str(row.get("cover") or "")
                if cover_name and (reel_dir / cover_name).is_file():
                    _place(reel_dir / cover_name, "03_Reels", f"{stem}-cover.jpg")
                base_stem = Path(str(row.get("video") or "")).stem
                if base_stem:
                    txt_candidate = reel_dir / f"{base_stem}.txt"
                    if txt_candidate.is_file():
                        _place(txt_candidate, "03_Reels", f"{stem}.txt")
            preview_src = reel_dir / "reels-preview.mp4"
            if preview_src.is_file():
                _place(preview_src, "03_Reels", "00_All_Reels_Preview.mp4")

        context.progress(0.75, "collecting texts and thumbnails")
        # 04_Texts_and_YouTube
        for path in project.outputs.get("publish_pack", ()):
            if not path.is_file():
                continue
            if path.name == "publish_pack.md":
                _place(path, "04_Texts_and_YouTube", "YouTube_SEO_and_Chapters.md")
            elif path.name == "youtube_chapters.txt":
                _place(path, "04_Texts_and_YouTube", "YouTube_Chapters.txt")
            elif path.name == "publish_pack.json":
                _place(path, "04_Texts_and_YouTube", "Publish_Pack.json")
            elif path.parent.name == "thumbnails" and path.suffix.lower() in {".jpg", ".jpeg",
                                                                              ".png"}:
                _place(path, "05_Thumbnails", path.name)

        for path in project.outputs.get("text", ()):
            if not path.is_file():
                continue
            if path.name == "article.md":
                _place(path, "04_Texts_and_YouTube", "Article.md")
            elif path.name == "article.json":
                _place(path, "04_Texts_and_YouTube", "Article.json")
            elif path.name == "proofread.json":
                _place(path, "04_Texts_and_YouTube", "02_Proofread/transcript.proofread.json")
            elif path.name == "proofread-report.json":
                _place(path, "04_Texts_and_YouTube", "02_Proofread/proofread_report.json")
            elif path.suffix.lower() == ".srt":
                _place(path, "04_Texts_and_YouTube", "02_Proofread/transcript.proofread.srt")
            elif path.suffix.lower() == ".txt":
                _place(path, "04_Texts_and_YouTube", "02_Proofread/transcript.proofread.txt")

        for path in project.outputs.get("speakers", ()):
            if path.is_file() and path.name == "diarization.json":
                _place(path, "04_Texts_and_YouTube", "01_Whisper/diarization.json")

        for path in project.outputs.get("reels", ()):
            if not path.is_file():
                continue
            if path.name == "reels_summary.md":
                _place(path, "04_Texts_and_YouTube", "Reels_Moments.md")
            elif path.name == "moments.json":
                _place(path, "04_Texts_and_YouTube", "Reels_Moments.json")
            elif path.name == "report.json":
                _place(path, "04_Texts_and_YouTube", "Reels_Report.json")

        tl_path = project.transcripts.get("timeline")
        if tl_path is not None and tl_path.is_file():
            _place(tl_path, "04_Texts_and_YouTube", "01_Whisper/transcript.whisper.json")
            raw_srt = tl_path.with_suffix(".srt")
            if raw_srt.is_file():
                _place(raw_srt, "04_Texts_and_YouTube", "01_Whisper/transcript.whisper.srt")
            else:
                try:
                    from studio.core.transcript import Transcript, to_srt

                    dst_srt = (
                        target
                        / "04_Texts_and_YouTube"
                        / "01_Whisper"
                        / "transcript.whisper.srt"
                    )
                    dst_srt.parent.mkdir(parents=True, exist_ok=True)
                    dst_srt.write_text(to_srt(Transcript.load(tl_path)), encoding="utf-8")
                    expected.add(dst_srt)
                    delivered["04_Texts_and_YouTube"].append(
                        "01_Whisper/transcript.whisper.srt"
                    )
                except (OSError, ValueError):
                    pass

        # MANIFEST.txt
        manifest_lines = [
            f"BormoStudio Delivery — {label}",
            f"Folder: {target}",
            "",
        ]
        for sub in SUBDIRS:
            files_list = delivered[sub]
            if not files_list:
                continue
            manifest_lines.append(f"[{sub}] ({len(files_list)} file(s))")
            for fname in files_list:
                manifest_lines.append(f"  - {fname}")
            manifest_lines.append("")
        if warnings:
            manifest_lines.append("Warnings:")
            for w in warnings:
                manifest_lines.append(f"  ! {w}")
            manifest_lines.append("")

        manifest_path = target / "MANIFEST.txt"
        manifest_path.write_text("\n".join(manifest_lines), encoding="utf-8")
        expected.add(manifest_path)

        # Clean stale files from earlier runs inside READY/.
        _clean_directory_keep_subdirs(target, expected)

        report_path = context.work_dir / "stages" / "deliver" / "report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "folder": str(target),
                    "delivered": delivered,
                    "warnings": warnings,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        context.progress(1.0, "delivery folder ready")
        return StageOutput(
            (report_path,),
            {"outputs": {**project.outputs, "deliver": [report_path, manifest_path]}},
            warnings=tuple(warnings),
        )
