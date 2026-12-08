"""Desktop entry point for MiMo Voice Studio (pywebview + Edge WebView2)."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any

# Critical: configure bundled/conda DLL directories before importing opuslib/audio modules
from core.opus_codec import configure_native_dll_paths, get_loaded_opus_dir

configure_native_dll_paths()

from core.audio_io import SUPPORTED_FORMATS, parse_batch_file, read_audio, write_audio  # noqa: E402
from core.config import ConfigStore, get_app_data_dir  # noqa: E402
from core.dsp import apply_dsp  # noqa: E402
from core.opus_codec import decode_p3_bytes_to_pcm, encode_pcm_to_p3_bytes  # noqa: E402
from server import LocalAppServer, resolve_web_dir  # noqa: E402


def _show_error_dialog(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
            return
        except Exception:
            pass
    print(f"[{title}] {message}", file=sys.stderr)


def run_self_test(out_path: str | None = None) -> int:
    """Verify bundled DLLs, audio formats, WSOLA/soxr DSP, LUFS, TLS certs, web assets, and webview."""
    import certifi
    import numpy as np
    import soundfile as sf  # noqa: F401
    import webview  # noqa: F401

    report: dict[str, Any] = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "meipass": getattr(sys, "_MEIPASS", None),
        "opus_dir": get_loaded_opus_dir(),
        "checks": {},
    }

    try:
        # 1. Synthetic 440 Hz tone at 24000 Hz (1.2s)
        sr = 24000
        t = np.linspace(0.0, 1.2, int(sr * 1.2), endpoint=False, dtype=np.float32)
        tone = (0.35 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)

        # 2. P3 round-trip (including non-multiple sample length)
        p3_bytes, frame_count = encode_pcm_to_p3_bytes(tone, sr)
        pcm_16k, sr_16k, p3_info = decode_p3_bytes_to_pcm(p3_bytes)
        assert sr_16k == 16000 and frame_count == p3_info["frame_count"] and pcm_16k.size > 0
        report["checks"]["p3_roundtrip"] = {"ok": True, "frames": frame_count, "bytes": len(p3_bytes)}

        # 3. Full format write & read (wav, p3, mp3, flac, ogg)
        fmt_results = {}
        with tempfile.TemporaryDirectory(prefix="mimo_selftest_") as td:
            td_path = Path(td)
            for fmt in SUPPORTED_FORMATS:
                out_f = td_path / f"probe.{fmt}"
                write_audio(out_f, tone, sr, fmt, lufs_enabled=(fmt == "p3"), target_lufs=-16.0)
                dec, dec_sr, _meta = read_audio(out_f)
                assert dec.size > 0 and dec_sr > 0
                fmt_results[fmt] = {"ok": True, "size": out_f.stat().st_size}
        report["checks"]["formats"] = fmt_results

        # 4. DSP (WSOLA speed + soxr pitch + gain + LUFS)
        dsp_out, warns = apply_dsp(tone, sr, speed=1.25, pitch_semitones=2.0, gain_db=-1.5, lufs_enabled=True)
        assert dsp_out.size > 0 and abs(len(dsp_out) / len(tone) - (1.0 / 1.25)) < 0.1
        report["checks"]["dsp_wsola_soxr_lufs"] = {"ok": True, "warnings": warns}

        # 5. Web assets & certifi
        web_dir = resolve_web_dir()
        required_web = ["index.html", "styles.css", "app.js"]
        missing_web = [f for f in required_web if not (web_dir / f).is_file()]
        assert not missing_web, f"Missing web assets: {missing_web}"
        assert Path(certifi.where()).is_file(), "Missing certifi CA bundle"
        report["checks"]["web_assets"] = {"ok": True, "dir": str(web_dir)}
        report["checks"]["certifi"] = {"ok": True, "ca_bundle": certifi.where()}
        report["checks"]["webview_import"] = {"ok": True}

        report["ok"] = True
        exit_code = 0
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = 1

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out_path:
        Path(out_path).write_text(text, encoding="utf-8")
    try:
        print(text)
    except Exception:
        pass
    return exit_code


class DesktopBridge:
    """JavaScript-to-Python native dialog bridge for pywebview.

    IMPORTANT: Keep internal references private (leading `_`) so pywebview's
    recursive JS API inspector does not traverse WinForms/.NET objects.
    """

    def __init__(self, app_server: LocalAppServer) -> None:
        self._app_server = app_server
        self._window = None

    def _attach_window(self, window) -> None:
        self._window = window

    def _dialog_enum(self, webview_mod, kind: str):
        fd = getattr(webview_mod, "FileDialog", None)
        if fd is not None:
            return getattr(fd, kind)
        legacy = {"OPEN": "OPEN_DIALOG", "FOLDER": "FOLDER_DIALOG", "SAVE": "SAVE_DIALOG"}
        return getattr(webview_mod, legacy[kind])

    def pick_audio_files(self) -> dict[str, Any]:
        import webview

        if not self._window:
            return {"ok": False, "error": "窗口未就绪"}
        result = self._window.create_file_dialog(
            self._dialog_enum(webview, "OPEN"),
            allow_multiple=True,
            file_types=("音频文件 (*.wav;*.p3;*.mp3;*.flac;*.ogg)", "所有文件 (*.*)"),
        )
        if not result:
            return {"ok": True, "clips": [], "cancelled": True}

        clips = []
        errors = []
        for path in result:
            try:
                entry = self._app_server.clips.register_local_file(path, is_temp=False)
                clips.append(self._app_server._clip_descriptor(entry))
            except Exception as exc:
                errors.append(f"{Path(path).name}: {exc}")
        return {"ok": True, "clips": clips, "errors": errors}

    def pick_batch_file(self) -> dict[str, Any]:
        import webview

        if not self._window:
            return {"ok": False, "error": "窗口未就绪"}
        result = self._window.create_file_dialog(
            self._dialog_enum(webview, "OPEN"),
            allow_multiple=False,
            file_types=("批量文本 (*.txt;*.csv;*.json)", "所有文件 (*.*)"),
        )
        if not result:
            return {"ok": True, "items": [], "cancelled": True}

        path = Path(result[0])
        items = parse_batch_file(path.read_bytes(), path.name)
        return {"ok": True, "items": items, "filename": path.name}

    def pick_folder(self, initial_dir: str = "") -> dict[str, Any]:
        import webview

        if not self._window:
            return {"ok": False, "error": "窗口未就绪"}
        kwargs: dict[str, Any] = {}
        if initial_dir and Path(initial_dir).is_dir():
            kwargs["directory"] = initial_dir
        result = self._window.create_file_dialog(self._dialog_enum(webview, "FOLDER"), **kwargs)
        if not result:
            return {"ok": True, "path": None, "cancelled": True}
        return {"ok": True, "path": str(result[0])}


class _LogCollector(logging.Handler):
    """Capture pywebview ERROR/CRITICAL log records during GUI smoke checks."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MiMo Voice Studio")
    parser.add_argument("--self-test", action="store_true", help="Run offline frozen self-test and exit")
    parser.add_argument("--smoke-gui", action="store_true", help="Open real WebView2 window, verify responsiveness, and exit")
    parser.add_argument("--self-test-out", type=str, default=None, help="Optional file path to write test JSON")
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test(args.self_test_out)

    try:
        import webview
    except Exception as exc:
        _show_error_dialog("启动失败", f"无法加载桌面 WebView 组件:\n{exc}")
        return 1

    log_collector: _LogCollector | None = None
    if args.smoke_gui:
        log_collector = _LogCollector()
        logging.getLogger("pywebview").addHandler(log_collector)

    config_store = ConfigStore()
    pub_cfg = config_store.get_public_config()
    bg_color = "#161513" if pub_cfg.get("theme") == "dark" else "#F2F0E9"

    app_server = LocalAppServer(config_store=config_store)
    url = app_server.start()
    atexit.register(app_server.shutdown)

    bridge = DesktopBridge(app_server)
    window = webview.create_window(
        title="MiMo Voice Studio",
        url=url,
        js_api=bridge,
        width=1160,
        height=780,
        min_size=(900, 620),
        background_color=bg_color,
        text_select=True,
    )
    bridge._attach_window(window)

    def _on_closed() -> None:
        app_server.shutdown()

    try:
        window.events.closed += _on_closed
    except Exception:
        pass

    smoke_state: dict[str, Any] = {"ok": False, "errors": []}
    smoke_wav_cleanup: Path | None = None

    def _on_loaded() -> None:
        try:
            from webview.dom import DOMEventHandler

            def _on_drop(e):
                try:
                    files = (e.get("dataTransfer") or {}).get("files") or []
                    if not files:
                        return
                    paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                    payload = json.dumps(paths, ensure_ascii=False)
                    window.evaluate_js(f"window.__onNativeFileDrop && window.__onNativeFileDrop({payload})")
                except Exception:
                    logging.getLogger("pywebview").exception("Error handling native file drop")

            window.dom.document.events.drop += DOMEventHandler(_on_drop, True, False)
            window.evaluate_js(
                "window.__setNativeDropReady ? window.__setNativeDropReady(true) : (window.__nativeDropReady = true)"
            )
        except Exception:
            logging.getLogger("pywebview").exception("Failed to attach native file drop handler")

    try:
        window.events.loaded += _on_loaded
    except Exception as exc:
        logging.getLogger("pywebview").warning("Failed to bind loaded drop hook: %s", exc)

    if args.smoke_gui:
        def _watchdog() -> None:
            time.sleep(12.0)
            smoke_state["errors"] = list(log_collector.messages if log_collector else []) + ["GUI smoke timed out after 12s"]
            if args.self_test_out:
                Path(args.self_test_out).write_text(json.dumps(smoke_state, ensure_ascii=False, indent=2), encoding="utf-8")
            os._exit(2)

        threading.Thread(target=_watchdog, daemon=True).start()

        def _on_smoke_loaded() -> None:
            nonlocal smoke_wav_cleanup
            try:
                import numpy as np
                from webview.dom import _dnd_state

                native_drop_ready = False
                pills_ready = False
                for _ in range(40):
                    time.sleep(0.05)
                    probe_ready = window.evaluate_js(
                        "Boolean(window.__nativeDropReady) && document.querySelectorAll('#stylePillsRow .tag-btn').length > 0"
                    )
                    if probe_ready:
                        native_drop_ready = True
                        pills_ready = True
                        break
                if not native_drop_ready:
                    native_drop_ready = bool(window.evaluate_js("Boolean(window.__nativeDropReady)"))

                dnd_listeners = int(_dnd_state.get("num_listeners", 0))

                style_probe_raw = window.evaluate_js(
                    """
                    (function() {
                      function clickTag(rowId, label) {
                        var btns = Array.from(document.querySelectorAll('#' + rowId + ' .tag-btn'));
                        var target = btns.find(function(b) { return b.textContent.trim() === label; });
                        if (target) target.click();
                        return Boolean(target);
                      }
                      function activeLabels(rowId) {
                        return Array.from(document.querySelectorAll('#' + rowId + ' .tag-btn.active')).map(function(b) {
                          return b.textContent.trim();
                        });
                      }
                      var tabTts = document.querySelector('.nav-tab[data-tab="tts"]');
                      if (tabTts) tabTts.click();

                      // 1. Single-select check
                      clickTag('stylePillsRow', '温柔');
                      clickTag('stylePillsRow', '开心');
                      var step1Styles = activeLabels('stylePillsRow');

                      // 2. Style auto-clears preset instruction
                      var presetSel = document.getElementById('presetSelect');
                      var instr = document.getElementById('directorInstruction');
                      if (presetSel) {
                        presetSel.value = 'cheerful_chat';
                        presetSel.dispatchEvent(new Event('change', { bubbles: true }));
                      }
                      var step2HadInstr = Boolean(instr && instr.value.trim().length > 0);
                      clickTag('stylePillsRow', '悲伤');
                      var step2Styles = activeLabels('stylePillsRow');
                      var step2InstrCleared = Boolean(instr && instr.value.trim() === '');

                      // 3. Mandarin-anchor style isolates selected dialect
                      clickTag('dialectPillsRow', '四川话');
                      var step3DialectOn = activeLabels('dialectPillsRow');
                      clickTag('stylePillsRow', '深沉');
                      var step3DialectAfter = activeLabels('dialectPillsRow');

                      // 4. Persona isolates voice gender & singing clears styles/dialect
                      var vc = document.getElementById('customVoiceInput');
                      if (vc) {
                        vc.value = '茉莉';
                        vc.dispatchEvent(new Event('input', { bubbles: true }));
                      }
                      clickTag('personaPillsRow', '大叔音');
                      var step4Voice = vc ? vc.value.trim() : '';
                      clickTag('dialectPillsRow', '粤语');
                      clickTag('personaPillsRow', '唱歌模式');
                      var step4SingingStyles = activeLabels('stylePillsRow');
                      var step4SingingDialects = activeLabels('dialectPillsRow');

                      var clrBtn = document.getElementById('btnClearStyles');
                      if (clrBtn) clrBtn.click();
                      if (presetSel) {
                        presetSel.value = 'default_warm';
                        presetSel.dispatchEvent(new Event('change', { bubbles: true }));
                      }

                      var ok = (
                        step1Styles.length === 1 && step1Styles[0] === '开心' &&
                        step2HadInstr === true &&
                        step2Styles.length === 1 && step2Styles[0] === '悲伤' &&
                        step2InstrCleared === true &&
                        step3DialectOn.length === 1 && step3DialectOn[0] === '四川话' &&
                        step3DialectAfter.length === 0 &&
                        step4Voice === '白桦' &&
                        step4SingingStyles.length === 0 &&
                        step4SingingDialects.length === 0
                      );
                      return JSON.stringify({
                        ok: ok,
                        step1Styles: step1Styles,
                        step2HadInstr: step2HadInstr,
                        step2Styles: step2Styles,
                        step2InstrCleared: step2InstrCleared,
                        step3DialectOn: step3DialectOn,
                        step3DialectAfter: step3DialectAfter,
                        step4Voice: step4Voice,
                        step4SingingStyles: step4SingingStyles,
                        step4SingingDialects: step4SingingDialects
                      });
                    })();
                    """
                )
                style_probe = json.loads(style_probe_raw) if isinstance(style_probe_raw, str) else (style_probe_raw or {})
                style_isolation_ok = bool(pills_ready and style_probe.get("ok") is True)

                sr_smoke = 16000
                t_arr = np.linspace(0.0, 0.15, int(sr_smoke * 0.15), endpoint=False, dtype=np.float32)
                tone_smoke = (0.25 * np.sin(2.0 * np.pi * 440.0 * t_arr)).astype(np.float32)
                smoke_wav = Path(tempfile.gettempdir()) / f"mimo_smoke_drop_{os.getpid()}.wav"
                write_audio(smoke_wav, tone_smoke, sr_smoke, "wav")
                smoke_wav_cleanup = smoke_wav

                drag_probe_raw = window.evaluate_js(
                    """
                    (function() {
                      var tab = document.querySelector('.nav-tab[data-tab="player"]');
                      if (tab) tab.click();
                      var dt = new DataTransfer();
                      dt.items.add(new File(["RIFF"], "probe.wav", { type: "audio/wav" }));
                      var bigWave = document.getElementById("bigWave");
                      var playlistBox = document.getElementById("playlistBox");
                      var panelPlayer = document.getElementById("panel-player");
                      var enterEv = new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt });
                      if (bigWave) bigWave.dispatchEvent(enterEv);
                      var overBigEv = new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt });
                      if (bigWave) bigWave.dispatchEvent(overBigEv);
                      var overlayActiveDuringDrag = Boolean(panelPlayer && panelPlayer.classList.contains("drag-over"));
                      var overPlayEv = new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt });
                      if (playlistBox) playlistBox.dispatchEvent(overPlayEv);
                      var leaveEv = new DragEvent("dragleave", { bubbles: true, cancelable: true, dataTransfer: dt });
                      if (bigWave) bigWave.dispatchEvent(leaveEv);
                      var overlayClearedAfterDrag = Boolean(panelPlayer && !panelPlayer.classList.contains("drag-over"));
                      var autoBtn = document.getElementById("btnAutoPlay");
                      var autoInitLabel = autoBtn ? autoBtn.textContent.trim() : "";
                      var autoInitPressed = autoBtn ? autoBtn.getAttribute("aria-pressed") : "";
                      if (autoBtn) autoBtn.click();
                      var autoOffLabel = autoBtn ? autoBtn.textContent.trim() : "";
                      var autoOffPressed = autoBtn ? autoBtn.getAttribute("aria-pressed") : "";
                      return JSON.stringify({
                        bigWavePrevented: overBigEv.defaultPrevented,
                        playlistPrevented: overPlayEv.defaultPrevented,
                        overlayActiveDuringDrag: overlayActiveDuringDrag,
                        overlayClearedAfterDrag: overlayClearedAfterDrag,
                        autoInitLabel: autoInitLabel,
                        autoInitPressed: autoInitPressed,
                        autoOffLabel: autoOffLabel,
                        autoOffPressed: autoOffPressed
                      });
                    })();
                    """
                )
                drag_probe = json.loads(drag_probe_raw) if isinstance(drag_probe_raw, str) else (drag_probe_raw or {})

                window.evaluate_js(
                    f"window.__onNativeFileDrop && window.__onNativeFileDrop({json.dumps([str(smoke_wav)], ensure_ascii=False)})"
                )
                player_count_first = 0
                player_title = ""
                for _ in range(40):
                    time.sleep(0.05)
                    state_raw = window.evaluate_js(
                        "JSON.stringify({count: document.querySelectorAll('#playlistBox .playlist-item').length, title: (document.getElementById('playerTitle') || {}).textContent || ''})"
                    )
                    st_obj = json.loads(state_raw) if isinstance(state_raw, str) else (state_raw or {})
                    player_count_first = int(st_obj.get("count") or 0)
                    player_title = str(st_obj.get("title") or "")
                    if player_count_first >= 1:
                        break

                window.evaluate_js(
                    f"window.__onNativeFileDrop && window.__onNativeFileDrop({json.dumps([str(smoke_wav)], ensure_ascii=False)})"
                )
                time.sleep(0.25)
                dedup_raw = window.evaluate_js(
                    "JSON.stringify({count: document.querySelectorAll('#playlistBox .playlist-item').length, title: document.title, apiKeys: window.pywebview && window.pywebview.api ? Object.keys(window.pywebview.api).sort() : [], autoBtnOnAfter: (function(){ var b=document.getElementById('btnAutoPlay'); if(b) b.click(); return b ? {text: b.textContent.trim(), pressed: b.getAttribute('aria-pressed')} : null; })()})"
                )
                parsed = json.loads(dedup_raw) if isinstance(dedup_raw, str) else (dedup_raw or {})
                player_count_dedup = int(parsed.get("count") or 0)
                auto_on_after = parsed.get("autoBtnOnAfter") or {}
                auto_play_toggle_ok = (
                    drag_probe.get("autoInitLabel") == "自动播放: 开"
                    and drag_probe.get("autoInitPressed") == "true"
                    and drag_probe.get("autoOffLabel") == "自动播放: 关"
                    and drag_probe.get("autoOffPressed") == "false"
                    and auto_on_after.get("text") == "自动播放: 开"
                    and auto_on_after.get("pressed") == "true"
                )

                window.evaluate_js("var s = document.getElementById('btnPlayerStop'); if (s) s.click();")

                errors = list(log_collector.messages if log_collector else [])
                api_keys = parsed.get("apiKeys") or []
                ok = (
                    len(errors) == 0
                    and api_keys == ["pick_audio_files", "pick_batch_file", "pick_folder"]
                    and native_drop_ready is True
                    and dnd_listeners >= 1
                    and drag_probe.get("bigWavePrevented") is True
                    and drag_probe.get("playlistPrevented") is True
                    and drag_probe.get("overlayActiveDuringDrag") is True
                    and drag_probe.get("overlayClearedAfterDrag") is True
                    and style_isolation_ok is True
                    and auto_play_toggle_ok is True
                    and player_count_first == 1
                    and player_count_dedup == 1
                    and player_title == smoke_wav.name
                )
                smoke_state.update(
                    {
                        "ok": ok,
                        "title": parsed.get("title"),
                        "apiKeys": api_keys,
                        "nativeDropReady": native_drop_ready,
                        "dndListeners": dnd_listeners,
                        "styleIsolationOk": style_isolation_ok,
                        "styleProbe": style_probe,
                        "bigWavePrevented": drag_probe.get("bigWavePrevented"),
                        "playlistPrevented": drag_probe.get("playlistPrevented"),
                        "overlayActiveDuringDrag": drag_probe.get("overlayActiveDuringDrag"),
                        "overlayClearedAfterDrag": drag_probe.get("overlayClearedAfterDrag"),
                        "autoPlayToggleOk": auto_play_toggle_ok,
                        "playerDropAddedCount": player_count_first,
                        "playerDropDedupCount": player_count_dedup,
                        "playerTitle": player_title,
                        "errors": errors,
                    }
                )
            except Exception as exc:
                smoke_state["errors"].append(f"{type(exc).__name__}: {exc}")
            finally:
                if args.self_test_out:
                    Path(args.self_test_out).write_text(
                        json.dumps(smoke_state, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                try:
                    window.destroy()
                except Exception:
                    os._exit(0 if smoke_state.get("ok") else 1)

        window.events.loaded += _on_smoke_loaded

    webview_storage_dir = get_app_data_dir() / "webview"
    webview_storage_dir.mkdir(parents=True, exist_ok=True)
    webview_storage = str(webview_storage_dir)
    try:
        webview.start(
            gui="edgechromium",
            storage_path=webview_storage,
            private_mode=False,
        )
    except TypeError:
        webview.start(gui="edgechromium")
    except Exception as exc:
        app_server.shutdown()
        _show_error_dialog(
            "WebView2 启动失败",
            f"需要 Windows 系统内置的 Microsoft Edge WebView2 Runtime。\n"
            f"请安装或修复 Edge WebView2 后重试。\n\n详细信息：{exc}",
        )
        return 1

    app_server.shutdown()
    if smoke_wav_cleanup is not None:
        try:
            smoke_wav_cleanup.unlink(missing_ok=True)
        except OSError:
            pass
    if args.smoke_gui:
        return 0 if smoke_state.get("ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
