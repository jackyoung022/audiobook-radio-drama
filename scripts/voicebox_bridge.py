#!/usr/bin/env python3
"""
Voicebox 音色资产桥接工具：
一键从本地 Voicebox（默认 http://127.0.0.1:17493）导出所有 Profiles（克隆参考音频 + 预设音色）
为 Colab 合成器可直接使用的 cast.json + refs/*.wav。
仅使用 Python 标准库。
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path


def http_json(url: str, timeout: int = 30):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dest: Path, timeout: int = 60) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=timeout) as resp, dest.open("wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or "voice"


def cmd_export_cast(args: argparse.Namespace) -> None:
    base_url = args.url.rstrip("/")
    profiles = http_json(f"{base_url}/profiles")
    if not profiles:
        raise SystemExit(f"在 {base_url} 未获取到任何 Voicebox Profile")

    out_cast: Path = args.out.resolve()
    refs_dir = out_cast.parent / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)

    roles: dict[str, dict] = {}
    for idx, p in enumerate(profiles):
        pid = p["id"]
        name = p["name"]
        vtype = p.get("voice_type", "")
        lang = p.get("language") or "zh"
        desc = (p.get("description") or p.get("personality") or "").strip()

        if vtype == "preset" and p.get("preset_voice_id"):
            roles[name] = {
                "type": "preset",
                "speaker": p["preset_voice_id"],
                "language": lang,
                "track": idx,
                "default_instruct": desc[:120],
                "voicebox_profile_id": pid,
            }
            print(f"  [preset] {name} -> speaker={p['preset_voice_id']}")
        else:
            samples = http_json(f"{base_url}/profiles/{pid}/samples")
            if not samples:
                print(f"  [跳过] {name}（无参考音频样本）")
                continue
            s0 = samples[0]
            sid = s0["id"]
            ref_text = (s0.get("reference_text") or "").strip()
            ref_wav = refs_dir / f"{safe_filename(name)}_{sid[:8]}.wav"
            download_file(f"{base_url}/samples/{sid}", ref_wav)
            roles[name] = {
                "type": "clone",
                "ref_audio": str(ref_wav.relative_to(out_cast.parent)),
                "ref_text": ref_text,
                "language": lang,
                "track": idx,
                "default_instruct": desc[:120],
                "voicebox_profile_id": pid,
            }
            print(f"  [clone]  {name} -> {ref_wav.name}（参考文本 {len(ref_text)} 字）")

    payload = {
        "source": f"voicebox:{base_url}",
        "default_language": "Chinese",
        "roles": roles,
    }
    out_cast.parent.mkdir(parents=True, exist_ok=True)
    out_cast.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已导出 {len(roles)} 个音色到 {out_cast}")
    print("提示：可将 roles 中的 key（或复制条目）重命名为剧本中的具体角色名，例如 '旁白'、'林川'、'周长老'。")


def main() -> None:
    parser = argparse.ArgumentParser(description="Voicebox 音色资产桥接工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export-cast", help="从本地 Voicebox 导出 cast.json 与克隆参考音频")
    p_exp.add_argument("--url", default="http://127.0.0.1:17493", help="Voicebox 本地 API 地址")
    p_exp.add_argument("--out", type=Path, required=True, help="输出 cast.json 路径")
    p_exp.set_defaults(func=cmd_export_cast)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
