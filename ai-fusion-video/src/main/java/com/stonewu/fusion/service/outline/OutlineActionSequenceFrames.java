package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;
import com.stonewu.fusion.service.outline.OutlineSceneFrameExtractor.SceneGap;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.CancellationException;

/** 对自动发现的镜头缺口补看有界连续画面，保留独立窗口及真实PTS。 */
@Component
public class OutlineActionSequenceFrames {
    public static final String RULES_VERSION = "action-sequence-v1";
    private static final double EPSILON = 0.0005;
    private static final double INTERVAL = 0.25;
    private static final double MAX_WINDOW_SECONDS = 6;
    private static final int MAX_FRAMES = 240;
    private static final int MAX_SEQUENCE_FRAMES = 24;
    private static final int OVERLAP_FRAMES = 2;
    private final OutlineMediaExtractor extractor;

    public OutlineActionSequenceFrames(OutlineMediaExtractor extractor) { this.extractor = extractor; }

    public SequenceSamples prepare(Path video, Path directory, Probe probe, List<SceneGap> gaps) throws IOException {
        active();
        validate(video, probe, gaps);
        if (gaps.isEmpty()) return new SequenceSamples(List.of(), 0, 0, List.of());
        List<Window> windows = plan(probe.videoEndSeconds(), gaps);
        TreeSet<Double> requested = new TreeSet<>();
        windows.forEach(window -> requested.addAll(window.targets()));
        List<Window> selected = new ArrayList<>();
        TreeSet<Double> targets = new TreeSet<>();
        // 整窗保留，避免预算截断后只留下动作开头；同长度优先原始时序。
        for (Window window : windows.stream().sorted(Comparator.comparingDouble(Window::length)
                .thenComparingDouble(Window::start)).toList()) {
            TreeSet<Double> combined = new TreeSet<>(targets);
            combined.addAll(window.targets());
            if (combined.size() <= MAX_FRAMES) { selected.add(window); targets = combined; }
        }
        selected.sort(Comparator.comparingDouble(Window::start));
        List<String> notes = new ArrayList<>();
        if (selected.size() < windows.size()) notes.add("动作连续补帧原计划" + windows.size() + "个窗口、"
                + requested.size() + "个去重时点；本次预算最多240帧，已选择" + selected.size() + "个完整窗口、"
                + targets.size() + "个时点，仍有" + (windows.size() - selected.size()) + "个窗口未连续核实，不能声称动作证据完整");
        if (selected.stream().anyMatch(window -> window.end() >= probe.videoEndSeconds() - EPSILON)) {
            double last = extractor.lastVideoFrameTimestamp(video, directory, probe);
            active();
            if (!Double.isFinite(last) || last < 0 || last >= probe.videoEndSeconds())
                throw invalid("动作连续补帧缺少有效的原生尾帧时间");
            TreeSet<Double> clamped = new TreeSet<>();
            for (double target : targets) clamped.add(Math.min(target, last));
            targets = clamped;
        }
        List<TimedFrame> decoded = extractor.extractFramesAt(video, directory, probe, List.copyOf(targets));
        active();
        validateDecoded(decoded, targets, probe);
        List<Sequence> sequences = new ArrayList<>();
        Set<Double> used = new HashSet<>();
        for (Window window : selected) {
            List<TimedFrame> frames = decoded.stream().filter(frame -> frame.timestampSeconds() + EPSILON >= window.start()
                    && frame.timestampSeconds() < window.end() + EPSILON).toList();
            if (frames.isEmpty()) { notes.add("动作窗口" + window.start() + "–" + window.end() + "秒没有可解码帧，未核实该段动作"); continue; }
            if (frames.size() < 2) notes.add("动作窗口" + window.start() + "–" + window.end() + "秒仅有1幅原生画面，不能据此确认完整动作过程");
            frames.forEach(frame -> used.add(frame.timestampSeconds()));
            for (int offset = 0; offset < frames.size();) {
                int end = Math.min(offset + MAX_SEQUENCE_FRAMES, frames.size());
                List<TimedFrame> group = frames.subList(offset, end);
                sequences.add(new Sequence(group.getFirst().timestampSeconds(), group.getLast().timestampSeconds(), group));
                if (end == frames.size()) break;
                offset = end - OVERLAP_FRAMES;
            }
        }
        active();
        sequences.sort(Comparator.comparingDouble(Sequence::startSeconds).thenComparingDouble(Sequence::endSeconds));
        return new SequenceSamples(sequences, requested.size(), used.size(), notes);
    }

    private static List<Window> plan(double videoEnd, List<SceneGap> gaps) {
        List<Range> expanded = gaps.stream().map(gap -> new Range(Math.max(0, gap.startSeconds() - 1),
                Math.min(videoEnd, gap.endSeconds() + 1.5))).sorted(Comparator.comparingDouble(Range::start)).toList();
        List<Range> merged = new ArrayList<>();
        for (Range range : expanded) {
            if (merged.isEmpty() || range.start() > merged.getLast().end() + EPSILON) merged.add(range);
            else {
                Range previous = merged.removeLast();
                merged.add(new Range(previous.start(), Math.max(previous.end(), range.end())));
            }
        }
        List<Window> result = new ArrayList<>();
        for (Range range : merged) {
            for (double start = range.start(); start < range.end() - EPSILON;) {
                double end = Math.min(range.end(), start + MAX_WINDOW_SECONDS);
                TreeSet<Double> targets = new TreeSet<>();
                for (int index = 0; start + index * INTERVAL < end - EPSILON; index++)
                    targets.add(round(start + index * INTERVAL));
                for (SceneGap gap : gaps) if (gap.actualTimestampSeconds() + EPSILON >= start && gap.actualTimestampSeconds() < end - EPSILON)
                    targets.add(round(gap.actualTimestampSeconds()));
                result.add(new Window(start, end, List.copyOf(targets)));
                if (end >= range.end() - EPSILON) break;
                start = end - 1; // 长窗口按一秒重叠分段，仍不跨不相连的动作窗口。
            }
        }
        return result;
    }

    private static void validate(Path video, Probe probe, List<SceneGap> gaps) throws IOException {
        if (probe == null || !Double.isFinite(probe.duration()) || probe.duration() <= 0 || probe.duration() > 600
                || !Double.isFinite(probe.videoEndSeconds()) || probe.videoEndSeconds() <= 0
                || probe.videoEndSeconds() > 600 || probe.videoEndSeconds() > probe.duration() + 0.1)
            throw invalid("动作连续补帧缺少有效视频时间范围");
        if (gaps == null || gaps.size() > 120) throw invalid("动作连续补帧镜头缺口不能超过120个");
        for (SceneGap gap : gaps) if (gap == null || !Double.isFinite(gap.startSeconds()) || !Double.isFinite(gap.endSeconds())
                || !Double.isFinite(gap.targetSeconds()) || !Double.isFinite(gap.actualTimestampSeconds())
                || gap.startSeconds() < 0 || gap.startSeconds() >= gap.endSeconds() || gap.endSeconds() > probe.videoEndSeconds() + EPSILON
                || gap.targetSeconds() < gap.startSeconds() || gap.targetSeconds() >= gap.endSeconds()
                || gap.actualTimestampSeconds() + EPSILON < gap.startSeconds() || gap.actualTimestampSeconds() >= gap.endSeconds() - EPSILON)
            throw invalid("动作连续补帧缺口时间与真实镜头不一致");
        if (!Files.isRegularFile(video) || Files.size(video) <= 0 || Files.size(video) > 100L * 1024 * 1024)
            throw invalid("动作连续补帧源视频必须存在且不超过100MB");
    }

    private static void validateDecoded(List<TimedFrame> decoded, Set<Double> targets, Probe probe) {
        if (decoded == null || decoded.isEmpty() || decoded.size() > targets.size() || decoded.size() > MAX_FRAMES)
            throw invalid("动作连续补帧返回数量无效");
        double previous = -1;
        for (TimedFrame frame : decoded) {
            if (frame == null || !Double.isFinite(frame.timestampSeconds()) || frame.timestampSeconds() <= previous
                    || frame.timestampSeconds() < 0 || frame.timestampSeconds() >= probe.videoEndSeconds()
                    || frame.path() == null || !Files.isRegularFile(frame.path()))
                throw invalid("动作连续补帧返回无效原生时间或图片");
            previous = frame.timestampSeconds();
        }
        for (double target : targets) if (decoded.stream().noneMatch(frame -> frame.timestampSeconds() + EPSILON >= target))
            throw invalid("动作连续补帧目标缺少对应的原生画面");
    }

    private static double round(double value) { return Math.round(value * 1_000_000) / 1_000_000.0; }
    private static void active() { if (Thread.currentThread().isInterrupted()) throw new CancellationException("动作连续补帧已停止"); }
    private static BusinessException invalid(String message) { return new BusinessException(400, message); }
    private record Range(double start, double end) { }
    private record Window(double start, double end, List<Double> targets) { double length() { return end - start; } }
    public record Sequence(double startSeconds, double endSeconds, List<TimedFrame> frames) {
        public Sequence { frames = List.copyOf(frames); }
    }
    public record SequenceSamples(List<Sequence> sequences, int requestedFrames, int extractedFrames, List<String> notes) {
        public SequenceSamples { sequences = List.copyOf(sequences); notes = List.copyOf(notes); }
    }
}
