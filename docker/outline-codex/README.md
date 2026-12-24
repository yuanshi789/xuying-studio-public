# Outline Codex runner

## 分集审校流水

`OUTLINE_CODEX_REVIEW_CONCURRENCY` 可设为 `1` 至 `4`，代码默认 `1`；私有创建请求的 `reviewConcurrency` 可显式覆盖环境值。接收新任务时会把实际值写进持久请求，已接收任务不会随环境变动改变并发数。

原文作者批次还受 `OUTLINE_CODEX_AUTHOR_BATCH_SECONDS` 限制，默认每个作者回合最多合并 300 秒视频，允许配置 120 至 600 秒。该上限与 `OUTLINE_CODEX_AUTHOR_BATCH_SIZE` 共同生效，避免长集字幕和图片一次性进入过大的作者上下文；独立审校、自动修订和复审流程不受影响。

设为 `2` 时最多保留两集待收割的独立审校，作者按已审前文继续写下一批；失败立即停止无效后续回合。作者与每个审校客户端分别保存 Codex home、帧预算和进程记录，共享已绑定的只读原片与证据。停止和崩溃恢复必须等所有客户端及工具退出后才能发布或清理任务。

格式或字数错误只修失败字段，完整待修正文会在模型纠错前保存。跨修订沿用匹配输入和执行版本的待修稿；草稿与通过稿分别计数，不能因显示了草稿就宣布交付完成。全集速度仍以最后一集上传到最终工作簿的真实耗时为准，运行预算不是速度承诺。

## 按任务清理运行数据

任务完成后，后端可以调用下面的私有接口，一次删除该任务的所有修订和运行目录：

```http
DELETE /v1/jobs/{jobId}
Authorization: Bearer <runner-token>
```

成功返回 `200`：

```json
{"jobId":"job-123","deleted":true}
```

接口会先检查该任务的所有运行。只要存在仍在执行、尚未完全停止或残留进程的运行，就返回 `409 RUN_NOT_QUIESCENT`，并且不会写入删除标记或删除任何目录。所有运行都已结束时，接口会删除对应的 `RUN_ROOT/<runId>/` 目录，并在 `RUN_ROOT/deleted-jobs/<jobId>.json` 保留小型删除标记。

删除标记用于阻止迟到的创建、停止和状态写入；这些请求返回 `410 JOB_DELETED`。重复调用删除接口是幂等的，仍返回 `200`。删除只作用于同一个 `jobId`，不会影响其他任务的运行目录或只读来源文件。

单个运行的 `DELETE /v1/runs/{runId}/delete` 接口仍保留，任务级清理优先使用上面的接口，以覆盖所有历史修订和不同输入指纹。

## 本地验证

运行任务级删除契约测试：

```bash
python3 -m unittest docker/outline-codex/test_project_deletion.py
```
