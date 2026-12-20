#!/usr/bin/env python3
"""
通过 Google Colab GPU（google-colab-cli + Qwen3-TTS-1.7B）批量合成多角色广播剧有声书。
支持：
  1. 克隆音色（type: "clone"，使用 Qwen3-TTS-12Hz-1.7B-Base）
  2. 预设情绪音色（type: "preset"，使用 Qwen3-TTS-12Hz-1.7B-CustomVoice，原生支持 instruct 情绪控制）
  3. 长度分桶批量并行推理 + 显存安全切换（T4/L4/A100 自适应）
  4. 本地增量缓存/断点续传（修改单句后仅重合成改动的句子）
  5. 本地 ffmpeg 响度标准化（-16 LUFS）+ 剧本停顿精准拼接导出 MP3/WAV
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CAST = SKILL_DIR / "assets" / "cast.json"
BASE_MODEL_DEFAULT = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
CUSTOM_MODEL_DEFAULT = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
DEFAULT_SESSION = "audiobook-drama-tts"
SUPPORTED_GPUS = ("T4", "L4", "G4", "A100", "H100")

LANGUAGE_MAP = {
    "zh": "Chinese",
    "zh-cn": "Chinese",
    "chinese": "Chinese",
    "en": "English",
    "english": "English",
    "ja": "Japanese",
    "japanese": "Japanese",
    "ko": "Korean",
    "korean": "Korean",
    "auto": "Auto",
}


def find_colab_bin() -> str:
    colab_bin = shutil.which("colab")
    if colab_bin:
        return colab_bin
    fallback = Path.home() / ".local" / "bin" / "colab"
    if fallback.exists():
        return str(fallback)
    raise SystemExit("未找到 `colab` 命令。请先安装：uv tool install google-colab-cli")


def run_colab(
    args: list[str],
    *,
    capture: bool = False,
    check: bool = True,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [find_colab_bin(), *args]
    return subprocess.run(cmd, input=stdin_text, text=True, capture_output=capture, check=check)


def session_is_active(session: str) -> bool:
    proc = run_colab(["status", "-s", session], capture=True, check=False)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        return False
    if "not found" in combined.lower() or "no active session" in combined.lower():
        return False
    return bool(combined.strip())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_language(lang: str) -> str:
    return LANGUAGE_MAP.get(lang.strip().lower(), lang.strip())


def resolve_ref_audio(raw_path: str, cast_dir: Path) -> Path:
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = (cast_dir / p).resolve()
    if not p.exists():
        raise SystemExit(f"角色参考音频不存在：{p}")
    return p


def load_cast(cast_path: Path) -> tuple[dict, dict[str, dict]]:
    data = json.loads(cast_path.read_text(encoding="utf-8"))
    roles = data.get("roles")
    if not isinstance(roles, dict) or not roles:
        raise SystemExit(f"cast.json 缺少有效的 roles 定义：{cast_path}")
    cast_dir = cast_path.resolve().parent
    normalized: dict[str, dict] = {}
    for role_name, cfg in roles.items():
        rtype = cfg.get("type", "clone").strip().lower()
        if rtype not in ("clone", "preset"):
            raise SystemExit(f"角色 '{role_name}' 的 type 必须为 'clone' 或 'preset'，当前为：{rtype}")
        entry = {
            "role": role_name,
            "type": rtype,
            "track": int(cfg.get("track", 0)),
            "default_instruct": (cfg.get("default_instruct") or "").strip(),
            "language": normalize_language(cfg.get("language", data.get("default_language", "Chinese"))),
        }
        if rtype == "clone":
            ref_audio = resolve_ref_audio(cfg["ref_audio"], cast_dir)
            if cfg.get("ref_text"):
                ref_text = str(cfg["ref_text"]).strip()
            elif cfg.get("ref_text_file"):
                rtf = Path(cfg["ref_text_file"]).expanduser()
                if not rtf.is_absolute():
                    rtf = (cast_dir / rtf).resolve()
                ref_text = rtf.read_text(encoding="utf-8").strip()
            else:
                raise SystemExit(f"克隆角色 '{role_name}' 必须提供 ref_text 或 ref_text_file")
            ref_hash = hashlib.sha256(f"{sha256_file(ref_audio)}|{ref_text}".encode("utf-8")).hexdigest()[:16]
            entry.update({
                "ref_audio_local": ref_audio,
                "ref_audio_remote": f"/content/drama_refs/{ref_hash}{ref_audio.suffix.lower() or '.wav'}",
                "ref_text": ref_text,
                "role_sig": f"clone:{ref_hash}",
            })
        else:
            speaker_id = (cfg.get("speaker") or cfg.get("preset_voice_id") or "").strip()
            if not speaker_id:
                raise SystemExit(f"预设角色 '{role_name}' 必须提供 speaker（如 Uncle_Fu / Vivian / Serena）")
            entry.update({
                "speaker": speaker_id,
                "role_sig": f"preset:{speaker_id}",
            })
        normalized[role_name] = entry
    return data, normalized


def line_signature(role_cfg: dict, text: str, instruct: str, language: str) -> str:
    raw = f"{role_cfg['role_sig']}|{language}|{text}|{instruct}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def ensure_session_and_packages(session: str, gpu: str) -> None:
    if not session_is_active(session):
        print(f"[colab-drama] 正在创建 Colab 会话 '{session}' (GPU: {gpu})...", flush=True)
        run_colab(["new", "-s", session, "--gpu", gpu])
    else:
        print(f"[colab-drama] 复用已运行的 Colab 会话 '{session}'", flush=True)

    check_code = (
        "import importlib.util, json\n"
        "pkgs = all(importlib.util.find_spec(m) is not None for m in ('qwen_tts', 'soundfile', 'numpy'))\n"
        "print('PKGS_JSON:' + json.dumps({'pkgs': pkgs}))"
    )
    proc = run_colab(["exec", "-s", session, "--timeout", "120"], capture=True, check=True, stdin_text=check_code)
    pkgs_ok = False
    for line in proc.stdout.splitlines():
        if line.startswith("PKGS_JSON:"):
            pkgs_ok = bool(json.loads(line[len("PKGS_JSON:") :])["pkgs"])
    if not pkgs_ok:
        print("[colab-drama] 正在远程安装 qwen-tts 与 soundfile...", flush=True)
        run_colab(["install", "-s", session, "qwen-tts", "soundfile"])


def upload_needed_clone_refs(session: str, used_clone_roles: dict[str, dict]) -> None:
    if not used_clone_roles:
        return
    # 查询远程已存在的参考音频文件，避免重复上传
    check_code = (
        "import json, os\n"
        "os.makedirs('/content/drama_refs', exist_ok=True)\n"
        "print('REFS_JSON:' + json.dumps(sorted(os.listdir('/content/drama_refs'))))"
    )
    proc = run_colab(["exec", "-s", session, "--timeout", "60"], capture=True, check=True, stdin_text=check_code)
    existing: set[str] = set()
    for line in proc.stdout.splitlines():
        if line.startswith("REFS_JSON:"):
            existing = set(json.loads(line[len("REFS_JSON:") :]))

    uploaded_remote_paths: set[str] = set()
    for role_name, cfg in used_clone_roles.items():
        remote_path = cfg["ref_audio_remote"]
        remote_name = os.path.basename(remote_path)
        if remote_name in existing or remote_path in uploaded_remote_paths:
            continue
        print(f"[colab-drama] 上传角色 '{role_name}' 参考音频：{cfg['ref_audio_local'].name}", flush=True)
        run_colab(["upload", "-s", session, str(cfg["ref_audio_local"]), remote_path])
        uploaded_remote_paths.add(remote_path)


def get_audio_duration_ms(audio_path: Path) -> int:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return int(round(float(out) * 1000))


def mix_episode_ffmpeg(
    rendered_items: list[dict],
    out_dir: Path,
    slug: str,
    keep_wav: bool = False,
) -> tuple[Path, float]:
    norm_dir = out_dir / "norm_clips"
    silences_dir = out_dir / "silences"
    norm_dir.mkdir(parents=True, exist_ok=True)
    silences_dir.mkdir(parents=True, exist_ok=True)

    concat_list = out_dir / "concat.txt"
    silence_cache: dict[int, Path] = {}

    with concat_list.open("w", encoding="utf-8") as cf:
        for seg in rendered_items:
            norm_path = norm_dir / f"{seg['index']:04d}.wav"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-i", str(seg["clip_path"]),
                    "-ar", "24000", "-ac", "1",
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                    str(norm_path),
                ],
                check=True,
            )
            cf.write(f"file '{norm_path}'\n")
            p_ms = int(seg["pause_ms"])
            if p_ms > 0:
                if p_ms not in silence_cache:
                    sil_path = silences_dir / f"sil_{p_ms}ms.wav"
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-v", "error",
                            "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                            "-t", f"{p_ms / 1000:.3f}",
                            str(sil_path),
                        ],
                        check=True,
                    )
                    silence_cache[p_ms] = sil_path
                cf.write(f"file '{silence_cache[p_ms]}'\n")

    merged_wav = out_dir / f"{slug}.wav"
    final_mp3 = out_dir / f"{slug}.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(merged_wav)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(merged_wav), "-codec:a", "libmp3lame", "-b:a", "192k", str(final_mp3)],
        check=True,
    )
    dur_s = get_audio_duration_ms(final_mp3) / 1000.0
    if not keep_wav:
        merged_wav.unlink(missing_ok=True)
    return final_mp3, dur_s


def cmd_start(args: argparse.Namespace) -> None:
    ensure_session_and_packages(args.session, args.gpu)
    print(f"[colab-drama] 会话 '{args.session}' 已就绪。完成后请记得执行 stop 关机。")


def cmd_generate(args: argparse.Namespace) -> None:
    script = json.loads(args.script.read_text(encoding="utf-8"))
    cast_raw, roles = load_cast(args.cast)

    title = script.get("title") or args.script.stem
    slug = script.get("slug") or args.script.stem
    raw_lines = script.get("lines") or []
    if args.limit > 0:
        raw_lines = raw_lines[: args.limit]
    if not raw_lines:
        raise SystemExit("剧本中没有有效台词 lines")

    out_dir = args.out_dir.resolve()
    clips_dir = out_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"

    prev_manifest: dict = {}
    if manifest_path.exists():
        prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    prev_by_index = {str(item["index"]): item for item in prev_manifest.get("items", [])}

    fallback_role = "旁白" if "旁白" in roles else next(iter(roles))
    plan: list[dict] = []
    todo_tasks: list[dict] = []
    used_clone_roles: dict[str, dict] = {}

    for idx, line in enumerate(raw_lines, 1):
        speaker = (line.get("speaker") or fallback_role).strip()
        text = (line.get("text") or "").strip()
        if not text:
            continue
        role_cfg = roles.get(speaker) or roles[fallback_role]
        instruct = (line.get("instruct") or role_cfg["default_instruct"] or "").strip()
        language = normalize_language(line.get("language") or role_cfg["language"])
        pause_ms = int(line.get("pause_ms", 350))
        sig = line_signature(role_cfg, text, instruct, language)
        clip_name = f"{idx:04d}_{speaker}.wav"
        clip_path = clips_dir / clip_name

        cached = prev_by_index.get(str(idx))
        is_cached = (
            not args.force
            and cached is not None
            and cached.get("sig") == sig
            and clip_path.exists()
            and clip_path.stat().st_size > 1024
        )

        item = {
            "index": idx,
            "speaker": speaker,
            "text": text,
            "instruct": instruct,
            "language": language,
            "pause_ms": pause_ms,
            "track": role_cfg["track"],
            "role_type": role_cfg["type"],
            "role_sig": role_cfg["role_sig"],
            "sig": sig,
            "clip_name": clip_name,
            "clip_path": str(clip_path),
            "cached": is_cached,
        }
        plan.append(item)

        if not is_cached:
            task = {
                "index": idx,
                "clip_name": clip_name,
                "role_type": role_cfg["type"],
                "role_sig": role_cfg["role_sig"],
                "text": text,
                "language": language,
                "instruct": instruct,
            }
            if role_cfg["type"] == "clone":
                used_clone_roles[speaker] = role_cfg
                task["ref_audio"] = role_cfg["ref_audio_remote"]
                task["ref_text"] = role_cfg["ref_text"]
            else:
                task["preset_speaker"] = role_cfg["speaker"]
            todo_tasks.append(task)

    cached_count = len(plan) - len(todo_tasks)
    print(f"[colab-drama] 《{title}》共 {len(plan)} 句：缓存命中 {cached_count} 句，需 Colab 合成 {len(todo_tasks)} 句", flush=True)

    remote_meta = {}
    t_start = time.time()

    if todo_tasks:
        ensure_session_and_packages(args.session, args.gpu)
        upload_needed_clone_refs(args.session, used_clone_roles)

        job = {
            "base_model": args.base_model,
            "custom_model": args.custom_model,
            "batch_size": args.batch_size,
            "max_batch_chars": args.max_batch_chars,
            "tasks": todo_tasks,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
            json.dump(job, tf, ensure_ascii=False)
            job_local = Path(tf.name)
        try:
            run_colab(["upload", "-s", args.session, str(job_local), "/content/drama_job.json"])
        finally:
            job_local.unlink(missing_ok=True)

        remote_code = r"""
import gc, json, os, shutil, tarfile, time
from collections import defaultdict
from pathlib import Path
import numpy as np
import soundfile as sf
import torch

os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
from qwen_tts import Qwen3TTSModel

t0 = time.time()
if not torch.cuda.is_available():
    raise RuntimeError("CUDA 不可用，请确认已分配 Colab GPU 实例。")

gpu_name = torch.cuda.get_device_name(0)
total_vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
major, minor = torch.cuda.get_device_capability(0)
dtype = torch.bfloat16 if major >= 8 else torch.float16
dtype_name = "bfloat16" if major >= 8 else "float16"
keep_both_models = total_vram_gb >= 20.0

print(f"[remote] GPU: {gpu_name} ({total_vram_gb:.1f} GB, cc {major}.{minor}, dtype={dtype_name})", flush=True)

with open("/content/drama_job.json", "r", encoding="utf-8") as f:
    job = json.load(f)

tasks = job["tasks"]
batch_size = max(1, int(job.get("batch_size", 4)))
max_batch_chars = max(80, int(job.get("max_batch_chars", 360)))
base_model_id = job["base_model"]
custom_model_id = job["custom_model"]

out_dir = Path("/content/drama_out")
if out_dir.exists():
    shutil.rmtree(out_dir)
out_dir.mkdir(parents=True, exist_ok=True)

st = globals().setdefault("_DRAMA_TTS_STATE", {"models": {}, "prompts": {}})

def unload_other_models(keep_key: str):
    if keep_both_models:
        return
    removed = False
    for k in list(st["models"].keys()):
        if k != keep_key:
            del st["models"][k]
            removed = True
    if removed:
        gc.collect()
        torch.cuda.empty_cache()

def get_model(key: str, model_id: str):
    unload_other_models(key)
    cur = st["models"].get(key)
    if cur is not None and cur["id"] == model_id:
        return cur["model"]
    print(f"[remote] 正在加载模型 {model_id} ...", flush=True)
    m = Qwen3TTSModel.from_pretrained(
        model_id,
        device_map="cuda:0",
        dtype=dtype,
        attn_implementation="sdpa",
    )
    st["models"][key] = {"id": model_id, "model": m}
    return m

def make_batches(group_tasks):
    ordered = sorted(group_tasks, key=lambda x: (len(x["text"]), x["index"]))
    batches, cur, chars = [], [], 0
    for item in ordered:
        n = len(item["text"])
        if cur and (len(cur) >= batch_size or chars + n > max_batch_chars):
            batches.append(cur)
            cur, chars = [], 0
        cur.append(item)
        chars += n
    if cur:
        batches.append(cur)
    return batches

def save_wav(clip_name: str, raw_wav, sr: int):
    wav = np.asarray(raw_wav, dtype=np.float32)
    if wav.ndim > 1:
        wav = wav.mean(axis=-1)
    sf.write(str(out_dir / clip_name), wav, int(sr), subtype="PCM_16")
    return round(len(wav) / int(sr), 4)

torch.cuda.reset_peak_memory_stats(0)
durations = {}

clone_tasks = [t for t in tasks if t["role_type"] == "clone"]
preset_tasks = [t for t in tasks if t["role_type"] == "preset"]

# Stage 1: Clone roles (Qwen3-TTS-Base)
if clone_tasks:
    base_model = get_model("base", base_model_id)
    by_role = defaultdict(list)
    for t in clone_tasks:
        by_role[t["role_sig"]].append(t)

    for role_sig, group in by_role.items():
        if role_sig not in st["prompts"]:
            sample = group[0]
            print(f"[remote] 提取克隆音色特征 ({role_sig})...", flush=True)
            st["prompts"][role_sig] = base_model.create_voice_clone_prompt(
                ref_audio=sample["ref_audio"],
                ref_text=sample["ref_text"],
                x_vector_only_mode=False,
            )
        prompt = st["prompts"][role_sig]
        batches = make_batches(group)
        for b_idx, batch in enumerate(batches, 1):
            idxs = [x["index"] for x in batch]
            print(f"[remote][clone {role_sig}] 批次 {b_idx}/{len(batches)}（句号 {idxs}）...", flush=True)
            try:
                with torch.inference_mode():
                    wavs, sr = base_model.generate_voice_clone(
                        text=[x["text"] for x in batch] if len(batch) > 1 else batch[0]["text"],
                        language=[x["language"] for x in batch] if len(batch) > 1 else batch[0]["language"],
                        voice_clone_prompt=prompt,
                    )
                for x, w in zip(batch, wavs):
                    durations[str(x["index"])] = save_wav(x["clip_name"], w, sr)
            except torch.cuda.OutOfMemoryError:
                print(f"[remote] 显存不足，批次 {b_idx} 降级为逐句串行...", flush=True)
                torch.cuda.empty_cache()
                for x in batch:
                    with torch.inference_mode():
                        wavs, sr = base_model.generate_voice_clone(
                            text=x["text"],
                            language=x["language"],
                            voice_clone_prompt=prompt,
                        )
                    durations[str(x["index"])] = save_wav(x["clip_name"], wavs[0], sr)
                    torch.cuda.empty_cache()
            torch.cuda.empty_cache()

# Stage 2: Preset roles with instruct (Qwen3-TTS-CustomVoice)
if preset_tasks:
    custom_model = get_model("custom", custom_model_id)
    batches = make_batches(preset_tasks)
    for b_idx, batch in enumerate(batches, 1):
        idxs = [x["index"] for x in batch]
        print(f"[remote][preset] 批次 {b_idx}/{len(batches)}（句号 {idxs}）...", flush=True)
        try:
            with torch.inference_mode():
                if len(batch) == 1:
                    x = batch[0]
                    wavs, sr = custom_model.generate_custom_voice(
                        text=x["text"],
                        language=x["language"],
                        speaker=x["preset_speaker"],
                        instruct=x["instruct"] or None,
                    )
                else:
                    wavs, sr = custom_model.generate_custom_voice(
                        text=[x["text"] for x in batch],
                        language=[x["language"] for x in batch],
                        speaker=[x["preset_speaker"] for x in batch],
                        instruct=[x["instruct"] for x in batch],
                    )
            for x, w in zip(batch, wavs):
                durations[str(x["index"])] = save_wav(x["clip_name"], w, sr)
        except torch.cuda.OutOfMemoryError:
            print(f"[remote] 显存不足，preset 批次 {b_idx} 降级为逐句串行...", flush=True)
            torch.cuda.empty_cache()
            for x in batch:
                with torch.inference_mode():
                    wavs, sr = custom_model.generate_custom_voice(
                        text=x["text"],
                        language=x["language"],
                        speaker=x["preset_speaker"],
                        instruct=x["instruct"] or None,
                    )
                durations[str(x["index"])] = save_wav(x["clip_name"], wavs[0], sr)
                torch.cuda.empty_cache()
        torch.cuda.empty_cache()

peak_mem_gb = round(torch.cuda.max_memory_allocated(0) / (1024 ** 3), 2)
meta = {
    "gpu": gpu_name,
    "dtype": dtype_name,
    "peak_vram_gb": peak_mem_gb,
    "generated_count": len(tasks),
    "remote_elapsed_sec": round(time.time() - t0, 2),
    "durations": durations,
}
(out_dir / "remote_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

tar_path = Path("/content/drama_clips.tar.gz")
with tarfile.open(tar_path, "w:gz") as tar:
    for p in sorted(out_dir.iterdir()):
        tar.add(p, arcname=p.name)

print(
    f"[remote] 合成完成：{len(tasks)} 句（峰值显存 {peak_mem_gb:.2f} GB，远程耗时 {meta['remote_elapsed_sec']:.1f}s）",
    flush=True,
)
""".strip()

        run_colab(["exec", "-s", args.session, "--timeout", "0"], stdin_text=remote_code)

        with tempfile.NamedTemporaryFile(dir=clips_dir, suffix=".tar.gz", delete=False) as tf:
            temp_tar = Path(tf.name)
        try:
            print("[colab-drama] 正在下载分句音频包...", flush=True)
            run_colab(["download", "-s", args.session, "/content/drama_clips.tar.gz", str(temp_tar)])
            with tarfile.open(temp_tar, "r:gz") as tar:
                tar.extractall(path=clips_dir)
        finally:
            temp_tar.unlink(missing_ok=True)

        rm_file = clips_dir / "remote_meta.json"
        if rm_file.exists():
            remote_meta = json.loads(rm_file.read_text(encoding="utf-8"))
            rm_file.unlink(missing_ok=True)

    # 校验并补齐每句时长，写入 manifest.json
    cursor_ms = 0
    manifest_items = []
    for item in plan:
        cp = Path(item["clip_path"])
        if not cp.exists() or cp.stat().st_size <= 1024:
            raise RuntimeError(f"分句音频缺失或为空：{cp}")
        dur_ms = get_audio_duration_ms(cp)
        entry = {
            "index": item["index"],
            "speaker": item["speaker"],
            "text": item["text"],
            "instruct": item["instruct"],
            "language": item["language"],
            "role_type": item["role_type"],
            "sig": item["sig"],
            "track": item["track"],
            "clip_path": str(cp),
            "start_ms": cursor_ms,
            "duration_ms": dur_ms,
            "pause_ms": item["pause_ms"],
        }
        manifest_items.append(entry)
        cursor_ms += dur_ms + item["pause_ms"]

    final_mp3, total_dur_s = mix_episode_ffmpeg(manifest_items, out_dir, slug, keep_wav=args.keep_wav)

    manifest = {
        "title": title,
        "slug": slug,
        "engine": "colab-qwen3-tts-drama",
        "remote_meta": remote_meta,
        "total_lines": len(manifest_items),
        "total_duration_sec": round(total_dur_s, 2),
        "output_mp3": str(final_mp3),
        "items": manifest_items,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"\n[colab-drama] 全部完成！成品：{final_mp3}（{len(manifest_items)} 句，时长 {total_dur_s/60:.1f} 分钟 / {total_dur_s:.1f}s，本次总耗时 {time.time() - t_start:.1f}s）",
        flush=True,
    )

    if args.auto_stop and todo_tasks:
        cmd_stop(args)
    elif todo_tasks:
        print(
            f"[提示] Colab 会话 '{args.session}' 仍在运行中以便你试听或修改单句热重跑。"
            f"确认音频无误后请务必执行关机：python3 {Path(__file__).resolve()} stop --session {args.session}",
            flush=True,
        )


def cmd_status(args: argparse.Namespace) -> None:
    if not session_is_active(args.session):
        print(f"[colab-drama] 会话 '{args.session}' 未运行。")
        return
    proc = run_colab(["status", "-s", args.session], capture=True, check=False)
    print(proc.stdout.strip())
    code = (
        "import torch\n"
        "st = globals().get('_DRAMA_TTS_STATE') or {}\n"
        "gpu = torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'\n"
        "mem = torch.cuda.memory_allocated(0)/(1024**3) if torch.cuda.is_available() else 0.0\n"
        "loaded = list((st.get('models') or {}).keys())\n"
        "prompts = list((st.get('prompts') or {}).keys())\n"
        "print(f'GPU: {gpu} | 显存已用: {mem:.2f} GB | 已载模型: {loaded} | 缓存克隆音色: {len(prompts)} 个')"
    )
    run_colab(["exec", "-s", args.session, "--timeout", "30"], stdin_text=code, check=False)


def cmd_stop(args: argparse.Namespace) -> None:
    if not session_is_active(args.session):
        print(f"[colab-drama] 会话 '{args.session}' 未运行，无需关机。")
        return
    print(f"[colab-drama] 正在关闭并销毁 Colab 会话 '{args.session}'...", flush=True)
    run_colab(["stop", "-s", args.session])
    if session_is_active(args.session):
        raise SystemExit(f"[colab-drama] 警告：会话 '{args.session}' 似乎仍在运行，请手动检查 `colab sessions`")
    print(f"[colab-drama] 会话 '{args.session}' 已成功关机并释放算力。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Google Colab GPU 多角色广播剧有声书合成器")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="启动 Colab GPU 并安装依赖")
    p_start.add_argument("--session", default=DEFAULT_SESSION)
    p_start.add_argument("--gpu", default="T4", choices=SUPPORTED_GPUS)
    p_start.set_defaults(func=cmd_start)

    p_gen = sub.add_parser("generate", help="使用 Colab GPU 批量合成多角色剧本并混音导出 MP3")
    p_gen.add_argument("--script", type=Path, required=True, help="剧本 JSON 路径")
    p_gen.add_argument("--cast", type=Path, default=DEFAULT_CAST, help=f"角色音色表 cast.json 路径（默认：{DEFAULT_CAST}）")
    p_gen.add_argument("--out-dir", type=Path, required=True, help="输出目录（保存 clips / manifest.json / 成品 MP3）")
    p_gen.add_argument("--session", default=DEFAULT_SESSION, help=f"Colab 会话名（默认：{DEFAULT_SESSION}）")
    p_gen.add_argument("--gpu", default="T4", choices=SUPPORTED_GPUS, help="Colab GPU 档位（默认 T4，可选 L4/A100）")
    p_gen.add_argument("--base-model", default=BASE_MODEL_DEFAULT, help="克隆音色模型 ID")
    p_gen.add_argument("--custom-model", default=CUSTOM_MODEL_DEFAULT, help="预设情绪音色模型 ID")
    p_gen.add_argument("--batch-size", type=int, default=4, help="并行批量句数（默认 4，设 1 为串行）")
    p_gen.add_argument("--max-batch-chars", type=int, default=360, help="单批最大总字符数上限（默认 360）")
    p_gen.add_argument("--limit", type=int, default=0, help="仅渲染前 N 句用于快速试听")
    p_gen.add_argument("--force", action="store_true", help="忽略本地缓存，强制重生成全部句子")
    p_gen.add_argument("--keep-wav", action="store_true", help="同时保留未压缩的合并 WAV")
    p_gen.add_argument("--auto-stop", action="store_true", help="生成下载完成后立即关机释放 Colab")
    p_gen.set_defaults(func=cmd_generate)

    p_status = sub.add_parser("status", help="查看当前 Colab 会话与显存状态")
    p_status.add_argument("--session", default=DEFAULT_SESSION)
    p_status.set_defaults(func=cmd_status)

    p_stop = sub.add_parser("stop", help="关闭并销毁 Colab 会话，停止消耗算力点")
    p_stop.add_argument("--session", default=DEFAULT_SESSION)
    p_stop.set_defaults(func=cmd_stop)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
