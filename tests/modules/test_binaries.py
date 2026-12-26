"""Tests for T18: Zero-CLI binary installer (SHA-256 + traversal guard) and GGUF recommender."""

from __future__ import annotations

import hashlib
import io
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from studio.modules.binaries import (
    BinarySpec,
    download_and_install_binary,
    recommend_gguf_for_hardware,
)


def _serve_bytes(data: bytes, path_name: str) -> tuple[HTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path != f"/{path_name}":
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/{path_name}"


def test_download_install_tar_gz_and_sha_mismatch(tmp_path: Path) -> None:
    payload = b"#!/bin/sh\necho ok\n"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("pkg/bin/llama-server")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    archive_bytes = buf.getvalue()
    sha = hashlib.sha256(archive_bytes).hexdigest()

    server, url = _serve_bytes(archive_bytes, "llama.tar.gz")
    try:
        spec = BinarySpec(
            name="llama-server",
            platform_key="linux-x86_64",
            version="test",
            url=url,
            sha256=sha,
            executable_name="llama-server",
        )
        installed = download_and_install_binary(spec, dest_dir=tmp_path / "bin")
        assert installed.is_file()
        assert installed.read_bytes() == payload
        assert installed.stat().st_mode & 0o100

        bad_spec = BinarySpec(
            name="llama-server",
            platform_key="linux-x86_64",
            version="test",
            url=url,
            sha256="0" * 64,
            executable_name="llama-server",
        )
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            download_and_install_binary(bad_spec, dest_dir=tmp_path / "bin_bad")
        assert not (tmp_path / "bin_bad" / "llama-server").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_zip_slip_rejected(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil/llama-server", b"bad")
    archive_bytes = buf.getvalue()
    sha = hashlib.sha256(archive_bytes).hexdigest()
    server, url = _serve_bytes(archive_bytes, "evil.zip")
    try:
        spec = BinarySpec(
            name="llama-server",
            platform_key="linux-x86_64",
            version="test",
            url=url,
            sha256=sha,
            executable_name="llama-server",
        )
        with pytest.raises(ValueError, match="unsafe archive member"):
            download_and_install_binary(spec, dest_dir=tmp_path / "bin")
    finally:
        server.shutdown()
        server.server_close()


def test_recommend_gguf_all_tiers() -> None:
    assert recommend_gguf_for_hardware(4.0)["tier"] == "compact"
    assert recommend_gguf_for_hardware(10.0)["tier"] == "balanced"
    assert recommend_gguf_for_hardware(16.0)["tier"] == "quality"
    assert recommend_gguf_for_hardware(24.0)["tier"] == "studio"
