package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient.SubtitleLine;
import com.stonewu.fusion.service.storage.MediaStorageService;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.util.FileSystemUtils;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Comparator;
import java.util.List;
import java.util.TreeSet;
import java.util.UUID;
import java.util.concurrent.CancellationException;

/** 只补已有抽样未覆盖的OCR时间窗，字幕内容交给后续画面核验而非自动当作事实。 */
@Component
@RequiredArgsConstructor
public class OutlineSubtitleFrameProcessor {
    public static final String RULES_VERSION = "subtitle-window-cover-v1";
    private final OutlineMediaExtractor extractor;
    private final MediaStorageService storage;

    public List<Frame> prepare(Path video, OutlineVideoEvidenceRespVO evidence, List<SubtitleLine> subtitles,
            long userId, long projectId) {
        active();
        List<SubtitleLine> uncovered = uncovered(evidence, subtitles);
        if (uncovered.isEmpty()) return List.of();
        List<Double> targets = representativeTargets(uncovered);
        if (targets.size() > OutlineTimedFrameExtractor.MAX_FRAMES)
            throw new BusinessException(400, "字幕补帧时间点超过1200个，不能静默丢弃字幕");
        Path directory = null;
        try {
            directory = Files.createTempDirectory("outline-subtitle-frames-");
            var probe = extractor.probe(video, directory);
            active();
            var samples = extractor.extractFramesAt(video, directory, probe, targets);
            active();
            for (SubtitleLine segment : uncovered) if (samples.stream().noneMatch(frame ->
                    frame.timestampSeconds() + 0.0005 >= segment.start() && frame.timestampSeconds() < segment.end()))
                throw new BusinessException(502, "字幕补帧未覆盖已识别的时间窗，原始素材已保留");
            String base = "outline/" + userId + "/" + projectId + "/subtitle-evidence/" + UUID.randomUUID();
            long total = 0;
            List<Frame> result = new ArrayList<>();
            for (var sample : samples) {
                active();
                long size = Files.size(sample.path());
                total += size;
                if (size <= 0 || size > OutlineTimedFrameExtractor.MAX_FRAME_BYTES || total > OutlineTimedFrameExtractor.MAX_TOTAL_BYTES)
                    throw new BusinessException(400, "字幕补帧图片超出大小限制，原始素材已保留");
                byte[] bytes = Files.readAllBytes(sample.path());
                active();
                String url = storage.storeFile(sample.path(), base, "jpg");
                active();
                result.add(new Frame(sample.timestampSeconds(), url, "image/jpeg", Base64.getEncoder().encodeToString(bytes), size));
            }
            return List.copyOf(result);
        } catch (IOException exception) {
            throw new BusinessException(500, "字幕补帧不可用，请检查原文件、ffmpeg和存储空间");
        } finally {
            if (directory != null) FileSystemUtils.deleteRecursively(directory.toFile());
        }
    }

    static List<SubtitleLine> uncovered(OutlineVideoEvidenceRespVO evidence, List<SubtitleLine> subtitles) {
        if (subtitles == null || subtitles.size() > 10000) throw new BusinessException(400, "字幕时间线无效");
        TreeSet<Double> existing = new TreeSet<>();
        evidence.chunks().forEach(chunk -> chunk.frames().forEach(frame -> existing.add(frame.timestampSeconds())));
        List<SubtitleLine> uncovered = new ArrayList<>();
        for (SubtitleLine segment : subtitles) {
            if (!OutlineSubtitleClient.validLine(segment, evidence.durationSeconds()))
                throw new BusinessException(400, "字幕补帧需要有效的时间窗及字幕内容");
            Double inWindow = existing.ceiling(segment.start());
            if (inWindow == null || inWindow >= segment.end()) uncovered.add(segment);
        }
        return List.copyOf(uncovered);
    }

    /**
     * 在原OCR代表帧候选中求半开时间窗的最少覆盖点。
     * 优先处理最早结束的未覆盖窗，选择窗内最靠右的候选；该点可同时覆盖其他文字或空间区域。
     * 所有OCR行仍原样保留，真正解码后还须逐窗校验实际PTS，不能把选点成功当成抽帧成功。
     */
    static List<Double> representativeTargets(List<SubtitleLine> uncovered) {
        TreeSet<Double> candidates = new TreeSet<>();
        uncovered.forEach(segment -> candidates.add(segment.representativeTimestampSeconds()));
        List<SubtitleLine> ordered = uncovered.stream().sorted(Comparator.comparingDouble(SubtitleLine::end)
                .thenComparingDouble(SubtitleLine::start)
                .thenComparingDouble(SubtitleLine::representativeTimestampSeconds)).toList();
        TreeSet<Double> selected = new TreeSet<>();
        for (SubtitleLine segment : ordered) {
            active();
            Double covered = selected.ceiling(segment.start());
            if (covered != null && covered < segment.end()) continue;
            Double target = candidates.lower(segment.end());
            if (target == null || target < segment.start())
                throw new BusinessException(400, "字幕时间窗缺少有效代表帧，不能静默丢弃字幕");
            selected.add(target);
        }
        return List.copyOf(selected);
    }

    private static void active() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("字幕补帧已停止");
    }
}
