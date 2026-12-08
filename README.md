# MiMo Voice Studio 使用与开发说明

**MiMo Voice Studio** 是基于 `pywebview`（Microsoft Edge WebView2）与本地音频 DSP 引擎构建的轻量桌面语音工作室，集成了 **Xiaomi MiMo 文字转语音**、**免 FFmpeg 离线音频格式互转** 与 **P3 / 多格式波形播放器**，可编译为单文件独立运行的 `MiMoVoiceStudio.exe`。

---

## 核心功能

### 1. 文字转语音（TTS）
- **单条 / 批量合成**：支持单段长文本输入，也支持导入 `.txt` / `.csv` / `.json` 进行批量合成（带逐行进度、停止任务、失败项一键重试与单行试听）。
- **双生成模式**：
  - **预置音色模式（`mimo-v2.5-tts`）**：内置中文音色（茉莉、冰糖、苏打、白桦）、`mimo_default` 及英文音色（Mia、Chloe、Milo、Dean），支持自定义音色代号；支持中/英句内事件标签（如 `[停顿]`、`[轻笑]`、`[叹气]` / `[pause]`、`[laughs]`）与 `(唱歌)` 唱歌模式。
  - **音色设计 · 纯正方言（`mimo-v2.5-tts-voicedesign`）**：解除预置普通话音色绑定，通过自然语言人设描述（基础画像 + 方言档案 + 语气底色）直接驱动，发送前默认自动清理正文中不兼容的括号事件标签（`strip_tags_in_voicedesign`），并支持一键填入地道方言口语示例（四川话、粤语、东北话、河南话、台湾腔）。
- **风格单选与冲突人设自动隔离**：
  - **整体风格**、**方言**、**腔调 / 角色 / 唱歌** 均为单选（点击已激活项可取消）。
  - 选中任一项时，前端 `isolateConflictsForSelection` 会自动清理冲突项（如风格间互斥、播音向风格与方言互斥、角色与音色性别/基础画像互斥、「唱歌模式」自动隔离方言/风格、自动清空预设/建议带入的导演指令并刷新自动音色描述）。
  - 若存在用户手动输入的导演指令或自定义音色描述，界面底部横幅会提示并给出「清空导演指令 / 按当前标签重置描述」一键清理按钮。
- **调试与导出**：提供「查看实际发送」实时 JSON Payload 预览；支持直接导出为 `WAV + P3`、`P3`、`WAV`、`MP3`、`FLAC`、`OGG`。

### 2. 本地 DSP 实时微调（0 API 消耗）
- **语速调节（WSOLA 变速不变调）**：`0.50× – 2.00×`
- **音调调节（`soxr` 高质量重采样变调）**：`-6.0 – +6.0 st`
- **音量增益**：`-12.0 – +12.0 dB`
- **P3 响度标准化（`pyloudnorm` ITU-R BS.1770-4）**：支持开关与目标响度设置（默认 `-16.0 LUFS`，可调范围 `-36.0` 到 `-5.0 LUFS`），内置超短音频与静音安全保护。

### 3. 免 FFmpeg 全格式离线互转
- 内置 `libsndfile 1.2.2`（`soundfile`）与 `libopus 1.6.1`（`opuslib`），完整支持 **`WAV` / `P3` / `MP3` / `FLAC` / `OGG`** 双向离线互转，无需本机安装 FFmpeg。
- 导出 **MP3** 时自动对齐 MPEG 合法采样率（`MPEG_VALID_RATES`）；导出其他非 P3 格式时支持自定义采样率与单/双声道，并可勾选「同步应用当前语速/音调参数」。
- **P3 编码稳定性修复**：末尾不足 `60 ms`（`960` 采样点）的音频自动零填充补齐整帧，不再截断尾音；PCM 转换前执行 `[-1.0, 1.0]` 限幅，防止 `int16` 溢出爆音。

### 4. 音频 / P3 波形播放器
- **整页拖拽添加**：支持从资源管理器向「播放器」或「格式互转」页面任意区域拖入 `.wav` / `.p3` / `.mp3` / `.flac` / `.ogg` 文件；支持重复路径自动去重（播放器内重复拖入单曲时自动切换并提示）、不支持格式提示，以及文件夹拖入友好报错提示。
- **波形与播放控制**：主波形与底部常驻播放栏双画布同步渲染并支持点击定位进度；支持 **循环模式**（顺序 / 列表循环 / 单曲循环）与 **自动播放开关**（`自动播放: 开` / `自动播放: 关`，持久化到 `player_auto_play`，控制添加/切歌/播完后是否自动起播）；支持当前曲目快速「另存 WAV」或「另存 P3」。

### 5. 界面与快捷键
- 采用 **Warm Minimal Acoustic** 浅色 / 深色双主题，所有 CSS / JS / 图标均本地打包，**零外部 CDN 请求**。
- 快捷键：
  - `Ctrl + Enter`（或 `Cmd + Enter`）：在单条语音文本输入框内触发合成 / 试听。
  - `Space`：全局播放 / 暂停（焦点不在输入框/按钮/下拉框时）。
  - `Esc`：关闭设置抽屉或预设保存弹窗。

---

## 安全与配置说明

- **配置文件路径**：Windows 下保存在 `%APPDATA%\MiMoVoiceStudio\config.json`（Edge WebView2 缓存位于 `%APPDATA%\MiMoVoiceStudio\webview\`），默认输出目录为 `~/Documents/MiMoVoiceStudio_Output`。
- **API Key 读取优先级**：界面设置中保存的 `api_key` 优先，其次回退读取系统环境变量 `MIMO_API_KEY`。源码与打包后的 `.exe` 不包含任何硬编码密钥。
- **本地服务安全**：`LocalAppServer` 仅绑定 `127.0.0.1` 系统随机空闲端口；所有接口与 Range 音频流请求（`206 Partial Content`）均校验一次性随机 `X-Session-Token` / `?token=`；`DesktopBridge` 仅向前端暴露 `pick_audio_files`、`pick_batch_file`、`pick_folder` 三个安全方法。

---

## 目录结构与模块说明

```text
mimo_voice_studio/
├── app.py                     # 桌面入口：DLL 路径初始化、DesktopBridge、原生拖拽钩子、--self-test / --smoke-gui
├── server.py                  # 本地 HTTP 服务、ClipStore 临时缓存管理、异步 JobManager、Range 流媒体
├── requirements.txt           # Python 依赖声明
├── core/
│   ├── config.py              # 默认音色/预设/方言档案、标签字典、ConfigStore 原子持久化、文件名清洗
│   ├── opus_codec.py          # Windows DLL 目录注册、P3 (16kHz/Mono/60ms Opus) 编解码
│   ├── dsp.py                 # WSOLA 变速、soxr 变调、增益、pyloudnorm LUFS 测量与标准化
│   ├── audio_io.py            # 统一多格式读写、峰值提取、TXT/CSV/JSON 批量文本解析
│   └── tts_client.py          # MiMo Chat Completions TTS 客户端、双模式 Payload 组装与连通性检测
├── web/
│   ├── index.html             # 单页三栏桌面 UI 结构（TTS / 格式互转 / 播放器 / 设置抽屉 / 预设弹窗）
│   ├── styles.css             # Warm Minimal Acoustic 浅/深色主题与拖拽高亮动画样式
│   └── app.js                 # 状态管理、Canvas 双波形引擎、全局拖拽去重、冲突人设隔离逻辑
├── tests/
│   └── test_core.py           # 单元测试与前后端契约测试（20 项）
├── build/
│   ├── make_icon.py           # 纯标准库生成多尺寸 app.ico
│   ├── MiMoVoiceStudio.spec   # PyInstaller 单文件打包配置（console=False, upx=False, 排除重型无用库）
│   └── build_exe.ps1          # Windows PowerShell 一键构建脚本（默认构建后清理 build/work）
└── dist/
    └── MiMoVoiceStudio.exe    # 构建输出的独立可执行文件
```

---

## 开发运行、测试与自检

> 下列命令建议在 `mimo_voice_studio/` 目录下执行（若在工作区根目录执行，请注意调整对应路径）。

### 1. 安装依赖与源码运行
```powershell
pip install -r requirements.txt
python app.py
```

### 2. 运行单元测试（不生成 `__pycache__`）
```powershell
python -B -m unittest discover -s tests -v
```

### 3. 运行诊断与 GUI 冒烟自检
可执行文件与源码均支持内置诊断参数（配合 `--self-test-out <json路径>` 可将结果写入文件）：
- **核心引擎离线自检**（校验 `_MEIPASS` 下 `opus.dll`、P3 编解码、`WAV/P3/MP3/FLAC/OGG` 读写、WSOLA + `soxr` + LUFS、静态资源与 `certifi` 证书）：
  ```powershell
  .\dist\MiMoVoiceStudio.exe --self-test --self-test-out selftest.json
  ```
- **Edge WebView2 端到端界面冒烟检查**（校验窗口加载无报错、JS API 暴露、风格单选与冲突隔离、播放器自动播放按钮及拖入去重逻辑）：
  ```powershell
  .\dist\MiMoVoiceStudio.exe --smoke-gui --self-test-out smoke.json
  ```

### 4. 打包独立可执行文件（`.exe`）
1. 打包前请**关闭正在运行的 `MiMoVoiceStudio.exe`**，避免目标文件被系统占用导致覆盖失败（`WinError 5`）。
2. 执行构建脚本（构建完成后默认自动清理 `build\work` 临时目录；如需保留可追加 `-KeepWork`；若未激活目标 Python 环境，可通过 `-PythonExe <python.exe路径>` 指定解释器）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File build\build_exe.ps1
   ```
   构建脚本会将当前 Python 环境的 `Library\bin` 注入 `PATH`，确保 Conda 环境下的 `opus.dll` 等运行库被正确收集进单文件产物 `dist\MiMoVoiceStudio.exe`。

---

## P3（Protocol v3）音频协议规范

| 字段 | 规格 |
| :--- | :--- |
| 采样率 / 声道 | `16000 Hz` / 单声道（Mono） |
| 帧长 / 每帧采样数 | `60 ms` / `960` samples |
| 帧结构（循环拼接） | 4 字节大端头 `struct.pack(">BBH", 0, 0, len(opus_payload))` + Opus 编码负载字节 |

---

## 常见问题

- **启动弹窗提示 WebView2 初始化失败**：请在系统安装或修复 Microsoft Edge WebView2 Runtime 后重试。
- **生成方言带普通话腔或效果不明显**：建议切换至 **「音色设计 · 纯正方言」** 模式，使用当地口语化文本，并保持整体风格单选或留空、清空手动填写的普通话导演指令。
- **拖入文件夹无反应或报错**：目前仅支持拖入 `.wav` / `.p3` / `.mp3` / `.flac` / `.ogg` 音频文件，暂不支持直接拖入文件夹，请全选文件夹内的音频文件后拖入。
- **无法覆盖 `dist\MiMoVoiceStudio.exe`**：请先退出桌面正在运行的 MiMo Voice Studio 窗口后再重新执行 `build\build_exe.ps1`。
