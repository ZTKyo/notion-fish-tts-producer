# Fish Audio 官方 API 边界

核验日期：2026-08-11。上线前若官方 API、模型或计费可能变化，重新检查下列第一方页面：

- `https://docs.fish.audio/api-reference/endpoint/openapi-v1/text-to-speech`
- `https://docs.fish.audio/developer-guide/models-pricing/models-overview`
- `https://docs.fish.audio/developer-guide/core-features/emotions`
- `https://docs.fish.audio/api-reference/sdk/python/types`
- 机器可读契约：`https://api.fish.audio/openapi.json`

## 已核验请求

- Endpoint：`POST https://api.fish.audio/v1/tts`
- Headers：`Authorization: Bearer <token>`、`Content-Type: application/json`、`model: <model-id>`
- API key：只从 `FISH_AUDIO_API_KEY` 环境变量读取。
- 单说话人 Voice：请求体 `reference_id`。
- 当前模型选项包括 `s1`、`s2-pro`、`s2.1-pro`、`s2.1-pro-free`；官方页默认回退为 `s2.1-pro`。不要仅凭名称假定账户可用，真实生成前用 `--test` 验证。
- WAV/PCM 支持 8k、16k、24k、32k、44.1kHz；WAV 为 16-bit mono，默认 44.1kHz。
- 主要请求字段：`text`、`reference_id`、`prosody.speed`、`chunk_length`（100–300）、`normalize`、`format`、`sample_rate`、`latency`、`condition_on_previous_chunks`。
- S2.1-Pro/S2-Pro 使用方括号自然语言 cues，可在文本中间出现；常见官方示例含 `[emphasis]`、`[pause]`、`[sad]`、`[inhale]`、`[exhale]`、`[sigh]`。S1 使用圆括号语法。

## 生产解释

Fish 的 `chunk_length` 是推理内部文本块大小，不等同于用户可见音频分段。脚本只在章节超出本地 `max_chars_per_request` 时创建临时请求 chunk，最后解析并合并为唯一章节 WAV。

`condition_on_previous_chunks` 由 Fish 在单次请求内部保持上下文；外部分成多个 HTTP 请求时不能声称跨请求共享隐藏状态。脚本通过同一 voice、model、prosody、顺序生成和容器级合并降低差异，但真实连续性仍需试听验证。

## 错误边界

- 401：认证失败；不重试。
- 402：账户/余额/套餐问题；不重试或绕过。
- 422：请求或 Voice 参数无效；不机械重试。
- 429、5xx、timeout、network error：有限指数退避，最多使用配置的 3–5 次。
- 响应必须能作为 WAV 打开并满足期望采样率、声道和采样宽度；否则该章失败。
