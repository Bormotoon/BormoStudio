"""Minimal stdlib JSON-RPC 2.0 / MCP stdio server for BormoStudio."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from studio.core.capabilities import inspect_compute
from studio.core.project import Project
from studio.core.recipes import detect_recipe
from studio.core.semantic_search import search_transcript
from studio.core.settings import load_settings
from studio.core.transcript import Transcript
from studio.slint_gui.result_timeline import add_custom_moment, toggle_cut_override
from studio.stages.planner import build_plan
from studio.stages.worker import stage_registry

PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "studio_doctor",
        "description": "Report system compute, GPU, and ffmpeg capabilities.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "studio_scan",
        "description": "Detect media recipe for a source folder inside the allowed root.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "studio_plan",
        "description": "Return the stage execution plan for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
    {
        "name": "studio_run",
        "description": "Validate and return runnable stages for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "stages": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["project"],
        },
    },
    {
        "name": "studio_get_transcript",
        "description": "Read transcript segments within an optional [start_s, end_s] range.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "start_s": {"type": "number"},
                "end_s": {"type": "number"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "studio_search",
        "description": "Search a project transcript semantically (BM25 + stemming fallback).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
            },
            "required": ["project", "query"],
        },
    },
    {
        "name": "studio_review_cut",
        "description": "Accept or reject a manual cut range in _studio/edit-overrides.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "start_s": {"type": "number"},
                "end_s": {"type": "number"},
                "cut": {"type": "boolean"},
                "reason": {"type": "string"},
            },
            "required": ["project", "start_s", "end_s", "cut"],
        },
    },
    {
        "name": "studio_set_cameras",
        "description": "Update speaker-to-camera mapping on a project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "mapping": {"type": "object"},
            },
            "required": ["project", "mapping"],
        },
    },
    {
        "name": "studio_create_reel",
        "description": "Add a custom reel moment to _studio/custom_moments.json.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "start_s": {"type": "number"},
                "end_s": {"type": "number"},
                "title": {"type": "string"},
                "hook": {"type": "string"},
            },
            "required": ["project", "start_s", "end_s"],
        },
    },
    {
        "name": "studio_get_publish_pack",
        "description": "Return publish_pack.json contents and READY/ file listing if present.",
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string"}},
            "required": ["project"],
        },
    },
]


class McpServer:
    """Stateful MCP JSON-RPC 2.0 handler confined to a single allowed ``root`` directory."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _safe_path(self, raw: str) -> Path:
        candidate = Path(raw)
        resolved = (candidate if candidate.is_absolute() else self.root / candidate).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PermissionError(f"path escapes allowed root: {raw}") from exc
        return resolved

    def _load_project(self, raw: str) -> Project:
        path = self._safe_path(raw)
        work_dir = path if (path / "project.json").is_file() else path / "_studio"
        proj_file = work_dir / "project.json"
        if not proj_file.is_file():
            raise FileNotFoundError(f"project.json not found in {work_dir}")
        return Project.load(proj_file)

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        req_id = message.get("id")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}

        if req_id is None and method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                return self._ok(req_id, {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "bormostudio-mcp", "version": "1.0.0"},
                })
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS_SPEC})
            if method == "resources/list":
                resources: list[dict[str, str]] = []
                for fname, mime in (
                    ("project.json", "application/json"),
                    ("MANIFEST.txt", "text/plain"),
                    ("publish_pack.md", "text/markdown"),
                ):
                    for found in sorted(self.root.rglob(fname)):
                        if found.is_file():
                            rel = found.relative_to(self.root).as_posix()
                            resources.append({
                                "uri": f"file://{rel}",
                                "name": rel,
                                "mimeType": mime,
                            })
                return self._ok(req_id, {"resources": resources})
            if method == "resources/read":
                uri = str(params.get("uri") or "")
                raw_rel = uri.removeprefix("file://").lstrip("/")
                target = self._safe_path(raw_rel)
                if not target.is_file():
                    return self._error(req_id, -32002, f"resource not found: {uri}")
                mime = (
                    "application/json" if target.suffix == ".json"
                    else "text/markdown" if target.suffix == ".md"
                    else "text/plain"
                )
                return self._ok(req_id, {
                    "contents": [{
                        "uri": uri,
                        "mimeType": mime,
                        "text": target.read_text(encoding="utf-8", errors="replace"),
                    }]
                })
            if method == "tools/call":
                name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    arguments = {}
                try:
                    result = self.call_tool(name, arguments)
                    return self._ok(req_id, {
                        "content": [{"type": "text", "text": json.dumps(
                            result, ensure_ascii=False, indent=2
                        )}],
                        "isError": False,
                    })
                except (PermissionError, FileNotFoundError, ValueError, KeyError) as exc:
                    return self._ok(req_id, {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    })
            return self._error(req_id, -32601, f"method not found: {method}")
        except Exception as exc:
            return self._error(req_id, -32000, str(exc))

    def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "studio_doctor":
            return inspect_compute()
        if name == "studio_scan":
            path = self._safe_path(str(args["path"]))
            return detect_recipe([path]).to_dict()
        if name == "studio_plan":
            project = self._load_project(str(args["project"]))
            settings = load_settings([project.work_dir / "settings.yaml"]).to_dict()
            plan = build_plan(stage_registry().values(), project, settings)
            return {
                "revision": plan.revision,
                "stages": [
                    {
                        "id": s.stage_id,
                        "decision": s.decision.kind.value,
                        "reason": s.decision.reason,
                        "reuse": s.will_reuse,
                    }
                    for s in plan.stages
                ],
            }
        if name == "studio_run":
            from studio.stages.runner import run_stage_process

            project = self._load_project(str(args["project"]))
            requested = [str(s) for s in (args.get("stages") or [])]
            dry_run = bool(args.get("dry_run", False))
            settings_path = project.work_dir / "settings.yaml"
            settings = load_settings([settings_path]).to_dict()
            registry = stage_registry()
            plan = build_plan(registry.values(), project, settings)
            selected = [
                s for s in plan.stages
                if (not requested or s.stage_id in requested) and s.decision.kind.value == "run"
            ]
            if dry_run:
                return {
                    "project": str(project.work_dir),
                    "dry_run": True,
                    "runnable_stages": [s.stage_id for s in selected],
                }
            executed: list[dict[str, Any]] = []
            for item in selected:
                res = run_stage_process(
                    item.stage_id,
                    project.work_dir / "project.json",
                    settings_path,
                    item.fingerprint,
                    effective_settings=settings,
                )
                executed.append({
                    "stage": item.stage_id,
                    "status": res.manifest.status.value,
                    "artifacts": [str(a.path) for a in res.manifest.artifacts],
                })
                project = Project.load(project.work_dir / "project.json")
            return {
                "project": str(project.work_dir),
                "dry_run": False,
                "executed": executed,
                "outputs": {k: [str(p) for p in v] for k, v in project.outputs.items()},
            }
        if name == "studio_get_transcript":
            project = self._load_project(str(args["project"]))
            tl_path = project.transcripts.get("edited") or project.transcripts.get("timeline")
            if tl_path is None or not tl_path.is_file():
                raise FileNotFoundError("transcript not found")
            transcript = Transcript.load(tl_path)
            start_s = float(args.get("start_s", 0.0))
            end_s = float(args.get("end_s", transcript.duration))
            segs = [
                {"start_s": s.start, "end_s": s.end, "text": s.text}
                for s in transcript.segments
                if s.end >= start_s and s.start <= end_s
            ]
            return {"duration_s": transcript.duration, "segments": segs}
        if name == "studio_search":
            project = self._load_project(str(args["project"]))
            tl_path = project.transcripts.get("edited") or project.transcripts.get("timeline")
            if tl_path is None or not tl_path.is_file():
                raise FileNotFoundError("transcript not found")
            transcript = Transcript.load(tl_path)
            hits = search_transcript(
                transcript,
                str(args["query"]),
                top_k=max(1, int(args.get("top_k", 10))),
            )
            return [
                {
                    "index": h.index,
                    "start_s": h.start_s,
                    "end_s": h.end_s,
                    "text": h.text,
                    "score": h.score,
                    "method": h.method,
                }
                for h in hits
            ]
        if name == "studio_review_cut":
            project = self._load_project(str(args["project"]))
            target = toggle_cut_override(
                project.work_dir,
                float(args["start_s"]),
                float(args["end_s"]),
                cut=bool(args["cut"]),
                reason=str(args.get("reason", "mcp")),
            )
            return {"updated": str(target)}
        if name == "studio_set_cameras":
            project = self._load_project(str(args["project"]))
            mapping = args.get("mapping")
            if not isinstance(mapping, dict):
                raise ValueError("mapping must be an object")
            clean = {str(k): str(v) for k, v in mapping.items()}
            updated = Project(
                source_dir=project.source_dir,
                work_dir=project.work_dir,
                assets=project.assets,
                placements=project.placements,
                audio_warp_maps=project.audio_warp_maps,
                transcripts=project.transcripts,
                outputs=project.outputs,
                speaker_cameras=clean,
            )
            updated.save(project.work_dir / "project.json")
            return {"speaker_cameras": clean}
        if name == "studio_create_reel":
            project = self._load_project(str(args["project"]))
            target = add_custom_moment(
                project.work_dir,
                float(args["start_s"]),
                float(args["end_s"]),
                str(args.get("title", "")),
                hook=str(args.get("hook", "")),
            )
            return {"updated": str(target)}
        if name == "studio_get_publish_pack":
            from studio.core.project import find_project_artifact

            project = self._load_project(str(args["project"]))
            pub_file = find_project_artifact(project, "publish_pack", "publish_pack.json")
            pack: dict[str, Any] = {}
            if pub_file is not None:
                pack = json.loads(pub_file.read_text(encoding="utf-8"))
            ready_dir = project.source_dir / "READY"
            files = (
                sorted(str(p.relative_to(ready_dir)) for p in ready_dir.rglob("*") if p.is_file())
                if ready_dir.is_dir()
                else []
            )
            return {"publish_pack": pack, "ready_files": files}
        raise ValueError(f"unknown tool: {name}")

    @staticmethod
    def _ok(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def serve_stdio(
    root: Path,
    *,
    inp: TextIO | None = None,
    out: TextIO | None = None,
) -> int:
    """Serve newline-delimited JSON-RPC 2.0 MCP messages over stdio."""
    reader = inp if inp is not None else sys.stdin
    writer = out if out is not None else sys.stdout
    server = McpServer(root)
    for line in reader:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            resp: dict[str, Any] | None = server._error(None, -32700, f"parse error: {exc}")
        else:
            if not isinstance(message, dict):
                resp = server._error(None, -32600, "invalid request")
            else:
                resp = server.handle_request(message)
        if resp is not None:
            writer.write(json.dumps(resp, ensure_ascii=False) + "\n")
            writer.flush()
    return 0
