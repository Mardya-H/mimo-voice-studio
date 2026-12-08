"""Xiaomi MiMo TTS HTTP client using httpx + certifi (OpenAI Chat Completions compatible)."""

from __future__ import annotations

import base64
import re
from typing import Any

import certifi
import httpx

from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, DEFAULT_VOICEDESIGN_MODEL, DIALECT_PROFILES

_LEGACY_STYLE_RE = re.compile(r"<\s*style\s*>(.*?)<\s*/\s*style\s*>", re.IGNORECASE | re.DOTALL)
_LEADING_STYLE_RE = re.compile(r"^\s*[\(（]([^()（）]+)[\)）]\s*")
_LEADING_SHORT_PAREN_RE = re.compile(r"^\s*[\(（][^()（）]{1,40}[\)）]\s*")
_INLINE_BRACKET_RE = re.compile(r"\[[^\[\]]{1,24}\]")


class TTSError(Exception):
    """User-facing TTS synthesis error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def strip_audio_tags(text: str) -> str:
    """Strip audio/style tags when targeting mimo-v2.5-tts-voicedesign (which rejects tags)."""
    cleaned = _LEGACY_STYLE_RE.sub("", (text or "").strip())
    cleaned = _LEADING_SHORT_PAREN_RE.sub("", cleaned)
    cleaned = _INLINE_BRACKET_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def compose_tts_messages(
    text: str,
    instruction: str = "",
    styles: list[str] | None = None,
    model: str = DEFAULT_MODEL,
    voice_mode: str = "preset",
    voice_design: str = "",
    strip_tags_in_voicedesign: bool = True,
) -> list[dict[str, str]]:
    """Compose MiMo-V2.5-TTS compliant messages payload.

    Preset mode (`mimo-v2.5-tts`):
      - Normalizes `<style>...</style>` to `(...)`.
      - Places `(style ...)` or `(唱歌)` strictly at index 0 of `assistant` content.
      - Never injects synthetic `user` prompt so selected dialects are not polluted;
        only includes `user` when the user explicitly wrote a director instruction.

    VoiceDesign mode (`mimo-v2.5-tts-voicedesign`):
      - Strips `[tag]` / `(tag)` markers from `assistant` if `strip_tags_in_voicedesign=True`.
      - Builds `user` voice & dialect identity description cleanly (without `audio.voice` binding).
    """
    raw_text = (text or "").strip()
    clean_instruction = (instruction or "").strip()
    clean_design = (voice_design or "").strip()

    style_list: list[str] = []
    for raw in styles or []:
        tok = str(raw or "").strip()
        if tok and tok not in style_list:
            style_list.append(tok)

    is_voicedesign = (voice_mode == "voicedesign") or ("voicedesign" in (model or "").lower())

    if is_voicedesign:
        final_text = strip_audio_tags(raw_text) if strip_tags_in_voicedesign else raw_text
        non_singing = [s for s in style_list if s.lower() not in {"唱歌", "sing", "singing"}]
        base_desc = clean_design

        if not base_desc and non_singing:
            dialect = next((s for s in non_singing if s in DIALECT_PROFILES), None)
            tones = [s for s in non_singing if s != dialect]
            if dialect:
                prof = DIALECT_PROFILES[dialect]
                base_desc = f"青年女性，{prof['region']}。{prof['texture']}"
            if tones:
                tone_str = f"整体呈现{'、'.join(tones)}的语气底色。"
                base_desc = f"{base_desc}{tone_str}" if base_desc else f"成年人声线，{tone_str}"
        elif base_desc and non_singing:
            missing_tones = [s for s in non_singing if s not in DIALECT_PROFILES and s not in base_desc]
            if missing_tones:
                base_desc = f"{base_desc} 整体带{'、'.join(missing_tones)}的语气底色。"

        if base_desc and clean_instruction:
            user_content = base_desc if clean_instruction in base_desc else f"{base_desc} {clean_instruction}"
        else:
            user_content = base_desc or clean_instruction

        messages: list[dict[str, str]] = []
        if user_content:
            messages.append({"role": "user", "content": user_content})
        messages.append({"role": "assistant", "content": final_text})
        return messages

    # Preset voice mode: strictly follow official SKILL.md without synthetic user prompts
    clean_text = _LEGACY_STYLE_RE.sub(lambda m: f"({m.group(1).strip()})", raw_text)
    is_singing = any(s.lower() in {"唱歌", "sing", "singing"} for s in style_list)

    final_text = clean_text
    if style_list:
        m = _LEADING_STYLE_RE.match(clean_text)
        existing_tokens: list[str] = []
        body = clean_text
        if m:
            existing_tokens = [x.strip() for x in m.group(1).split() if x.strip()]
            body = clean_text[m.end() :]

        if is_singing:
            final_text = f"(唱歌){body}"
        else:
            merged: list[str] = []
            for tok in style_list + existing_tokens:
                if tok not in merged:
                    merged.append(tok)
            final_text = f"({' '.join(merged)}){body}"

    messages = []
    if clean_instruction:
        messages.append({"role": "user", "content": clean_instruction})
    messages.append({"role": "assistant", "content": final_text})
    return messages


def build_tts_request_body(
    text: str,
    voice: str = "茉莉",
    instruction: str = "",
    model: str = DEFAULT_MODEL,
    styles: list[str] | None = None,
    voice_mode: str = "preset",
    voice_design: str = "",
    strip_tags_in_voicedesign: bool = True,
) -> dict[str, Any]:
    """Build complete MiMo /chat/completions request JSON for preset or voicedesign mode."""
    clean_text = (text or "").strip()
    if not clean_text:
        raise TTSError("合成文本不能为空")

    configured_model = (model or DEFAULT_MODEL).strip()
    use_voicedesign = (voice_mode == "voicedesign") or (
        voice_mode != "preset" and "voicedesign" in configured_model.lower()
    )
    if voice_mode == "voicedesign":
        effective_model = configured_model if "voicedesign" in configured_model.lower() else DEFAULT_VOICEDESIGN_MODEL
    elif voice_mode == "preset":
        effective_model = DEFAULT_MODEL if "voicedesign" in configured_model.lower() else configured_model
    else:
        effective_model = configured_model

    messages = compose_tts_messages(
        clean_text,
        instruction=instruction,
        styles=styles,
        model=effective_model,
        voice_mode="voicedesign" if use_voicedesign else "preset",
        voice_design=voice_design,
        strip_tags_in_voicedesign=strip_tags_in_voicedesign,
    )

    if use_voicedesign:
        has_user = any(m.get("role") == "user" and m.get("content", "").strip() for m in messages)
        if not has_user:
            raise TTSError("音色设计模式需要填写音色/方言描述")
        asst = next((m.get("content", "") for m in messages if m.get("role") == "assistant"), "")
        if not asst.strip():
            raise TTSError("清理括号标签后正文为空，请补充实际朗读文本")
        audio_cfg: dict[str, Any] = {"format": "wav"}
    else:
        audio_cfg = {
            "format": "wav",
            "voice": (voice or "茉莉").strip(),
        }

    return {
        "model": effective_model,
        "messages": messages,
        "audio": audio_cfg,
    }


def _extract_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if payload.get("message"):
                return str(payload["message"])
    except Exception:
        pass
    text = (response.text or "").strip()
    return text[:240] if text else f"HTTP {response.status_code}"


def _build_client(timeout: httpx.Timeout, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "verify": certifi.where(),
    }
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)


def synthesize(
    text: str,
    voice: str,
    instruction: str,
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    styles: list[str] | None = None,
    voice_mode: str = "preset",
    voice_design: str = "",
    strip_tags_in_voicedesign: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> bytes:
    """Call MiMo Chat Completions TTS endpoint and return raw WAV bytes."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise TTSError("尚未配置 MiMo API Key，请先在右上角「设置」中填写")

    payload = build_tts_request_body(
        text=text,
        voice=voice,
        instruction=instruction,
        model=model,
        styles=styles,
        voice_mode=voice_mode,
        voice_design=voice_design,
        strip_tags_in_voicedesign=strip_tags_in_voicedesign,
    )
    endpoint = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {clean_key}",
        "Content-Type": "application/json",
    }

    timeout = httpx.Timeout(connect=15.0, read=90.0, write=15.0, pool=15.0)
    try:
        with _build_client(timeout, transport=transport) as client:
            resp = client.post(endpoint, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise TTSError("请求 MiMo 接口超时，请检查网络或稍后重试") from exc
    except httpx.RequestError as exc:
        raise TTSError(f"无法连接到 MiMo 接口: {exc}") from exc

    if resp.status_code in (401, 403):
        detail = _extract_error_detail(resp)
        raise TTSError(f"API Key 无效或无权限 ({detail})", status_code=resp.status_code)
    if resp.status_code == 404:
        detail = _extract_error_detail(resp)
        raise TTSError(f"接口地址或模型名不存在 ({detail})", status_code=404)
    if resp.status_code == 429:
        raise TTSError("请求过于频繁 (429)，请稍后再试", status_code=429)
    if resp.status_code >= 500:
        detail = _extract_error_detail(resp)
        raise TTSError(f"MiMo 服务端异常 ({resp.status_code}: {detail})", status_code=resp.status_code)
    if resp.status_code >= 400:
        detail = _extract_error_detail(resp)
        raise TTSError(f"合成请求被拒绝 ({resp.status_code}): {detail}", status_code=resp.status_code)

    try:
        data = resp.json()
    except Exception as exc:
        raise TTSError("MiMo 返回了非 JSON 响应") from exc

    if isinstance(data, dict) and "error" in data and data["error"]:
        raise TTSError(f"接口返回错误: {data['error']}")

    try:
        audio_b64 = data["choices"][0]["message"]["audio"]["data"]
    except (KeyError, IndexError, TypeError) as exc:
        raise TTSError("响应中缺少音频数据 (choices[0].message.audio.data)") from exc

    if not audio_b64:
        raise TTSError("服务端返回的音频数据为空")

    try:
        return base64.b64decode(audio_b64)
    except Exception as exc:
        raise TTSError("音频 Base64 解码失败") from exc


def test_connection(
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Verify MiMo API connectivity and key validity cleanly."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise TTSError("请先填写 API Key")

    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    headers = {"Authorization": f"Bearer {clean_key}"}
    timeout = httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)

    try:
        with _build_client(timeout, transport=transport) as client:
            resp = client.get(f"{base}/models", headers=headers)
            if resp.status_code == 200:
                return {"ok": True, "message": "连接正常，API Key 验证通过"}
            if resp.status_code in (401, 403):
                raise TTSError(f"API Key 无效或无权限 ({_extract_error_detail(resp)})", status_code=resp.status_code)
            if resp.status_code in (404, 405):
                wav_bytes = synthesize(
                    text="你好",
                    voice="茉莉",
                    instruction="",
                    api_key=clean_key,
                    base_url=base,
                    model=model,
                    transport=transport,
                )
                return {"ok": True, "message": f"连接与合成接口可用（返回 {len(wav_bytes)} 字节）"}
            raise TTSError(f"接口响应异常 ({resp.status_code}): {_extract_error_detail(resp)}", status_code=resp.status_code)
    except TTSError:
        raise
    except httpx.TimeoutException as exc:
        raise TTSError("连接超时，请检查网络或代理设置") from exc
    except httpx.RequestError as exc:
        raise TTSError(f"网络连接失败: {exc}") from exc
