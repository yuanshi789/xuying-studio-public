package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** 一次有界解码命中全部目标点，保留容器原点以及视频流相对延迟。 */
final class OutlineTimedFrameExtractor {
    static final int MAX_FRAMES = 1200;
    static final long MAX_FRAME_BYTES = 1024 * 1024;
    static final long MAX_TOTAL_BYTES = 64L * 1024 * 1024;
    private static final double ROUNDING_EPSILON = 0.0005;
    private static final Pattern TIME = Pattern.compile("\\bn:\\s*(\\d+)\\s+pts:.*?\\bpts_time:([-+0-9.eE]+)");

    private OutlineTimedFrameExtractor() { }

    static List<TimedFrame> extract(String ffmpeg, Path input, Path parent, Probe probe, List<Double> timestamps)
            throws IOException {
        active();
        if (timestamps == null || timestamps.size() > MAX_FRAMES)
            throw invalid("字幕补帧时间点不能超过1200个");
        if (timestamps.isEmpty()) return List.of();
        if (!Double.isFinite(probe.duration()) || probe.duration() <= 0 || probe.duration() > 600
                || !Double.isFinite(probe.videoEndSeconds()) || probe.videoEndSeconds() <= 0
                || probe.videoEndSeconds() > probe.duration() + 0.1)
            throw invalid("字幕补帧缺少有效的视频画面时间范围");
        for (Double timestamp : timestamps) if (timestamp == null || !Double.isFinite(timestamp)
                || timestamp < 0 || timestamp >= probe.videoEndSeconds())
            throw invalid("字幕补帧时间点必须位于真实视频画面范围内");
        if (!Files.isRegularFile(input) || Files.size(input) == 0 || Files.size(input) > 100L * 1024 * 1024)
            throw invalid("字幕补帧源视频必须存在且不超过100MB");
        List<Double> targets = timestamps.stream().distinct().sorted().toList();
        Path directory = Files.createTempDirectory(parent, "subtitle-targets-");
        List<String> terms = new ArrayList<>();
        for (double timestamp : targets) {
            String threshold = String.format(Locale.ROOT, "%.6f", Math.max(0, timestamp - ROUNDING_EPSILON));
            terms.add("gte(t," + threshold + ")*(isnan(prev_selected_t)+lt(prev_selected_t," + threshold + "))");
        }
        // ffmpeg 的表达式解析有递归深度限制；平衡树保留全部目标且只解码一遍。
        String filter = "select='" + balancedSum(terms, 0, terms.size())
                + "',showinfo,scale=640:640:force_original_aspect_ratio=decrease";
        Path log = directory.resolve("timestamps.log");
        List<String> command = List.of(ffmpeg, "-hide_banner", "-loglevel", "info", "-nostdin", "-y", "-xerror",
                "-copyts", "-start_at_zero", "-threads", "2", "-filter_threads", "1",
                "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi,mpeg,mpegvideo",
                "-i", input.toString(), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filter,
                "-fps_mode", "passthrough", "-frames:v", Integer.toString(targets.size()), "-q:v", "3", "-threads", "2",
                directory.resolve("target-%04d.jpg").toString());
        run(command, directory, log);
        List<Double> actual = new ArrayList<>();
        try (var reader = Files.newBufferedReader(log)) {
            for (String line; (line = reader.readLine()) != null;) {
                var match = TIME.matcher(line);
                if (!line.contains("showinfo") || !match.find()) continue;
                if (Integer.parseInt(match.group(1)) != actual.size()) throw invalid("字幕补帧时间戳顺序异常");
                double time = Double.parseDouble(match.group(2));
                if (!Double.isFinite(time) || time < 0 || time >= probe.videoEndSeconds()
                        || !actual.isEmpty() && time <= actual.getLast())
                    throw invalid("字幕补帧返回了无效画面时间");
                actual.add(time);
            }
        }
        List<Path> pictures = pictures(directory);
        if (actual.isEmpty() || actual.size() != pictures.size() || actual.size() > targets.size())
            throw invalid("字幕补帧数量或时间戳不完整");
        for (double target : targets) if (actual.stream().noneMatch(time -> time + ROUNDING_EPSILON >= target))
            throw invalid("指定字幕时间点没有对应的可解码画面");
        List<TimedFrame> result = new ArrayList<>();
        for (int index = 0; index < pictures.size(); index++) result.add(new TimedFrame(actual.get(index), pictures.get(index)));
        active();
        return List.copyOf(result);
    }

    private static String balancedSum(List<String> terms, int start, int end) {
        if (end - start == 1) return terms.get(start);
        int middle = (start + end) / 2;
        return "(" + balancedSum(terms, start, middle) + "+" + balancedSum(terms, middle, end) + ")";
    }

    private static void run(List<String> command, Path directory, Path log) throws IOException {
        active();
        Process process = new ProcessBuilder(command).directory(directory.toFile())
                .redirectOutput(ProcessBuilder.Redirect.DISCARD).redirectError(log.toFile()).start();
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(180);
        try {
            while (!process.waitFor(200, TimeUnit.MILLISECONDS)) {
                active();
                verifySize(directory, log);
                if (System.nanoTime() >= deadline) throw new BusinessException(504, "字幕补帧超时，原始素材已保留");
            }
            active();
            verifySize(directory, log);
            if (process.exitValue() != 0) throw invalid("字幕补帧失败，原始素材已保留");
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new CancellationException("字幕补帧已停止");
        } finally {
            if (process.isAlive()) process.destroyForcibly();
        }
    }

    private static void verifySize(Path directory, Path log) throws IOException {
        if (Files.size(log) > 8L * 1024 * 1024) throw invalid("字幕补帧日志超过大小限制");
        long total = 0;
        List<Path> pictures = pictures(directory);
        if (pictures.size() > MAX_FRAMES) throw invalid("字幕补帧数量超过1200幅");
        for (Path picture : pictures) {
            long size = Files.size(picture);
            total += size;
            if (size > MAX_FRAME_BYTES || total > MAX_TOTAL_BYTES) throw invalid("字幕补帧图片超出大小限制");
        }
    }

    private static List<Path> pictures(Path directory) throws IOException {
        try (var paths = Files.list(directory)) {
            return paths.filter(path -> path.getFileName().toString().matches("target-\\d{4}\\.jpg")).sorted().toList();
        }
    }

    private static void active() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("字幕补帧已停止");
    }

    private static BusinessException invalid(String message) { return new BusinessException(400, message); }
}
