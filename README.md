# audiobook-radio-drama

一个面向 AI Agent 的多人广播剧有声书制作 Skill：将 `.mobi` / `.epub` / `.txt` 电子书拆解为多角色结构化剧本，并自动调度 **Google Colab GPU** 运行 **Qwen3-TTS-12Hz-1.7B** 并行合成克隆音色与情绪预设音色，最后在本地通过 `ffmpeg` 统一响度与停顿拼接导出成品 MP3。

## 核心特性

- **无依赖解包分章**：纯 Python 标准库读取 `.mobi` / `.epub` / `.txt`，无需安装 Calibre。
- **AI 导演拆剧本**：按 `references/script_schema.md` 规范将小说拆成包含 `speaker`、`text`、`instruct`、`pause_ms` 的结构化 JSON。
- **克隆 + 预设音色混用**：内置开箱即用的 `assets/cast.json` 与参考音频，也支持通过 `scripts/voicebox_bridge.py` 从本地 Voicebox 一键同步音色库。
- **本地轻量 + 云端按需算力**：本地仅负责解包、拆本与最终 `ffmpeg` 混音；重度 TTS 推理交由 Google Colab GPU（支持 `T4` / `L4` / `A100`）分桶并行，T4 自动分阶段释放显存防 OOM，L4/A100 双模型常驻。
- **单句增量热修**：本地 `manifest.json` 记录每句签名，试听发现某几句多音字或情绪不理想时，改完剧本重跑只把改动句发往云端，几秒重新拼出新版 MP3。
- **确认即关机**：试听确认无误后通过 `stop` 命令一键销毁 Colab 实例，避免闲置消耗算力点。

## 目录结构

```text
audiobook-radio-drama/
├── SKILL.md                     # Agent Skill 主指令
├── references/
│   └── script_schema.md         # 剧本 JSON 与角色音色表规范
├── scripts/
│   ├── extract_ebook.py         # 无依赖电子书解包与分章
│   ├── voicebox_bridge.py       # 本地 Voicebox 音色库导出桥接
│   └── colab_drama_tts.py       # Colab GPU 调度、批量合成、增量缓存与本地混音
└── assets/
    ├── cast.json                # 默认角色音色配置
    └── refs/                    # 克隆参考音频样本
```

## 前置依赖

1. **Google Colab CLI**：安装 `google-colab-cli`（`uv tool install google-colab-cli`）并在本机完成 OAuth 登录（`colab whoami`）。
2. **FFmpeg**：本机安装 `ffmpeg` 与 `ffprobe`（用于 `-16 LUFS` 响度标准化和 MP3 拼接）。
3. **Python 3.9+**。

## 快速开始

```bash
SKILL_DIR="/path/to/audiobook-radio-drama"

# 1. 解包电子书并按章切分
python3 "$SKILL_DIR/scripts/extract_ebook.py" /path/to/book.epub ./chapters

# 2. （可选）从本地 Voicebox 同步自定义音色库
python3 "$SKILL_DIR/scripts/voicebox_bridge.py" export-cast \
  --url http://127.0.0.1:17493 \
  --out ./cast.json

# 3. 使用 Colab GPU 批量合成一集广播剧（默认 T4 + batch=4）
python3 "$SKILL_DIR/scripts/colab_drama_tts.py" generate \
  --script ./scripts/ep01_script.json \
  --cast ./cast.json \
  --out-dir ./output/ep01 \
  --gpu T4 \
  --batch-size 4

# 4. 试听确认音频无误后，立即关闭 Colab 实例释放算力
python3 "$SKILL_DIR/scripts/colab_drama_tts.py" stop
```

更完整的 Agent 协作规范请直接阅读 [SKILL.md](./SKILL.md)。

## 合规与版权声明

本工具仅用于处理用户合法拥有或公版、原创文本的个人学习与自用听书场景。请勿将受版权保护的作品转制音频用于二次分发、平台上传或商业用途；公开发布任何由本流程合成的原创音频时，请明确标注声音由 AI 合成。
