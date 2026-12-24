# 大纲语音与字幕识别服务

`/transcribe` 提供语音转写，`/subtitles` 提供半秒采样的全画面 OCR。字幕识别结果必须通过版本、时间轴、空间位置及完整性校验，失败时不导出不完整结果。

后端分别使用以下部署配置：

| 配置 | 默认地址 | 用途 |
| --- | --- | --- |
| `OUTLINE_ASR_URL` | `http://asr:8000` | 语音转写 |
| `OUTLINE_OCR_URL` | `http://asr:8000` | 画面文字识别 |

现有 Compose 默认两者均连接本项目的 `asr` 容器。需要独立识别节点时，由部署环境显式设置 `OUTLINE_OCR_URL`；服务必须实现相同的 `/subtitles` 接口和 `spatial-consensus-v3` 协议。新地址不由网页用户输入，连接失败不自动改用其它节点。使用自定义语音地址的部署，升级时也应明确设置字幕地址。

## ASR 诊断与缓存版本

`/health` 和 `/transcribe` 均返回 `profile`。它包含模型、固定模型 revision、引擎版本、计算精度及识别参数；`id` 是去掉 `id` 后按键排序的紧凑 JSON 的 SHA-256。更改前处理或识别逻辑时须更新 `ASR_PROFILE_VERSION`；部署继续固定 `ASR_MODEL_REVISION`，避免相同模型名背后的权重发生无记录变化。

`/transcribe` 另外返回实际音频 `duration`、`durationAfterVad` 和 `recognitionStatus`。非空文字为 `text_detected`，空文字为 `uncertain`，不能据此断言没有对白。空结果的 `emptyReason` 为 `vad_removed_all_audio`（VAD 后时长为零）或 `no_text_after_vad`（留下音频但没有文字）；后者不能进一步证明是解码器的无语音阈值触发。已输出的文字片段保留可用的 `avgLogProbability`、`noSpeechProbability`、`compressionRatio`，不保存模型内部推理或原始日志。

Codex 媒体工具每次查缓存前读取当前服务 profile，并将其 ID 加入原视频 SHA、起止时间组成的缓存键。请求用 `X-Outline-ASR-Profile` 绑定配置，服务在配置不一致时返回 409，防止查询与转写之间发生升级而错误归档。相同配置仍复用已完成的缓存，包括标记为不确定的空结果；不自动追加无 VAD 识别或无限重试。

升级顺序：先更新 ASR 服务并确认 `/health.profile` 和转写诊断字段存在，再更新 Codex runner。新增响应字段兼容旧 runner；新 runner 遇到未升级的服务会明确报错，不静默降级到旧缓存。旧字幕文件不删除、不改写，仍可作为历史证据读取；新转写请求不会将缺少 profile 的文件作为当前配置缓存。已有任务的历史证据快照不会因此自动重跑，需由任务恢复/重新提取逻辑明确发起新转写。

用户已选择将整个工作流留在服务器；本机 Mac 仅用于隔离性能诊断。独立地址配置不会自动迁移计算、申请机器或启用尚未验证的 GPU。

OCR 的模型、全画面长边 1280、0.5 秒采样和质量审校不因节点拆分而改变。跨运行环境时须检查实际模型哈希、采样 PTS、解码像素差异、原图关键文字及完整流程产出。单纯复现原 OCR 的误读不代表质量通过；短样本速度也不代表整剧完成时间。
