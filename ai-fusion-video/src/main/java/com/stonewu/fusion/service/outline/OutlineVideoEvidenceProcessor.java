package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Chunk;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.service.storage.MediaStorageService;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.util.FileSystemUtils;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CancellationException;
import java.util.concurrent.Semaphore;

/** 同步执行一集的证据准备；并发和临时目录均有边界，错误不转为成功。 */
@Component
@RequiredArgsConstructor
public class OutlineVideoEvidenceProcessor {

    private static final Set<String> EXTENSIONS = Set.of("mp4", "mov", "webm", "mkv", "avi", "mpeg", "mpg", "m4v");
    private final OutlineMediaExtractor extractor;
    private final OutlineAsrClient asr;
    private final MediaStorageService storage;
    private final ObjectMapper mapper;
    private final Semaphore slots = new Semaphore(2);

    public OutlineVideoEvidenceRespVO prepare(MultipartFile file, long userId, long projectId) {
        ensureActive();
        String extension = validateUpload(file);
        if (!slots.tryAcquire()) {
            throw new BusinessException(429, "正在准备其他视频，请稍后重试当前集");
        }
        Path directory = null;
        try {
            directory = Files.createTempDirectory("outline-evidence-");
            Path input = directory.resolve("source." + extension);
            // 用户文件名只用于回显，绝不参与磁盘路径或命令拼接。
            file.transferTo(input);
            ensureActive();
            return prepareInput(input, file.getOriginalFilename(), null, userId, projectId, directory);
        } catch (IOException exception) {
            throw new BusinessException(500, "无法准备视频证据，请检查存储空间与文件完整性");
        } finally {
            if (directory != null) FileSystemUtils.deleteRecursively(directory.toFile());
            slots.release();
        }
    }

    /**
     * 工作流已将视频持久化到本地时直接读取源文件，避免每集再次复制整段视频到临时目录。
     * 证据图片、音频和转写仍按原契约写入媒体存储，源文件本身不会被删除或改写。
     */
    public OutlineVideoEvidenceRespVO prepare(Path source, String originalFilename, long userId, long projectId) {
        return prepare(source, originalFilename, null, userId, projectId);
    }

    /** 与上传阶段已有的持久化地址复用同一份源文件，避免第二次整文件写入。 */
    public OutlineVideoEvidenceRespVO prepare(Path source, String originalFilename, String existingSourceUrl,
            long userId, long projectId) {
        ensureActive();
        validateSource(source, originalFilename);
        if (!slots.tryAcquire()) {
            throw new BusinessException(429, "正在准备其他视频，请稍后重试当前集");
        }
        Path directory = null;
        try {
            directory = Files.createTempDirectory("outline-evidence-");
            return prepareInput(source, originalFilename, existingSourceUrl, userId, projectId, directory);
        } catch (IOException exception) {
            throw new BusinessException(500, "无法准备视频证据，请检查存储空间与文件完整性");
        } finally {
            if (directory != null) {
                FileSystemUtils.deleteRecursively(directory.toFile());
            }
            slots.release();
        }
    }

    private OutlineVideoEvidenceRespVO prepareInput(Path input, String originalFilename, String existingSourceUrl,
            long userId, long projectId, Path directory) throws IOException {
        String extension = extension(originalFilename);
        var probe = extractor.probe(input, directory);
        String base = "outline/" + userId + "/" + projectId + "/evidence/" + UUID.randomUUID();
        ensureActive();
        String sourceUrl = existingSourceUrl == null || existingSourceUrl.isBlank()
                ? storage.storeFile(input, base + "/original", extension) : existingSourceUrl;
        ensureActive();
        var samples = extractor.extractFrames(input, directory, probe);
        List<Frame> frames = new ArrayList<>();
        long totalBytes = 0;
        for (int index = 0; index < samples.paths().size(); index++) {
            ensureActive();
            Path path = samples.paths().get(index);
            long size = Files.size(path);
            totalBytes += size;
            if (size <= 0 || size > 1024 * 1024 || totalBytes > 16 * 1024 * 1024) {
                throw new BusinessException(400, "抽帧图片总量超出处理限制，请缩短单集视频");
            }
            byte[] bytes = Files.readAllBytes(path);
            ensureActive();
            String url = storage.storeFile(path, base + "/frames", "jpg");
            frames.add(new Frame(index * samples.interval(), url, "image/jpeg",
                    Base64.getEncoder().encodeToString(bytes), size));
        }
        ensureActive();
        String audioUrl = null;
        String transcriptUrl = null;
        OutlineAsrClient.Transcript transcript = new OutlineAsrClient.Transcript("", List.of(), null);
        List<String> warnings = new ArrayList<>();
        if (probe.duration() - probe.videoEndSeconds() > 0.1) {
            warnings.add(String.format(Locale.ROOT,
                    "画面时间线结束于 %.3f 秒，文件总时长 %.3f 秒；尾部音轨仍完整处理，不能把尾部对白推断成未出现的画面。",
                    probe.videoEndSeconds(), probe.duration()));
        }
        if (probe.hasAudio()) {
            Path wav = extractor.extractAudio(input, directory, probe.duration());
            ensureActive();
            audioUrl = storage.storeFile(wav, base + "/audio", "wav");
            ensureActive();
            transcript = asr.transcribe(wav, probe.duration());
            ensureActive();
            transcriptUrl = storage.storeBytes(mapper.writeValueAsBytes(transcript), base + "/transcript", "json");
            if (transcript.text().isBlank() && transcript.segments().isEmpty()) {
                warnings.add("视频包含音轨，但未识别到可辨语音；请以画面证据为限，不补写对白。");
            }
        } else {
            warnings.add("此视频没有音轨，未执行语音转写；请以画面证据为限，不补写对白。");
        }
        warnings.add(String.format(Locale.ROOT,
                "画面按约 %.2f 秒间隔抽样，共 %d 帧；时间戳为采样位置，短暂画面可能未覆盖。", samples.interval(), frames.size()));
        List<Chunk> chunks = new ArrayList<>();
        for (int startIndex = 0; startIndex < frames.size(); startIndex += 8) {
            ensureActive();
            int endIndex = Math.min(startIndex + 8, frames.size());
            double start = startIndex * samples.interval();
            double end = endIndex == frames.size() ? probe.duration() : endIndex * samples.interval();
            var segments = transcript.segments().stream()
                    .filter(segment -> segment.start() < end && segment.end() >= start).toList();
            chunks.add(new Chunk(chunks.size() + 1, start, end,
                    List.copyOf(frames.subList(startIndex, endIndex)), segments));
        }
        return new OutlineVideoEvidenceRespVO(originalFilename, sourceUrl, audioUrl,
                transcriptUrl, probe.duration(), samples.interval(), probe.hasAudio(),
                transcript.language(), transcript.text(), transcript.segments(), List.copyOf(chunks), List.copyOf(warnings));
    }

    private void ensureActive() {
        if (Thread.currentThread().isInterrupted()) throw new CancellationException("视频证据准备已停止");
    }

    private String validateUpload(MultipartFile file) {
        if (file == null || file.isEmpty() || file.getSize() > 100L * 1024 * 1024) {
            throw new BusinessException(400, "单集视频大小必须在 1B 到 100MB 之间");
        }
        String name = file.getOriginalFilename();
        return extension(name);
    }

    private void validateSource(Path source, String originalFilename) {
        if (source == null || !Files.isRegularFile(source)) throw new BusinessException(400, "源视频文件不存在");
        try {
            if (Files.size(source) <= 0 || Files.size(source) > 100L * 1024 * 1024)
                throw new BusinessException(400, "单集视频大小必须在 1B 到 100MB 之间");
        } catch (IOException exception) {
            throw new BusinessException(500, "源视频文件不可读取");
        }
        extension(originalFilename);
    }

    private String extension(String name) {
        int dot = name == null ? -1 : name.lastIndexOf('.');
        String extension = dot < 0 ? "" : name.substring(dot + 1).toLowerCase(Locale.ROOT);
        if (!EXTENSIONS.contains(extension)) throw new BusinessException(400, "请上传 MP4、MOV、WebM、MKV、AVI 或 MPEG 视频");
        return extension;
    }
}
