package com.stonewu.fusion.service.outline.workflow;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** 剧集工作窗口与模型请求配额独立；窗口限制内存和依赖重验范围。 */
@Component
public class OutlineEpisodeConcurrency {
    private final int episodes;

    public OutlineEpisodeConcurrency(@Value("${outline.workflow.episode-concurrency:4}") int episodes) {
        if (episodes < 1 || episodes > 8)
            throw new IllegalArgumentException("outline.workflow.episode-concurrency 必须在 1 到 8 之间");
        this.episodes = episodes;
    }

    public int episodes() { return episodes; }
}
