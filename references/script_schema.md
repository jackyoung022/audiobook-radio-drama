# 广播剧剧本（script.json）与角色音色表（cast.json）规范

## 1. 剧本 JSON 规范（`script.json`）

```json
{
  "title": "书名 第01集：章节标题",
  "slug": "ep01_chapter_title",
  "source": "002_第一章.txt (第1节)",
  "lines": [
    {
      "speaker": "旁白",
      "text": "第一章，雨夜来客。",
      "instruct": "沉稳报幕，略带张力",
      "pause_ms": 900
    },
    {
      "speaker": "林川",
      "text": "外面雨太大了，这封信我必须今晚交到掌柜手里。",
      "instruct": "温和诚恳，带着一点急切与喘息",
      "pause_ms": 300
    }
  ]
}
```

### 拆本质量规则（给 Agent 拆本时严格遵守）
1. **严格限定角色名**：所有 `speaker` 必须属于 `cast.json` 中定义的角色表；一次性配角统一归入 `龙套男1` / `龙套女1` 等通用声线，避免音色泛滥。
2. **对白与动作分离**：引号内台词归具体角色，引号外的动作/神态/“某某笑道：”归入 `旁白`；如果旁白极短（如“他问道。”）且会打断紧张对手戏节奏，可酌情省略或合并到前一句旁白。
3. **单条长度控制**：每条 `text` 控制在 **20~260 字**以内，避免过长导致语调漂移或显存峰值过高；按自然呼吸感与语义断句。
4. **停顿节奏参考（`pause_ms`）**：
   - 紧凑抢话/快节奏对白：`180 ~ 250`
   - 常规对白/旁白衔接：`300 ~ 400`
   - 段落小转场：`500 ~ 650`
   - 章节标题/大场景切换：`900 ~ 1200`
5. **情绪指令（`instruct`）**：精炼 10~25 字描述情绪、语速与状态（如“低沉克制、略带试探”、“哭笑不得、连珠炮般吐槽”）。对 `type: "preset"`（CustomVoice 模型）直接生效；对 `type: "clone"`（Base 模型）作为剧本记录与缓存签名保留。
6. **保留原著完整性**：不要删减剧情细节，但可清理电子书残留的排版噪音（如页码、乱码符号），必要时对极生僻多音字做读音微调。

---

## 2. 角色音色表规范（`cast.json`）

支持在同一个 `cast.json` 中混用 **克隆音色（`clone`）** 与 **Qwen3-TTS 预设情绪音色（`preset`）**：

```json
{
  "default_language": "Chinese",
  "roles": {
    "旁白": {
      "type": "clone",
      "ref_audio": "refs/narrator.wav",
      "ref_text": "参考音频对应的逐字准确文本。",
      "track": 0,
      "default_instruct": "沉稳克制，语速平稳"
    },
    "林川": {
      "type": "clone",
      "ref_audio": "refs/young_male.wav",
      "ref_text": "参考音频对应的逐字准确文本。",
      "track": 1,
      "default_instruct": "清亮温和的少年男声"
    },
    "周长老": {
      "type": "preset",
      "speaker": "Uncle_Fu",
      "track": 3,
      "default_instruct": "老成持重、苍老慈爱"
    },
    "沈青": {
      "type": "preset",
      "speaker": "Vivian",
      "track": 4,
      "default_instruct": "果敢清亮，带有干练气场"
    },
    "苏婉": {
      "type": "preset",
      "speaker": "Serena",
      "track": 4,
      "default_instruct": "温柔灵动，清冷克制"
    }
  }
}
```

### Qwen3-TTS CustomVoice 常用中文预设 `speaker`
- `Uncle_Fu`：苍老沉稳男声（长者、老臣、史官）
- `Vivian`：自信飒爽女声（强势女主、谋士女性）
- `Serena`：温柔灵动年轻女声（温婉女主、少女）
- `Dylan`：北京青年男声
- `Eric`：四川方言/特色男声
- `Ryan` / `Aiden`：偏现代/国际感男声
