"""Local loopback HTTP server bridging the WebView UI and Python audio/TTS core."""

from __future__ import annotations

import base64
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
import uuid

from core.audio_io import (
    SUPPORTED_FORMATS,
    encode_wav_bytes,
    extract_waveform_peaks,
    parse_batch_file,
    read_audio,
    read_wav_bytes,
    write_audio,
)
from core.config import (
    DEFAULT_VOICES,
    DIALECT_PROFILES,
    INLINE_TAGS,
    VOICEDESIGN_ARCHETYPES,
    ConfigStore,
    sanitize_filename,
)
from core.dsp import apply_dsp, format_warnings, measure_lufs
from core.tts_client import TTSError, build_tts_request_body, synthesize, test_connection


def resolve_web_dir() -> Path:
    """Resolve bundled web assets path for both dev and PyInstaller frozen modes."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "web"
        if candidate.is_dir():
            return candidate
    return Path(__file__).resolve().parent / "web"


class ClipStore:
    """Bounded in-memory + temp-dir store for raw, preview, uploaded, and local audio clips."""

    def __init__(self, temp_dir: Path, max_entries: int = 80) -> None:
        self.temp_dir = temp_dir
        self.max_entries = max_entries
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def _evict_if_needed_locked(self) -> None:
        while len(self._entries) > self.max_entries:
            _old_id, entry = self._entries.popitem(last=False)
            for key in ("temp_file", "preview_wav_path"):
                p = entry.get(key)
                if p:
                    try:
                        Path(p).unlink(missing_ok=True)
                    except OSError:
                        pass

    def _store_wav_entry(
        self,
        audio,
        sr: int,
        wav_bytes: bytes,
        name_hint: str,
        kind: str,
    ) -> tuple[str, dict[str, Any]]:
        peaks = extract_waveform_peaks(audio)
        channels = 1 if audio.ndim == 1 else int(audio.shape[1])
        duration = round(audio.shape[0] / float(sr), 3) if sr else 0.0
        lufs = measure_lufs(audio, sr)
        clip_id = f"{kind}_{uuid.uuid4().hex[:12]}"
        wav_path = self.temp_dir / f"{clip_id}.wav"
        wav_path.write_bytes(wav_bytes)
        safe_stem = sanitize_filename(name_hint)
        entry = {
            "clip_id": clip_id,
            "kind": kind,
            "filename": f"{safe_stem}.wav",
            "stem": safe_stem,
            "source_path": str(wav_path),
            "temp_file": str(wav_path),
            "preview_wav_path": str(wav_path),
            "meta": {
                "format": "wav",
                "sample_rate": sr,
                "channels": channels,
                "frames": int(audio.shape[0]),
                "duration": duration,
                "file_size": len(wav_bytes),
                "lufs": lufs,
            },
            "peaks": peaks,
        }
        with self._lock:
            self._entries[clip_id] = entry
            self._evict_if_needed_locked()
        return clip_id, entry

    def put_raw_wav(self, wav_bytes: bytes, name_hint: str = "tts") -> tuple[str, dict[str, Any]]:
        audio, sr = read_wav_bytes(wav_bytes)
        return self._store_wav_entry(audio, sr, wav_bytes, name_hint, kind="raw")

    def put_processed_wav(self, audio, sr: int, stem: str, kind: str = "preview") -> tuple[str, dict[str, Any]]:
        wav_bytes = encode_wav_bytes(audio, sr)
        return self._store_wav_entry(audio, sr, wav_bytes, stem, kind=kind)

    def register_local_file(self, path: str | Path, is_temp: bool = False, display_name: str | None = None) -> dict[str, Any]:
        p = Path(path)
        audio, sr, meta = read_audio(p)
        peaks = extract_waveform_peaks(audio)
        clip_id = f"file_{uuid.uuid4().hex[:12]}"
        fname = display_name or p.name
        stem = sanitize_filename(Path(fname).stem)

        preview_path = None
        if meta.get("format") == "wav" and not meta.get("truncated"):
            preview_path = str(p)
        else:
            preview_path = str(self.temp_dir / f"{clip_id}_preview.wav")
            Path(preview_path).write_bytes(encode_wav_bytes(audio, sr))

        entry = {
            "clip_id": clip_id,
            "kind": "upload" if is_temp else "local",
            "filename": fname,
            "stem": stem,
            "source_path": str(p),
            "temp_file": str(p) if is_temp else None,
            "preview_wav_path": preview_path,
            "meta": meta,
            "peaks": peaks,
        }
        with self._lock:
            self._entries[clip_id] = entry
            self._evict_if_needed_locked()
        return entry

    def get(self, clip_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._entries.get(clip_id)
            if entry is not None:
                self._entries.move_to_end(clip_id)
            return entry

    def ensure_preview_wav(self, clip_id: str) -> Path:
        entry = self.get(clip_id)
        if not entry:
            raise KeyError("音频片段不存在或已过期")
        preview = entry.get("preview_wav_path")
        if preview and Path(preview).exists():
            return Path(preview)
        audio, sr, _meta = read_audio(entry["source_path"])
        out_path = self.temp_dir / f"{clip_id}_preview.wav"
        out_path.write_bytes(encode_wav_bytes(audio, sr))
        with self._lock:
            entry["preview_wav_path"] = str(out_path)
        return out_path


class JobManager:
    """Thread-safe tracker for background batch TTS and batch conversion jobs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def create_job(self, kind: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        cancel_event = threading.Event()
        job = {
            "job_id": job_id,
            "kind": kind,
            "status": "running",
            "progress": 0.0,
            "total": len(items),
            "completed": 0,
            "failed": 0,
            "cancelled": False,
            "cancel_event": cancel_event,
            "items": items,
            "error": None,
        }
        with self._lock:
            self._jobs[job_id] = job
        return job

    def get_public(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            return {
                "job_id": job["job_id"],
                "kind": job["kind"],
                "status": job["status"],
                "progress": round(float(job["progress"]), 4),
                "total": job["total"],
                "completed": job["completed"],
                "failed": job["failed"],
                "cancelled": job["cancelled"],
                "error": job["error"],
                "items": [dict(item) for item in job["items"]],
            }

    def update_item(self, job_id: str, index: int, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or not (0 <= index < len(job["items"])):
                return
            job["items"][index].update(fields)
            done = sum(1 for it in job["items"] if it["status"] in ("done", "error", "cancelled"))
            failed = sum(1 for it in job["items"] if it["status"] == "error")
            job["completed"] = done
            job["failed"] = failed
            job["progress"] = (done / job["total"]) if job["total"] else 1.0

    def finish_job(self, job_id: str, status: str, error: str | None = None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["status"] = status
            job["error"] = error
            if status in ("done", "cancelled"):
                job["progress"] = 1.0 if status == "done" else job["progress"]

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            job["cancelled"] = True
            job["cancel_event"].set()
            return True


class LocalAppServer:
    """Loopback HTTP server with session-token protection and Range audio streaming."""

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        web_dir: Path | None = None,
        transport=None,
        port: int = 0,
    ) -> None:
        self.config_store = config_store or ConfigStore()
        self.web_dir = Path(web_dir) if web_dir else resolve_web_dir()
        self.transport = transport
        self.session_token = secrets.token_urlsafe(24)
        self.temp_dir = Path(tempfile.mkdtemp(prefix="mimo_voice_"))
        self.clips = ClipStore(self.temp_dir)
        self.jobs = JobManager()
        self._httpd = self._create_server(port)
        self.port = int(self._httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread: threading.Thread | None = None
        self._shutdown_lock = threading.Lock()
        self._closed = False

    def start(self) -> str:
        if self._thread is None:
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            self._thread.start()
        return self.base_url

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._closed:
                return
            self._closed = True
        try:
            if self._thread is not None and self._thread.is_alive():
                self._httpd.shutdown()
                self._thread.join(timeout=3.0)
            self._httpd.server_close()
        except Exception:
            pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _clip_descriptor(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "clip_id": entry["clip_id"],
            "filename": entry["filename"],
            "stem": entry["stem"],
            "source_path": entry["source_path"],
            "meta": entry["meta"],
            "peaks": entry["peaks"],
            "audio_url": f"/api/audio/{entry['clip_id']}?token={self.session_token}",
        }

    def _export_audio_modes(
        self,
        audio,
        sr: int,
        output_dir: Path,
        stem: str,
        format_mode: str,
        lufs_enabled: bool = False,
        target_lufs: float = -16.0,
    ) -> tuple[list[str], list[str]]:
        safe_stem = sanitize_filename(stem, "mimo_tts")
        mode = (format_mode or "wav+p3").lower()
        formats = ["wav", "p3"] if mode == "wav+p3" else [mode]
        saved: list[str] = []
        all_warnings: list[str] = []

        for fmt in formats:
            if fmt not in SUPPORTED_FORMATS:
                raise ValueError(f"不支持的导出格式: {fmt}")
            out_path = output_dir / f"{safe_stem}.{fmt}"
            written_path, warns = write_audio(
                out_path,
                audio,
                sr,
                fmt,
                lufs_enabled=lufs_enabled if fmt == "p3" else False,
                target_lufs=target_lufs,
            )
            saved.append(str(written_path))
            all_warnings.extend(warns)

        return saved, format_warnings(all_warnings)

    def _run_batch_tts(
        self,
        job_id: str,
        items_input: list[dict[str, Any]],
        voice: str,
        instruction: str,
        styles: list[str],
        voice_mode: str,
        voice_design: str,
        strip_tags: bool,
        dsp_opts: dict[str, Any],
        format_mode: str,
        output_dir: Path,
        api_key: str,
        base_url: str,
        model: str,
    ) -> None:
        job = self.jobs._jobs[job_id]
        cancel_event: threading.Event = job["cancel_event"]

        for idx, item in enumerate(items_input):
            if cancel_event.is_set():
                self.jobs.update_item(job_id, idx, status="cancelled")
                continue

            self.jobs.update_item(job_id, idx, status="running", progress=0.2)
            try:
                wav_bytes = synthesize(
                    text=item["text"],
                    voice=voice,
                    instruction=instruction,
                    api_key=api_key,
                    base_url=base_url,
                    model=model,
                    styles=styles,
                    voice_mode=voice_mode,
                    voice_design=voice_design,
                    strip_tags_in_voicedesign=strip_tags,
                    transport=self.transport,
                )
                audio, sr = read_wav_bytes(wav_bytes)
                processed, dsp_warns = apply_dsp(
                    audio,
                    sr,
                    speed=float(dsp_opts.get("speed", 1.0)),
                    pitch_semitones=float(dsp_opts.get("pitch", 0.0)),
                    gain_db=float(dsp_opts.get("gain", 0.0)),
                    lufs_enabled=False,
                )
                lufs_on = bool(dsp_opts.get("lufs_enabled", False))
                target_lufs = float(dsp_opts.get("target_lufs", -16.0))
                outputs, export_warns = self._export_audio_modes(
                    processed,
                    sr,
                    output_dir,
                    item["filename"],
                    format_mode,
                    lufs_enabled=lufs_on,
                    target_lufs=target_lufs,
                )
                preview_id, preview_entry = self.clips.put_processed_wav(
                    processed, sr, item["filename"], kind="batch"
                )
                self.jobs.update_item(
                    job_id,
                    idx,
                    status="done",
                    progress=1.0,
                    outputs=outputs,
                    preview_clip_id=preview_id,
                    audio_url=f"/api/audio/{preview_id}?token={self.session_token}",
                    peaks=preview_entry["peaks"],
                    meta=preview_entry["meta"],
                    warnings=format_warnings(dsp_warns + export_warns),
                    error=None,
                )
            except Exception as exc:
                self.jobs.update_item(job_id, idx, status="error", progress=0.0, error=str(exc))

        final_status = "cancelled" if cancel_event.is_set() else "done"
        self.jobs.finish_job(job_id, final_status)

    def _run_batch_convert(
        self,
        job_id: str,
        clip_ids: list[str],
        target_format: str,
        output_dir: Path,
        target_sr: int | None,
        target_channels: int | None,
        lufs_enabled: bool,
        target_lufs: float,
        dsp_opts: dict[str, Any] | None,
    ) -> None:
        job = self.jobs._jobs[job_id]
        cancel_event: threading.Event = job["cancel_event"]

        for idx, cid in enumerate(clip_ids):
            if cancel_event.is_set():
                self.jobs.update_item(job_id, idx, status="cancelled")
                continue

            self.jobs.update_item(job_id, idx, status="running", progress=0.25)
            try:
                entry = self.clips.get(cid)
                if not entry:
                    raise KeyError("源文件已失效，请重新添加")
                audio, sr, _meta = read_audio(entry["source_path"])
                warnings: list[str] = []

                if dsp_opts and dsp_opts.get("enabled"):
                    audio, dsp_warns = apply_dsp(
                        audio,
                        sr,
                        speed=float(dsp_opts.get("speed", 1.0)),
                        pitch_semitones=float(dsp_opts.get("pitch", 0.0)),
                        gain_db=float(dsp_opts.get("gain", 0.0)),
                        lufs_enabled=False,
                    )
                    warnings.extend(dsp_warns)

                stem = sanitize_filename(entry["stem"], f"converted_{idx+1:03d}")
                out_path = output_dir / f"{stem}.{target_format.lower()}"
                written_path, w_warns = write_audio(
                    out_path,
                    audio,
                    sr,
                    target_format,
                    target_sr=target_sr,
                    target_channels=target_channels,
                    lufs_enabled=lufs_enabled,
                    target_lufs=target_lufs,
                )
                warnings.extend(w_warns)

                out_entry = self.clips.register_local_file(written_path, is_temp=False)
                self.jobs.update_item(
                    job_id,
                    idx,
                    status="done",
                    progress=1.0,
                    output_path=str(written_path),
                    output_clip_id=out_entry["clip_id"],
                    audio_url=f"/api/audio/{out_entry['clip_id']}?token={self.session_token}",
                    peaks=out_entry["peaks"],
                    meta=out_entry["meta"],
                    warnings=format_warnings(warnings),
                    error=None,
                )
            except Exception as exc:
                self.jobs.update_item(job_id, idx, status="error", progress=0.0, error=str(exc))

        final_status = "cancelled" if cancel_event.is_set() else "done"
        self.jobs.finish_job(job_id, final_status)

    def _create_server(self, port: int) -> ThreadingHTTPServer:
        app_server = self

        class RequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return  # Keep stdout clean for desktop GUI

            def _send_json(self, status: int, data: Any) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_error_json(self, status: int, message: str) -> None:
                self._send_json(status, {"ok": False, "error": message})

            def _check_token(self, query_params: dict[str, list[str]] | None = None) -> bool:
                hdr = self.headers.get("X-Session-Token", "")
                if secrets.compare_digest(hdr, app_server.session_token):
                    return True
                if query_params and "token" in query_params:
                    q_tok = query_params["token"][0]
                    if secrets.compare_digest(q_tok, app_server.session_token):
                        return True
                return False

            def _read_body_bytes(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return b""
                return self.rfile.read(length)

            def _read_json_body(self) -> dict[str, Any]:
                raw = self._read_body_bytes()
                if not raw:
                    return {}
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("请求体必须为 JSON 对象")
                return data

            def _serve_static(self, rel_path: str) -> None:
                clean_rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
                target = (app_server.web_dir / clean_rel).resolve()
                web_root = app_server.web_dir.resolve()
                if not str(target).startswith(str(web_root)) or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return

                content = target.read_bytes()
                ctype, _ = mimetypes.guess_type(str(target))
                if clean_rel == "index.html":
                    html = content.decode("utf-8")
                    meta_tag = f'<meta name="session-token" content="{app_server.session_token}" />'
                    if 'name="session-token"' in html:
                        html = html.replace('__SESSION_TOKEN__', app_server.session_token)
                    else:
                        html = html.replace("</head>", f"  {meta_tag}\n</head>", 1)
                    content = html.encode("utf-8")
                    ctype = "text/html; charset=utf-8"
                elif target.suffix == ".css":
                    ctype = "text/css; charset=utf-8"
                elif target.suffix == ".js":
                    ctype = "application/javascript; charset=utf-8"

                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)

            def _serve_audio_stream(self, clip_id: str, query: dict[str, list[str]]) -> None:
                if not self._check_token(query):
                    self._send_error_json(403, "会话校验失败")
                    return
                try:
                    wav_path = app_server.clips.ensure_preview_wav(clip_id)
                except KeyError as exc:
                    self._send_error_json(404, str(exc))
                    return
                except Exception as exc:
                    self._send_error_json(500, f"音频解码失败: {exc}")
                    return

                file_size = wav_path.stat().st_size
                range_hdr = self.headers.get("Range")
                start = 0
                end = file_size - 1
                status = HTTPStatus.OK

                if range_hdr and range_hdr.startswith("bytes="):
                    spec = range_hdr[6:].split(",")[0].strip()
                    parts = spec.split("-", 1)
                    if parts[0]:
                        start = max(0, int(parts[0]))
                    if len(parts) > 1 and parts[1]:
                        end = min(file_size - 1, int(parts[1]))
                    if start > end or start >= file_size:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = HTTPStatus.PARTIAL_CONTENT

                chunk_len = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(chunk_len))
                if status == HTTPStatus.PARTIAL_CONTENT:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

                with wav_path.open("rb") as f:
                    f.seek(start)
                    remaining = chunk_len
                    while remaining > 0:
                        buf = f.read(min(65536, remaining))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        remaining -= len(buf)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)

                if path == "/api/health":
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/bootstrap":
                    if not self._check_token(query):
                        self._send_error_json(403, "会话校验失败")
                        return
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "config": app_server.config_store.get_public_config(),
                            "voices": DEFAULT_VOICES,
                            "presets": app_server.config_store.get_all_presets(),
                            "tags": INLINE_TAGS,
                            "dialect_profiles": DIALECT_PROFILES,
                            "voicedesign_archetypes": VOICEDESIGN_ARCHETYPES,
                            "formats": list(SUPPORTED_FORMATS),
                        },
                    )
                    return

                if path.startswith("/api/jobs/"):
                    if not self._check_token(query):
                        self._send_error_json(403, "会话校验失败")
                        return
                    job_id = path.split("/api/jobs/", 1)[1].strip("/")
                    job_data = app_server.jobs.get_public(job_id)
                    if not job_data:
                        self._send_error_json(404, "任务不存在")
                        return
                    self._send_json(200, {"ok": True, "job": job_data})
                    return

                if path.startswith("/api/audio/"):
                    clip_id = unquote(path.split("/api/audio/", 1)[1].strip("/"))
                    self._serve_audio_stream(clip_id, query)
                    return

                self._serve_static(path)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                if not self._check_token():
                    self._send_error_json(403, "会话校验失败")
                    return

                try:
                    if path == "/api/files/upload":
                        raw_bytes = self._read_body_bytes()
                        if not raw_bytes:
                            self._send_error_json(400, "上传文件内容为空")
                            return
                        orig_name = unquote(self.headers.get("X-Filename") or "upload.wav")
                        ext = Path(orig_name).suffix.lower()
                        if ext.lstrip(".") not in SUPPORTED_FORMATS:
                            self._send_error_json(400, f"不支持的音频格式: {ext or '未知'}")
                            return
                        tmp_path = app_server.temp_dir / f"up_{uuid.uuid4().hex[:10]}{ext}"
                        tmp_path.write_bytes(raw_bytes)
                        entry = app_server.clips.register_local_file(tmp_path, is_temp=True, display_name=Path(orig_name).name)
                        self._send_json(200, {"ok": True, "clip": app_server._clip_descriptor(entry)})
                        return

                    body = self._read_json_body()

                    if path == "/api/config":
                        updated = app_server.config_store.update(body)
                        self._send_json(200, {"ok": True, "config": updated})
                        return

                    if path == "/api/config/test":
                        saved_key, _ = app_server.config_store.resolve_api_key()
                        pub = app_server.config_store.get_public_config()
                        candidate_key = str(body.get("api_key") or "").strip()
                        if not candidate_key or "•" in candidate_key:
                            candidate_key = saved_key
                        res = test_connection(
                            api_key=candidate_key,
                            base_url=str(body.get("base_url") or pub["base_url"]),
                            model=str(body.get("model") or pub["model"]),
                            transport=app_server.transport,
                        )
                        self._send_json(200, res)
                        return

                    if path == "/api/presets":
                        preset = app_server.config_store.save_preset(body)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "preset": preset,
                                "presets": app_server.config_store.get_all_presets(),
                            },
                        )
                        return

                    if path == "/api/tts/synthesize":
                        api_key, _ = app_server.config_store.resolve_api_key()
                        pub = app_server.config_store.get_public_config()
                        text = str(body.get("text") or "")
                        voice = str(body.get("voice") or "茉莉")
                        instruction = str(body.get("instruction") or "")
                        raw_styles = body.get("styles") or []
                        styles = [str(s).strip() for s in raw_styles if str(s).strip()] if isinstance(raw_styles, list) else []
                        voice_mode = str(body.get("voice_mode") or "preset")
                        voice_design = str(body.get("voice_design") or "")
                        strip_tags = bool(body.get("strip_tags", True))
                        filename = sanitize_filename(str(body.get("filename") or ""), "mimo_tts")
                        dsp_opts = body.get("dsp") or {}

                        sent_payload = build_tts_request_body(
                            text=text,
                            voice=voice,
                            instruction=instruction,
                            model=pub["model"],
                            styles=styles,
                            voice_mode=voice_mode,
                            voice_design=voice_design,
                            strip_tags_in_voicedesign=strip_tags,
                        )
                        wav_bytes = synthesize(
                            text=text,
                            voice=voice,
                            instruction=instruction,
                            api_key=api_key,
                            base_url=pub["base_url"],
                            model=pub["model"],
                            styles=styles,
                            voice_mode=voice_mode,
                            voice_design=voice_design,
                            strip_tags_in_voicedesign=strip_tags,
                            transport=app_server.transport,
                        )
                        raw_id, _raw_entry = app_server.clips.put_raw_wav(wav_bytes, name_hint=filename)
                        audio, sr = read_wav_bytes(wav_bytes)
                        processed, warnings = apply_dsp(
                            audio,
                            sr,
                            speed=float(dsp_opts.get("speed", 1.0)),
                            pitch_semitones=float(dsp_opts.get("pitch", 0.0)),
                            gain_db=float(dsp_opts.get("gain", 0.0)),
                            lufs_enabled=False,
                        )
                        preview_id, preview_entry = app_server.clips.put_processed_wav(
                            processed, sr, filename, kind="preview"
                        )
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "raw_clip_id": raw_id,
                                "preview": app_server._clip_descriptor(preview_entry),
                                "sent_payload": sent_payload,
                                "sent_messages": sent_payload["messages"],
                                "warnings": format_warnings(warnings),
                            },
                        )
                        return

                    if path == "/api/dsp/apply":
                        raw_clip_id = str(body.get("raw_clip_id") or "")
                        raw_entry = app_server.clips.get(raw_clip_id)
                        if not raw_entry:
                            self._send_error_json(404, "原始合成音频已过期，请重新合成")
                            return
                        audio, sr, _meta = read_audio(raw_entry["source_path"])
                        processed, warnings = apply_dsp(
                            audio,
                            sr,
                            speed=float(body.get("speed", 1.0)),
                            pitch_semitones=float(body.get("pitch", 0.0)),
                            gain_db=float(body.get("gain", 0.0)),
                            lufs_enabled=False,
                        )
                        stem = sanitize_filename(str(body.get("filename") or raw_entry["stem"]), raw_entry["stem"])
                        _pid, preview_entry = app_server.clips.put_processed_wav(processed, sr, stem, kind="preview")
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "preview": app_server._clip_descriptor(preview_entry),
                                "warnings": format_warnings(warnings),
                            },
                        )
                        return

                    if path == "/api/tts/export":
                        raw_clip_id = str(body.get("raw_clip_id") or "")
                        raw_entry = app_server.clips.get(raw_clip_id)
                        if not raw_entry:
                            self._send_error_json(404, "请先合成一段语音后再导出")
                            return
                        pub = app_server.config_store.get_public_config()
                        out_dir = Path(str(body.get("output_dir") or pub["output_dir"]))
                        stem = sanitize_filename(str(body.get("filename") or raw_entry["stem"]), raw_entry["stem"])
                        format_mode = str(body.get("format_mode") or "wav+p3")
                        dsp_opts = body.get("dsp") or {}
                        lufs_enabled = bool(dsp_opts.get("lufs_enabled", pub["p3_lufs_enabled"]))
                        target_lufs = float(dsp_opts.get("target_lufs", pub["p3_target_lufs"]))

                        audio, sr, _meta = read_audio(raw_entry["source_path"])
                        processed, dsp_warns = apply_dsp(
                            audio,
                            sr,
                            speed=float(dsp_opts.get("speed", 1.0)),
                            pitch_semitones=float(dsp_opts.get("pitch", 0.0)),
                            gain_db=float(dsp_opts.get("gain", 0.0)),
                            lufs_enabled=False,
                        )
                        saved_paths, export_warns = app_server._export_audio_modes(
                            processed,
                            sr,
                            out_dir,
                            stem,
                            format_mode,
                            lufs_enabled=lufs_enabled,
                            target_lufs=target_lufs,
                        )
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "outputs": saved_paths,
                                "warnings": format_warnings(dsp_warns + export_warns),
                            },
                        )
                        return

                    if path == "/api/tts/batch/parse":
                        b64_data = str(body.get("content_base64") or "")
                        fname = str(body.get("filename") or "batch.txt")
                        raw_bytes = base64.b64decode(b64_data)
                        parsed_items = parse_batch_file(raw_bytes, fname)
                        self._send_json(200, {"ok": True, "items": parsed_items})
                        return

                    if path == "/api/tts/batch/start":
                        api_key, _ = app_server.config_store.resolve_api_key()
                        if not api_key:
                            raise TTSError("尚未配置 MiMo API Key，请先在右上角「设置」中填写")
                        pub = app_server.config_store.get_public_config()
                        raw_items = body.get("items") or []
                        if not raw_items:
                            self._send_error_json(400, "批量列表为空")
                            return

                        norm_items: list[dict[str, Any]] = []
                        job_items: list[dict[str, Any]] = []
                        for idx, row in enumerate(raw_items):
                            txt = str(row.get("text") or "").strip()
                            if not txt:
                                continue
                            fn = sanitize_filename(str(row.get("filename") or f"clip_{idx+1:03d}"), f"clip_{idx+1:03d}")
                            row_id = str(row.get("id") or f"row_{idx}")
                            norm_items.append({"id": row_id, "filename": fn, "text": txt})
                            job_items.append(
                                {
                                    "id": row_id,
                                    "filename": fn,
                                    "text": txt,
                                    "status": "pending",
                                    "progress": 0.0,
                                    "outputs": [],
                                    "preview_clip_id": None,
                                    "audio_url": None,
                                    "peaks": None,
                                    "meta": None,
                                    "warnings": [],
                                    "error": None,
                                }
                            )
                        if not norm_items:
                            self._send_error_json(400, "没有有效文本条目")
                            return

                        job = app_server.jobs.create_job("tts_batch", job_items)
                        out_dir = Path(str(body.get("output_dir") or pub["output_dir"]))
                        raw_styles = body.get("styles") or []
                        styles = [str(s).strip() for s in raw_styles if str(s).strip()] if isinstance(raw_styles, list) else []
                        voice_mode = str(body.get("voice_mode") or "preset")
                        voice_design = str(body.get("voice_design") or "")
                        strip_tags = bool(body.get("strip_tags", True))
                        t = threading.Thread(
                            target=app_server._run_batch_tts,
                            args=(
                                job["job_id"],
                                norm_items,
                                str(body.get("voice") or "茉莉"),
                                str(body.get("instruction") or ""),
                                styles,
                                voice_mode,
                                voice_design,
                                strip_tags,
                                body.get("dsp") or {},
                                str(body.get("format_mode") or "wav+p3"),
                                out_dir,
                                api_key,
                                pub["base_url"],
                                pub["model"],
                            ),
                            daemon=True,
                        )
                        t.start()
                        self._send_json(200, {"ok": True, "job_id": job["job_id"]})
                        return

                    if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                        job_id = path[len("/api/jobs/") : -len("/cancel")].strip("/")
                        ok = app_server.jobs.cancel(job_id)
                        self._send_json(200 if ok else 404, {"ok": ok})
                        return

                    if path == "/api/files/register":
                        paths = body.get("paths") or []
                        clips = []
                        errors = []
                        for p in paths:
                            path_obj = Path(str(p))
                            if path_obj.is_dir():
                                errors.append(f"{path_obj.name or str(p)}: 暂不支持直接拖入文件夹，请选择或拖入音频文件")
                                continue
                            try:
                                entry = app_server.clips.register_local_file(p, is_temp=False)
                                clips.append(app_server._clip_descriptor(entry))
                            except Exception as exc:
                                errors.append(f"{path_obj.name}: {exc}")
                        self._send_json(200, {"ok": True, "clips": clips, "errors": errors})
                        return

                    if path == "/api/convert/start":
                        clip_ids = [str(x) for x in (body.get("clip_ids") or []) if x]
                        if not clip_ids:
                            self._send_error_json(400, "请先添加至少一个待转换文件")
                            return
                        target_fmt = str(body.get("target_format") or "p3").lower().lstrip(".")
                        if target_fmt not in SUPPORTED_FORMATS:
                            self._send_error_json(400, f"不支持的目标格式: {target_fmt}")
                            return

                        pub = app_server.config_store.get_public_config()
                        out_dir = Path(str(body.get("output_dir") or pub["output_dir"]))
                        target_sr = int(body["target_sr"]) if body.get("target_sr") else None
                        target_channels = int(body["target_channels"]) if body.get("target_channels") else None
                        lufs_enabled = bool(body.get("lufs_enabled", False))
                        target_lufs = float(body.get("target_lufs", pub["p3_target_lufs"]))
                        dsp_opts = body.get("dsp")

                        job_items = []
                        for cid in clip_ids:
                            entry = app_server.clips.get(cid)
                            job_items.append(
                                {
                                    "clip_id": cid,
                                    "filename": entry["filename"] if entry else cid,
                                    "status": "pending",
                                    "progress": 0.0,
                                    "output_path": None,
                                    "output_clip_id": None,
                                    "audio_url": None,
                                    "peaks": None,
                                    "meta": None,
                                    "warnings": [],
                                    "error": None,
                                }
                            )
                        job = app_server.jobs.create_job("convert_batch", job_items)
                        t = threading.Thread(
                            target=app_server._run_batch_convert,
                            args=(
                                job["job_id"],
                                clip_ids,
                                target_fmt,
                                out_dir,
                                target_sr,
                                target_channels,
                                lufs_enabled,
                                target_lufs,
                                dsp_opts,
                            ),
                            daemon=True,
                        )
                        t.start()
                        self._send_json(200, {"ok": True, "job_id": job["job_id"]})
                        return

                    if path == "/api/player/export":
                        clip_id = str(body.get("clip_id") or "")
                        entry = app_server.clips.get(clip_id)
                        if not entry:
                            self._send_error_json(404, "音频片段不存在")
                            return
                        fmt = str(body.get("format") or "wav").lower().lstrip(".")
                        pub = app_server.config_store.get_public_config()
                        out_dir = Path(str(body.get("output_dir") or pub["output_dir"]))
                        audio, sr, _meta = read_audio(entry["source_path"])
                        out_path = out_dir / f"{sanitize_filename(entry['stem'])}.{fmt}"
                        written, warns = write_audio(out_path, audio, sr, fmt)
                        self._send_json(200, {"ok": True, "output_path": str(written), "warnings": warns})
                        return

                    if path == "/api/system/open_dir":
                        raw_target = str(body.get("path") or "")
                        reveal = bool(body.get("reveal", False))
                        if not raw_target:
                            raw_target = app_server.config_store.get_public_config()["output_dir"]
                        p = Path(raw_target)
                        if not p.exists() and not reveal:
                            p.mkdir(parents=True, exist_ok=True)
                        if not p.exists():
                            self._send_error_json(404, f"路径不存在: {p}")
                            return
                        if os.name == "nt":
                            if reveal and p.is_file():
                                subprocess.Popen(["explorer", "/select,", str(p)])
                            else:
                                folder = p if p.is_dir() else p.parent
                                os.startfile(str(folder))
                        self._send_json(200, {"ok": True})
                        return

                    self._send_error_json(404, f"未知接口: {path}")
                except TTSError as exc:
                    self._send_error_json(exc.status_code or 400, str(exc))
                except (ValueError, KeyError) as exc:
                    self._send_error_json(400, str(exc))
                except Exception as exc:
                    self._send_error_json(500, f"内部处理失败: {exc}")

            def do_DELETE(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                if not self._check_token():
                    self._send_error_json(403, "会话校验失败")
                    return
                if path.startswith("/api/presets/"):
                    preset_id = unquote(path.split("/api/presets/", 1)[1].strip("/"))
                    try:
                        app_server.config_store.delete_preset(preset_id)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "presets": app_server.config_store.get_all_presets(),
                            },
                        )
                    except KeyError as exc:
                        self._send_error_json(404, str(exc))
                    except ValueError as exc:
                        self._send_error_json(400, str(exc))
                    return
                self._send_error_json(404, f"未知接口: {path}")

        class QuietThreadingHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        return QuietThreadingHTTPServer(("127.0.0.1", port), RequestHandler)
