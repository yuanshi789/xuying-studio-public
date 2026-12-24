package com.stonewu.fusion.service.outline.workflow;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** 整剧槽位独立于剧内并发；所有模型请求仍受现有网关总配额限制。 */
@Component
public class OutlineWorkflowCapacity {
    private final int original;
    private final int replacement;

    public OutlineWorkflowCapacity(
            @Value("${outline.workflow.original-concurrency:1}") int original,
            @Value("${outline.workflow.replacement-concurrency:1}") int replacement) {
        if (original < 1 || original > 8 || replacement < 1 || replacement > 8)
            throw new IllegalArgumentException("整剧并发必须在 1 到 8 之间");
        this.original = original;
        this.replacement = replacement;
    }

    public int forKind(String kind) {
        return switch (kind) {
            case "original" -> original;
            case "replacement" -> replacement;
            default -> throw new IllegalArgumentException("不支持的大纲任务类型");
        };
    }
}
