---
name: audiobook-radio-drama
description: 将电子书（.mobi / .epub / .txt）制作成多人演出类广播剧有声书：无依赖解包分章 → AI 拆分为多角色剧本 JSON → 调用 Google Colab GPU（默认 T4，支持 L4/A100）运行 Qwen3-TTS-1.7B 批量并行合成克隆音色与情绪预设音色 → 本地 ffmpeg 统一响度与停顿拼接导出 MP3，并在用户试听确认后自动关闭 Colab 实例释放算力。支持一键从本地 Voicebox 导出音色库。当用户需要制作多人有声书、广播剧、把电子书转成多角色配音音频，或关闭有声书 Colab 实例时使用。
---

# 多人广播剧有声书制作（Colab GPU 合成版）

将电子书一键转化为多人演出广播剧：本地仅负责电子书解包、剧本拆分与 `ffmpeg` 混音，重负载的多角色 **Qwen3-TTS-12Hz-1.7B** 推理全部调度至 **Google Colab GPU**（`google-colab-cli`）并行执行，并在试听确认后自动关机释放算力。

所有脚本位于本 Skill 目录下的 `scripts/`。

## 标准工作流（解包 → 配音表 → 拆本 → Colab 合成/热修 → 确认关机）

1. **电子书解包与分章**
   - 运行 `scripts/extract_ebook.py` 将 `.mobi` / `.epub` / `.txt` 无损提取为纯文本并按章切分到 `chapters/`（纯 Python 标准库，无需 Calibre）。
   - 单章超过 5,000 字时，建议按原著小节（如 `1.`、`2.`）切分为 2,500~4,000 字/集，先跑通第一集试听效果。

2. **准备角色音色表（`cast.json`）**
   - 本 Skill 已内置开箱即用的默认音色库 `assets/cast.json`（参考音频位于 `assets/refs/`），不传 `--cast` 时自动使用：
     - **`旁白` / `男声4`**（`clone`）：温柔自然、稳定清晰、节奏平稳的中文男声，**默认专职旁白**。
     - **`男声3`**（`clone`）：沉稳富有层次的男声（适合沉稳主角、谋士、威严男性）。
     - **`男声2`**（`clone`）：清亮明快、亲和自然的青年男声（适合年轻男主、少年角色）。
     - **`男声1`**（`preset`: `Uncle_Fu`）：苍老厚重男声（适合老者、长辈、史官，支持 `instruct`）。
     - **`女声1`**（`preset`: `Vivian`）：自信飒爽女声（适合强势/果敢女性角色，支持 `instruct`）。
     - **`女声2`**（`preset`: `Serena`）：温柔灵动年轻女声（适合温婉/少女角色，支持 `instruct`）。
     - **`yoyo`**（`clone`）：个人克隆音色。
   - 制作具体书目时，可复制 `assets/cast.json` 到项目目录，将各角色名（如 `林川`、`周长老`、`沈青`）映射到上述对应音色条目（注意更新 `ref_audio` 为绝对路径或复制 `refs/`）。
   - **如果用户在本地 Voicebox 新增/修改了音色**：运行 `scripts/voicebox_bridge.py export-cast` 即可重新导出同步。详细字段规范见 `references/script_schema.md`。

3. **小说文本 → 多角色广播剧剧本（`script.json`）**
   - 阅读 `references/script_schema.md` 的拆本规范，将本集正文拆分为结构化 JSON（每条含 `speaker`、`text`、`instruct`、`pause_ms`）。
   - 所有 `speaker` 必须严格落在 `cast.json` 已定义角色内；单条长度控制在 20~260 字。

4. **Colab GPU 批量并行合成与本地混音**
   - 运行 `scripts/colab_drama_tts.py generate`：
     - 自动创建/复用 Colab GPU 会话（默认 `--gpu T4`，可选 `L4` / `A100`），安装 `qwen-tts` 与 `soundfile`。
     - 自动上传所需克隆参考音频并缓存 `voice_clone_prompt`；按角色 + 长度分桶并行推理（默认 `--batch-size 4`、`--max-batch-chars 360`，遇 OOM 自动降级串行）。
     - T4（16GB）自动按 `clone` / `preset` 分阶段切换释放模型避免爆显存；L4/A100（≥20GB）自动双模型常驻显存。
     - **增量缓存**：本地 `manifest.json` 校验每句签名，修改某几句后热重跑**仅把改动的句子发往 Colab**，几秒即可重出新版 MP3。
     - 下载分句 WAV 后，本地 `ffmpeg` 自动做 `-16 LUFS` 响度统一并按 `pause_ms` 精准拼接导出成品 `.mp3`。
   - **交付试听并提醒状态**：核对成品 `.mp3` 非空且可解码，向用户提供文件链接与实测时长，并**明确提醒 Colab GPU 实例仍在运行中**（便于单句修改热重跑）。

5. **确认无误后立即关机（铁律）**
   - 收到用户确认音频无误（或明确不再继续生成）后，**立即执行 `scripts/colab_drama_tts.py stop`** 销毁 Colab 实例并验证已关闭，避免持续消耗算力点。
   - 若用户一次性明确要求“生成完直接关机”，可在 `generate` 时加 `--auto-stop`。

## 常用命令

```bash
# 将 SKILL_DIR 替换为本仓库在本地的实际路径
SKILL_DIR="/path/to/audiobook-radio-drama"

# 1. 解包电子书（支持 .mobi / .epub / .txt）
python3 "$SKILL_DIR/scripts/extract_ebook.py" /path/to/book.mobi ./chapters

# 2. （可选）从本地 Voicebox 一键导出音色库为 cast.json + refs/*.wav
python3 "$SKILL_DIR/scripts/voicebox_bridge.py" export-cast \
  --url http://127.0.0.1:17493 \
  --out ./cast.json

# 3. 使用 Colab GPU 批量合成一集广播剧（默认 T4 + batch=4，生成后保持开机以便试听微调）
python3 "$SKILL_DIR/scripts/colab_drama_tts.py" generate \
  --script ./scripts/ep01_script.json \
  --cast ./cast.json \
  --out-dir ./output/ep01 \
  --gpu T4 \
  --batch-size 4

# 4. 查看当前 Colab 会话与显存状态
python3 "$SKILL_DIR/scripts/colab_drama_tts.py" status

# 5. 确认音频无误后，立即关机释放算力
python3 "$SKILL_DIR/scripts/colab_drama_tts.py" stop
```

## 前置依赖与排查

- **Colab CLI**：本机需已安装 `google-colab-cli`（`uv tool install google-colab-cli`）并完成 OAuth 登录（`colab whoami`）。若报 401/403，提示用户重新执行 `colab whoami`。
- **FFmpeg**：本机需已安装 `ffmpeg` 与 `ffprobe`（用于响度标准化和 MP3 拼接）。
- **GPU 缺卡或超额**：若分配失败，如实报错并询问是否改试 `--gpu T4` 或 `--gpu L4`。
