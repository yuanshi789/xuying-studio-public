package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.ClassPathResource;
import org.springframework.stereotype.Component;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.LinkOption;
import java.nio.file.DirectoryNotEmptyException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Locale;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Stream;

@Component
public class OutlineWorkflowFiles {
    private final Path root;
    private final ObjectMapper mapper;

    public OutlineWorkflowFiles(ObjectMapper mapper, @Value("${OUTLINE_WORKFLOW_PATH:./data/outline-workflows}") String root) {
        this.mapper = mapper;
        this.root = Path.of(root).toAbsolutePath().normalize();
    }

    public String upload(String jobId, MultipartFile file, boolean video) {
        String name = file.getOriginalFilename();
        String extension = name == null || !name.contains(".") ? "" : name.substring(name.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
        Set<String> allowed = video ? Set.of("mp4", "mov", "mkv", "avi", "webm", "m4v", "mpeg", "mpg") : Set.of("xlsx");
        if (!allowed.contains(extension) || file.isEmpty() || file.getSize() > (video ? 100L : 10L) * 1024 * 1024)
            throw new BusinessException(400, video ? "请上传不超过100MB的单集视频" : "请上传不超过10MB的XLSX工作簿");
        String ref = jobId + "/" + UUID.randomUUID().toString().replace("-", "") + "." + extension;
        try {
            Path target = path(ref); Files.createDirectories(target.getParent()); file.transferTo(target); return ref;
        } catch (IOException exception) { throw new BusinessException(500, "保存原文件失败，请检查存储空间"); }
    }

    public String template(String jobId) {
        String ref = jobId + "/template.xlsx";
        try (var input = new ClassPathResource("outline/default-template.xlsx").getInputStream()) {
            Path target = path(ref); Files.createDirectories(target.getParent()); Files.copy(input, target); return ref;
        } catch (IOException exception) { throw new BusinessException(500, "读取默认大纲模板失败"); }
    }

    public Path path(String ref) {
        Path result = root.resolve(ref).normalize();
        if (!result.startsWith(root) || result.equals(root)) throw new BusinessException(400, "无效的工作流文件引用");
        return result;
    }

    /** Returns the private per-job directory used for uploads and checkpoints. */
    public Path jobDirectory(String jobId) {
        if (jobId == null || !jobId.matches("[A-Za-z0-9_-]{1,160}"))
            throw new BusinessException(400, "无效的大纲任务编号");
        Path directory = root.resolve(jobId).normalize();
        if (!directory.startsWith(root) || directory.equals(root))
            throw new BusinessException(400, "无效的大纲任务目录");
        return directory;
    }

    /** Idempotently removes every upload and checkpoint belonging to one job. */
    public void deleteJobDirectory(String jobId) throws IOException {
        Path directory = jobDirectory(jobId);
        if (Files.notExists(directory, LinkOption.NOFOLLOW_LINKS)) return;
        rejectSymlinkPath(directory);
        try (Stream<Path> entries = Files.walk(directory)) {
            for (Path entry : entries.sorted(Comparator.reverseOrder()).toList()) {
                if (Files.isSymbolicLink(entry)) throw new IOException("工作流清理路径包含符号链接");
                Files.deleteIfExists(entry);
            }
        }
    }

    /** Completed daily cleanup retains input and template workbooks for future replacement. */
    public void deleteJobArtifactsExceptWorkbooks(String jobId) throws IOException {
        Path directory = jobDirectory(jobId);
        if (Files.notExists(directory, LinkOption.NOFOLLOW_LINKS)) return;
        rejectSymlinkPath(directory);
        List<Path> entries;
        try (Stream<Path> stream = Files.walk(directory)) {
            entries = stream.sorted(Comparator.reverseOrder()).toList();
        }
        // Validate the entire tree before deleting any member.
        for (Path entry : entries)
            if (Files.isSymbolicLink(entry)) throw new IOException("工作流清理路径包含符号链接");
        for (Path entry : entries) {
            if (Files.isDirectory(entry, LinkOption.NOFOLLOW_LINKS)) {
                try { Files.deleteIfExists(entry); }
                catch (DirectoryNotEmptyException retainedWorkbook) { /* Keep the workbook's parent. */ }
                continue;
            }
            if (!Files.isRegularFile(entry, LinkOption.NOFOLLOW_LINKS))
                throw new IOException("工作流清理路径包含非常规文件");
            String name = entry.getFileName().toString().toLowerCase(Locale.ROOT);
            if (name.endsWith(".xlsx") || name.endsWith(".xls") || name.endsWith(".csv") || name.endsWith(".tsv")) continue;
            Files.deleteIfExists(entry);
        }
    }

    /**
     * Reads every JSON checkpoint beneath one job directory before the directory is removed.
     * The scan is deliberately limited to regular {@code .json} files and refuses symlinks so
     * cleanup never follows an attacker-controlled path or treats arbitrary text as media.
     */
    public List<JsonNode> readJsonDocuments(String jobId) throws IOException {
        Path directory = jobDirectory(jobId);
        if (Files.notExists(directory, LinkOption.NOFOLLOW_LINKS)) return List.of();
        rejectSymlinkPath(directory);
        List<JsonNode> documents = new ArrayList<>();
        try (Stream<Path> entries = Files.walk(directory)) {
            for (Path entry : entries.sorted().toList()) {
                if (Files.isSymbolicLink(entry)) throw new IOException("工作流清理路径包含符号链接");
                if (!Files.isRegularFile(entry, LinkOption.NOFOLLOW_LINKS)
                        || !entry.getFileName().toString().toLowerCase(Locale.ROOT).endsWith(".json")) continue;
                JsonNode document;
                try {
                    document = mapper.readTree(entry.toFile());
                } catch (IOException failure) {
                    throw new IOException("工作流检查点不可解析: " + entry.getFileName(), failure);
                }
                if (document != null) documents.add(document);
            }
        }
        return List.copyOf(documents);
    }

    private void rejectSymlinkPath(Path target) throws IOException {
        for (Path current = target; current != null && current.startsWith(root); current = current.getParent()) {
            if (Files.isSymbolicLink(current)) throw new IOException("工作流清理路径包含符号链接");
        }
    }

    public byte[] read(String ref) {
        try { return Files.readAllBytes(path(ref)); }
        catch (IOException exception) { throw new BusinessException(500, "工作流原文件不可读取，请检查持久存储"); }
    }

    public Path reusableVideo(String sourceJobId, String sourceRef, long expectedSize) {
        if (sourceRef == null || sourceJobId == null) throw new BusinessException(409, "源视频引用缺失");
        Path source = path(sourceRef);
        if (sourceRef == null || !sourceRef.startsWith(sourceJobId + "/")
                || !source.startsWith(jobDirectory(sourceJobId)) || source.equals(jobDirectory(sourceJobId)))
            throw new BusinessException(409, "源视频引用不属于原任务");
        try {
            rejectSymlinkPath(source);
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS)
                    || expectedSize <= 0 || Files.size(source) != expectedSize)
                throw new IOException("源视频文件不存在或大小变化");
        } catch (IOException failure) {
            throw new BusinessException(409, "原视频文件不可复用，原文件已保留");
        }
        String name = source.getFileName().toString();
        String extension = name.contains(".") ? name.substring(name.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT) : "";
        if (!Set.of("mp4", "mov", "mkv", "avi", "webm", "m4v", "mpeg", "mpg").contains(extension))
            throw new BusinessException(409, "原视频文件格式不受支持");
        return source;
    }

    /** Clone source bytes so cleanup of the old job cannot affect a new run. */
    public String cloneVideo(String sourceJobId, String sourceRef, long expectedSize, String targetJobId, int episode) {
        if (sourceJobId.equals(targetJobId) || episode < 1 || episode > 6)
            throw new BusinessException(400, "源测试必须使用独立任务目录与1至6集的集号");
        Path source = reusableVideo(sourceJobId, sourceRef, expectedSize);
        String name = source.getFileName().toString();
        String extension = name.substring(name.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
        String ref = targetJobId + "/source-test-" + episode + "." + extension;
        Path target = path(ref);
        try {
            Path directory = jobDirectory(targetJobId);
            rejectSymlinkPath(directory);
            Files.createDirectories(target.getParent());
            String priorHash = fileSha256(sourceRef);
            Files.copy(source, target);
            reusableVideo(sourceJobId, sourceRef, expectedSize);
            if (!Files.isRegularFile(target, LinkOption.NOFOLLOW_LINKS) || Files.size(target) != expectedSize
                    || !priorHash.equals(fileSha256(ref)) || !priorHash.equals(fileSha256(sourceRef)))
                throw new IOException("克隆后的源视频大小不一致");
            return ref;
        } catch (IOException failure) {
            throw new BusinessException(500, "复用原视频失败，原文件已保留");
        }
    }

    public String fileSha256(String ref) {
        try (var input = Files.newInputStream(path(ref))) {
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            byte[] buffer = new byte[1024 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) hash.update(buffer, 0, read);
            return HexFormat.of().formatHex(hash.digest());
        } catch (IOException | NoSuchAlgorithmException failure) {
            throw new BusinessException(500, "读取原视频指纹失败，原文件已保留");
        }
    }

    public Path reusableTemplate(String sourceJobId, String sourceRef) {
        if (sourceRef == null || sourceJobId == null || !sourceRef.endsWith(".xlsx"))
            throw new BusinessException(409, "原模板引用缺失或格式不符");
        Path source = path(sourceRef);
        if (!sourceRef.startsWith(sourceJobId + "/") || !source.startsWith(jobDirectory(sourceJobId)))
            throw new BusinessException(409, "原模板引用不属于原任务");
        try {
            rejectSymlinkPath(source);
            long size = Files.size(source);
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS) || size <= 0 || size > 10L * 1024 * 1024)
                throw new IOException("原模板不存在或大小不符");
            return source;
        } catch (IOException failure) {
            throw new BusinessException(409, "原模板文件不可复用，原文件已保留");
        }
    }

    public String cloneTemplate(String sourceJobId, String sourceRef, String targetJobId) {
        if (sourceJobId.equals(targetJobId)) throw new BusinessException(400, "源测试必须使用独立任务目录");
        Path source = reusableTemplate(sourceJobId, sourceRef);
        String ref = targetJobId + "/source-test-template.xlsx";
        Path target = path(ref);
        try {
            rejectSymlinkPath(jobDirectory(targetJobId));
            Files.createDirectories(target.getParent());
            String priorHash = fileSha256(sourceRef);
            Files.copy(source, target);
            reusableTemplate(sourceJobId, sourceRef);
            if (!priorHash.equals(fileSha256(ref)) || !priorHash.equals(fileSha256(sourceRef)))
                throw new IOException("克隆模板指纹不一致");
            return ref;
        } catch (IOException failure) {
            throw new BusinessException(500, "复用原模板失败，原文件已保留");
        }
    }

    public JsonNode json(String ref) {
        if (!Files.exists(path(ref))) return null;
        try { return mapper.readTree(path(ref).toFile()); }
        catch (IOException exception) { throw new BusinessException(500, "证据检查点不可读取"); }
    }

    public void writeJson(String ref, Object value) {
        try {
            Path target = path(ref); Files.createDirectories(target.getParent());
            Path temporary = Files.createTempFile(target.getParent(), "checkpoint-", ".tmp");
            mapper.writeValue(temporary.toFile(), value);
            Files.move(temporary, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (IOException exception) { throw new BusinessException(500, "保存证据检查点失败"); }
    }
}
