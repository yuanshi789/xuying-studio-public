package com.stonewu.fusion.controller.outline.vo;

import java.util.List;

/** 所有时间均为原视频起点后的秒数；chunk 序号从 1 开始。 */
public record OutlineVideoEvidenceRespVO(
        String fileName,
        String sourceUrl,
        String audioUrl,
        String transcriptUrl,
        double durationSeconds,
        double sampleIntervalSeconds,
        boolean hasAudio,
        String language,
        String transcript,
        List<Segment> segments,
        List<Chunk> chunks,
        List<String> warnings) {

    public record Segment(double start, double end, String text) {
    }

    public record Frame(double timestampSeconds, String resourceUrl, String mimeType, String data, long size) {
    }

    public record Chunk(int index, double startSeconds, double endSeconds, List<Frame> frames, List<Segment> segments) {
    }
}
