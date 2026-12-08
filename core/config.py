"""Configuration, preset storage, and filename sanitization."""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

APP_NAME = "MiMoVoiceStudio"
DEFAULT_BASE_URL = "https://api.xiaomimimo.com/v1"
DEFAULT_MODEL = "mimo-v2.5-tts"
DEFAULT_VOICEDESIGN_MODEL = "mimo-v2.5-tts-voicedesign"
DEFAULT_TARGET_LUFS = -16.0

DIALECT_PROFILES: dict[str, dict[str, str]] = {
    "四川话": {
        "region": "地道川渝本地人，纯正四川话口音",
        "texture": "声线自然松弛带点烟火气，咬字地道不带普通话播音腔，语速适中轻快。",
        "sample": "哎呀，今天这个天气巴适得很嘛！忙完手头这点事，晚上要不要一起去整顿火锅？",
    },
    "粤语": {
        "region": "地道广州本地人，纯正粤语口音",
        "texture": "声线柔和自然带日常口语松弛感，咬字地道不带普通话腔调，语速自然流畅。",
        "sample": "呢个真係好正啊！你今日得唔得闲，不如阵间一齐去饮茶行街啦？",
    },
    "东北话": {
        "region": "地道东北本地人，纯正东北话口音",
        "texture": "声线爽朗热络，儿化音自然接地气，完全不带普通话播音腔，节奏轻快有感染力。",
        "sample": "哎呀妈呀，今天这天儿也忒冷了吧！快进屋暖和暖和，瞅把你冻得！",
    },
    "河南话": {
        "region": "地道河南本地人，纯正河南话口音",
        "texture": "声线朴实厚道、中气十足，方言调值自然，不带普通话播音腔，节奏稳当。",
        "sample": "中！这事儿办得真得劲儿，咱明天一早再去街上喝碗胡辣汤！",
    },
    "台湾腔": {
        "region": "台湾本地说话习惯，自然柔和的台湾腔口音",
        "texture": "声线温软轻快，尾音微扬带生活化口语松弛感，语速适中。",
        "sample": "欸真的假的啦！这家店的珍珠奶茶超好喝的耶，等一下要不要顺便去买一杯？",
    },
}

VOICEDESIGN_ARCHETYPES: list[dict[str, str]] = [
    {"id": "青年女性", "label": "青年女性", "desc": "青年女性，声线清亮自然"},
    {"id": "成熟女性", "label": "成熟女性", "desc": "成熟女性，声线温润松弛"},
    {"id": "青年男性", "label": "青年男性", "desc": "青年男性，声线清爽有朝气"},
    {"id": "成熟男性", "label": "成熟男性", "desc": "成熟男性，声线低沉醇厚"},
    {"id": "慈祥长辈", "label": "慈祥长辈", "desc": "高龄长辈，声音温软缓慢带点岁月颗粒感"},
]

DEFAULT_VOICES: list[dict[str, str]] = [
    {"id": "茉莉", "name": "茉莉", "desc": "知性女声 · 女", "lang": "zh", "featured": "1"},
    {"id": "冰糖", "name": "冰糖", "desc": "活泼少女 · 女", "lang": "zh", "featured": "1"},
    {"id": "苏打", "name": "苏打", "desc": "阳光少年 · 男", "lang": "zh", "featured": "1"},
    {"id": "白桦", "name": "白桦", "desc": "成熟男声 · 男", "lang": "zh", "featured": "1"},
    {"id": "mimo_default", "name": "系统默认", "desc": "多语种均衡", "lang": "multi", "featured": "0"},
    {"id": "Mia", "name": "Mia", "desc": "Lively Girl · EN", "lang": "en", "featured": "0"},
    {"id": "Chloe", "name": "Chloe", "desc": "Sweet Dreamy · EN", "lang": "en", "featured": "0"},
    {"id": "Milo", "name": "Milo", "desc": "Sunny Boy · EN", "lang": "en", "featured": "0"},
    {"id": "Dean", "name": "Dean", "desc": "Steady Gentle · EN", "lang": "en", "featured": "0"},
]

DEFAULT_PRESETS: list[dict[str, Any]] = [
    {
        "id": "default_warm",
        "name": "默认 · 自然原声",
        "voice_mode": "preset",
        "voice": "茉莉",
        "voice_design": "",
        "styles": [],
        "instruction": "",
        "speed": 1.0,
        "pitch": 0.0,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
    {
        "id": "cheerful_chat",
        "name": "活力聊天",
        "voice_mode": "preset",
        "voice": "茉莉",
        "voice_design": "",
        "styles": ["活泼"],
        "instruction": "语气热情自然，像和老朋友轻松聊天，节奏明快亲切",
        "speed": 1.05,
        "pitch": 0.0,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
    {
        "id": "device_prompt",
        "name": "设备提示音",
        "voice_mode": "preset",
        "voice": "冰糖",
        "voice_design": "",
        "styles": ["干练"],
        "instruction": "声音清晰干脆，语速适中，适合智能硬件播报",
        "speed": 1.0,
        "pitch": 0.0,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
    {
        "id": "narrator_calm",
        "name": "沉稳旁白",
        "voice_mode": "preset",
        "voice": "白桦",
        "voice_design": "",
        "styles": ["深沉"],
        "instruction": "沉稳温暖、带磁性的叙述语气，停顿从容自然",
        "speed": 0.95,
        "pitch": -0.5,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
    {
        "id": "dialect_sichuan",
        "name": "四川话 · 纯正音色设计",
        "voice_mode": "voicedesign",
        "voice": "冰糖",
        "voice_design": "青年女性，地道川渝本地人，纯正四川话口音。声线自然松弛带点俏皮烟火气，咬字地道毫无普通话播音腔，语速适中轻快。",
        "styles": ["四川话"],
        "instruction": "",
        "speed": 1.0,
        "pitch": 0.0,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
    {
        "id": "dialect_cantonese",
        "name": "粤语 · 纯正音色设计",
        "voice_mode": "voicedesign",
        "voice": "冰糖",
        "voice_design": "青年女性，地道广州本地人，纯正粤语口音。声线柔和自然带日常口语松弛感，咬字地道不带普通话腔调，语速自然流畅。",
        "styles": ["粤语"],
        "instruction": "",
        "speed": 1.0,
        "pitch": 0.0,
        "gain": 0.0,
        "lufs_enabled": False,
        "target_lufs": -16.0,
        "builtin": True,
    },
]

_EVENTS_ZH: list[dict[str, str]] = [
    {"label": "[停顿]", "tag": "[停顿]"},
    {"label": "[长停顿]", "tag": "[长停顿]"},
    {"label": "[语速加快]", "tag": "[语速加快]"},
    {"label": "[语速放缓]", "tag": "[语速放缓]"},
    {"label": "[轻声]", "tag": "[轻声]"},
    {"label": "[低语]", "tag": "[低语]"},
    {"label": "[笑]", "tag": "[笑]"},
    {"label": "[轻笑]", "tag": "[轻笑]"},
    {"label": "[爽朗大笑]", "tag": "[爽朗大笑]"},
    {"label": "[苦笑]", "tag": "[苦笑]"},
    {"label": "[叹气]", "tag": "[叹气]"},
    {"label": "[长叹一口气]", "tag": "[长叹一口气]"},
    {"label": "[吸气]", "tag": "[吸气]"},
    {"label": "[咳嗽]", "tag": "[咳嗽]"},
    {"label": "[哽咽]", "tag": "[哽咽]"},
    {"label": "[强调]", "tag": "[强调]"},
]

_EVENTS_EN: list[dict[str, str]] = [
    {"label": "[pause]", "tag": "[pause]"},
    {"label": "[long pause]", "tag": "[long pause]"},
    {"label": "[fast]", "tag": "[fast]"},
    {"label": "[slow]", "tag": "[slow]"},
    {"label": "[whispering]", "tag": "[whispering]"},
    {"label": "[laughs]", "tag": "[laughs]"},
    {"label": "[hearty laugh]", "tag": "[hearty laugh]"},
    {"label": "[sighs]", "tag": "[sighs]"},
    {"label": "[inhale]", "tag": "[inhale]"},
    {"label": "[cough]", "tag": "[cough]"},
    {"label": "[choked up]", "tag": "[choked up]"},
    {"label": "[emphasis]", "tag": "[emphasis]"},
]

INLINE_TAGS: dict[str, Any] = {
    "events": _EVENTS_ZH,
    "events_zh": _EVENTS_ZH,
    "events_en": _EVENTS_EN,
    "styles": [
        {"id": "温柔", "label": "温柔"},
        {"id": "开心", "label": "开心"},
        {"id": "悲伤", "label": "悲伤"},
        {"id": "愤怒", "label": "愤怒"},
        {"id": "严肃", "label": "严肃"},
        {"id": "活泼", "label": "活泼"},
        {"id": "慵懒", "label": "慵懒"},
        {"id": "高冷", "label": "高冷"},
        {"id": "俏皮", "label": "俏皮"},
        {"id": "委屈", "label": "委屈"},
        {"id": "怅然", "label": "怅然"},
        {"id": "磁性", "label": "磁性"},
        {"id": "干练", "label": "干练"},
        {"id": "深沉", "label": "深沉"},
    ],
    "dialects": [
        {"id": "四川话", "label": "四川话"},
        {"id": "粤语", "label": "粤语"},
        {"id": "东北话", "label": "东北话"},
        {"id": "河南话", "label": "河南话"},
        {"id": "台湾腔", "label": "台湾腔"},
    ],
    "personas": [
        {"id": "夹子音", "label": "夹子音"},
        {"id": "御姐音", "label": "御姐音"},
        {"id": "大叔音", "label": "大叔音"},
        {"id": "孙悟空", "label": "孙悟空"},
        {"id": "林黛玉", "label": "林黛玉"},
        {"id": "唱歌", "label": "唱歌模式"},
    ],
    "instructions": [
        "用轻快上扬的语调，语速稍快，声音明亮有活力",
        "用温柔舒缓的语气，语速稍慢，带一点轻柔的气息",
        "声音清晰干脆，语速适中，适合智能硬件播报",
        "语速极慢，沉稳磁性，句间留有自然的停顿",
    ],
}

_KNOWN_AUDIO_EXTS = {".wav", ".p3", ".mp3", ".flac", ".ogg"}
_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def get_app_data_dir() -> Path:
    """Return writable per-user configuration directory."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        path = Path(base) / APP_NAME
    else:
        path = Path(os.path.expanduser("~")) / f".{APP_NAME.lower()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_default_output_dir() -> Path:
    """Return default directory for generated audio files without failing on read-only parents."""
    docs = Path(os.path.expanduser("~")) / "Documents"
    base = docs if docs.exists() else Path(os.path.expanduser("~"))
    out = base / "MiMoVoiceStudio_Output"
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return out


def sanitize_filename(name: str, fallback: str = "audio") -> str:
    """Sanitize a filename stem safely for Windows filesystems."""
    raw = str(name or "").strip()
    if "/" in raw or "\\" in raw:
        raw = raw.replace("\\", "/").split("/")[-1]
    raw = _INVALID_WIN_CHARS.sub("_", raw).strip().strip(".")

    stem, ext = os.path.splitext(raw)
    if ext.lower() in _KNOWN_AUDIO_EXTS and stem:
        raw = stem.strip().strip(".")

    if not raw or raw in {".", ".."}:
        raw = fallback
    if raw.upper() in _RESERVED_WIN_NAMES:
        raw = f"{raw}_clip"
    if len(raw) > 120:
        raw = raw[:120].rstrip(" .")
    return raw or fallback


def _mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return f"{key[:4]}{'•' * min(12, len(key) - 8)}{key[-4:]}"


class ConfigStore:
    """Thread-safe JSON config and custom preset persistence."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = Path(config_path) if config_path else (get_app_data_dir() / "config.json")
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data = self._load_locked()

    def _default_data(self) -> dict[str, Any]:
        return {
            "api_key": "",
            "base_url": DEFAULT_BASE_URL,
            "model": DEFAULT_MODEL,
            "output_dir": str(get_default_output_dir()),
            "theme": "light",
            "p3_lufs_enabled": False,
            "p3_target_lufs": DEFAULT_TARGET_LUFS,
            "player_auto_play": True,
            "custom_presets": [],
        }

    def _load_locked(self) -> dict[str, Any]:
        data = self._default_data()
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k in data:
                        if k in loaded:
                            data[k] = loaded[k]
            except Exception:
                pass
        if data.get("theme") not in ("light", "dark"):
            data["theme"] = "light"
        if not isinstance(data.get("custom_presets"), list):
            data["custom_presets"] = []
        return data

    def _save_locked(self) -> None:
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

    def resolve_api_key(self) -> tuple[str, str]:
        """Return (api_key, source) where source is 'config', 'env', or 'none'."""
        with self._lock:
            stored = str(self._data.get("api_key") or "").strip()
        if stored:
            return stored, "config"
        env_key = os.environ.get("MIMO_API_KEY", "").strip()
        if env_key:
            return env_key, "env"
        return "", "none"

    def get_public_config(self) -> dict[str, Any]:
        """Return config payload safe to expose to the UI."""
        with self._lock:
            key, source = self.resolve_api_key()
            return {
                "has_api_key": bool(key),
                "api_key_source": source,
                "api_key_masked": _mask_api_key(key) if source == "config" else "",
                "base_url": str(self._data.get("base_url") or DEFAULT_BASE_URL),
                "model": str(self._data.get("model") or DEFAULT_MODEL),
                "output_dir": str(self._data.get("output_dir") or get_default_output_dir()),
                "theme": self._data.get("theme", "light"),
                "p3_lufs_enabled": bool(self._data.get("p3_lufs_enabled", False)),
                "p3_target_lufs": float(self._data.get("p3_target_lufs", DEFAULT_TARGET_LUFS)),
                "player_auto_play": bool(self._data.get("player_auto_play", True)),
                "config_path": str(self.config_path),
            }

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Update config fields atomically and return updated public config."""
        with self._lock:
            if patch.get("clear_api_key") is True:
                self._data["api_key"] = ""
            elif "api_key" in patch and patch["api_key"] is not None:
                incoming_key = str(patch["api_key"]).strip()
                if incoming_key and "•" not in incoming_key:
                    self._data["api_key"] = incoming_key

            if "base_url" in patch and patch["base_url"] is not None:
                val = str(patch["base_url"]).strip()
                self._data["base_url"] = val or DEFAULT_BASE_URL

            if "model" in patch and patch["model"] is not None:
                val = str(patch["model"]).strip()
                self._data["model"] = val or DEFAULT_MODEL

            if "output_dir" in patch and patch["output_dir"] is not None:
                val = str(patch["output_dir"]).strip()
                if val:
                    self._data["output_dir"] = val

            if patch.get("theme") in ("light", "dark"):
                self._data["theme"] = patch["theme"]

            if "p3_lufs_enabled" in patch:
                self._data["p3_lufs_enabled"] = bool(patch["p3_lufs_enabled"])

            if "p3_target_lufs" in patch and patch["p3_target_lufs"] is not None:
                val = float(patch["p3_target_lufs"])
                self._data["p3_target_lufs"] = max(-36.0, min(-5.0, val))

            if "player_auto_play" in patch:
                self._data["player_auto_play"] = bool(patch["player_auto_play"])

            self._save_locked()
            return self.get_public_config()

    def get_all_presets(self) -> list[dict[str, Any]]:
        with self._lock:
            builtins = copy.deepcopy(DEFAULT_PRESETS)
            customs = []
            for p in self._data.get("custom_presets", []):
                if isinstance(p, dict) and p.get("id") and p.get("name"):
                    item = dict(p)
                    item["builtin"] = False
                    if not isinstance(item.get("styles"), list):
                        item["styles"] = []
                    if item.get("voice_mode") not in ("preset", "voicedesign"):
                        item["voice_mode"] = "preset"
                    item["voice_design"] = str(item.get("voice_design") or "")
                    customs.append(item)
            return builtins + customs

    def save_preset(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update a user preset."""
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("预设名称不能为空")
        preset_id = str(payload.get("id") or "").strip() or f"custom_{uuid.uuid4().hex[:8]}"
        builtin_ids = {p["id"] for p in DEFAULT_PRESETS}
        if preset_id in builtin_ids:
            preset_id = f"custom_{uuid.uuid4().hex[:8]}"

        raw_styles = payload.get("styles") or []
        styles = [str(s).strip() for s in raw_styles if str(s).strip()] if isinstance(raw_styles, list) else []
        voice_mode = payload.get("voice_mode") if payload.get("voice_mode") in ("preset", "voicedesign") else "preset"

        preset = {
            "id": preset_id,
            "name": name[:40],
            "voice_mode": voice_mode,
            "voice": str(payload.get("voice") or "茉莉").strip() or "茉莉",
            "voice_design": str(payload.get("voice_design") or "").strip(),
            "styles": styles,
            "instruction": str(payload.get("instruction") or "").strip(),
            "speed": float(payload.get("speed", 1.0)),
            "pitch": float(payload.get("pitch", 0.0)),
            "gain": float(payload.get("gain", 0.0)),
            "lufs_enabled": bool(payload.get("lufs_enabled", False)),
            "target_lufs": float(payload.get("target_lufs", DEFAULT_TARGET_LUFS)),
            "builtin": False,
        }

        with self._lock:
            customs = [p for p in self._data.get("custom_presets", []) if p.get("id") != preset_id]
            customs.append(preset)
            self._data["custom_presets"] = customs
            self._save_locked()
        return preset

    def delete_preset(self, preset_id: str) -> None:
        builtin_ids = {p["id"] for p in DEFAULT_PRESETS}
        if preset_id in builtin_ids:
            raise ValueError("内置预设不可删除")
        with self._lock:
            before = len(self._data.get("custom_presets", []))
            after_list = [p for p in self._data.get("custom_presets", []) if p.get("id") != preset_id]
            if len(after_list) == before:
                raise KeyError("预设不存在")
            self._data["custom_presets"] = after_list
            self._save_locked()
