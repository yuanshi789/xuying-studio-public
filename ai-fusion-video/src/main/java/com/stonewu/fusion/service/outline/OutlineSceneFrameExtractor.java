package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** 原生帧率低分辨率扫描切镜，只补充固定采样和字幕帧未覆盖的镜头。 */
public final class OutlineSceneFrameExtractor {
    public static final String RULES_VERSION = "scene-gap-v1";
    static final int MAX_FRAMES = 120;
    static final int MAX_SCAN_FRAMES = 200_000;
    static final long MAX_SCAN_BYTES = 16L * 1024 * 1024;
    private static final double SCENE_THRESHOLD = 0.20;
    private static final double FRAME_EPSILON = 0.0005;
    private static final Duration SCAN_TIMEOUT = Duration.ofSeconds(180);
    private static final Pattern TIME = Pattern.compile("^frame:(\\d+)\\s+pts:.*?\\bpts_time:([-+0-9.eE]+)");
    private static final String SCORE_PREFIX = "lavfi.scene_score=";

    private OutlineSceneFrameExtractor() { }

    static SceneSamples extract(String ffmpeg, Path input, Path parent, Probe probe,
            List<Double> coveredTimestamps) throws IOException {
        return extract(ffmpeg, input, parent, probe, coveredTimestamps, SCAN_TIMEOUT);
    }

    static SceneSamples extract(String ffmpeg, Path input, Path parent, Probe probe,
            List<Double> coveredTimestamps, Duration timeout) throws IOException {
        active();
        validate(input, probe, coveredTimestamps);
        if (timeout == null || timeout.isZero() || timeout.isNegative() || timeout.compareTo(SCAN_TIMEOUT) > 0)
            throw invalid("镜头扫描超时范围无效");
        Path directory = Files.createTempDirectory(parent, "scene-targets-");
        Path metadata = directory.resolve("scene-metadata.txt");
        scan(ffmpeg, input, directory, metadata, timeout);
        List<ScanFrame> scanned = readScan(metadata, probe);
        List<Shot> shots = shots(scanned, probe.videoEndSeconds());
        List<Shot> uncovered = shots.stream().filter(shot -> coveredTimestamps.stream().noneMatch(time ->
                time + FRAME_EPSILON >= shot.start() && time < shot.end() - FRAME_EPSILON)).toList();
        if (uncovered.isEmpty()) return new SceneSamples(List.of(), List.of(), shots.size(), 0, List.of());
        List<Shot> selected = uncovered.stream()
                .sorted(Comparator.comparingDouble((Shot shot) -> shot.end() - shot.start()).thenComparingDouble(Shot::start))
                .limit(MAX_FRAMES).sorted(Comparator.comparingDouble(Shot::start)).toList();
        List<String> notes = uncovered.size() > MAX_FRAMES
                ? List.of("检测到" + uncovered.size() + "个未覆盖镜头，本次按短镜头优先补充120帧，仍有"
                        + (uncovered.size() - MAX_FRAMES) + "个镜头未补帧核实；需保留未核实标记，不能声称画面已完整覆盖")
                : List.of();
        List<Double> targets = selected.stream().map(Shot::target).toList();
        List<TimedFrame> frames = OutlineTimedFrameExtractor.extract(ffmpeg, input, directory, probe, targets);
        if (frames.size() != selected.size()) throw invalid("镜头补帧数量不完整，原始素材已保留");
        List<SceneGap> gaps = new ArrayList<>();
        for (int index = 0; index < selected.size(); index++) {
            Shot shot = selected.get(index);
            double actual = frames.get(index).timestampSeconds();
            if (actual + FRAME_EPSILON < shot.start() || actual >= shot.end() - FRAME_EPSILON)
                throw invalid("镜头补帧时间落在相邻镜头，不能作为本镜头证据");
            gaps.add(new SceneGap(shot.start(), shot.end(), shot.target(), actual));
        }
        active();
        return new SceneSamples(frames, List.copyOf(gaps), shots.size(), uncovered.size(), notes);
    }

    private static void validate(Path input, Probe probe, List<Double> covered) throws IOException {
        if (probe == null || !Double.isFinite(probe.duration()) || probe.duration() <= 0 || probe.duration() > 600
                || !Double.isFinite(probe.videoEndSeconds()) || probe.videoEndSeconds() <= 0
                || probe.videoEndSeconds() > 600 || probe.videoEndSeconds() > probe.duration() + 0.1)
            throw invalid("镜头补帧缺少有效视频范围，单集不能超过600秒");
        if (covered == null || covered.size() > OutlineMediaExtractor.MAX_FRAMES + OutlineTimedFrameExtractor.MAX_FRAMES)
            throw invalid("镜头补帧已有画面时间点超出数量限制");
        for (Double time : covered) if (time == null || !Double.isFinite(time) || time < 0 || time >= probe.videoEndSeconds())
            throw invalid("镜头补帧已有时间点必须位于真实视频画面范围内");
        if (!Files.isRegularFile(input) || Files.size(input) == 0 || Files.size(input) > 100L * 1024 * 1024)
            throw invalid("镜头补帧源视频必须存在且不超过100MB");
    }

    private static void scan(String ffmpeg, Path input, Path directory, Path metadata, Duration timeout)
            throws IOException {
        // 保留所有原生PTS，使只有一帧的短镜头也能选到镜头内部的真实画面。
        String filter = "scale=160:-2,select='gte(scene,0)',metadata=print:file=scene-metadata.txt";
        List<String> command = List.of(ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-xerror",
                "-copyts", "-start_at_zero", "-threads", "2", "-filter_threads", "1",
                "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi,mpeg,mpegvideo",
                "-i", input.toString(), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filter,
                "-fps_mode", "passthrough", "-f", "null", "-");
        Path errors = directory.resolve("scan-errors.log");
        Process process;
        try {
            process = new ProcessBuilder(command).directory(directory.toFile())
                    .redirectOutput(ProcessBuilder.Redirect.DISCARD).redirectError(errors.toFile()).start();
        } catch (IOException exception) {
            throw new BusinessException(503, "镜头扫描不可用，请检查服务器ffmpeg安装");
        }
        long deadline = System.nanoTime() + timeout.toNanos();
        try {
            while (!process.waitFor(50, TimeUnit.MILLISECONDS)) {
                active();
                verifySize(metadata);
                verifySize(errors);
                if (System.nanoTime() >= deadline) throw new BusinessException(504, "镜头扫描超时，原始素材已保留");
            }
            active();
            verifySize(metadata);
            verifySize(errors);
            if (process.exitValue() != 0) throw invalid("镜头扫描失败，请检查视频是否完整；原始素材已保留");
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new CancellationException("镜头补帧已停止");
        } finally {
            if (process.isAlive()) process.destroyForcibly();
        }
    }

    private static void verifySize(Path file) throws IOException {
        if (Files.exists(file) && Files.size(file) > MAX_SCAN_BYTES)
            throw invalid("镜头扫描输出超过16MB限制，原始素材已保留");
    }

    private static List<ScanFrame> readScan(Path metadata, Probe probe) throws IOException {
        if (!Files.isRegularFile(metadata) || Files.size(metadata) == 0) throw invalid("镜头扫描未返回画面时间信息");
        List<ScanFrame> frames = new ArrayList<>();
        Double pending = null;
        try (var reader = Files.newBufferedReader(metadata)) {
            for (String line; (line = reader.readLine()) != null;) {
                active();
                var match = TIME.matcher(line);
                if (match.find()) {
                    if (pending != null || Integer.parseInt(match.group(1)) != frames.size())
                        throw invalid("镜头扫描帧序号不连续");
                    pending = Double.parseDouble(match.group(2));
                    if (!Double.isFinite(pending) || pending < 0 || pending >= probe.videoEndSeconds()
                            || !frames.isEmpty() && pending <= frames.getLast().time())
                        throw invalid("镜头扫描返回了无效画面时间");
                } else if (line.startsWith(SCORE_PREFIX)) {
                    double score = Double.parseDouble(line.substring(SCORE_PREFIX.length()));
                    if (pending == null || !Double.isFinite(score) || score < 0 || score > 1)
                        throw invalid("镜头扫描返回了无效切换分数");
                    frames.add(new ScanFrame(pending, score));
                    pending = null;
                    if (frames.size() > MAX_SCAN_FRAMES) throw invalid("镜头扫描原生帧数超过200000帧限制");
                }
            }
        } catch (NumberFormatException exception) {
            throw invalid("镜头扫描时间或分数格式无效");
        }
        if (frames.isEmpty() || pending != null) throw invalid("镜头扫描信息不完整");
        return frames;
    }

    private static List<Shot> shots(List<ScanFrame> frames, double videoEnd) {
        List<Shot> result = new ArrayList<>();
        int startIndex = 0;
        for (int index = 1; index <= frames.size(); index++) {
            if (index < frames.size() && frames.get(index).score() < SCENE_THRESHOLD) continue;
            double start = frames.get(startIndex).time();
            double end = index == frames.size() ? videoEnd : frames.get(index).time();
            double midpoint = (start + end) / 2;
            double target = start;
            for (int current = startIndex + 1; current < index; current++) {
                double candidate = frames.get(current).time();
                if (Math.abs(candidate - midpoint) < Math.abs(target - midpoint)) target = candidate;
            }
            result.add(new Shot(start, end, target));
            startIndex = index;
        }
        return result;
    }

    private static void active() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("镜头补帧已停止");
    }

    private static BusinessException invalid(String message) { return new BusinessException(400, message); }

    private record ScanFrame(double time, double score) { }
    private record Shot(double start, double end, double target) { }

    public record SceneGap(double startSeconds, double endSeconds, double targetSeconds, double actualTimestampSeconds) { }
    public record SceneSamples(List<TimedFrame> frames, List<SceneGap> gaps, int detectedShotCount,
            int uncoveredShotCount, List<String> notes) {
        public SceneSamples {
            frames = List.copyOf(frames);
            gaps = List.copyOf(gaps);
            notes = List.copyOf(notes);
        }
    }
}
