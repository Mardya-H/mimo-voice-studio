/* MiMo Voice Studio — Frontend State, Audio Waveform Engine & API Client */

(() => {
  "use strict";

  const tokenMeta = document.querySelector('meta[name="session-token"]');
  const SESSION_TOKEN = tokenMeta ? tokenMeta.getAttribute("content") || "" : "";

  const state = {
    activeTab: "tts",
    config: null,
    voices: [],
    presets: [],
    tags: { events: [], events_zh: [], events_en: [], styles: [], dialects: [], personas: [], instructions: [] },
    dialectProfiles: {},
    voicedesignArchetypes: [],
    tts: {
      mode: "single",
      formatMode: "wav+p3",
      voiceMode: "preset",
      voice: "茉莉",
      selectedArchetype: "青年女性",
      voiceDesignDirty: false,
      voiceDesignFromPreset: false,
      instructionFromPreset: false,
      tagLang: "zh",
      selectedStyles: [],
      selectedDialect: "",
      selectedPersona: "",
      showPayloadPreview: false,
      lastCaretStart: null,
      lastCaretEnd: null,
      rawClipId: null,
      previewClip: null,
      dsp: { speed: 1.0, pitch: 0.0, gain: 0.0, lufs_enabled: false, target_lufs: -16.0 },
      batchRows: [
        { id: "row_1", checked: true, filename: "morning_greeting", text: "早上好，今天也要元气满满哦！", status: "pending", progress: 0, preview: null, error: null },
        { id: "row_2", checked: true, filename: "weather_tip", text: "午后可能会下点小雨，出门记得带把伞。", status: "pending", progress: 0, preview: null, error: null },
        { id: "row_3", checked: true, filename: "weekend_plan", text: "忙完手头的事啦。[轻笑] 周末要不要一起去吃顿好的？", status: "pending", progress: 0, preview: null, error: null },
      ],
      batchJobId: null,
      synthesizing: false,
    },
    convert: {
      targetFormat: "p3",
      queue: [],
      jobId: null,
      running: false,
    },
    player: {
      playlist: [],
      currentIndex: -1,
      loopMode: "sequence", // sequence | one | all
      autoPlay: true,
    },
    audio: {
      clipId: null,
      title: "等待试听",
      subtitle: "MiMo Voice Studio",
      peaks: Array(96).fill(0.08),
      duration: 0,
      playing: false,
    },
  };

  const audioEl = new Audio();
  audioEl.preload = "auto";
  let dspDebounceTimer = null;
  let clearApiKeyFlag = false;
  let activeDspUpdating = false;

  const $ = (id) => document.getElementById(id);

  // ---------- HTTP Helper ----------
  async function apiFetch(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (SESSION_TOKEN) headers["X-Session-Token"] = SESSION_TOKEN;
    if (options.body && typeof options.body === "string" && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, Object.assign({}, options, { headers }));
    let data = null;
    const ct = resp.headers.get("Content-Type") || "";
    if (ct.includes("application/json")) {
      data = await resp.json();
    }
    if (!resp.ok || (data && data.ok === false)) {
      const msg = (data && data.error) || `请求失败 (${resp.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function showToast(message, type = "ok", duration = 3600) {
    const stack = $("toastStack");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      el.style.transition = "all 200ms ease";
      setTimeout(() => el.remove(), 220);
    }, duration);
  }

  function formatDuration(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const mins = Math.floor(s / 60);
    const rem = s - mins * 60;
    const remStr = rem < 10 ? `0${rem.toFixed(1)}` : rem.toFixed(1);
    return `${mins}:${remStr}`;
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function hasPyWebView() {
    return !!(window.pywebview && window.pywebview.api);
  }

  function syncSliderVisual(el) {
    const min = Number(el.min || 0);
    const max = Number(el.max || 100);
    const val = Number(el.value || 0);
    const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
    el.style.setProperty("--pct", `${pct}%`);
  }

  // ---------- Theme & Navigation ----------
  function applyTheme(theme) {
    const t = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", t);
    $("themeLabel").textContent = t === "dark" ? "切换浅色" : "切换深色";
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    if (typeof resetDragVisuals === "function") resetDragVisuals();
    const order = ["tts", "convert", "player"];
    const idx = Math.max(0, order.indexOf(tabName));
    $("tabIndicator").style.transform = `translateX(${idx * 100}%)`;

    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const isAct = btn.dataset.tab === tabName;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });

    order.forEach((name) => {
      const panel = $(`panel-${name}`);
      if (name === tabName) {
        panel.classList.remove("hidden");
        panel.style.animation = "none";
        void panel.offsetWidth;
        panel.style.animation = "";
      } else {
        panel.classList.add("hidden");
      }
    });
  }

  // ---------- Audio Player Engine + Dual Canvas Waveform ----------
  function loadAudioClip(clipDesc, subtitleText, autoPlay = true) {
    if (!clipDesc || !clipDesc.audio_url) return;
    state.audio.clipId = clipDesc.clip_id;
    state.audio.title = clipDesc.filename || "audio.wav";
    state.audio.subtitle = subtitleText || formatClipSubtitle(clipDesc);
    state.audio.peaks = Array.isArray(clipDesc.peaks) && clipDesc.peaks.length ? clipDesc.peaks : Array(96).fill(0.1);
    state.audio.duration = (clipDesc.meta && clipDesc.meta.duration) || 0;

    $("dockTitle").textContent = state.audio.title;
    $("dockSub").textContent = state.audio.subtitle;
    updateDockTime();

    audioEl.src = clipDesc.audio_url;
    audioEl.load();
    if (autoPlay) {
      audioEl.play().catch(() => {});
    } else {
      audioEl.pause();
      state.audio.playing = false;
      updatePlayButtonIcons();
    }
  }

  function formatClipSubtitle(clip) {
    const m = clip.meta || {};
    const fmt = (m.format || "wav").toUpperCase();
    const sr = m.sample_rate ? `${(m.sample_rate / 1000).toFixed(1).replace(/\.0$/, "")}kHz` : "";
    const ch = m.channels === 1 ? "Mono" : m.channels === 2 ? "Stereo" : "";
    return [fmt, sr, ch].filter(Boolean).join(" · ");
  }

  function updatePlayButtonIcons() {
    const playing = state.audio.playing;
    $("dockIconPlay").classList.toggle("hidden", playing);
    $("dockIconPause").classList.toggle("hidden", !playing);
  }

  function updateDockTime() {
    const dur = Number.isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : state.audio.duration;
    const cur = audioEl.currentTime || 0;
    $("dockTime").textContent = `${formatDuration(cur)} / ${formatDuration(dur)}`;
  }

  audioEl.addEventListener("play", () => {
    state.audio.playing = true;
    updatePlayButtonIcons();
  });
  audioEl.addEventListener("pause", () => {
    state.audio.playing = false;
    updatePlayButtonIcons();
  });
  audioEl.addEventListener("loadedmetadata", updateDockTime);
  audioEl.addEventListener("timeupdate", updateDockTime);
  audioEl.addEventListener("ended", () => {
    state.audio.playing = false;
    updatePlayButtonIcons();
    if (state.activeTab === "player" || state.player.currentIndex >= 0) {
      handleTrackEnded();
    }
  });

  function togglePlayPause() {
    if (!audioEl.src) {
      showToast("当前没有可播放的音频", "warn");
      return;
    }
    if (audioEl.paused) {
      audioEl.play().catch((err) => showToast(`播放失败: ${err.message}`, "err"));
    } else {
      audioEl.pause();
    }
  }

  function stopPlayback() {
    audioEl.pause();
    audioEl.currentTime = 0;
    state.audio.playing = false;
    updatePlayButtonIcons();
    updateDockTime();
  }

  function drawRoundedRect(ctx, x, y, w, h, r) {
    if (ctx.roundRect) {
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, r);
      ctx.fill();
      return;
    }
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.fill();
  }

  function renderWaveform(canvas, peaks, progress, timeMs, isBig) {
    const rect = canvas.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.floor(rect.width * dpr);
    const h = Math.floor(rect.height * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }

    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);

    const cs = getComputedStyle(document.documentElement);
    const cIdle = cs.getPropertyValue("--wave-idle").trim();
    const cActive = cs.getPropertyValue("--wave-active").trim();

    const data = peaks && peaks.length ? peaks : Array(64).fill(0.1);
    const count = isBig ? Math.min(data.length, 96) : Math.min(data.length, Math.max(28, Math.floor(rect.width / 6)));
    const gap = (isBig ? 3 : 2.2) * dpr;
    const barW = Math.max(2 * dpr, (w - gap * (count - 1)) / count);
    const midY = h / 2;
    const activeIdx = progress * count;

    for (let i = 0; i < count; i++) {
      const sample = data[Math.floor((i / count) * data.length)] || 0.08;
      const pulse = state.audio.playing
        ? 1 + 0.14 * Math.sin(timeMs * 0.009 + i * 0.55) * Math.exp(-Math.abs(i - activeIdx) * 0.2)
        : 1;
      const bh = Math.max(3 * dpr, Math.min(h * 0.88, sample * pulse * h * 0.86));
      const x = i * (barW + gap);
      const y = midY - bh / 2;
      ctx.fillStyle = i <= activeIdx ? cActive : cIdle;
      drawRoundedRect(ctx, x, y, barW, bh, Math.min(barW / 2, 3 * dpr));
    }
  }

  function attachScrubHandler(canvas, getProgressSource) {
    let dragging = false;
    const scrubAt = (clientX) => {
      const rect = canvas.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const dur = Number.isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : state.audio.duration;
      if (dur > 0 && getProgressSource()) {
        audioEl.currentTime = ratio * dur;
        updateDockTime();
      }
    };
    canvas.addEventListener("pointerdown", (e) => {
      dragging = true;
      canvas.setPointerCapture(e.pointerId);
      scrubAt(e.clientX);
    });
    canvas.addEventListener("pointermove", (e) => {
      if (dragging) scrubAt(e.clientX);
    });
    canvas.addEventListener("pointerup", () => {
      dragging = false;
    });
  }

  attachScrubHandler($("dockWave"), () => !!audioEl.src);
  attachScrubHandler($("bigWave"), () => !!audioEl.src);

  function animLoop(ts) {
    const dur = Number.isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : state.audio.duration;
    const progress = dur > 0 ? Math.min(1, (audioEl.currentTime || 0) / dur) : 0;

    renderWaveform($("dockWave"), state.audio.peaks, progress, ts, false);

    if (state.activeTab === "player") {
      const activeItem = state.player.playlist[state.player.currentIndex];
      const bigPeaks = activeItem ? activeItem.peaks : state.audio.peaks;
      const isPlayingActive = activeItem && state.audio.clipId === activeItem.clip_id;
      renderWaveform($("bigWave"), bigPeaks, isPlayingActive ? progress : 0, ts, true);
    }

    requestAnimationFrame(animLoop);
  }
  requestAnimationFrame(animLoop);

  // ---------- TTS View ----------
  const MANDARIN_ANCHOR_TONES = new Set(["干练", "深沉", "磁性", "高冷"]);

  const VOICE_GENDER = {
    "茉莉": "f",
    "冰糖": "f",
    "Mia": "f",
    "Chloe": "f",
    "苏打": "m",
    "白桦": "m",
    "Milo": "m",
    "Dean": "m",
  };

  const PERSONA_CONFLICT_STYLES = {
    "孙悟空": new Set(["温柔", "慵懒", "委屈", "怅然", "悲伤", "高冷", "磁性", "干练"]),
    "林黛玉": new Set(["开心", "活泼", "俏皮", "愤怒", "干练", "深沉", "磁性", "严肃"]),
    "夹子音": new Set(["深沉", "磁性", "严肃", "干练", "高冷", "愤怒"]),
    "御姐音": new Set(["委屈", "活泼", "俏皮"]),
    "大叔音": new Set(["俏皮", "委屈", "活泼"]),
  };

  const PERSONA_VOICE_COMPAT = {
    "夹子音": { gender: "f", defaultVoice: "冰糖", defaultArchetype: "青年女性", allowElder: false },
    "御姐音": { gender: "f", defaultVoice: "茉莉", defaultArchetype: "成熟女性", allowElder: false },
    "林黛玉": { gender: "f", defaultVoice: "茉莉", defaultArchetype: "青年女性", allowElder: false },
    "大叔音": { gender: "m", defaultVoice: "白桦", defaultArchetype: "成熟男性", allowElder: true },
    "孙悟空": { gender: "m", defaultVoice: "苏打", defaultArchetype: "青年男性", allowElder: false },
  };

  const PERSONA_DESIGN_HINTS = {
    "夹子音": "甜美软萌的夹子音腔调，音调偏高轻柔。",
    "御姐音": "从容优雅的御姐音腔调，声线大气有质感。",
    "大叔音": "浑厚稳重的大叔音腔调，低音饱满有历练感。",
    "孙悟空": "灵动桀骜的孙悟空式戏感腔调，语调起伏鲜明爽利。",
    "林黛玉": "纤细柔婉的林黛玉式古典腔调，气息轻柔带诗意感。",
  };

  function getActiveStyles() {
    const out = [];
    if (state.tts.selectedPersona) out.push(state.tts.selectedPersona);
    if (state.tts.selectedDialect) out.push(state.tts.selectedDialect);
    (state.tts.selectedStyles || []).forEach((s) => {
      if (s && !out.includes(s)) out.push(s);
    });
    return out;
  }

  function getEffectiveModel() {
    const cfgModel = (state.config && state.config.model) || "mimo-v2.5-tts";
    if (state.tts.voiceMode === "voicedesign") {
      return cfgModel.toLowerCase().includes("voicedesign") ? cfgModel : "mimo-v2.5-tts-voicedesign";
    }
    return cfgModel.toLowerCase().includes("voicedesign") ? "mimo-v2.5-tts" : cfgModel;
  }

  function stripAudioTags(text) {
    return String(text || "")
      .trim()
      .replace(/<\s*style\s*>[\s\S]*?<\s*\/\s*style\s*>/gi, "")
      .replace(/^\s*[\(（][^()（）]{1,40}[\)）]\s*/, "")
      .replace(/\[[^\[\]]{1,24}\]/g, "")
      .replace(/[ \t]{2,}/g, " ")
      .trim();
  }

  function buildSuggestedVoiceDesignText() {
    const arch = (state.voicedesignArchetypes || []).find((a) => a.id === state.tts.selectedArchetype);
    const archId = arch ? arch.id : (state.tts.selectedArchetype || "青年女性");
    const archDesc = arch ? arch.desc : "青年女性，声线清亮自然";
    const dialect = state.tts.selectedDialect;
    const persona = state.tts.selectedPersona;
    const prof = dialect ? state.dialectProfiles[dialect] : null;
    const tones = (state.tts.selectedStyles || []).filter((s) => s !== dialect);

    let text = prof ? `${archId}，${prof.region}。${prof.texture}` : `${archDesc}。`;
    if (persona && persona !== "唱歌") {
      text += PERSONA_DESIGN_HINTS[persona] || `${persona}腔调。`;
    }
    if (tones.length) {
      text += `整体呈现${tones.join("、")}的语气底色。`;
    }
    return text;
  }

  function syncVoiceDesignSuggestion(force = false) {
    const inp = $("voiceDesignInput");
    if (!force && state.tts.voiceDesignDirty && !state.tts.voiceDesignFromPreset && inp.value.trim()) return;
    inp.value = buildSuggestedVoiceDesignText();
    state.tts.voiceDesignDirty = false;
    state.tts.voiceDesignFromPreset = false;
  }

  function setVoiceMode(mode, opts = {}) {
    const nextMode = mode === "voicedesign" ? "voicedesign" : "preset";
    const prevMode = state.tts.voiceMode;
    state.tts.voiceMode = nextMode;
    const isDesign = nextMode === "voicedesign";

    $("voiceModeIndicator").style.transform = isDesign ? "translateX(100%)" : "translateX(0%)";
    $("btnVoiceModePreset").classList.toggle("active", !isDesign);
    $("btnVoiceModeDesign").classList.toggle("active", isDesign);
    $("presetVoicePane").classList.toggle("hidden", isDesign);
    $("voiceDesignPane").classList.toggle("hidden", !isDesign);
    $("activeModelTag").textContent = getEffectiveModel();
    $("voicedesignWarn").classList.toggle("hidden", !isDesign);

    if (isDesign && state.tts.selectedPersona === "唱歌") {
      state.tts.selectedPersona = "";
      showToast("音色设计模式暂不支持唱歌，已切换为说话模式", "warn");
    }
    if (isDesign && (!opts.skipAutoFill) && (opts.forceRebuildDesign || prevMode !== "voicedesign" || !$("voiceDesignInput").value.trim())) {
      syncVoiceDesignSuggestion(!!opts.forceRebuildDesign);
    }

    renderStyleAndDialectPills();
    updateDialectBanner();
    updatePayloadPreview();
  }

  function renderArchetypePills() {
    const row = $("archetypePillsRow");
    if (!row) return;
    row.innerHTML = "";
    (state.voicedesignArchetypes || []).forEach((a) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `tag-btn${state.tts.selectedArchetype === a.id ? " active" : ""}`;
      btn.textContent = a.label;
      btn.addEventListener("click", () => {
        state.tts.selectedArchetype = a.id;
        renderArchetypePills();
        syncVoiceDesignSuggestion(true);
        updatePayloadPreview();
      });
      row.appendChild(btn);
    });
  }

  function updateDialectBanner() {
    const banner = $("dialectBanner");
    const dialect = state.tts.selectedDialect;
    const isDesign = state.tts.voiceMode === "voicedesign";
    const manualInstr = !state.tts.instructionFromPreset && $("directorInstruction").value.trim().length > 0;
    const manualDesign =
      isDesign &&
      state.tts.voiceDesignDirty &&
      !state.tts.voiceDesignFromPreset &&
      $("voiceDesignInput").value.trim().length > 0;

    if (!dialect) {
      const activeNames = []
        .concat(state.tts.selectedStyles || [])
        .concat(state.tts.selectedPersona ? [state.tts.selectedPersona === "唱歌" ? "唱歌模式" : state.tts.selectedPersona] : []);
      if (activeNames.length && (manualInstr || manualDesign)) {
        banner.classList.remove("hidden", "pure");
        const parts = [];
        if (manualInstr) parts.push("手写导演指令");
        if (manualDesign) parts.push("自定义音色描述");
        banner.innerHTML = `
          <span style="flex: 1; min-width: 220px;">
            已选 <strong>${escapeHtml(activeNames.join(" + "))}</strong>；检测到当前仍有${parts.join("和")}，若与目标效果冲突可一键清理：
          </span>
          <div class="inline-row" style="gap: 6px;">
            ${manualInstr ? '<button id="btnBannerClearInstr" class="btn-secondary" type="button" style="padding: 3px 8px; font-size: 11.5px;">清空导演指令</button>' : ""}
            ${manualDesign ? '<button id="btnBannerResetDesign" class="btn-secondary" type="button" style="padding: 3px 8px; font-size: 11.5px;">按当前标签重置描述</button>' : ""}
          </div>
        `;
      } else {
        banner.classList.add("hidden");
        banner.classList.remove("pure");
        banner.innerHTML = "";
        return;
      }
    } else {
      banner.classList.remove("hidden");
      banner.classList.toggle("pure", isDesign);

      if (isDesign) {
        banner.innerHTML = `
          <span style="flex: 1; min-width: 220px;">
            ✓ 当前为<strong>音色设计模式</strong>（<span class="mono">mimo-v2.5-tts-voicedesign</span>），已解除预置普通话音色绑定，适合纯正<strong>${escapeHtml(dialect)}</strong>。
          </span>
          <div class="inline-row" style="gap: 6px;">
            ${manualInstr ? '<button id="btnBannerClearInstr" class="btn-secondary" type="button" style="padding: 3px 8px; font-size: 11.5px;">清空导演指令</button>' : ""}
            ${manualDesign ? '<button id="btnBannerResetDesign" class="btn-secondary" type="button" style="padding: 3px 8px; font-size: 11.5px;">重置音色描述</button>' : ""}
            <button id="btnFillDialectSample" class="btn-secondary" type="button" style="padding: 3px 9px; font-size: 11.5px;">填入${escapeHtml(dialect)}口语示例</button>
          </div>
        `;
      } else {
        const instrHint = manualInstr ? "（当前导演指令不为空，若影响口音可点击清空）" : "";
        banner.innerHTML = `
          <span style="flex: 1; min-width: 220px;">
            已采用纯净 <span class="mono">(${escapeHtml(dialect)})</span> 标签。若预置音色普通话味偏重，建议切至无普通话人设的音色设计模式${instrHint}：
          </span>
          <div class="inline-row" style="gap: 6px;">
            ${manualInstr ? '<button id="btnBannerClearInstr" class="btn-secondary" type="button" style="padding: 3px 8px; font-size: 11.5px;">清空导演指令</button>' : ""}
            <button id="btnFillDialectSample" class="btn-secondary" type="button" style="padding: 3px 9px; font-size: 11.5px;">填入${escapeHtml(dialect)}口语示例</button>
            <button id="btnSwitchToDesignDialect" class="pill-btn active" type="button" style="padding: 3px 9px; font-size: 11.5px;">切至音色设计（推荐）</button>
          </div>
        `;
      }
    }

    const btnSample = $("btnFillDialectSample");
    if (btnSample && dialect) {
      btnSample.addEventListener("click", () => {
        const prof = state.dialectProfiles[dialect];
        if (prof && prof.sample) {
          $("ttsTextarea").value = prof.sample;
          updateCharCounter();
          updatePayloadPreview();
          showToast(`已填入地道${dialect}口语示例`, "ok");
        }
      });
    }
    const btnSwitch = $("btnSwitchToDesignDialect");
    if (btnSwitch && dialect) {
      btnSwitch.addEventListener("click", () => {
        if (state.tts.instructionFromPreset) {
          $("directorInstruction").value = "";
          state.tts.instructionFromPreset = false;
        }
        setVoiceMode("voicedesign", { forceRebuildDesign: true });
        showToast(`已切换为「${dialect} · 音色设计模式」`, "ok");
      });
    }
    const btnClear = $("btnBannerClearInstr");
    if (btnClear) {
      btnClear.addEventListener("click", () => {
        $("directorInstruction").value = "";
        state.tts.instructionFromPreset = false;
        updateDialectBanner();
        updatePayloadPreview();
      });
    }
    const btnResetDesign = $("btnBannerResetDesign");
    if (btnResetDesign) {
      btnResetDesign.addEventListener("click", () => {
        syncVoiceDesignSuggestion(true);
        updateDialectBanner();
        updatePayloadPreview();
        showToast("已按当前标签重置音色描述", "ok");
      });
    }
  }

  function isolateConflictsForSelection(kind, selectedId) {
    const reasons = [];
    const clearPresetInstruction = () => {
      if (state.tts.instructionFromPreset && $("directorInstruction").value.trim()) {
        $("directorInstruction").value = "";
        state.tts.instructionFromPreset = false;
        reasons.push("清空预设导演指令");
      }
    };
    const refreshDesignIfAuto = (forceAlways = false) => {
      if (state.tts.voiceMode !== "voicedesign") return;
      const wasPreset = state.tts.voiceDesignFromPreset;
      if (forceAlways || !state.tts.voiceDesignDirty || wasPreset) {
        if (wasPreset) reasons.push("重置预设音色描述");
        syncVoiceDesignSuggestion(true);
      }
    };

    if (kind === "style") {
      if (state.tts.selectedPersona === "唱歌") {
        state.tts.selectedPersona = "";
        reasons.push("取消「唱歌模式」");
      } else if (
        state.tts.selectedPersona &&
        PERSONA_CONFLICT_STYLES[state.tts.selectedPersona] &&
        PERSONA_CONFLICT_STYLES[state.tts.selectedPersona].has(selectedId)
      ) {
        const oldP = state.tts.selectedPersona;
        state.tts.selectedPersona = "";
        reasons.push(`取消冲突角色「${oldP}」`);
      }
      if (state.tts.selectedDialect && MANDARIN_ANCHOR_TONES.has(selectedId)) {
        const oldD = state.tts.selectedDialect;
        state.tts.selectedDialect = "";
        reasons.push(`取消方言「${oldD}」`);
      }
      clearPresetInstruction();
      refreshDesignIfAuto(false);
      if (reasons.length) {
        showToast(`已为风格「${selectedId}」自动隔离冲突人设：${reasons.join("、")}`, "ok");
      }
      return;
    }

    if (kind === "dialect") {
      if (state.tts.selectedPersona) {
        const oldP = state.tts.selectedPersona;
        state.tts.selectedPersona = "";
        reasons.push(`取消「${oldP === "唱歌" ? "唱歌模式" : oldP}」`);
      }
      const removed = (state.tts.selectedStyles || []).filter((s) => MANDARIN_ANCHOR_TONES.has(s));
      if (removed.length) {
        state.tts.selectedStyles = state.tts.selectedStyles.filter((s) => !MANDARIN_ANCHOR_TONES.has(s));
        reasons.push(`取消播音风格「${removed.join("/")}」`);
      }
      if (state.tts.voiceMode === "preset") {
        const vInfo = (state.voices || []).find((v) => v.id === state.tts.voice);
        if (vInfo && vInfo.lang === "en") {
          state.tts.voice = "冰糖";
          $("customVoiceInput").value = "冰糖";
          renderVoices();
          reasons.push("英文音色切为「冰糖」");
        }
      }
      clearPresetInstruction();
      refreshDesignIfAuto(true);
      if (reasons.length) {
        showToast(`已为方言「${selectedId}」自动隔离冲突人设：${reasons.join("、")}`, "ok");
      }
      return;
    }

    if (kind === "persona") {
      if (selectedId === "唱歌") {
        if (state.tts.selectedDialect) {
          const oldD = state.tts.selectedDialect;
          state.tts.selectedDialect = "";
          reasons.push(`取消方言「${oldD}」`);
        }
        if ((state.tts.selectedStyles || []).length) {
          const oldS = state.tts.selectedStyles.join("/");
          state.tts.selectedStyles = [];
          reasons.push(`取消风格「${oldS}」`);
        }
        clearPresetInstruction();
      } else {
        if (state.tts.selectedDialect) {
          const oldD = state.tts.selectedDialect;
          state.tts.selectedDialect = "";
          reasons.push(`取消方言「${oldD}」`);
        }
        const cSet = PERSONA_CONFLICT_STYLES[selectedId];
        if (cSet && (state.tts.selectedStyles || []).length) {
          const removed = state.tts.selectedStyles.filter((s) => cSet.has(s));
          if (removed.length) {
            state.tts.selectedStyles = state.tts.selectedStyles.filter((s) => !cSet.has(s));
            reasons.push(`取消冲突风格「${removed.join("/")}」`);
          }
        }
        clearPresetInstruction();
        const rule = PERSONA_VOICE_COMPAT[selectedId];
        if (rule) {
          if (state.tts.voiceMode === "preset") {
            const vInfo = (state.voices || []).find((v) => v.id === state.tts.voice);
            const curGender = VOICE_GENDER[state.tts.voice];
            if ((vInfo && vInfo.lang === "en") || (curGender && curGender !== rule.gender)) {
              state.tts.voice = rule.defaultVoice;
              $("customVoiceInput").value = rule.defaultVoice;
              renderVoices();
              reasons.push(`音色切为「${rule.defaultVoice}」`);
            }
          } else {
            const curArch = state.tts.selectedArchetype || "";
            const conflictArch =
              (rule.gender === "f" && curArch.includes("男")) ||
              (rule.gender === "m" && curArch.includes("女")) ||
              (!rule.allowElder && curArch.includes("长辈"));
            if (conflictArch) {
              state.tts.selectedArchetype = rule.defaultArchetype;
              renderArchetypePills();
              reasons.push(`基础画像切为「${rule.defaultArchetype}」`);
            }
          }
        }
        refreshDesignIfAuto(false);
      }
      if (reasons.length) {
        const pLabel = selectedId === "唱歌" ? "唱歌模式" : selectedId;
        showToast(`已为「${pLabel}」自动隔离冲突人设：${reasons.join("、")}`, "ok");
      }
    }
  }

  function composePreviewPayload() {
    const model = getEffectiveModel();
    const isDesign = state.tts.voiceMode === "voicedesign";
    let sampleText = $("ttsTextarea").value;
    if (state.tts.mode === "batch") {
      const firstChecked = state.tts.batchRows.find((r) => r.checked && r.text.trim()) || state.tts.batchRows[0];
      sampleText = firstChecked ? firstChecked.text : "";
    }
    const cleanInstruction = $("directorInstruction").value.trim();
    const styleList = getActiveStyles();

    if (isDesign) {
      const stripTags = $("chkStripTagsInDesign").checked;
      const finalText = stripTags ? stripAudioTags(sampleText) : sampleText.trim();
      const nonSinging = styleList.filter((s) => !["唱歌", "sing", "singing"].includes(s.toLowerCase()));
      let baseDesc = $("voiceDesignInput").value.trim();
      if (!baseDesc && nonSinging.length) {
        baseDesc = buildSuggestedVoiceDesignText();
      } else if (baseDesc && nonSinging.length) {
        const missing = nonSinging.filter((s) => !(s in state.dialectProfiles) && !baseDesc.includes(s));
        if (missing.length) baseDesc += ` 整体带${missing.join("、")}的语气底色。`;
      }
      const userContent = baseDesc && cleanInstruction
        ? (baseDesc.includes(cleanInstruction) ? baseDesc : `${baseDesc} ${cleanInstruction}`)
        : (baseDesc || cleanInstruction);
      const msgs = [];
      if (userContent) msgs.push({ role: "user", content: userContent });
      msgs.push({ role: "assistant", content: finalText });
      return { model, audio: { format: "wav" }, messages: msgs };
    }

    const cleanText = String(sampleText || "").trim().replace(/<\s*style\s*>([\s\S]*?)<\s*\/\s*style\s*>/gi, (_, inner) => `(${inner.trim()})`);
    const isSinging = styleList.some((s) => ["唱歌", "sing", "singing"].includes(s.toLowerCase()));
    let finalText = cleanText;
    if (styleList.length) {
      const m = cleanText.match(/^\s*[\(（]([^()（）]+)[\)）]\s*/);
      let existingTokens = [];
      let body = cleanText;
      if (m) {
        existingTokens = m[1].split(/\s+/).map((x) => x.trim()).filter(Boolean);
        body = cleanText.slice(m[0].length);
      }
      if (isSinging) {
        finalText = `(唱歌)${body}`;
      } else {
        const merged = [];
        styleList.concat(existingTokens).forEach((t) => {
          if (!merged.includes(t)) merged.push(t);
        });
        finalText = `(${merged.join(" ")})${body}`;
      }
    }
    const msgs = [];
    if (cleanInstruction) msgs.push({ role: "user", content: cleanInstruction });
    msgs.push({ role: "assistant", content: finalText });
    return { model, audio: { format: "wav", voice: state.tts.voice }, messages: msgs };
  }

  function updatePayloadPreview(overridePayload = null) {
    const hasStyles = getActiveStyles().length > 0;
    $("btnClearStyles").classList.toggle("hidden", !hasStyles);
    $("btnClearInstruction").classList.toggle("hidden", !$("directorInstruction").value.trim());
    $("activeModelTag").textContent = getEffectiveModel();
    $("voicedesignWarn").classList.toggle("hidden", state.tts.voiceMode !== "voicedesign");

    if (!state.tts.showPayloadPreview) return;
    const payload = overridePayload || composePreviewPayload();
    $("payloadPreviewBox").textContent = JSON.stringify(payload, null, 2);
  }

  function renderEventTags() {
    const evRow = $("eventTagsRow");
    evRow.innerHTML = "";
    const items = state.tts.tagLang === "en" ? (state.tags.events_en || []) : (state.tags.events_zh || state.tags.events || []);
    $("btnTagLangToggle").textContent = state.tts.tagLang === "en" ? "EN（切换中文）" : "中文（切换 EN）";
    items.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tag-btn";
      btn.textContent = `+ ${item.label}`;
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => insertTagIntoTextarea(item.tag));
      evRow.appendChild(btn);
    });
  }

  function renderStyleAndDialectPills() {
    const stRow = $("stylePillsRow");
    const dlRow = $("dialectPillsRow");
    const psRow = $("personaPillsRow");
    stRow.innerHTML = "";
    dlRow.innerHTML = "";
    if (psRow) psRow.innerHTML = "";

    (state.tags.styles || []).forEach((item) => {
      const id = item.id || item.label;
      const isActive = state.tts.selectedStyles.length === 1 && state.tts.selectedStyles[0] === id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `tag-btn${isActive ? " active" : ""}`;
      btn.textContent = item.label;
      btn.setAttribute("aria-pressed", isActive ? "true" : "false");
      btn.addEventListener("click", () => {
        const activating = state.tts.selectedStyles[0] !== id;
        state.tts.selectedStyles = activating ? [id] : [];
        if (activating) {
          isolateConflictsForSelection("style", id);
        } else if (
          state.tts.voiceMode === "voicedesign" &&
          (!state.tts.voiceDesignDirty || state.tts.voiceDesignFromPreset)
        ) {
          syncVoiceDesignSuggestion(true);
        }
        renderStyleAndDialectPills();
        updatePayloadPreview();
      });
      stRow.appendChild(btn);
    });

    (state.tags.dialects || []).forEach((item) => {
      const id = item.id || item.label;
      const isActive = state.tts.selectedDialect === id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `tag-btn${isActive ? " active" : ""}`;
      btn.textContent = item.label;
      btn.setAttribute("aria-pressed", isActive ? "true" : "false");
      btn.addEventListener("click", () => {
        const activating = state.tts.selectedDialect !== id;
        state.tts.selectedDialect = activating ? id : "";
        if (activating) {
          isolateConflictsForSelection("dialect", id);
        } else if (
          state.tts.voiceMode === "voicedesign" &&
          (!state.tts.voiceDesignDirty || state.tts.voiceDesignFromPreset)
        ) {
          syncVoiceDesignSuggestion(true);
        }
        renderStyleAndDialectPills();
        updatePayloadPreview();
      });
      dlRow.appendChild(btn);
    });

    if (psRow) {
      const isDesign = state.tts.voiceMode === "voicedesign";
      (state.tags.personas || []).forEach((item) => {
        const id = item.id || item.label;
        const isActive = state.tts.selectedPersona === id;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `tag-btn${isActive ? " active" : ""}`;
        btn.textContent = item.label;
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
        if (isDesign && id === "唱歌") {
          btn.disabled = true;
          btn.title = "仅「预置音色」(mimo-v2.5-tts) 支持唱歌模式";
        }
        btn.addEventListener("click", () => {
          const activating = state.tts.selectedPersona !== id;
          state.tts.selectedPersona = activating ? id : "";
          if (activating) {
            isolateConflictsForSelection("persona", id);
          } else if (
            isDesign &&
            (!state.tts.voiceDesignDirty || state.tts.voiceDesignFromPreset)
          ) {
            syncVoiceDesignSuggestion(true);
          }
          renderStyleAndDialectPills();
          updatePayloadPreview();
        });
        psRow.appendChild(btn);
      });
    }
    updateDialectBanner();
    updatePayloadPreview();
  }

  function renderTagsAndSuggestions() {
    renderEventTags();
    renderStyleAndDialectPills();
    const sugRow = $("instructionSuggestions");
    sugRow.innerHTML = "";

    (state.tags.instructions || []).forEach((txt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tag-btn";
      btn.textContent = txt.length > 14 ? `${txt.slice(0, 14)}…` : txt;
      btn.title = txt;
      btn.addEventListener("click", () => {
        $("directorInstruction").value = txt;
        state.tts.instructionFromPreset = true;
        updateDialectBanner();
        updatePayloadPreview();
      });
      sugRow.appendChild(btn);
    });
  }

  function insertTagIntoTextarea(tag) {
    const ta = $("ttsTextarea");
    const focused = document.activeElement === ta;
    const start = focused ? (ta.selectionStart ?? ta.value.length) : (state.tts.lastCaretStart ?? ta.value.length);
    const end = focused ? (ta.selectionEnd ?? ta.value.length) : (state.tts.lastCaretEnd ?? ta.value.length);
    ta.value = ta.value.slice(0, start) + tag + ta.value.slice(end);
    ta.focus();
    const nextPos = start + tag.length;
    ta.selectionStart = ta.selectionEnd = nextPos;
    state.tts.lastCaretStart = state.tts.lastCaretEnd = nextPos;
    updateCharCounter();
    updatePayloadPreview();
  }

  function updateCharCounter() {
    $("charCounter").textContent = `${$("ttsTextarea").value.length} 字`;
  }

  function renderVoices() {
    const grid = $("featuredVoiceGrid");
    const more = $("moreVoicePills");
    grid.innerHTML = "";
    more.innerHTML = "";

    state.voices.forEach((v) => {
      if (v.featured === "1") {
        const card = document.createElement("button");
        card.type = "button";
        card.className = `voice-chip${state.tts.voice === v.id ? " active" : ""}`;
        card.innerHTML = `<div><div class="voice-chip-name">${escapeHtml(v.name)}</div><div class="voice-chip-desc">${escapeHtml(v.desc)}</div></div><span class="voice-dot"></span>`;
        card.addEventListener("click", () => selectVoice(v.id));
        grid.appendChild(card);
      } else {
        const pill = document.createElement("button");
        pill.type = "button";
        pill.className = `pill-btn${state.tts.voice === v.id ? " active" : ""}`;
        pill.textContent = v.name;
        pill.title = v.desc;
        pill.addEventListener("click", () => selectVoice(v.id));
        more.appendChild(pill);
      }
    });
  }

  function selectVoice(voiceId) {
    state.tts.voice = voiceId;
    $("customVoiceInput").value = voiceId;
    const vInfo = (state.voices || []).find((v) => v.id === voiceId);
    if (vInfo && (vInfo.lang === "en" || vInfo.lang === "zh") && state.tts.tagLang !== vInfo.lang) {
      state.tts.tagLang = vInfo.lang;
      renderEventTags();
    }
    renderVoices();
    updatePayloadPreview();
  }

  function renderPresetsDropdown(selectedId = null) {
    const sel = $("presetSelect");
    const prev = selectedId || sel.value;
    sel.innerHTML = "";
    state.presets.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.builtin ? `${p.name}（内置）` : `${p.name}（自定义）`;
      sel.appendChild(opt);
    });
    if (prev && state.presets.some((p) => p.id === prev)) {
      sel.value = prev;
    }
    updateDeletePresetVisibility();
  }

  function updateDeletePresetVisibility() {
    const cur = state.presets.find((p) => p.id === $("presetSelect").value);
    $("btnDeletePreset").classList.toggle("hidden", !cur || !!cur.builtin);
  }

  function applyPresetById(presetId) {
    const p = state.presets.find((x) => x.id === presetId);
    if (!p) return;
    const dialectIds = new Set((state.tags.dialects || []).map((d) => d.id || d.label));
    const personaIds = new Set((state.tags.personas || []).map((d) => d.id || d.label));
    const pStyles = Array.isArray(p.styles) ? p.styles : [];
    state.tts.selectedDialect = pStyles.find((s) => dialectIds.has(s)) || "";
    state.tts.selectedPersona = pStyles.find((s) => personaIds.has(s)) || "";
    const rawStyles = pStyles.filter((s) => !dialectIds.has(s) && !personaIds.has(s));
    state.tts.selectedStyles = rawStyles.length ? [rawStyles[0]] : [];

    selectVoice(p.voice || "茉莉");
    $("directorInstruction").value = p.instruction || "";
    state.tts.instructionFromPreset = Boolean(p.instruction);

    const pMode = p.voice_mode === "voicedesign" ? "voicedesign" : "preset";
    $("voiceDesignInput").value = p.voice_design || "";
    state.tts.voiceDesignDirty = Boolean(p.voice_design);
    state.tts.voiceDesignFromPreset = Boolean(p.voice_design);
    setVoiceMode(pMode, { skipAutoFill: true });

    setDspValues({
      speed: p.speed,
      pitch: p.pitch,
      gain: p.gain,
      lufs_enabled: p.lufs_enabled,
      target_lufs: p.target_lufs,
    }, true);
    updateDeletePresetVisibility();
    updateDialectBanner();
    updatePayloadPreview();
  }

  function setDspValues(vals, triggerReprocess = false) {
    const speed = Number(vals.speed ?? 1.0);
    const pitch = Number(vals.pitch ?? 0.0);
    const gain = Number(vals.gain ?? 0.0);
    state.tts.dsp.speed = speed;
    state.tts.dsp.pitch = pitch;
    state.tts.dsp.gain = gain;

    if (vals.lufs_enabled !== undefined) {
      state.tts.dsp.lufs_enabled = !!vals.lufs_enabled;
      $("ttsLufsToggle").checked = state.tts.dsp.lufs_enabled;
    }
    if (vals.target_lufs !== undefined) {
      state.tts.dsp.target_lufs = Number(vals.target_lufs);
      $("ttsTargetLufs").value = state.tts.dsp.target_lufs.toFixed(1);
    }

    $("slSpeed").value = speed.toFixed(2);
    $("slPitch").value = pitch.toFixed(1);
    $("slGain").value = gain.toFixed(1);
    syncSliderDisplays();
    if (triggerReprocess) scheduleDspPreview();
  }

  function syncSliderDisplays() {
    const s = Number($("slSpeed").value);
    const p = Number($("slPitch").value);
    const g = Number($("slGain").value);
    state.tts.dsp.speed = s;
    state.tts.dsp.pitch = p;
    state.tts.dsp.gain = g;
    $("valSpeed").textContent = `${s.toFixed(2)}×`;
    $("valPitch").textContent = `${p > 0 ? "+" : ""}${p.toFixed(1)} st`;
    $("valGain").textContent = `${g > 0 ? "+" : ""}${g.toFixed(1)} dB`;
    syncSliderVisual($("slSpeed"));
    syncSliderVisual($("slPitch"));
    syncSliderVisual($("slGain"));
  }

  function scheduleDspPreview() {
    if (!state.tts.rawClipId) return;
    clearTimeout(dspDebounceTimer);
    dspDebounceTimer = setTimeout(async () => {
      if (activeDspUpdating || !state.tts.rawClipId) return;
      activeDspUpdating = true;
      $("dockSub").textContent = "正在实时微调声学参数...";
      try {
        const res = await apiFetch("/api/dsp/apply", {
          method: "POST",
          body: JSON.stringify({
            raw_clip_id: state.tts.rawClipId,
            filename: $("singleFilename").value,
            speed: state.tts.dsp.speed,
            pitch: state.tts.dsp.pitch,
            gain: state.tts.dsp.gain,
          }),
        });
        state.tts.previewClip = res.preview;
        const wasPlaying = !audioEl.paused;
        loadAudioClip(
          res.preview,
          `${state.tts.voice} · ${state.tts.dsp.speed.toFixed(2)}× / ${state.tts.dsp.pitch.toFixed(1)}st`,
          wasPlaying || true
        );
      } catch (err) {
        showToast(err.message, "err");
      } finally {
        activeDspUpdating = false;
      }
    }, 240);
  }

  function setTtsMode(mode) {
    state.tts.mode = mode;
    const isBatch = mode === "batch";
    $("ttsModeIndicator").style.transform = isBatch ? "translateX(100%)" : "translateX(0%)";
    $("btnModeSingle").classList.toggle("active", !isBatch);
    $("btnModeBatch").classList.toggle("active", isBatch);
    $("singleModeBox").classList.toggle("hidden", isBatch);
    $("batchModeBox").classList.toggle("hidden", !isBatch);
    $("btnTtsExport").classList.toggle("hidden", isBatch);
    $("btnSynthText").textContent = isBatch ? "开始批量合成" : "合成并试听";
    $("charCounter").textContent = isBatch ? `${state.tts.batchRows.length} 条` : `${$("ttsTextarea").value.length} 字`;
  }

  function renderBatchRows() {
    const list = $("batchList");
    list.innerHTML = "";
    if (state.tts.mode === "batch") {
      $("charCounter").textContent = `${state.tts.batchRows.length} 条`;
    }
    state.tts.batchRows.forEach((row, idx) => {
      const el = document.createElement("div");
      el.className = "batch-row";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !!row.checked;
      cb.addEventListener("change", () => {
        row.checked = cb.checked;
      });

      const fnInput = document.createElement("input");
      fnInput.type = "text";
      fnInput.className = "field-input mono";
      fnInput.style.padding = "4px 7px";
      fnInput.style.fontSize = "12px";
      fnInput.value = row.filename;
      fnInput.addEventListener("input", () => {
        row.filename = fnInput.value;
      });

      const txtInput = document.createElement("input");
      txtInput.type = "text";
      txtInput.className = "field-input";
      txtInput.style.padding = "4px 7px";
      txtInput.style.fontSize = "12px";
      txtInput.value = row.text;
      txtInput.addEventListener("input", () => {
        row.text = txtInput.value;
      });

      const st = document.createElement("span");
      st.className = `status-badge ${row.status === "done" ? "done" : row.status === "error" ? "error" : row.status === "running" ? "running" : ""}`;
      st.textContent =
        row.status === "done"
          ? "✓ 已完成"
          : row.status === "error"
          ? "✕ 失败"
          : row.status === "running"
          ? "生成中..."
          : row.status === "cancelled"
          ? "已取消"
          : "待合成";
      if (row.error) st.title = row.error;

      const actions = document.createElement("div");
      actions.className = "inline-row";
      actions.style.gap = "2px";
      actions.style.justifyContent = "flex-end";

      if (row.preview) {
        const playBtn = document.createElement("button");
        playBtn.type = "button";
        playBtn.className = "btn-secondary";
        playBtn.style.padding = "3px 7px";
        playBtn.textContent = "▶";
        playBtn.title = "试听";
        playBtn.addEventListener("click", () => loadAudioClip(row.preview, `${row.filename} · ${state.tts.voice}`, true));
        actions.appendChild(playBtn);
      }

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-danger-ghost";
      delBtn.style.padding = "3px 6px";
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", () => {
        state.tts.batchRows.splice(idx, 1);
        renderBatchRows();
      });
      actions.appendChild(delBtn);

      el.append(cb, fnInput, txtInput, st, actions);
      list.appendChild(el);
    });
  }

  function ensureApiKeyOrPrompt() {
    if (state.config && state.config.has_api_key) return true;
    showToast("请先在「设置」中配置 MiMo API Key", "warn");
    openSettingsDrawer(true);
    return false;
  }

  async function handleSynthesizeClick() {
    if (!ensureApiKeyOrPrompt()) return;

    if (state.tts.mode === "batch") {
      await startBatchSynthesis(false);
      return;
    }

    const text = $("ttsTextarea").value.trim();
    if (!text) {
      showToast("请输入要合成的文本内容", "warn");
      $("ttsTextarea").focus();
      return;
    }

    const btn = $("btnSynthesize");
    btn.disabled = true;
    btn.innerHTML = `<span class="eq-bars"><span class="eq-bar"></span><span class="eq-bar"></span><span class="eq-bar"></span></span><span>合成中...</span>`;

    try {
      const voice = $("customVoiceInput").value.trim() || state.tts.voice || "茉莉";
      state.tts.voice = voice;
      const res = await apiFetch("/api/tts/synthesize", {
        method: "POST",
        body: JSON.stringify({
          text,
          voice,
          voice_mode: state.tts.voiceMode,
          voice_design: $("voiceDesignInput").value.trim(),
          strip_tags: $("chkStripTagsInDesign").checked,
          instruction: $("directorInstruction").value.trim(),
          styles: getActiveStyles(),
          filename: $("singleFilename").value.trim() || "mimo_voice_clip",
          dsp: {
            speed: state.tts.dsp.speed,
            pitch: state.tts.dsp.pitch,
            gain: state.tts.dsp.gain,
          },
        }),
      });
      state.tts.rawClipId = res.raw_clip_id;
      state.tts.previewClip = res.preview;
      if (res.sent_payload) updatePayloadPreview(res.sent_payload);
      $("btnTtsExport").disabled = false;
      const labelVoice = state.tts.voiceMode === "voicedesign" ? (state.tts.selectedDialect || "音色设计") : voice;
      loadAudioClip(res.preview, `${labelVoice} · ${formatClipSubtitle(res.preview)}`, true);
      showToast("语音合成完成，已开始试听", "ok");
    } catch (err) {
      showToast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<span id="btnSynthText">合成并试听</span>`;
    }
  }

  async function handleExportSingleTts() {
    if (!state.tts.rawClipId) {
      showToast("请先合成一段语音", "warn");
      return;
    }
    try {
      const res = await apiFetch("/api/tts/export", {
        method: "POST",
        body: JSON.stringify({
          raw_clip_id: state.tts.rawClipId,
          filename: $("singleFilename").value.trim() || "mimo_voice_clip",
          format_mode: state.tts.formatMode,
          dsp: {
            speed: state.tts.dsp.speed,
            pitch: state.tts.dsp.pitch,
            gain: state.tts.dsp.gain,
            lufs_enabled: $("ttsLufsToggle").checked,
            target_lufs: Number($("ttsTargetLufs").value || -16.0),
          },
        }),
      });
      const names = (res.outputs || []).map((p) => p.split(/[\\/]/).pop()).join("、");
      showToast(`已导出：${names}`, "ok");
      (res.warnings || []).forEach((w) => showToast(w, "warn", 4600));
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  async function startBatchSynthesis(onlyFailed = false) {
    const targetRows = state.tts.batchRows.filter((r) => {
      if (!r.text.trim()) return false;
      return onlyFailed ? r.status === "error" : r.checked;
    });
    if (!targetRows.length) {
      showToast(onlyFailed ? "没有需要重试的失败条目" : "请至少勾选一条有效文本", "warn");
      return;
    }

    targetRows.forEach((r) => {
      r.status = "pending";
      r.error = null;
    });
    renderBatchRows();

    $("batchProgressWrap").classList.remove("hidden");
    $("btnBatchStop").classList.remove("hidden");
    $("btnBatchRetry").classList.add("hidden");
    $("btnSynthesize").disabled = true;

    try {
      const voice = $("customVoiceInput").value.trim() || state.tts.voice || "茉莉";
      const res = await apiFetch("/api/tts/batch/start", {
        method: "POST",
        body: JSON.stringify({
          items: targetRows.map((r) => ({ id: r.id, filename: r.filename, text: r.text })),
          voice,
          voice_mode: state.tts.voiceMode,
          voice_design: $("voiceDesignInput").value.trim(),
          strip_tags: $("chkStripTagsInDesign").checked,
          instruction: $("directorInstruction").value.trim(),
          styles: getActiveStyles(),
          format_mode: state.tts.formatMode,
          dsp: {
            speed: state.tts.dsp.speed,
            pitch: state.tts.dsp.pitch,
            gain: state.tts.dsp.gain,
            lufs_enabled: $("ttsLufsToggle").checked,
            target_lufs: Number($("ttsTargetLufs").value || -16.0),
          },
        }),
      });
      state.tts.batchJobId = res.job_id;
      pollBatchTtsJob(res.job_id);
    } catch (err) {
      $("btnSynthesize").disabled = false;
      $("btnBatchStop").classList.add("hidden");
      showToast(err.message, "err");
    }
  }

  async function pollBatchTtsJob(jobId) {
    try {
      const res = await apiFetch(`/api/jobs/${jobId}`);
      const job = res.job;
      const pct = Math.round((job.progress || 0) * 100);
      $("batchProgressPct").textContent = `${pct}%`;
      $("batchProgressFill").style.width = `${pct}%`;
      $("batchProgressText").textContent = `已完成 ${job.completed} / ${job.total}${job.failed ? `（失败 ${job.failed}）` : ""}`;

      job.items.forEach((ji) => {
        const row = state.tts.batchRows.find((r) => r.id === ji.id);
        if (row) {
          row.status = ji.status;
          row.error = ji.error;
          if (ji.preview_clip_id) {
            row.preview = {
              clip_id: ji.preview_clip_id,
              filename: `${row.filename}.wav`,
              audio_url: ji.audio_url,
              peaks: ji.peaks,
              meta: ji.meta,
            };
          }
        }
      });
      renderBatchRows();

      if (job.status === "running") {
        setTimeout(() => pollBatchTtsJob(jobId), 240);
      } else {
        $("btnSynthesize").disabled = false;
        $("btnBatchStop").classList.add("hidden");
        $("batchProgressFill").classList.remove("running");
        if (job.failed > 0) {
          $("btnBatchRetry").classList.remove("hidden");
        }
        showToast(
          job.status === "cancelled" ? "批量合成已停止" : `批量合成结束（成功 ${job.completed - job.failed} / ${job.total}）`,
          job.failed > 0 ? "warn" : "ok"
        );
      }
    } catch (err) {
      $("btnSynthesize").disabled = false;
      $("btnBatchStop").classList.add("hidden");
      showToast(err.message, "err");
    }
  }

  // ---------- Format Converter View ----------
  const SUPPORTED_AUDIO_EXTS = new Set(["wav", "p3", "mp3", "flac", "ogg"]);

  function getFileExt(filename) {
    const name = String(filename || "").trim();
    const dot = name.lastIndexOf(".");
    return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "";
  }

  function getPathBasename(p) {
    return String(p || "").split(/[\\/]/).pop() || "";
  }

  function notifyClipsAdded(targetTab, clips, stats) {
    const label = targetTab === "player" ? "播放列表" : "待转换队列";
    if (stats.added > 0) {
      const dupNote = stats.duplicates > 0 ? `（跳过 ${stats.duplicates} 个重复）` : "";
      showToast(`已添加 ${stats.added} 个音频到${label}${dupNote}`, "ok");
    } else if (stats.duplicates > 0) {
      if (targetTab === "player" && clips.length === 1 && stats.firstDupIndex >= 0) {
        playPlaylistIndex(stats.firstDupIndex, state.player.autoPlay);
        showToast(
          `「${clips[0].filename}」已在播放列表中，${state.player.autoPlay ? "已切换播放" : "已选中"}`,
          "ok"
        );
      } else {
        showToast(`所选音频已在${label}中`, "warn");
      }
    }
  }

  function commitClipsToTarget(clips, targetTab, errors = [], renderWhenEmpty = true) {
    const list = Array.isArray(clips) ? clips : [];
    const stats = { added: 0, duplicates: 0, firstDupIndex: -1 };
    list.forEach((c) => {
      const r = addClipToTarget(c, targetTab);
      if (r.status === "added") {
        stats.added += 1;
      } else {
        stats.duplicates += 1;
        if (stats.firstDupIndex < 0) stats.firstDupIndex = r.index;
      }
    });
    (errors || []).forEach((e) => showToast(e, "err"));
    if (renderWhenEmpty || stats.added > 0 || stats.duplicates > 0) {
      if (targetTab === "convert") renderConvertQueue();
      else renderPlaylist();
      notifyClipsAdded(targetTab, list, stats);
    }
  }

  async function uploadOrRegisterFiles(fileList, targetTab = "convert") {
    const files = Array.from(fileList || []);
    if (!files.length) return;

    const nativePaths = files.map((f) => f.path).filter((p) => typeof p === "string" && p.length > 0);
    if (nativePaths.length === files.length) {
      await registerPathsToTarget(nativePaths, targetTab);
      return;
    }

    const uploadedClips = [];
    for (const file of files) {
      const ext = getFileExt(file.name);
      if (!SUPPORTED_AUDIO_EXTS.has(ext)) {
        if (file.size === 0 && !ext) {
          showToast(`${file.name || "所选项目"}: 暂不支持直接拖入文件夹，请选择或拖入音频文件`, "warn");
        } else {
          showToast(`${file.name}: 不支持的音频格式（仅支持 WAV / P3 / MP3 / FLAC / OGG）`, "warn");
        }
        continue;
      }
      try {
        const buf = await file.arrayBuffer();
        const res = await apiFetch("/api/files/upload", {
          method: "POST",
          headers: { "X-Filename": encodeURIComponent(file.name) },
          body: buf,
        });
        uploadedClips.push(res.clip);
      } catch (err) {
        showToast(`${file.name}: ${err.message}`, "err");
      }
    }
    commitClipsToTarget(uploadedClips, targetTab, [], false);
  }

  async function registerPathsToTarget(paths, targetTab) {
    try {
      const res = await apiFetch("/api/files/register", {
        method: "POST",
        body: JSON.stringify({ paths }),
      });
      commitClipsToTarget(res.clips, targetTab, res.errors, true);
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  function addClipToTarget(clip, targetTab) {
    if (targetTab === "convert") {
      const srcNorm = String(clip.source_path || "").toLowerCase();
      const dupIdx = state.convert.queue.findIndex(
        (q) =>
          (srcNorm && String(q.source_path || "").toLowerCase() === srcNorm) ||
          (q.source_path === clip.source_path && q.filename === clip.filename)
      );
      if (dupIdx >= 0) return { status: "duplicate", index: dupIdx };
      state.convert.queue.push({
        clip_id: clip.clip_id,
        checked: true,
        filename: clip.filename,
        source_path: clip.source_path,
        meta: clip.meta,
        peaks: clip.peaks,
        audio_url: clip.audio_url,
        status: "pending",
        progress: 0,
        outputClip: null,
        error: null,
      });
      return { status: "added", index: state.convert.queue.length - 1 };
    }

    const srcNorm = String(clip.source_path || "").toLowerCase();
    const dupIdx = srcNorm
      ? state.player.playlist.findIndex((p) => String(p.source_path || "").toLowerCase() === srcNorm)
      : -1;
    if (dupIdx >= 0) return { status: "duplicate", index: dupIdx };
    state.player.playlist.push(clip);
    const addedIdx = state.player.playlist.length - 1;
    if (state.player.currentIndex === -1) {
      playPlaylistIndex(0);
    }
    return { status: "added", index: addedIdx };
  }

  function renderConvertQueue() {
    const box = $("convQueueList");
    box.innerHTML = "";
    if (!state.convert.queue.length) {
      box.innerHTML = `<div class="muted" style="text-align:center; padding: 24px 0;">队列暂无文件，请拖拽或点击上方区域添加音频</div>`;
      return;
    }

    state.convert.queue.forEach((item, idx) => {
      const row = document.createElement("div");
      row.className = "queue-row";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !!item.checked;
      cb.addEventListener("change", () => {
        item.checked = cb.checked;
      });

      const nameCol = document.createElement("div");
      nameCol.className = "mono";
      nameCol.style.overflow = "hidden";
      nameCol.style.textOverflow = "ellipsis";
      nameCol.style.whiteSpace = "nowrap";
      nameCol.textContent = item.filename;
      nameCol.title = item.source_path;

      const metaCol = document.createElement("div");
      metaCol.className = "muted mono";
      const m = item.meta || {};
      const extra = m.frame_count ? ` · ${m.frame_count}帧` : "";
      metaCol.textContent = `${(m.format || "").toUpperCase()} · ${Math.round((m.sample_rate || 0) / 100) / 10}k · ${(m.duration || 0).toFixed(1)}s${extra}`;

      const progWrap = document.createElement("div");
      progWrap.className = "progress-track";
      const progFill = document.createElement("div");
      progFill.className = `progress-fill ${item.status === "done" ? "done" : item.status === "error" ? "error" : item.status === "running" ? "running" : ""}`;
      progFill.style.width = `${Math.round((item.progress || 0) * 100)}%`;
      progWrap.appendChild(progFill);

      const badge = document.createElement("span");
      badge.className = `status-badge ${item.status === "done" ? "done" : item.status === "error" ? "error" : item.status === "running" ? "running" : ""}`;
      badge.textContent =
        item.status === "done" ? "✓ 完成" : item.status === "error" ? "✕ 失败" : item.status === "running" ? "转换中" : item.status === "cancelled" ? "已取消" : "待转换";
      if (item.error) badge.title = item.error;

      const act = document.createElement("div");
      act.className = "inline-row";
      act.style.gap = "2px";
      act.style.justifyContent = "flex-end";

      const playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "btn-secondary";
      playBtn.style.padding = "3px 7px";
      playBtn.textContent = "▶";
      playBtn.title = item.outputClip ? "试听转换结果" : "试听原文件";
      playBtn.addEventListener("click", () => {
        const target = item.outputClip || item;
        loadAudioClip(target, `${target.filename} · ${formatClipSubtitle(target)}`, true);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-danger-ghost";
      delBtn.style.padding = "3px 6px";
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", () => {
        state.convert.queue.splice(idx, 1);
        renderConvertQueue();
      });

      act.append(playBtn, delBtn);
      row.append(cb, nameCol, metaCol, progWrap, badge, act);
      box.appendChild(row);
    });
  }

  async function startConversion(convertAll) {
    const items = state.convert.queue.filter((it) => convertAll || it.checked);
    if (!items.length) {
      showToast(convertAll ? "队列为空，请先添加文件" : "请先勾选要转换的文件", "warn");
      return;
    }

    items.forEach((it) => {
      it.status = "pending";
      it.progress = 0;
      it.error = null;
    });
    renderConvertQueue();

    $("btnConvertAll").disabled = true;
    $("btnConvertSelected").disabled = true;
    $("btnConvStop").classList.remove("hidden");

    const fmt = state.convert.targetFormat;
    const isP3 = fmt === "p3";
    try {
      const res = await apiFetch("/api/convert/start", {
        method: "POST",
        body: JSON.stringify({
          clip_ids: items.map((i) => i.clip_id),
          target_format: fmt,
          output_dir: $("convOutputDir").value.trim(),
          target_sr: isP3 ? 16000 : $("convSrSelect").value ? Number($("convSrSelect").value) : null,
          target_channels: isP3 ? 1 : $("convChSelect").value ? Number($("convChSelect").value) : null,
          lufs_enabled: isP3 ? $("convLufsToggle").checked : false,
          target_lufs: Number($("convTargetLufs").value || -16.0),
          dsp: $("convApplyDsp").checked
            ? {
                enabled: true,
                speed: state.tts.dsp.speed,
                pitch: state.tts.dsp.pitch,
                gain: state.tts.dsp.gain,
              }
            : null,
        }),
      });
      state.convert.jobId = res.job_id;
      pollConvertJob(res.job_id);
    } catch (err) {
      $("btnConvertAll").disabled = false;
      $("btnConvertSelected").disabled = false;
      $("btnConvStop").classList.add("hidden");
      showToast(err.message, "err");
    }
  }

  async function pollConvertJob(jobId) {
    try {
      const res = await apiFetch(`/api/jobs/${jobId}`);
      const job = res.job;
      job.items.forEach((ji) => {
        const row = state.convert.queue.find((q) => q.clip_id === ji.clip_id);
        if (row) {
          row.status = ji.status;
          row.progress = ji.progress;
          row.error = ji.error;
          if (ji.output_clip_id) {
            row.outputClip = {
              clip_id: ji.output_clip_id,
              filename: (ji.output_path || row.filename).split(/[\\/]/).pop(),
              audio_url: ji.audio_url,
              peaks: ji.peaks,
              meta: ji.meta,
            };
          }
        }
      });
      renderConvertQueue();

      if (job.status === "running") {
        setTimeout(() => pollConvertJob(jobId), 220);
      } else {
        $("btnConvertAll").disabled = false;
        $("btnConvertSelected").disabled = false;
        $("btnConvStop").classList.add("hidden");
        showToast(
          job.status === "cancelled" ? "转换已停止" : `格式转换完成（成功 ${job.completed - job.failed} / ${job.total}）`,
          job.failed > 0 ? "warn" : "ok"
        );
      }
    } catch (err) {
      $("btnConvertAll").disabled = false;
      $("btnConvertSelected").disabled = false;
      $("btnConvStop").classList.add("hidden");
      showToast(err.message, "err");
    }
  }

  // ---------- Player View ----------
  function renderPlaylist() {
    const box = $("playlistBox");
    box.innerHTML = "";
    if (!state.player.playlist.length) {
      box.innerHTML = `<div class="playlist-empty-drop" role="button" tabindex="0"><div class="playlist-empty-title">拖拽音频文件到此处</div><div class="muted" style="font-size:11.5px;">或点击添加 WAV / P3 / MP3 / FLAC / OGG</div></div>`;
      const emptyDrop = box.querySelector(".playlist-empty-drop");
      if (emptyDrop) {
        emptyDrop.addEventListener("click", () => pickAudioFiles("player"));
        emptyDrop.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            pickAudioFiles("player");
          }
        });
      }
      $("playerTitle").textContent = "尚未选择音频文件";
      $("playerSubtitle").textContent = "支持 P3 / WAV / MP3 / FLAC / OGG 无缝播放与波形定位";
      $("playerFormatBadge").textContent = "--";
      $("playerSpecChips").innerHTML = "";
      $("btnPlayerExportWav").disabled = true;
      $("btnPlayerExportP3").disabled = true;
      return;
    }

    state.player.playlist.forEach((clip, idx) => {
      const el = document.createElement("div");
      const active = idx === state.player.currentIndex;
      el.className = `playlist-item${active ? " active" : ""}`;
      el.innerHTML = `
        <div style="min-width:0; flex:1;">
          <div class="mono" style="font-size:12.5px; font-weight:${active ? "650" : "500"}; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(clip.filename)}</div>
          <div class="muted mono" style="font-size:11px;">${escapeHtml(formatClipSubtitle(clip))} · ${formatDuration(clip.meta?.duration || 0)}</div>
        </div>
        <button class="btn-danger-ghost" type="button" title="移除">✕</button>
      `;
      el.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        playPlaylistIndex(idx);
      });
      el.querySelector("button").addEventListener("click", () => {
        state.player.playlist.splice(idx, 1);
        if (state.player.currentIndex === idx) {
          state.player.currentIndex = state.player.playlist.length ? Math.min(idx, state.player.playlist.length - 1) : -1;
          if (state.player.currentIndex >= 0) playPlaylistIndex(state.player.currentIndex);
          else stopPlayback();
        } else if (state.player.currentIndex > idx) {
          state.player.currentIndex -= 1;
        }
        renderPlaylist();
      });
      box.appendChild(el);
    });
  }

  function syncAutoPlayButton() {
    const btn = $("btnAutoPlay");
    if (!btn) return;
    const on = !!state.player.autoPlay;
    btn.textContent = on ? "自动播放: 开" : "自动播放: 关";
    btn.classList.toggle("btn-toggle-active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  }

  function playPlaylistIndex(idx, autoPlay = state.player.autoPlay) {
    if (idx < 0 || idx >= state.player.playlist.length) return;
    state.player.currentIndex = idx;
    const clip = state.player.playlist[idx];
    const m = clip.meta || {};
    $("playerTitle").textContent = clip.filename;
    $("playerSubtitle").textContent = clip.source_path || "";
    $("playerFormatBadge").textContent = (m.format || "WAV").toUpperCase();

    const chips = [
      `${m.sample_rate || "--"} Hz`,
      m.channels === 1 ? "单声道" : "立体声",
      `时长 ${(m.duration || 0).toFixed(2)} s`,
      `大小 ${formatBytes(m.file_size || 0)}`,
    ];
    if (m.lufs !== null && m.lufs !== undefined) chips.push(`${m.lufs} LUFS`);
    if (m.frame_count) chips.push(`Opus 60ms × ${m.frame_count} 帧`);
    if (m.avg_bitrate_kbps) chips.push(`~${m.avg_bitrate_kbps} kbps`);
    $("playerSpecChips").innerHTML = chips.map((c) => `<span class="spec-chip mono">${escapeHtml(c)}</span>`).join("");

    $("btnPlayerExportWav").disabled = false;
    $("btnPlayerExportP3").disabled = false;
    loadAudioClip(clip, formatClipSubtitle(clip), Boolean(autoPlay));
    renderPlaylist();
  }

  function handleTrackEnded() {
    const len = state.player.playlist.length;
    if (!len || state.player.currentIndex < 0) return;
    if (state.player.loopMode === "one") {
      audioEl.currentTime = 0;
      audioEl.play().catch(() => {});
      return;
    }
    if (!state.player.autoPlay) return;
    if (state.player.currentIndex + 1 < len) {
      playPlaylistIndex(state.player.currentIndex + 1, true);
    } else if (state.player.loopMode === "all") {
      playPlaylistIndex(0, true);
    }
  }

  async function quickExportPlayerClip(fmt) {
    const clip = state.player.playlist[state.player.currentIndex];
    if (!clip) return;
    try {
      const res = await apiFetch("/api/player/export", {
        method: "POST",
        body: JSON.stringify({ clip_id: clip.clip_id, format: fmt }),
      });
      showToast(`已另存至：${res.output_path}`, "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  }

  // ---------- Settings Drawer & Preset Modal ----------
  function populateSettingsDrawer() {
    const c = state.config || {};
    clearApiKeyFlag = false;
    $("cfgApiKey").value = "";
    $("cfgApiKey").placeholder = c.has_api_key ? `已保存 (${c.api_key_masked || "环境变量"})，留空保持不变` : "粘贴 sk-...";
    $("cfgBaseUrl").value = c.base_url || "https://api.xiaomimimo.com/v1";
    $("cfgModel").value = c.model || "mimo-v2.5-tts";
    $("cfgOutputDir").value = c.output_dir || "";
    $("cfgPathReadout").textContent = c.config_path || "";
    $("testConnStatus").textContent = "";

    const badge = $("cfgKeySourceBadge");
    if (c.api_key_source === "config") {
      badge.textContent = "已保存在本机";
      badge.className = "status-badge done";
    } else if (c.api_key_source === "env") {
      badge.textContent = "来自环境变量";
      badge.className = "status-badge done";
    } else {
      badge.textContent = "未配置";
      badge.className = "status-badge error";
    }
    $("apiStatusDot").classList.toggle("ok", !!c.has_api_key);
  }

  function openSettingsDrawer(focusKey = false) {
    populateSettingsDrawer();
    $("drawerBackdrop").classList.add("open");
    $("settingsDrawer").classList.add("open");
    if (focusKey) setTimeout(() => $("cfgApiKey").focus(), 180);
  }

  function closeSettingsDrawer() {
    $("drawerBackdrop").classList.remove("open");
    $("settingsDrawer").classList.remove("open");
  }

  function openPresetModal() {
    $("presetNameInput").value = "";
    $("presetModalBackdrop").classList.add("open");
    $("presetModal").classList.add("open");
    setTimeout(() => $("presetNameInput").focus(), 120);
  }

  function closePresetModal() {
    $("presetModalBackdrop").classList.remove("open");
    $("presetModal").classList.remove("open");
  }

  // ---------- Native Dialog Wrappers ----------
  async function pickAudioFiles(targetTab) {
    if (hasPyWebView()) {
      const res = await window.pywebview.api.pick_audio_files();
      if (res && !res.cancelled) {
        commitClipsToTarget(res.clips, targetTab, res.errors, true);
      }
      return;
    }
    $(targetTab === "convert" ? "convertFileInput" : "playerFileInput").click();
  }

  async function pickFolderInto(inputEl, syncConfig = false) {
    if (hasPyWebView()) {
      const res = await window.pywebview.api.pick_folder(inputEl.value.trim());
      if (res && res.path) {
        inputEl.value = res.path;
        if (syncConfig) {
          const updated = await apiFetch("/api/config", {
            method: "POST",
            body: JSON.stringify({ output_dir: res.path }),
          });
          state.config = updated.config;
        }
      }
      return;
    }
    showToast("请直接在输入框修改目录路径", "warn");
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---------- Native Drag & Drop Bridge + Global Document Drop ----------
  window.__nativeDropReady = Boolean(window.__nativeDropReady);
  window.__setNativeDropReady = (ready) => {
    window.__nativeDropReady = Boolean(ready);
  };

  let dragDepth = 0;
  let dropSeq = 0;
  const pendingDrops = [];
  const recentFallbackDrops = [];
  const FALLBACK_DELAY_MS = 800;
  const RECENT_TTL_MS = 5000;

  function isFileDrag(e) {
    const dt = e && e.dataTransfer;
    if (!dt) return false;
    if (dt.types && Array.from(dt.types).includes("Files")) return true;
    if (dt.files && dt.files.length > 0) return true;
    if (dt.items && Array.from(dt.items).some((it) => it.kind === "file")) return true;
    return false;
  }

  function setDragVisuals(active) {
    ["panel-player", "playlistBox", "panel-convert", "convertDropZone"].forEach((id) => {
      const el = $(id);
      if (el) el.classList.remove("drag-over");
    });
    if (!active) return;
    if (state.activeTab === "player") {
      if ($("panel-player")) $("panel-player").classList.add("drag-over");
      if ($("playlistBox")) $("playlistBox").classList.add("drag-over");
    } else if (state.activeTab === "convert") {
      if ($("panel-convert")) $("panel-convert").classList.add("drag-over");
      if ($("convertDropZone")) $("convertDropZone").classList.add("drag-over");
    }
  }

  function resetDragVisuals() {
    dragDepth = 0;
    setDragVisuals(false);
  }

  function pruneRecentFallbackDrops(now = Date.now()) {
    while (recentFallbackDrops.length && now - recentFallbackDrops[0].ts > RECENT_TTL_MS) {
      recentFallbackDrops.shift();
    }
  }

  function recordFallbackFiles(files) {
    const now = Date.now();
    pruneRecentFallbackDrops(now);
    const names = new Map();
    files.forEach((f) => {
      const key = String(f.name || "").toLowerCase();
      if (key) names.set(key, (names.get(key) || 0) + 1);
    });
    if (names.size > 0) {
      recentFallbackDrops.push({ ts: now, names });
    }
  }

  function filterOutRecentFallbackPaths(paths) {
    pruneRecentFallbackDrops();
    if (!recentFallbackDrops.length) return paths;
    return paths.filter((p) => {
      const base = getPathBasename(p).toLowerCase();
      for (const rec of recentFallbackDrops) {
        const cnt = rec.names.get(base) || 0;
        if (cnt > 0) {
          rec.names.set(base, cnt - 1);
          return false;
        }
      }
      return true;
    });
  }

  function flushPendingDropFallback(dropId) {
    const idx = pendingDrops.findIndex((d) => d.id === dropId);
    if (idx < 0) return;
    const [entry] = pendingDrops.splice(idx, 1);
    if (entry.timer) clearTimeout(entry.timer);
    if (!entry.files.length) return;
    if (entry.switchedFromTts && state.activeTab === "tts") {
      switchTab("convert");
    }
    recordFallbackFiles(entry.files);
    uploadOrRegisterFiles(entry.files, entry.target);
  }

  window.__onNativeFileDrop = (paths) => {
    const validPaths = Array.isArray(paths)
      ? paths.filter((p) => typeof p === "string" && p.length > 0)
      : [];
    const pending = pendingDrops.length ? pendingDrops.shift() : null;
    if (pending && pending.timer) clearTimeout(pending.timer);

    const target = pending ? pending.target : state.activeTab === "player" ? "player" : "convert";
    const effectivePaths = pending ? validPaths : filterOutRecentFallbackPaths(validPaths);

    const matchedCounts = new Map();
    validPaths.forEach((p) => {
      const base = getPathBasename(p).toLowerCase();
      if (base) matchedCounts.set(base, (matchedCounts.get(base) || 0) + 1);
    });

    const unmatchedFiles = [];
    if (pending && pending.files.length) {
      pending.files.forEach((f) => {
        const base = String(f.name || "").toLowerCase();
        const cnt = matchedCounts.get(base) || 0;
        if (cnt > 0) {
          matchedCounts.set(base, cnt - 1);
        } else {
          unmatchedFiles.push(f);
        }
      });
    }

    if ((effectivePaths.length || unmatchedFiles.length) && state.activeTab === "tts") {
      switchTab("convert");
    }
    if (effectivePaths.length) {
      registerPathsToTarget(effectivePaths, target);
    }
    if (unmatchedFiles.length) {
      recordFallbackFiles(unmatchedFiles);
      uploadOrRegisterFiles(unmatchedFiles, target);
    }
  };

  function wireGlobalFileDrop() {
    document.addEventListener("dragenter", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      dragDepth += 1;
      setDragVisuals(true);
    });

    document.addEventListener("dragover", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      if (dragDepth === 0) {
        dragDepth = 1;
        setDragVisuals(true);
      }
    });

    document.addEventListener("dragleave", (e) => {
      if (!isFileDrag(e) && dragDepth === 0) return;
      dragDepth = Math.max(0, dragDepth - 1);
      const leftViewport =
        e.relatedTarget === null &&
        (e.clientX <= 0 ||
          e.clientY <= 0 ||
          e.clientX >= window.innerWidth ||
          e.clientY >= window.innerHeight);
      if (dragDepth === 0 || leftViewport) {
        resetDragVisuals();
      }
    });

    document.addEventListener("dragend", resetDragVisuals);
    window.addEventListener("blur", resetDragVisuals);

    document.addEventListener("drop", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      // Do NOT stopPropagation() here so pywebview's document drop listener can run.
      resetDragVisuals();
      const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
      if (!files.length) return;
      const switchedFromTts = state.activeTab === "tts";
      const target = state.activeTab === "player" ? "player" : "convert";
      const id = ++dropSeq;
      const entry = { id, files, target, switchedFromTts, timer: null };
      pendingDrops.push(entry);
      if (window.__nativeDropReady) {
        entry.timer = setTimeout(() => flushPendingDropFallback(id), FALLBACK_DELAY_MS);
      } else {
        flushPendingDropFallback(id);
      }
    });
  }

  // ---------- Event Wiring ----------
  function wireEvents() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("btnThemeToggle").addEventListener("click", async () => {
      const cur = document.documentElement.getAttribute("data-theme") || "light";
      const next = cur === "dark" ? "light" : "dark";
      applyTheme(next);
      try {
        const res = await apiFetch("/api/config", { method: "POST", body: JSON.stringify({ theme: next }) });
        state.config = res.config;
      } catch (_) {}
    });

    $("btnOpenSettings").addEventListener("click", () => openSettingsDrawer(false));
    $("btnCloseSettings").addEventListener("click", closeSettingsDrawer);
    $("btnCancelSettings").addEventListener("click", closeSettingsDrawer);
    $("drawerBackdrop").addEventListener("click", closeSettingsDrawer);

    $("btnToggleKeyVis").addEventListener("click", () => {
      const inp = $("cfgApiKey");
      const isPwd = inp.type === "password";
      inp.type = isPwd ? "text" : "password";
      $("btnToggleKeyVis").textContent = isPwd ? "隐藏" : "显示";
    });

    $("btnClearApiKey").addEventListener("click", () => {
      clearApiKeyFlag = true;
      $("cfgApiKey").value = "";
      $("cfgApiKey").placeholder = "保存后将清除已存密钥";
      showToast("点击「保存设置」后清除本机 API Key", "warn");
    });

    $("btnCfgPickDir").addEventListener("click", () => pickFolderInto($("cfgOutputDir"), false));

    $("btnTestConn").addEventListener("click", async () => {
      $("testConnStatus").textContent = "测试中...";
      try {
        const res = await apiFetch("/api/config/test", {
          method: "POST",
          body: JSON.stringify({
            api_key: $("cfgApiKey").value.trim(),
            base_url: $("cfgBaseUrl").value.trim(),
            model: $("cfgModel").value.trim(),
          }),
        });
        $("testConnStatus").textContent = res.message || "连接正常";
        $("testConnStatus").style.color = "var(--ok)";
      } catch (err) {
        $("testConnStatus").textContent = err.message;
        $("testConnStatus").style.color = "var(--err)";
      }
    });

    $("btnSaveSettings").addEventListener("click", async () => {
      try {
        const payload = {
          base_url: $("cfgBaseUrl").value.trim(),
          model: $("cfgModel").value.trim(),
          output_dir: $("cfgOutputDir").value.trim(),
        };
        if (clearApiKeyFlag) {
          payload.clear_api_key = true;
        } else if ($("cfgApiKey").value.trim()) {
          payload.api_key = $("cfgApiKey").value.trim();
        }
        const res = await apiFetch("/api/config", { method: "POST", body: JSON.stringify(payload) });
        state.config = res.config;
        $("convOutputDir").value = state.config.output_dir;
        $("activeModelTag").textContent = state.config.model;
        updatePayloadPreview();
        populateSettingsDrawer();
        closeSettingsDrawer();
        showToast("设置已保存至本机", "ok");
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    // TTS single/batch mode & inputs
    $("btnModeSingle").addEventListener("click", () => { setTtsMode("single"); updatePayloadPreview(); });
    $("btnModeBatch").addEventListener("click", () => { setTtsMode("batch"); updatePayloadPreview(); });
    const recordCaret = () => {
      const ta = $("ttsTextarea");
      state.tts.lastCaretStart = ta.selectionStart;
      state.tts.lastCaretEnd = ta.selectionEnd;
    };
    $("ttsTextarea").addEventListener("input", () => {
      recordCaret();
      updateCharCounter();
      updatePayloadPreview();
    });
    ["keyup", "mouseup", "blur"].forEach((evt) => $("ttsTextarea").addEventListener(evt, recordCaret));
    $("ttsTextarea").addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        handleSynthesizeClick();
      }
    });

    $("btnTagLangToggle").addEventListener("click", () => {
      state.tts.tagLang = state.tts.tagLang === "zh" ? "en" : "zh";
      renderEventTags();
    });
    $("btnClearStyles").addEventListener("click", () => {
      state.tts.selectedStyles = [];
      state.tts.selectedDialect = "";
      state.tts.selectedPersona = "";
      if (
        state.tts.voiceMode === "voicedesign" &&
        (!state.tts.voiceDesignDirty || state.tts.voiceDesignFromPreset)
      ) {
        syncVoiceDesignSuggestion(true);
      }
      renderStyleAndDialectPills();
      updatePayloadPreview();
    });
    $("directorInstruction").addEventListener("input", () => {
      state.tts.instructionFromPreset = false;
      updateDialectBanner();
      updatePayloadPreview();
    });
    $("btnClearInstruction").addEventListener("click", () => {
      $("directorInstruction").value = "";
      state.tts.instructionFromPreset = false;
      updateDialectBanner();
      updatePayloadPreview();
    });
    $("btnVoiceModePreset").addEventListener("click", () => setVoiceMode("preset"));
    $("btnVoiceModeDesign").addEventListener("click", () => setVoiceMode("voicedesign"));
    $("voiceDesignInput").addEventListener("input", () => {
      state.tts.voiceDesignDirty = true;
      state.tts.voiceDesignFromPreset = false;
      updateDialectBanner();
      updatePayloadPreview();
    });
    $("btnRebuildDesign").addEventListener("click", () => {
      syncVoiceDesignSuggestion(true);
      updateDialectBanner();
      updatePayloadPreview();
    });
    $("chkStripTagsInDesign").addEventListener("change", () => updatePayloadPreview());
    $("btnTogglePayloadPreview").addEventListener("click", () => {
      state.tts.showPayloadPreview = !state.tts.showPayloadPreview;
      $("payloadPreviewBox").classList.toggle("hidden", !state.tts.showPayloadPreview);
      $("btnTogglePayloadPreview").classList.toggle("active", state.tts.showPayloadPreview);
      updatePayloadPreview();
    });

    $("customVoiceInput").addEventListener("input", () => {
      state.tts.voice = $("customVoiceInput").value.trim() || "茉莉";
      renderVoices();
      updatePayloadPreview();
    });

    $("presetSelect").addEventListener("change", () => applyPresetById($("presetSelect").value));
    $("btnSavePreset").addEventListener("click", openPresetModal);
    $("btnClosePresetModal").addEventListener("click", closePresetModal);
    $("btnCancelPresetModal").addEventListener("click", closePresetModal);
    $("presetModalBackdrop").addEventListener("click", closePresetModal);

    $("btnConfirmPresetModal").addEventListener("click", async () => {
      const name = $("presetNameInput").value.trim();
      if (!name) {
        showToast("请输入预设名称", "warn");
        return;
      }
      try {
        const res = await apiFetch("/api/presets", {
          method: "POST",
          body: JSON.stringify({
            name,
            voice_mode: state.tts.voiceMode,
            voice: $("customVoiceInput").value.trim() || state.tts.voice,
            voice_design: $("voiceDesignInput").value.trim(),
            styles: getActiveStyles(),
            instruction: $("directorInstruction").value.trim(),
            speed: state.tts.dsp.speed,
            pitch: state.tts.dsp.pitch,
            gain: state.tts.dsp.gain,
            lufs_enabled: $("ttsLufsToggle").checked,
            target_lufs: Number($("ttsTargetLufs").value || -16.0),
          }),
        });
        state.presets = res.presets;
        renderPresetsDropdown(res.preset.id);
        closePresetModal();
        showToast(`预设「${res.preset.name}」已保存`, "ok");
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    $("btnDeletePreset").addEventListener("click", async () => {
      const pid = $("presetSelect").value;
      try {
        const res = await apiFetch(`/api/presets/${encodeURIComponent(pid)}`, { method: "DELETE" });
        state.presets = res.presets;
        renderPresetsDropdown();
        showToast("已删除自定义预设", "ok");
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    [$("slSpeed"), $("slPitch"), $("slGain")].forEach((sl) => {
      sl.addEventListener("input", () => {
        syncSliderDisplays();
        scheduleDspPreview();
      });
    });

    $("btnResetDsp").addEventListener("click", () => {
      setDspValues({ speed: 1.0, pitch: 0.0, gain: 0.0 }, true);
    });

    $("ttsLufsToggle").addEventListener("change", () => {
      apiFetch("/api/config", {
        method: "POST",
        body: JSON.stringify({
          p3_lufs_enabled: $("ttsLufsToggle").checked,
          p3_target_lufs: Number($("ttsTargetLufs").value || -16.0),
        }),
      }).catch(() => {});
    });

    document.querySelectorAll("#ttsFormatGroup .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tts.formatMode = btn.dataset.fmt;
        document.querySelectorAll("#ttsFormatGroup .pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    $("btnSynthesize").addEventListener("click", handleSynthesizeClick);
    $("btnTtsExport").addEventListener("click", handleExportSingleTts);
    $("btnTtsOpenDir").addEventListener("click", () => {
      apiFetch("/api/system/open_dir", { method: "POST", body: JSON.stringify({}) }).catch((e) => showToast(e.message, "err"));
    });

    // Batch TTS controls
    $("btnBatchAddRow").addEventListener("click", () => {
      const nextIdx = state.tts.batchRows.length + 1;
      state.tts.batchRows.push({
        id: `row_${Date.now()}_${nextIdx}`,
        checked: true,
        filename: `clip_${String(nextIdx).padStart(3, "0")}`,
        text: "",
        status: "pending",
        progress: 0,
        preview: null,
        error: null,
      });
      renderBatchRows();
    });
    $("btnBatchLoadDemo").addEventListener("click", () => {
      state.tts.batchRows = [
        { id: "d1", checked: true, filename: "morning_greeting", text: "早上好，今天也要元气满满哦！", status: "pending", progress: 0, preview: null, error: null },
        { id: "d2", checked: true, filename: "weather_tip", text: "午后可能会下点小雨，出门记得带把伞。", status: "pending", progress: 0, preview: null, error: null },
        { id: "d3", checked: true, filename: "coffee_break", text: "忙了这么久，先喝杯咖啡休息一下吧。", status: "pending", progress: 0, preview: null, error: null },
        { id: "d4", checked: true, filename: "weekend_plan", text: "忙完手头的事啦。[轻笑] 周末要不要一起去吃顿好的？", status: "pending", progress: 0, preview: null, error: null },
      ];
      renderBatchRows();
    });
    $("btnBatchToggleAll").addEventListener("click", () => {
      const anyUnchecked = state.tts.batchRows.some((r) => !r.checked);
      state.tts.batchRows.forEach((r) => (r.checked = anyUnchecked));
      renderBatchRows();
    });
    $("btnBatchClear").addEventListener("click", () => {
      state.tts.batchRows = [];
      renderBatchRows();
    });
    $("btnBatchStop").addEventListener("click", () => {
      if (state.tts.batchJobId) apiFetch(`/api/jobs/${state.tts.batchJobId}/cancel`, { method: "POST", body: "{}" });
    });
    $("btnBatchRetry").addEventListener("click", () => startBatchSynthesis(true));

    $("btnBatchImport").addEventListener("click", async () => {
      if (hasPyWebView()) {
        const res = await window.pywebview.api.pick_batch_file();
        if (res && !res.cancelled) {
          state.tts.batchRows = (res.items || []).map((it, i) => ({
            id: `imp_${Date.now()}_${i}`,
            checked: true,
            filename: it.filename,
            text: it.text,
            status: "pending",
            progress: 0,
            preview: null,
            error: null,
          }));
          renderBatchRows();
          showToast(`已导入 ${state.tts.batchRows.length} 条文本`, "ok");
        }
        return;
      }
      $("batchFileInput").click();
    });

    $("batchFileInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const buf = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      for (let i = 0; i < buf.length; i++) binary += String.fromCharCode(buf[i]);
      const res = await apiFetch("/api/tts/batch/parse", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: btoa(binary) }),
      });
      state.tts.batchRows = (res.items || []).map((it, i) => ({
        id: `imp_${Date.now()}_${i}`,
        checked: true,
        filename: it.filename,
        text: it.text,
        status: "pending",
        progress: 0,
        preview: null,
        error: null,
      }));
      renderBatchRows();
      showToast(`已导入 ${state.tts.batchRows.length} 条文本`, "ok");
      e.target.value = "";
    });

    // Converter controls
    const dz = $("convertDropZone");
    dz.addEventListener("click", () => pickAudioFiles("convert"));
    $("convertFileInput").addEventListener("change", (e) => {
      uploadOrRegisterFiles(e.target.files, "convert");
      e.target.value = "";
    });

    document.querySelectorAll("#convTargetGroup .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.convert.targetFormat = btn.dataset.fmt;
        document.querySelectorAll("#convTargetGroup .pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
        const isP3 = state.convert.targetFormat === "p3";
        $("convP3Opts").classList.toggle("hidden", !isP3);
        $("convAudioOpts").classList.toggle("hidden", isP3);
      });
    });

    $("btnConvPickDir").addEventListener("click", () => pickFolderInto($("convOutputDir"), true));
    $("btnConvOpenDir").addEventListener("click", () => {
      apiFetch("/api/system/open_dir", {
        method: "POST",
        body: JSON.stringify({ path: $("convOutputDir").value.trim() }),
      }).catch((e) => showToast(e.message, "err"));
    });
    $("btnConvSelectAll").addEventListener("click", () => {
      const anyUnchecked = state.convert.queue.some((q) => !q.checked);
      state.convert.queue.forEach((q) => (q.checked = anyUnchecked));
      renderConvertQueue();
    });
    $("btnConvRemoveSel").addEventListener("click", () => {
      state.convert.queue = state.convert.queue.filter((q) => !q.checked);
      renderConvertQueue();
    });
    $("btnConvClear").addEventListener("click", () => {
      state.convert.queue = [];
      renderConvertQueue();
    });
    $("btnConvertAll").addEventListener("click", () => startConversion(true));
    $("btnConvertSelected").addEventListener("click", () => startConversion(false));
    $("btnConvStop").addEventListener("click", () => {
      if (state.convert.jobId) apiFetch(`/api/jobs/${state.convert.jobId}/cancel`, { method: "POST", body: "{}" });
    });

    // Player controls
    $("btnPlayerAdd").addEventListener("click", () => pickAudioFiles("player"));
    $("playerFileInput").addEventListener("change", (e) => {
      uploadOrRegisterFiles(e.target.files, "player");
      e.target.value = "";
    });

    wireGlobalFileDrop();
    $("btnPlayerClear").addEventListener("click", () => {
      state.player.playlist = [];
      state.player.currentIndex = -1;
      stopPlayback();
      renderPlaylist();
    });
    $("btnPrevTrack").addEventListener("click", () => {
      if (!state.player.playlist.length) return;
      const prev = (state.player.currentIndex - 1 + state.player.playlist.length) % state.player.playlist.length;
      playPlaylistIndex(prev);
    });
    $("btnNextTrack").addEventListener("click", () => {
      if (!state.player.playlist.length) return;
      const next = (state.player.currentIndex + 1) % state.player.playlist.length;
      playPlaylistIndex(next);
    });
    $("btnPlayerPlay").addEventListener("click", togglePlayPause);
    $("btnPlayerStop").addEventListener("click", stopPlayback);
    $("btnLoopMode").addEventListener("click", () => {
      const modes = ["sequence", "all", "one"];
      const labels = { sequence: "循环: 顺序", all: "循环: 列表循环", one: "循环: 单曲循环" };
      const idx = (modes.indexOf(state.player.loopMode) + 1) % modes.length;
      state.player.loopMode = modes[idx];
      $("btnLoopMode").textContent = labels[state.player.loopMode];
    });
    $("btnAutoPlay").addEventListener("click", async () => {
      state.player.autoPlay = !state.player.autoPlay;
      syncAutoPlayButton();
      showToast(
        state.player.autoPlay ? "已开启自动播放" : "已关闭自动播放（添加或切歌后需手动播放）",
        "ok",
        2200
      );
      try {
        const res = await apiFetch("/api/config", {
          method: "POST",
          body: JSON.stringify({ player_auto_play: state.player.autoPlay }),
        });
        state.config = res.config;
      } catch (_) {}
    });
    syncAutoPlayButton();
    $("btnPlayerExportWav").addEventListener("click", () => quickExportPlayerClip("wav"));
    $("btnPlayerExportP3").addEventListener("click", () => quickExportPlayerClip("p3"));

    // Bottom Dock
    $("btnDockPlay").addEventListener("click", togglePlayPause);
    $("btnDockStop").addEventListener("click", stopPlayback);
    $("slDockVolume").addEventListener("input", () => {
      audioEl.volume = Number($("slDockVolume").value);
      syncSliderVisual($("slDockVolume"));
    });
    syncSliderVisual($("slDockVolume"));

    // Global Keyboard Shortcuts
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeSettingsDrawer();
        closePresetModal();
        return;
      }
      if (e.code === "Space") {
        const tag = (document.activeElement && document.activeElement.tagName || "").toUpperCase();
        if (!["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(tag)) {
          e.preventDefault();
          togglePlayPause();
        }
      }
    });
  }

  // ---------- Bootstrap ----------
  async function bootstrap() {
    wireEvents();
    updateCharCounter();
    syncSliderDisplays();
    renderBatchRows();
    renderConvertQueue();
    renderPlaylist();

    try {
      const data = await apiFetch("/api/bootstrap");
      state.config = data.config;
      state.voices = data.voices || [];
      state.presets = data.presets || [];
      state.tags = data.tags || state.tags;
      state.dialectProfiles = data.dialect_profiles || {};
      state.voicedesignArchetypes = data.voicedesign_archetypes || [];

      applyTheme(state.config.theme);
      state.player.autoPlay = state.config.player_auto_play !== false;
      syncAutoPlayButton();
      $("convOutputDir").value = state.config.output_dir || "";
      $("activeModelTag").textContent = getEffectiveModel();
      $("ttsLufsToggle").checked = !!state.config.p3_lufs_enabled;
      $("ttsTargetLufs").value = Number(state.config.p3_target_lufs ?? -16.0).toFixed(1);
      $("apiStatusDot").classList.toggle("ok", !!state.config.has_api_key);

      renderTagsAndSuggestions();
      renderArchetypePills();
      renderVoices();
      renderPresetsDropdown();
      setVoiceMode((state.config.model || "").toLowerCase().includes("voicedesign") ? "voicedesign" : "preset", { skipAutoFill: true });
    } catch (err) {
      showToast(`初始化失败: ${err.message}`, "err");
    }
  }

  bootstrap();
})();
