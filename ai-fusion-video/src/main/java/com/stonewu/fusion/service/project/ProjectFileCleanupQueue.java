package com.stonewu.fusion.service.project;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.service.outline.workflow.OutlineCodexClient;
import com.stonewu.fusion.service.outline.workflow.OutlineCodexNativeVideoProfile;
import lombok.extern.slf4j.Slf4j;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.List;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;

/** Files are reclaimed after commit; failures survive restarts and retry without the project row. */
@Service
@Slf4j
public class ProjectFileCleanupQueue {
    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final OutlineCodexClient codex;
    private final ProjectMediaCleanupService media;
    private final TransactionTemplate transactions;

    public ProjectFileCleanupQueue(JdbcTemplate jdbc, ObjectMapper mapper, OutlineCodexClient codex,
                                   ProjectMediaCleanupService media, PlatformTransactionManager manager) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.codex = codex;
        this.media = media;
        this.transactions = new TransactionTemplate(manager);
        this.transactions.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
    }

    public record Directory(String root, String relativePath) { }
    public record Plan(List<String> codexJobIds, List<Directory> directories,
                       List<ProjectMediaCleanupService.Descriptor> media, Map<String, String> runnerRoutes) {
        /** Compatibility constructor for plans written before executor routes were persisted. */
        public Plan(List<String> codexJobIds, List<Directory> directories,
                    List<ProjectMediaCleanupService.Descriptor> media) {
            this(codexJobIds, directories, media, null);
        }

        public Plan {
            codexJobIds = codexJobIds == null ? List.of() : List.copyOf(codexJobIds);
            directories = directories == null ? List.of() : List.copyOf(directories);
            media = media == null ? List.of() : List.copyOf(media);
            if (runnerRoutes == null) {
                // Plans written before native routing existed belong to the legacy runner.
                Map<String, String> legacy = new LinkedHashMap<>();
                codexJobIds.forEach(id -> legacy.put(id, "legacy"));
                runnerRoutes = legacy;
            }
            runnerRoutes = Map.copyOf(runnerRoutes);
            if (!runnerRoutes.keySet().equals(Set.copyOf(codexJobIds)))
                throw new IllegalArgumentException("Project cleanup runner routes do not match the job identities");
            runnerRoutes.values().forEach(OutlineCodexNativeVideoProfile::validateRoute);
        }
    }

    /** Must join the transaction that removes project records. Rollback leaves files intact. */
    public void enqueue(long projectId, Plan plan) {
        if (!TransactionSynchronizationManager.isActualTransactionActive()) {
            throw new IllegalStateException("Project cleanup must be registered in a transaction");
        }
        try {
            jdbc.update("INSERT INTO afv_project_file_cleanup(project_id,plan_json) VALUES (?,?)",
                    projectId, mapper.writeValueAsString(plan));
        } catch (JsonProcessingException failure) {
            throw new IllegalStateException("Cannot serialize project cleanup plan", failure);
        }
        // The scheduler sees this row only after commit. Keeping I/O out of the
        // request avoids a browser timeout while large video folders are reclaimed.
    }

    @Scheduled(fixedDelayString = "${app.project.cleanup-interval-ms:10000}", initialDelay = 10000)
    public void retryPending() {
        List<Long> projects = jdbc.queryForList("SELECT project_id FROM afv_project_file_cleanup "
                + "WHERE next_attempt_at<=CURRENT_TIMESTAMP(3) ORDER BY next_attempt_at LIMIT 10", Long.class);
        projects.forEach(this::process);
    }

    void process(long projectId) {
        try {
            transactions.executeWithoutResult(ignored -> {
                List<String> plans = jdbc.queryForList("SELECT plan_json FROM afv_project_file_cleanup "
                        + "WHERE project_id=? AND next_attempt_at<=CURRENT_TIMESTAMP(3) FOR UPDATE SKIP LOCKED",
                        String.class, projectId);
                if (plans.isEmpty()) return;
                try {
                    Plan plan = mapper.readValue(plans.getFirst(), Plan.class);
                    // Checkpoints must be quiescent before their source/work directories disappear.
                    for (String job : plan.codexJobIds()) codex.deleteJob(job, plan.runnerRoutes().get(job));
                    for (ProjectMediaCleanupService.Descriptor file : plan.media()) media.deleteIfUnreferenced(file);
                    for (Directory directory : plan.directories()) {
                        if (directory.relativePath().startsWith("outline/")) {
                            Path root = Path.of(directory.root()).toAbsolutePath().normalize();
                            media.deleteLocalDirectoryIfUnreferenced(root, root.resolve(directory.relativePath()));
                        } else {
                            deleteDirectory(directory);
                        }
                    }
                    jdbc.update("DELETE FROM afv_project_file_cleanup WHERE project_id=?", projectId);
                } catch (Exception failure) {
                    // Keep the full plan until all operations succeed; deletes are idempotent.
                    jdbc.update("UPDATE afv_project_file_cleanup SET attempts=attempts+1, "
                                    + "next_attempt_at=DATE_ADD(CURRENT_TIMESTAMP(3),INTERVAL 1 MINUTE),last_error=? WHERE project_id=?",
                            failure.getClass().getSimpleName(), projectId);
                    log.warn("项目文件清理待重试 [projectId={}, type={}]", projectId, failure.getClass().getSimpleName());
                }
            });
        } catch (RuntimeException failure) {
            log.error("项目文件清理队列暂不可用 [projectId={}]", projectId, failure);
        }
    }

    /** Shared safe directory deletion primitive for project and task cleanup queues. */
    public static void deleteDirectory(Directory directory) throws IOException {
        Path root = Path.of(directory.root()).toAbsolutePath().normalize();
        Path relative = Path.of(directory.relativePath());
        if (relative.isAbsolute() || relative.toString().isBlank()) throw new IOException("Invalid cleanup path");
        for (Path part : relative) {
            if (part.toString().equals("..") || part.toString().equals(".")) throw new IOException("Invalid cleanup path");
        }
        Path target = root.resolve(relative).normalize();
        if (!target.startsWith(root) || target.equals(root)) throw new IOException("Cleanup escapes root");
        // Do not traverse a symlink at any ancestor, including ancestors of the configured root.
        for (Path current = target; current != null; current = current.getParent()) {
            if (Files.isSymbolicLink(current)) throw new IOException("Cleanup path contains symlink");
        }
        if (!Files.exists(target, LinkOption.NOFOLLOW_LINKS)) return;
        try (Stream<Path> entries = Files.walk(target)) {
            for (Path entry : entries.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(entry);
        }
    }
}
