"""Comprehensive unit & integration tests for MiMo Voice Studio."""

from __future__ import annotations

import base64
import io
import json
import math
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest

import httpx
import numpy as np

STUDIO_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = STUDIO_DIR.parent
SAMPLES_DIR = REPO_ROOT / "audio_samples"
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from core.opus_codec import (  # noqa: E402
    P3_FRAME_SIZE,
    P3_SAMPLE_RATE,
    configure_native_dll_paths,
    decode_p3_bytes_to_pcm,
    encode_pcm_to_p3_bytes,
)

configure_native_dll_paths()

from core.audio_io import (  # noqa: E402
    encode_wav_bytes,
    extract_waveform_peaks,
    parse_batch_file,
    read_audio,
    write_audio,
)
from core.config import ConfigStore, sanitize_filename  # noqa: E402
from core.dsp import apply_dsp, normalize_lufs  # noqa: E402
from core.tts_client import TTSError, build_tts_request_body, compose_tts_messages, strip_audio_tags, synthesize  # noqa: E402
from app import DesktopBridge  # noqa: E402
from server import LocalAppServer  # noqa: E402


def _get_or_create_sample_wav(tmp_dir: Path, name: str = "sample_voice.wav") -> Path:
    local = SAMPLES_DIR / "coach_ask.wav"
    if local.is_file():
        return local
    sr = 24000
    t = np.linspace(0.0, 1.76, int(sr * 1.76), endpoint=False, dtype=np.float32)
    sig = (0.3 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    out = tmp_dir / name
    write_audio(out, sig, sr, "wav")
    return out


class TestOpusCodec(unittest.TestCase):
    def test_p3_roundtrip_and_tail_padding(self):
        sr = 24000
        # 1.25s => 30000 samples @ 24k => 20000 samples @ 16k => ceil(20000/960) = 21 frames
        t = np.linspace(0.0, 1.25, int(sr * 1.25), endpoint=False, dtype=np.float32)
        sine = (0.4 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        p3_bytes, frame_count = encode_pcm_to_p3_bytes(sine, sr)
        expected_frames = math.ceil(20000 / P3_FRAME_SIZE)
        self.assertEqual(frame_count, expected_frames)

        pcm, out_sr, info = decode_p3_bytes_to_pcm(p3_bytes)
        self.assertEqual(out_sr, P3_SAMPLE_RATE)
        self.assertEqual(info["frame_count"], expected_frames)
        self.assertFalse(info["truncated"])
        self.assertEqual(pcm.size, expected_frames * P3_FRAME_SIZE)

    def test_p3_single_frame_exact(self):
        frame = (0.25 * np.sin(2.0 * np.pi * 300.0 * np.arange(P3_FRAME_SIZE) / 16000.0)).astype(np.float32)
        p3_bytes, frame_count = encode_pcm_to_p3_bytes(frame, 16000)
        self.assertEqual(frame_count, 1)
        pcm, _sr, info = decode_p3_bytes_to_pcm(p3_bytes)
        self.assertEqual(info["frame_count"], 1)
        self.assertEqual(pcm.size, P3_FRAME_SIZE)

    def test_p3_truncated_trailing_bytes(self):
        t = np.linspace(0.0, 0.5, 8000, endpoint=False, dtype=np.float32)
        p3_bytes, fc = encode_pcm_to_p3_bytes(0.3 * np.sin(2 * np.pi * 220 * t), 16000)
        corrupted = p3_bytes + b"\x00\x00\x00\x10\x01\x02"
        pcm, _sr, info = decode_p3_bytes_to_pcm(corrupted)
        self.assertEqual(info["frame_count"], fc)
        self.assertTrue(info["truncated"])
        self.assertGreater(pcm.size, 0)

    def test_workspace_sample_coach_ask_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            sample = _get_or_create_sample_wav(td_path)
            audio, sr, meta = read_audio(sample)
            self.assertEqual(sr, 24000)
            self.assertEqual(meta["channels"], 1)
            p3_path = td_path / "sample.p3"
            write_audio(p3_path, audio, sr, "p3")
            dec, dec_sr, p3_meta = read_audio(p3_path)
            self.assertEqual(dec_sr, 16000)
            self.assertEqual(p3_meta["frame_count"], 30)
            self.assertGreater(dec.size, 27000)


class TestAudioIO(unittest.TestCase):
    def test_bidirectional_format_matrix(self):
        sr = 22050
        t = np.linspace(0.0, 1.0, sr, endpoint=False, dtype=np.float32)
        tone = (0.3 * np.sin(2.0 * np.pi * 523.25 * t)).astype(np.float32)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for fmt in ("wav", "p3", "mp3", "flac", "ogg"):
                p = d / f"out.{fmt}"
                _, warns = write_audio(p, tone, sr, fmt)
                self.assertTrue(p.exists())
                dec, dec_sr, meta = read_audio(p)
                self.assertGreater(dec.size, 0)
                self.assertGreater(dec_sr, 0)
                self.assertEqual(meta["format"], fmt)
                self.assertEqual(warns, [])

            # Non-standard sample rate snapping for MP3
            odd_mp3 = d / "odd.mp3"
            _, warns = write_audio(odd_mp3, tone, 19123, "mp3")
            self.assertTrue(any("重采样" in w for w in warns))

    def test_waveform_peaks_and_silence(self):
        silence = np.zeros(16000, dtype=np.float32)
        peaks_s = extract_waveform_peaks(silence, num_bars=64)
        self.assertEqual(len(peaks_s), 64)
        self.assertTrue(all(abs(v - 0.06) < 1e-5 for v in peaks_s))

        t = np.linspace(0.0, 1.0, 16000, endpoint=False, dtype=np.float32)
        sig = (0.8 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        peaks = extract_waveform_peaks(sig, num_bars=64)
        self.assertEqual(len(peaks), 64)
        self.assertTrue(all(0.06 <= v <= 1.0 for v in peaks))

    def test_parse_batch_formats(self):
        txt = "# comment\nhello|早上好，今天天气不错\n纯文本行\n".encode("utf-8")
        items = parse_batch_file(txt, "prompts.txt")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["filename"], "hello")
        self.assertEqual(items[1]["filename"], "clip_002")

        csv_bytes = "\ufefffilename,text\na1,你好\na2,世界\n".encode("utf-8")
        csv_items = parse_batch_file(csv_bytes, "prompts.csv")
        self.assertEqual(csv_items, [{"filename": "a1", "text": "你好"}, {"filename": "a2", "text": "世界"}])

        json_bytes = json.dumps([{"filename": "j1", "text": "测试"}]).encode("utf-8")
        self.assertEqual(parse_batch_file(json_bytes, "prompts.json")[0]["filename"], "j1")


class TestDSP(unittest.TestCase):
    def _dominant_freq(self, y: np.ndarray, sr: int) -> float:
        spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
        freqs = np.fft.rfftfreq(len(y), 1.0 / sr)
        return float(freqs[int(np.argmax(spec))])

    def test_dsp_bypass(self):
        rng = np.random.default_rng(7)
        x = rng.uniform(-0.5, 0.5, 12000).astype(np.float32)
        y, warns = apply_dsp(x, 24000, speed=1.0, pitch_semitones=0.0, gain_db=0.0, lufs_enabled=False)
        self.assertEqual(warns, [])
        np.testing.assert_array_equal(x, y)

    def test_wsola_speed_and_soxr_pitch(self):
        sr = 24000
        t = np.linspace(0.0, 1.5, int(sr * 1.5), endpoint=False, dtype=np.float32)
        f0 = 300.0
        tone = (0.4 * np.sin(2.0 * np.pi * f0 * t)).astype(np.float32)

        # Speed 1.5x -> ~2/3 duration
        fast, _ = apply_dsp(tone, sr, speed=1.5)
        self.assertLess(abs(len(fast) / len(tone) - (1.0 / 1.5)), 0.08)

        # Speed 0.7x -> ~1/0.7 duration
        slow, _ = apply_dsp(tone, sr, speed=0.7)
        self.assertLess(abs(len(slow) / len(tone) - (1.0 / 0.7)), 0.08)

        # Pitch +4 semitones -> preserves duration, shifts frequency
        pitched, _ = apply_dsp(tone, sr, speed=1.0, pitch_semitones=4.0)
        self.assertLess(abs(len(pitched) / len(tone) - 1.0), 0.05)
        dom = self._dominant_freq(pitched, sr)
        expected_f = f0 * (2.0 ** (4.0 / 12.0))
        self.assertLess(abs(dom - expected_f) / expected_f, 0.05)

        # Combined speed + pitch
        combo, _ = apply_dsp(tone, sr, speed=1.25, pitch_semitones=2.0, gain_db=12.0)
        self.assertLess(abs(len(combo) / len(tone) - (1.0 / 1.25)), 0.08)
        self.assertLessEqual(float(np.max(np.abs(combo))), 1.0)

    def test_lufs_guards_short_and_silence(self):
        sr = 16000
        short = (0.2 * np.sin(2 * np.pi * 440 * np.linspace(0, 0.2, 3200))).astype(np.float32)
        out_s, warn_s = normalize_lufs(short, sr, -16.0)
        self.assertIsNotNone(warn_s)
        self.assertEqual(len(out_s), len(short))

        silence = np.zeros(16000, dtype=np.float32)
        out_z, warn_z = normalize_lufs(silence, sr, -16.0)
        self.assertIsNotNone(warn_z)
        self.assertFalse(np.isnan(out_z).any())


class TestConfigAndTTSClient(unittest.TestCase):
    def test_sanitize_and_config_store(self):
        self.assertEqual(sanitize_filename(r"../../evil:name*?.wav"), "evil_name__")
        self.assertEqual(sanitize_filename("CON"), "CON_clip")

        with tempfile.TemporaryDirectory() as td:
            store = ConfigStore(Path(td) / "config.json")
            self.assertEqual(store.resolve_api_key(), ("", "none"))
            store.update({"api_key": "sk-test12345678", "theme": "dark"})
            pub = store.get_public_config()
            self.assertTrue(pub["has_api_key"])
            self.assertEqual(pub["theme"], "dark")
            self.assertIn("••••", pub["api_key_masked"])

            p = store.save_preset({
                "name": "测试预设",
                "voice_mode": "voicedesign",
                "voice": "苏打",
                "voice_design": "青年男性，纯正东北话口音",
                "styles": ["东北话", "开心"],
                "speed": 1.15,
            })
            self.assertEqual(p["voice"], "苏打")
            self.assertEqual(p["voice_mode"], "voicedesign")
            self.assertEqual(p["voice_design"], "青年男性，纯正东北话口音")
            self.assertEqual(p["styles"], ["东北话", "开心"])
            loaded = [x for x in store.get_all_presets() if x["id"] == p["id"]][0]
            self.assertEqual(loaded["styles"], ["东北话", "开心"])
            self.assertEqual(loaded["voice_mode"], "voicedesign")
            dialect_presets = {x["id"]: x for x in store.get_all_presets()}
            self.assertEqual(dialect_presets["dialect_sichuan"]["voice_mode"], "voicedesign")
            self.assertEqual(dialect_presets["dialect_cantonese"]["voice_mode"], "voicedesign")
            with self.assertRaises(ValueError):
                store.delete_preset("default_warm")
            store.delete_preset(p["id"])

    def test_compose_tts_messages_official_spec(self):
        # 1. Empty instruction + empty styles -> omits user message
        msgs1 = compose_tts_messages("你好……[叹气]算了", instruction="", styles=[])
        self.assertEqual(msgs1, [{"role": "assistant", "content": "你好……[叹气]算了"}])

        # 2. Pure dialect in preset mode -> strictly prepends (四川话 开心) and NEVER injects synthetic user prompt
        body2 = build_tts_request_body("今天巴适得很！", voice="冰糖", instruction="", styles=["四川话", "开心"], voice_mode="preset")
        self.assertEqual(body2["model"], "mimo-v2.5-tts")
        self.assertEqual(body2["audio"], {"format": "wav", "voice": "冰糖"})
        self.assertEqual(body2["messages"], [{"role": "assistant", "content": "(四川话 开心)今天巴适得很！"}])

        # 3. Explicit user instruction in preset mode -> preserved verbatim
        body3 = build_tts_request_body("今天巴适得很！", voice="冰糖", instruction="像老朋友聊天", styles=["四川话"], voice_mode="preset")
        self.assertEqual(body3["messages"][0], {"role": "user", "content": "像老朋友聊天"})
        self.assertEqual(body3["messages"][1], {"role": "assistant", "content": "(四川话)今天巴适得很！"})

        # 4. Singing mode -> strict `(唱歌)歌词` with zero space & omits empty user prompt
        msgs4 = compose_tts_messages("小星星亮晶晶", instruction="", styles=["唱歌"])
        self.assertEqual(msgs4, [{"role": "assistant", "content": "(唱歌)小星星亮晶晶"}])

        # 5. Legacy <style>...</style> normalized + duplicate leading bracket merged
        msgs5 = compose_tts_messages("<style>唱歌</style>原谅我这一生", instruction="", styles=[])
        self.assertEqual(msgs5, [{"role": "assistant", "content": "(唱歌)原谅我这一生"}])

        msgs6 = compose_tts_messages("(四川话)火锅走起", instruction="", styles=["四川话", "开心"])
        self.assertEqual(msgs6[0]["content"], "(四川话 开心)火锅走起")

        # 6. Voicedesign mode -> switches model, omits audio.voice, puts dialect profile in user, strips tags in assistant
        self.assertEqual(strip_audio_tags("(四川话)今天……[轻笑]吃火锅！"), "今天……吃火锅！")
        body_vd = build_tts_request_body(
            "(四川话)今天……[轻笑]吃火锅！",
            voice="茉莉",
            instruction="",
            model="mimo-v2.5-tts",
            styles=["四川话"],
            voice_mode="voicedesign",
            voice_design="青年女性，地道川渝本地人，纯正四川话口音。",
            strip_tags_in_voicedesign=True,
        )
        self.assertEqual(body_vd["model"], "mimo-v2.5-tts-voicedesign")
        self.assertEqual(body_vd["audio"], {"format": "wav"})
        self.assertNotIn("voice", body_vd["audio"])
        self.assertEqual(body_vd["messages"][0]["role"], "user")
        self.assertIn("四川话", body_vd["messages"][0]["content"])
        self.assertEqual(body_vd["messages"][1], {"role": "assistant", "content": "今天……吃火锅！"})

        # 7. Voicedesign without description/styles/instruction -> raises TTSError
        with self.assertRaises(TTSError):
            build_tts_request_body("测试", voice_mode="voicedesign", voice_design="", styles=[], instruction="")

    def test_default_director_instruction_empty_in_html(self):
        html = (STUDIO_DIR / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="directorInstruction"', html)
        self.assertRegex(html, r'id="directorInstruction"[^>]*value=""')
        self.assertNotIn("健身教练", html)
        self.assertNotIn("跑步机", html)

    def test_tts_client_mock_and_errors(self):
        t = np.linspace(0.0, 0.5, 12000, endpoint=False, dtype=np.float32)
        wav_bytes = encode_wav_bytes(0.3 * np.sin(2 * np.pi * 440 * t), 24000)
        b64 = base64.b64encode(wav_bytes).decode("ascii")
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content.decode("utf-8"))
            auth = request.headers.get("Authorization", "")
            if auth == "Bearer bad":
                return httpx.Response(401, json={"error": {"message": "invalid key"}})
            if auth == "Bearer rate":
                return httpx.Response(429, text="too many requests")
            return httpx.Response(200, json={"choices": [{"message": {"audio": {"data": b64}}}]})

        transport = httpx.MockTransport(handler)
        out = synthesize("你好世界", "茉莉", "温柔", api_key="good", transport=transport)
        self.assertEqual(out, wav_bytes)
        self.assertEqual(captured["body"]["audio"]["voice"], "茉莉")
        self.assertEqual(captured["body"]["messages"][0]["content"], "温柔")

        with self.assertRaises(TTSError) as ctx1:
            synthesize("你好", "茉莉", "", api_key="bad", transport=transport)
        self.assertEqual(ctx1.exception.status_code, 401)

        with self.assertRaises(TTSError) as ctx2:
            synthesize("你好", "茉莉", "", api_key="rate", transport=transport)
        self.assertEqual(ctx2.exception.status_code, 429)


class _FakeSocket:
    """Zero-socket in-memory transport compatible with socketserver.StreamRequestHandler."""

    def __init__(self, req_bytes: bytes) -> None:
        self._in = io.BytesIO(req_bytes)
        self._out = io.BytesIO()

    def makefile(self, mode: str = "r", buffering: int = -1):
        if "r" in mode:
            return self._in
        return _SocketWriterAdapter(self)

    def sendall(self, data: bytes) -> None:
        self._out.write(data)

    def send(self, data: bytes) -> int:
        self._out.write(data)
        return len(data)

    def recv(self, n: int) -> bytes:
        return self._in.read(n)

    def setsockopt(self, *args, **kwargs) -> None:
        pass

    def settimeout(self, *args, **kwargs) -> None:
        pass

    def close(self) -> None:
        pass

    @property
    def response_bytes(self) -> bytes:
        return self._out.getvalue()


class _SocketWriterAdapter(io.RawIOBase):
    def __init__(self, sock: _FakeSocket) -> None:
        super().__init__()
        self._sock = sock

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        data = bytes(b)
        self._sock.sendall(data)
        return len(data)


class _SocketPairHTTPMixin:
    @staticmethod
    def _exchange_http(httpd, method: str, target: str, headers: dict[str, str] | None = None, body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
        hdrs = {"Host": "127.0.0.1", "Connection": "close"}
        if headers:
            hdrs.update(headers)
        if body:
            hdrs.setdefault("Content-Length", str(len(body)))
        raw_req = f"{method} {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
        fake_sock = _FakeSocket(raw_req.encode("ascii") + body)
        httpd.RequestHandlerClass(fake_sock, ("127.0.0.1", 0), httpd)
        raw = fake_sock.response_bytes
        head_bytes, resp_body = raw.split(b"\r\n\r\n", 1)
        lines = head_bytes.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split(" ", 2)[1])
        resp_headers = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                resp_headers[k.strip().lower()] = v.strip()
        return status, resp_headers, resp_body


class TestServerAndSecurity(unittest.TestCase, _SocketPairHTTPMixin):
    def test_server_end_to_end_and_auth(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cfg = ConfigStore(td_path / "config.json")
            cfg.update({"output_dir": str(td_path / "out")})
            srv = LocalAppServer(config_store=cfg)
            try:
                # 1. Index injects session token
                status, _h, html_bytes = self._exchange_http(srv._httpd, "GET", "/")
                self.assertEqual(status, 200)
                self.assertIn(srv.session_token, html_bytes.decode("utf-8"))

                # 2. Unauthenticated POST rejected with 403
                status, _h, _b = self._exchange_http(
                    srv._httpd,
                    "POST",
                    "/api/config",
                    headers={"Content-Type": "application/json"},
                    body=b'{"theme":"dark"}',
                )
                self.assertEqual(status, 403)

                # 3. Upload sample WAV -> convert to P3 -> poll -> stream with Range
                sample_wav = _get_or_create_sample_wav(td_path)
                sample_bytes = sample_wav.read_bytes()
                status, _h, up_raw = self._exchange_http(
                    srv._httpd,
                    "POST",
                    "/api/files/upload",
                    headers={
                        "X-Session-Token": srv.session_token,
                        "X-Filename": sample_wav.name,
                    },
                    body=sample_bytes,
                )
                self.assertEqual(status, 200)
                clip_id = json.loads(up_raw.decode("utf-8"))["clip"]["clip_id"]

                status, _h, conv_raw = self._exchange_http(
                    srv._httpd,
                    "POST",
                    "/api/convert/start",
                    headers={
                        "X-Session-Token": srv.session_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"clip_ids": [clip_id], "target_format": "p3"}).encode("utf-8"),
                )
                self.assertEqual(status, 200)
                job_id = json.loads(conv_raw.decode("utf-8"))["job_id"]

                job_data = None
                for _ in range(40):
                    st, _h, j_raw = self._exchange_http(
                        srv._httpd,
                        "GET",
                        f"/api/jobs/{job_id}",
                        headers={"X-Session-Token": srv.session_token},
                    )
                    self.assertEqual(st, 200)
                    j = json.loads(j_raw.decode("utf-8"))["job"]
                    if j["status"] != "running":
                        job_data = j
                        break
                    time.sleep(0.05)

                self.assertIsNotNone(job_data)
                self.assertEqual(job_data["status"], "done")
                out_p3 = Path(job_data["items"][0]["output_path"])
                self.assertTrue(out_p3.exists())
                audio_url = job_data["items"][0]["audio_url"]

                # Range 206 partial content check
                st_r, _h_r, chunk = self._exchange_http(
                    srv._httpd,
                    "GET",
                    audio_url,
                    headers={"Range": "bytes=0-1023"},
                )
                self.assertEqual(st_r, 206)
                self.assertTrue(chunk.startswith(b"RIFF"))
            finally:
                srv.shutdown()
                srv.shutdown()  # Idempotent, must not block

    def test_no_hardcoded_secret_and_no_cdn(self):
        secret_re = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")
        ext_asset_re = re.compile(r'(?:<script[^>]+src|<link[^>]+href|@import\s+url)\s*[=(]?\s*["\']?https?://', re.I)
        for p in STUDIO_DIR.rglob("*"):
            rel_parts = set(p.relative_to(STUDIO_DIR).parts)
            if ".git" in rel_parts or "dist" in rel_parts or "work" in rel_parts:
                continue
            if p.is_file() and p.suffix in {".py", ".md", ".html", ".css", ".js", ".spec", ".ps1", ".txt"}:
                content = p.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(secret_re.search(content), f"Potential API key leaked in {p}")
                if p.parent.name == "web" and p.suffix in {".html", ".css"}:
                    self.assertIsNone(ext_asset_re.search(content), f"External CDN asset found in {p}")

    def test_desktop_bridge_exposes_only_safe_methods_and_valid_filters(self):
        from webview.util import parse_file_type

        bridge = DesktopBridge(app_server=object())
        bridge._attach_window(object())
        public_attrs = sorted(name for name in dir(bridge) if not name.startswith("_"))
        self.assertEqual(public_attrs, ["pick_audio_files", "pick_batch_file", "pick_folder"])
        for name in public_attrs:
            self.assertTrue(callable(getattr(bridge, name)))

        for ft in (
            "音频文件 (*.wav;*.p3;*.mp3;*.flac;*.ogg)",
            "批量文本 (*.txt;*.csv;*.json)",
            "所有文件 (*.*)",
        ):
            desc, exts = parse_file_type(ft)
            self.assertTrue(desc and exts)

    def test_register_files_and_drop_contract(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cfg = ConfigStore(td_path / "config.json")
            srv = LocalAppServer(config_store=cfg)
            try:
                sample_wav = _get_or_create_sample_wav(td_path)
                st, _h, raw = self._exchange_http(
                    srv._httpd,
                    "POST",
                    "/api/files/register",
                    headers={
                        "X-Session-Token": srv.session_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"paths": [str(sample_wav), str(td_path)]}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(len(data["clips"]), 1)
                self.assertEqual(data["clips"][0]["filename"], sample_wav.name)
                self.assertEqual(Path(data["clips"][0]["source_path"]).resolve(), sample_wav.resolve())
                self.assertEqual(len(data["errors"]), 1)
                self.assertIn("文件夹", data["errors"][0])
            finally:
                srv.shutdown()

        app_py = (STUDIO_DIR / "app.py").read_text(encoding="utf-8")
        self.assertIn("DOMEventHandler(_on_drop, True, False)", app_py)
        self.assertNotIn("if not args.smoke_gui:", app_py)

        app_js = (STUDIO_DIR / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("f.pywebviewFullPath", app_js)
        self.assertIn("wireGlobalFileDrop", app_js)
        self.assertIn("__setNativeDropReady", app_js)

        index_html = (STUDIO_DIR / "web" / "index.html").read_text(encoding="utf-8")
        conv_seg = index_html.split('id="panel-convert"', 1)[1].split('id="panel-player"', 1)[0]
        player_seg = index_html.split('id="panel-player"', 1)[1].split("</main>", 1)[0]
        self.assertIn("panel-drop-overlay", conv_seg)
        self.assertIn("panel-drop-overlay", player_seg)

    def test_player_auto_play_config_and_ui_contract(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = ConfigStore(cfg_path)
            self.assertTrue(cfg.get_public_config()["player_auto_play"])
            updated = cfg.update({"player_auto_play": False})
            self.assertFalse(updated["player_auto_play"])
            reloaded = ConfigStore(cfg_path)
            self.assertFalse(reloaded.get_public_config()["player_auto_play"])

        index_html = (STUDIO_DIR / "web" / "index.html").read_text(encoding="utf-8")
        player_seg = index_html.split('id="panel-player"', 1)[1].split("</main>", 1)[0]
        self.assertIn('id="btnAutoPlay"', player_seg)

        app_js = (STUDIO_DIR / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("syncAutoPlayButton", app_js)
        self.assertIn("player_auto_play", app_js)
        self.assertIn("playPlaylistIndex(idx, autoPlay = state.player.autoPlay)", app_js)

    def test_single_style_and_conflict_isolation_contract(self):
        from core.config import DEFAULT_PRESETS, INLINE_TAGS

        dialect_ids = {d["id"] for d in INLINE_TAGS["dialects"]}
        persona_ids = {p["id"] for p in INLINE_TAGS["personas"]}
        for preset in DEFAULT_PRESETS:
            overall = [s for s in preset.get("styles", []) if s not in dialect_ids and s not in persona_ids]
            self.assertLessEqual(len(overall), 1, f"Preset {preset['id']} has multiple overall styles: {overall}")

        index_html = (STUDIO_DIR / "web" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("整体风格（多选", index_html)
        self.assertIn("整体风格（单选，自动隔离冲突人设", index_html)
        self.assertIn("腔调 / 角色 / 唱歌（单选，自动隔离冲突人设", index_html)

        app_js = (STUDIO_DIR / "web" / "app.js").read_text(encoding="utf-8")
        for symbol in (
            "isolateConflictsForSelection",
            "PERSONA_CONFLICT_STYLES",
            "PERSONA_VOICE_COMPAT",
            "PERSONA_DESIGN_HINTS",
            "voiceDesignFromPreset",
        ):
            self.assertIn(symbol, app_js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
