package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.BufferedReader;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

/** 只处理本次上传的本地文件；禁止播放列表、网络协议及用户提供的命令参数。 */
@Component
public class OutlineMediaExtractor {

    public static final int MAX_FRAMES = 120;
    public static final int MAX_DURATION_SECONDS = 600;
    private static final String FORMATS = "mov,matroska,webm,avi,mpeg,mpegvideo";

    private final ObjectMapper mapper;
    private final String ffmpeg;
    private final String ffprobe;

    public OutlineMediaExtractor(ObjectMapper mapper,
            @Value("${video.compose.ffmpeg-path:ffmpeg}") String ffmpeg,
            @Value("${video.compose.ffprobe-path:ffprobe}") String ffprobe) {
        this.mapper = mapper;
        this.ffmpeg = ffmpeg;
        this.ffprobe = ffprobe;
    }

    public Probe probe(Path input, Path directory) throws IOException {
        Path output = directory.resolve("probe.json");
        run(List.of(ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe",
                "-format_whitelist", FORMATS, "-show_entries",
                "format=format_name,duration,start_time:stream=codec_type,duration,start_time,width,height:stream_tags=DURATION", "-of", "json", input.toString()),
                output, directory, 30, "视频格式检测");
        if (Files.size(output) > 1024 * 1024) {
            throw invalid("视频元数据过大");
        }
        JsonNode root = mapper.readTree(Files.readAllBytes(output));
        double duration = root.path("format").path("duration").asDouble(Double.NaN);
        boolean hasVideo = false;
        boolean hasAudio = false;
        JsonNode video = null;
        for (JsonNode stream : root.path("streams")) {
            if ("video".equals(stream.path("codec_type").asText()) && !hasVideo) {
                int width = stream.path("width").asInt();
                int height = stream.path("height").asInt();
                if (width <= 0 || height <= 0 || width > 8192 || height > 8192
                        || (long) width * height > 33554432L) {
                    throw invalid("视频尺寸无效或超过 8K 处理限制");
                }
                hasVideo = true;
                video = stream;
            }
            hasAudio |= "audio".equals(stream.path("codec_type").asText());
        }
        if (!hasVideo) {
            throw invalid("上传文件没有可读取的视频画面");
        }
        if (!Double.isFinite(duration) || duration <= 0 || duration > MAX_DURATION_SECONDS) {
            throw invalid("单集视频时长须大于 0 且不超过 10 分钟，请先分集或分段");
        }
        double origin = root.path("format").path("start_time").asDouble(0);
        double videoEnd = videoEnd(input, directory, root.path("format").path("format_name").asText(), video, origin);
        if (!Double.isFinite(videoEnd) || videoEnd <= 0 || videoEnd > MAX_DURATION_SECONDS) {
            throw invalid("无法确认有效的画面时间范围，请检查视频时间信息");
        }
        return new Probe(duration, hasAudio, videoEnd);
    }

    public Samples extractFrames(Path input, Path directory, Probe probe) throws IOException {
        double interval = Math.max(2.0, probe.duration() / MAX_FRAMES);
        String filter = "fps=fps=" + String.format(Locale.ROOT, "%.12f", 1.0 / interval)
                + ":start_time=0:round=up,scale=640:640:force_original_aspect_ratio=decrease";
        List<String> command = baseCommand(input);
        // 输出侧 -t 会按低采样帧率截断尾帧；时长已由 probe 校验，另有总帧数与进程超时限制。
        command.addAll(List.of("-map", "0:v:0", "-an",
                "-vf", filter, "-frames:v", Integer.toString(MAX_FRAMES), "-q:v", "4", "-threads", "2",
                directory.resolve("frame-%03d.jpg").toString()));
        run(command, null, directory, 180, "画面抽帧");
        List<Path> frames;
        try (var files = Files.list(directory)) {
            frames = files.filter(path -> path.getFileName().toString().matches("frame-\\d{3}\\.jpg"))
                    .sorted().toList();
        }
        // AAC尾部可能比画面长几毫秒；必须按视频流结束点计数，不能按容器时长要求不存在的尾帧。
        int expected = Math.min(MAX_FRAMES, Math.max(1, (int) Math.ceil(probe.videoEndSeconds() / interval - 1e-9)));
        // AVI等容器的解码重排可能多产生合法尾帧；保留这些画面，但不能少于已声明的覆盖范围。
        if (frames.size() < expected) {
            throw invalid("画面抽帧数量异常（至少应有" + expected + "帧，实际" + frames.size()
                    + "帧），请重试或检查视频能否完整播放");
        }
        // 解码重排的额外尾帧若已超出文件时间线，不作为新的采样点，避免产生起点晚于终点的证据分块。
        int timelineFrames = Math.max(1, (int) Math.ceil(probe.duration() / interval - 1e-9));
        return new Samples(interval, List.copyOf(frames.subList(0, Math.min(frames.size(), timelineFrames))));
    }

    /** 仅补充OCR已定位但固定采样未覆盖的本地画面，返回真实解码时间戳。 */
    public List<TimedFrame> extractFramesAt(Path input, Path directory, Probe probe, List<Double> timestamps) throws IOException {
        return OutlineTimedFrameExtractor.extract(ffmpeg, input, directory, probe, timestamps);
    }

    /** 自动发现固定采样和字幕实际帧未覆盖的镜头，按真实PTS补充镜头内画面。 */
    public OutlineSceneFrameExtractor.SceneSamples extractSceneFrames(Path input, Path directory, Probe probe,
            List<Double> coveredTimestamps) throws IOException {
        return OutlineSceneFrameExtractor.extract(ffmpeg, input, directory, probe, coveredTimestamps);
    }

    /** 仅在连续窗口触及视频末尾时查询；容器结束时间不等于最后一幅可解码画面的PTS。 */
    public double lastVideoFrameTimestamp(Path input, Path directory, Probe probe) throws IOException {
        if (probe == null || !Double.isFinite(probe.duration()) || probe.duration() <= 0 || probe.duration() > 600
                || !Double.isFinite(probe.videoEndSeconds()) || probe.videoEndSeconds() <= 0
                || probe.videoEndSeconds() > 600 || probe.videoEndSeconds() > probe.duration() + 0.1)
            throw invalid("尾帧检测缺少有效的视频画面时间范围");
        if (!Files.isRegularFile(input) || Files.size(input) <= 0 || Files.size(input) > 100L * 1024 * 1024)
            throw invalid("尾帧检测源视频必须存在且不超过100MB");
        Path output = Files.createTempFile(directory, "video-frame-timeline-", ".json");
        run(List.of(ffprobe, "-v", "error", "-threads", "2", "-protocol_whitelist", "file,pipe",
                "-format_whitelist", FORMATS, "-select_streams", "v:0", "-show_entries",
                "format=start_time:frame=best_effort_timestamp_time", "-of", "json", input.toString()),
                output, directory, 180, "最后画面时间检测");
        if (Files.size(output) > 16L * 1024 * 1024) throw invalid("尾帧时间信息超过16MB限制");
        JsonNode root = mapper.readTree(Files.readAllBytes(output));
        JsonNode frames = root.path("frames");
        double origin = root.path("format").path("start_time").asDouble(0);
        if (!Double.isFinite(origin) || !frames.isArray() || frames.isEmpty() || frames.size() > 200_000)
            throw invalid("尾帧时间信息不完整或原生帧数超过限制");
        double last = Double.NEGATIVE_INFINITY;
        for (JsonNode frame : frames) {
            double timestamp = frame.path("best_effort_timestamp_time").asDouble(Double.NaN) - origin;
            if (!Double.isFinite(timestamp)) throw invalid("尾帧检测未返回有效原生时间");
            // 与基线和定点抽帧使用同一有效视频范围，不借用音轨尾部或解码重排溢出的时点。
            if (timestamp >= 0 && timestamp < probe.videoEndSeconds()) last = Math.max(last, timestamp);
        }
        if (!Double.isFinite(last)) throw invalid("有效视频范围内没有可解码尾帧");
        return last;
    }

    private double videoEnd(Path input, Path directory, String format, JsonNode video, double origin) throws IOException {
        double streamDuration = video.path("duration").asDouble(Double.NaN);
        if (Double.isFinite(streamDuration) && streamDuration > 0) {
            return video.path("start_time").asDouble(0) - origin + streamDuration;
        }
        // Matroska/WebM的DURATION标签记录绝对结束PTS，不是从stream.start_time起算的长度。
        if (format.contains("matroska") || format.contains("webm")) {
            String tag = video.path("tags").path("DURATION").asText();
            if (tag.matches("\\d{2,}:\\d{2}:\\d{2}(?:\\.\\d+)?")) {
                String[] parts = tag.split(":");
                double end = Double.parseDouble(parts[0]) * 3600 + Double.parseDouble(parts[1]) * 60
                        + Double.parseDouble(parts[2]);
                return end - origin;
            }
        }
        // 没有流时长元数据的已支持格式，直接检查视频包时间线；不借用音轨时长或放宽少帧校验。
        Path packets = directory.resolve("video-packets.csv");
        run(List.of(ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS,
                "-select_streams", "v:0", "-show_entries", "packet=pts_time,duration_time:packet_side_data=",
                "-of", "csv=p=0", input.toString()), packets, directory, 30, "画面时间检测");
        if (Files.size(packets) > 16 * 1024 * 1024) throw invalid("视频时间信息超出处理限制");
        double end = Double.NEGATIVE_INFINITY;
        try (BufferedReader reader = Files.newBufferedReader(packets)) {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.isBlank()) continue;
                String[] fields = line.split(",", -1);
                try {
                    if (fields.length < 2) throw new NumberFormatException();
                    double pts = Double.parseDouble(fields[0]);
                    double length = Double.parseDouble(fields[1]);
                    if (!Double.isFinite(pts) || !Double.isFinite(length) || length <= 0) throw new NumberFormatException();
                    end = Math.max(end, pts + length - origin);
                } catch (NumberFormatException exception) {
                    throw invalid("无法确认视频包的画面时间，请检查视频时间信息");
                }
            }
        }
        return end;
    }

    public Path extractAudio(Path input, Path directory, double duration) throws IOException {
        Path wav = directory.resolve("audio.wav");
        List<String> command = baseCommand(input);
        command.addAll(List.of("-map", "0:a:0", "-vn", "-t", Double.toString(duration),
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav.toString()));
        run(command, null, directory, 120, "音轨提取");
        if (!Files.isRegularFile(wav) || Files.size(wav) <= 44 || Files.size(wav) > 20 * 1024 * 1024) {
            throw invalid("音轨提取为空或超出大小限制");
        }
        return wav;
    }

    private List<String> baseCommand(Path input) {
        return new ArrayList<>(List.of(ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-xerror",
                "-threads", "2", "-filter_threads", "1", "-protocol_whitelist", "file,pipe",
                "-format_whitelist", FORMATS, "-i", input.toString()));
    }

    private void run(List<String> command, Path output, Path directory, int timeoutSeconds, String action)
            throws IOException {
        ProcessBuilder builder = new ProcessBuilder(command)
                .redirectError(ProcessBuilder.Redirect.DISCARD);
        builder.redirectOutput(output == null ? ProcessBuilder.Redirect.DISCARD
                : ProcessBuilder.Redirect.to(output.toFile()));
        builder.directory(directory.toFile());
        Process process;
        try {
            process = builder.start();
        } catch (IOException exception) {
            throw new BusinessException(503, action + "不可用，请检查服务器 ffmpeg / ffprobe 安装");
        }
        try {
            if (!process.waitFor(timeoutSeconds, TimeUnit.SECONDS)) {
                throw new BusinessException(504, action + "超时，请缩短单集视频后重试");
            }
            if (process.exitValue() != 0) {
                throw invalid(action + "失败，请上传完整且可播放的 MP4、MOV、WebM、MKV 或 AVI 视频");
            }
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new BusinessException(503, action + "已中断");
        } finally {
            if (process.isAlive()) {
                process.destroyForcibly();
            }
        }
    }

    private BusinessException invalid(String message) {
        return new BusinessException(400, message);
    }

    public record Probe(double duration, boolean hasAudio, double videoEndSeconds) { }
    public record Samples(double interval, List<Path> paths) { }
    public record TimedFrame(double timestampSeconds, Path path) { }
}
