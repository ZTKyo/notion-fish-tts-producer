# Notion Fish TTS Producer

A reusable ChatGPT/Codex Skill that turns finalized Chinese book-narration scripts into chapter-level Fish Audio WAV files.

这是一个面向中文 YouTube 讲书、书评和睡前旁白生产的可复用 Skill。它读取 Notion 导出或 Markdown/TXT 终稿，清理非朗读内容，识别开场、章节和结尾，以克制的睡前讲书风格加入 Fish Audio S2 cues，并严格输出“一章一个 WAV”。

## 功能

- 识别 `00 开场`、`01..N 章节`、`99 结尾`
- 排除配音方向、时间戳、checkbox、callout、剪辑/技术/制作说明
- 睡前讲书语义增强与内容一致性校验
- 长章节内部安全切块，最终只保留一个章节 WAV
- 容器级 WAV 合并和音频参数校验
- `--dry-run`、`--test`、`--resume`、`--chapter 03`
- 章节级 `manifest.csv` 与 `project_summary.json`
- 429/5xx/timeout 的有限指数退避
- API key 只从环境变量读取

## 安装到 Codex

使用 Codex 的 `$skill-installer`：

```text
$skill-installer install ZTKyo/notion-fish-tts-producer path notion-fish-tts-producer
```

也可以使用安装脚本：

```powershell
python "$HOME/.codex/skills/.system/skill-installer/scripts/install-skill-from-github.py" `
  --repo ZTKyo/notion-fish-tts-producer `
  --path notion-fish-tts-producer
```

Codex 通常会自动发现新 Skill；如果没有出现，重启 Codex。

## 私密配置

不要把 API key 或个人 Voice ID 提交到 Git。

1. 复制配置模板：

   ```powershell
   Copy-Item config.example.yaml config.local.yaml
   ```

2. 在 `config.local.yaml` 填写自己的 `voice.reference_id`。该文件已被 `.gitignore` 忽略。
3. 在当前终端设置 Fish Audio API key：

   ```powershell
   $env:FISH_AUDIO_API_KEY = "<your-new-key>"
   ```

如果 key 曾出现在聊天、截图或 Git 历史中，请先在 Fish Audio 后台轮换。

## 使用

在 Codex 中直接说：

```text
使用 $notion-fish-tts-producer，把《活过》这期最终旁白生成配音。
```

其他示例：

```text
读取这个 Notion 页面，先 dry run，不调用 Fish Audio。
第三章的配音重做。
只生成开场测试 Voice 和速度。
从上次失败的章节继续生成。
```

也可以直接运行 CLI：

```powershell
python scripts/produce_tts.py --input episode.md --output output --dry-run
python scripts/produce_tts.py --input episode.md --output output --test
python scripts/produce_tts.py --input episode.md --output output
python scripts/produce_tts.py --input episode.md --output output --resume
python scripts/produce_tts.py --input episode.md --output output --chapter 03
```

Notion 页面应由 ChatGPT/Codex 的已授权 Notion Connector 读取后交给脚本；无 Connector 时导出为 Markdown/TXT。

## 输出

```text
活过_TTS/
├── 00_开场.wav
├── 01_活过不等于从未害怕.wav
├── 02_方向从反复喜欢的事开始.wav
├── 99_结尾.wav
├── enhanced_text/
├── manifest.csv
└── project_summary.json
```

全选 WAV，按文件名排序后即可拖入剪映。

## 测试

项目仅依赖 Python 标准库；可选安装 PyYAML 以读取更复杂的 YAML。

```powershell
cd notion-fish-tts-producer
python -m unittest discover -s tests -v
python scripts/produce_tts.py --input your-script.md --output output --mock
```

`--mock` 只生成结构有效的本地测试 WAV，不调用 Fish Audio，也不能用于评估真实 Voice 音色。

## 安全边界

- 不绕过 Fish Audio 会员、额度、认证或计费限制
- 不使用非官方破解 API
- 不硬编码或记录 API key
- 不静默更换 Voice
- 不擅自改写终稿
- 不向用户暴露内部临时 chunk

实现依据 Fish Audio 官方 `POST /v1/tts`、模型与 emotion cue 文档。API 会变化，生产使用前应重新核对 `references/fish-api.md` 中的官方链接。

## License

MIT
