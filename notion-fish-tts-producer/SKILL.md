---
name: notion-fish-tts-producer
description: 把已定稿的中文讲书、书评或 YouTube 旁白从 Notion 页面或 Markdown/TXT 中读取，清理非朗读内容，按开场/章节/结尾识别结构，以克制的睡前讲书风格加入 Fish Audio S2 语气提示，并通过官方 API 生成“一章一个 WAV”、manifest 和项目摘要。用于“把这期讲书稿生成 TTS”“读取 Notion 最终旁白生成 Fish Audio”“生成视频配音”“把 03 最终旁白做成 WAV”“用睡前讲书声音生成旁白”“重新生成第三章”“第三章配音重做”等请求；不用于视频剪辑、绕过会员限制、非官方 API、段落级音频或擅自改写终稿。
---

# Notion Fish TTS Producer

把终稿变成可直接按文件名排序拖入剪映的章节 WAV。坚持一个章节对应一个最终 WAV；内部 chunk 只作临时实现细节。

## 生产流程

1. 确认用户提供了 Notion Page URL/Page ID 或 Markdown/TXT。存在 Notion Connector 时直接读取页面；否则要求或使用本地导出文件。不要尝试从无关位置寻找 Notion token。
2. 读取 `references/enhancement-rules.md`。首次调用或官方参数可能变化时再读 `references/fish-api.md`。
3. 首次使用时将 `config.example.yaml` 复制为 `config.local.yaml`，只在本地填写 `voice.reference_id`。Git 必须忽略该文件。API key 只放在 `FISH_AUDIO_API_KEY` 环境变量。
4. 将 Notion 内容原样保存为 UTF-8 Markdown/TXT 临时输入；不要把配音方向、callout、checkbox、剪辑说明、技术说明或制作备注混入旁白。
5. 先执行 dry run：

   ```powershell
   python scripts/produce_tts.py --input <稿件.md> --config <config.yaml> --output <output> --dry-run
   ```

6. 检查 `enhanced_text/`。语言模型必须按增强规则理解语义、情绪和焦点，只插入允许的 cues，不增删或改写实质文字。需要覆盖内置保守增强时，把核准文本放进单独目录并传 `--enhanced-dir <目录>`；脚本会再次做内容一致性校验。
7. 正式生成前先运行 `--test`，默认只生成 `00_开场.wav`。确认 Voice、速度和增强强度后才生成全篇。
8. 正式运行：

   ```powershell
   $env:FISH_AUDIO_API_KEY = "<secret>"
   python scripts/produce_tts.py --input <稿件.md> --config <config.yaml> --output <output>
   ```

9. 报告章节数、成功/失败、总时长、Voice、Model、Speed、Enhancement、WAV 列表和输出目录。不要暴露 API key 或内部 chunk 文件。

## 局部操作

- 重新生成第三章：传 `--chapter 03`。只覆盖 `03_*.wav` 和该章 manifest 行。
- 从失败处继续：传 `--resume`。仅跳过 manifest 为 `success` 且 WAV 校验仍通过的章节。
- 仅检查文本：传 `--dry-run`。不得调用 Fish API。
- 无密钥验证：传 `--mock`；生成结构有效的测试 WAV，但必须明确标记为 mock，不得冒充真实配音。
- 指定项目名：传 `--project-name "活过"`。

## 安全与质量门

- 只从 `FISH_AUDIO_API_KEY` 读取密钥；不得写入 Skill、配置、日志或 Git。
- 必须显式配置 `voice.reference_id`；不得擅自更换 Voice。
- 使用 Fish Audio 官方 `https://api.fish.audio/v1/tts`。收到 401/402/422 时停止该章并报告；429、5xx、timeout、network error 仅做有限指数退避。
- 每章增强后先运行内容一致性校验。失败时标记 `validation_failed`，不得调用 API。
- 只把完整章节 WAV 暴露给用户。临时 chunk 成功合并并校验后删除，除非 `keep_temp_files: true`。
- WAV 合并必须解析容器并检查声道、采样宽度、采样率和时长；禁止二进制直接拼接。
- 不降低用户指定的 WAV 质量，不绕过会员、额度、认证或付费边界。

## 资源

- `scripts/produce_tts.py`：稳定 CLI 入口。
- `scripts/notion_fish_tts.py`：解析、增强、校验、API、重试、WAV、manifest 和恢复逻辑。
- `config.example.yaml`：可公开模板；复制为被 Git 忽略的 `config.local.yaml` 后填写 `reference_id`，不要填 API key。
- `references/enhancement-rules.md`：睡前讲书语义增强规范。
- `references/fish-api.md`：已核验的官方 API 边界与更新检查点。
