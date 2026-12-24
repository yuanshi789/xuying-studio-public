package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.storage.MediaStorageService;
import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;
import software.amazon.awssdk.awscore.exception.AwsServiceException;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.file.FileSystemException;
import java.nio.file.Files;
import java.time.Instant;
import java.util.Base64;
import java.util.Locale;
import java.util.Objects;
import java.util.function.Consumer;

/** 已通过完整交付门禁的工作簿阶段；恢复不再进入模型或读取原视频。 */
@Component
@RequiredArgsConstructor
public class OutlineWorkbookDelivery {
    static final String FIELD = "workbookDelivery";
    static final String VERSION = "verified-workbook-delivery-v1";
    static final int MAX_ATTEMPTS = 3;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkbookProcessor workbooks;
    private final MediaStorageService storage;
    private final JdbcTemplate jdbc;
    private final TransactionTemplate transactions;
    private final ObjectMapper mapper;

    /** Only called before the engine; a malformed existing checkpoint fails closed. */
    boolean resume(OutlineJob job) throws InterruptedException {
        OutlineJob current = owned(job);
        check("original".equals(job.kind()), "Excel恢复仅支持原文任务");
        if (!current.payload().has(FIELD)) return false;
        verify(current.payload());
        check(job.id().equals(current.payload().path(FIELD).path("jobId").asText()), "Excel交付检查点不属于当前任务");
        deliver(job);
        return true;
    }

    /** The sole creation site is Worker after CodexEngine's complete delivery gate succeeds. */
    void freezeAndDeliver(OutlineJob job, JsonNode verifiedResult) throws InterruptedException {
        OutlineJob current = owned(job);
        check("original".equals(job.kind()), "Excel恢复仅支持原文任务");
        check(verifiedResult != null && verifiedResult.isObject(), "Excel交付稿件缺失");
        JsonNode execution = current.payload().path("codexExecution");
        check(execution.path("request").isObject()
                && "completed".equals(execution.path("lastState").path("status").asText())
                && execution.path("lastState").path("quiescent").asBoolean(false), "Excel交付前执行器尚未完成");
        check(OutlineCodexHashes.json(verifiedResult).equals(execution.path("lastState").path("receipt").path("resultSha256").asText()),
                "Excel交付稿件与通过门禁的原生回执不一致");
        String templateHash = execution.path("request").path("input").path("template").path("sha256").asText();
        check(templateHash.matches("[0-9a-f]{64}"), "Excel交付模板缺少核验哈希");
        ObjectNode frozen = mapper.createObjectNode().put("version", VERSION).put("jobId", job.id())
                .put("kind", "original").put("runId", execution.path("runId").asText())
                .put("revision", current.payload().path("codexRevision").asInt())
                .put("requestSha256", OutlineCodexHashes.json(execution.path("request")))
                .put("stateSha256", OutlineCodexHashes.json(execution.path("lastState")))
                .put("resultSha256", OutlineCodexHashes.json(verifiedResult))
                .put("templateSha256", templateHash)
                .put("templateReference", current.payload().path("template").asText())
                .put("createdAt", now().toString()).put("attempts", 0).put("totalAttempts", 0)
                .put("manualWindows", 0).put("nextAttemptAt", now().toString());
        frozen.set("result", verifiedResult.deepCopy());
        frozen.set("mapping", current.mapping() == null ? mapper.nullNode() : current.mapping().deepCopy());
        frozen.put("mappingSha256", OutlineCodexHashes.json(frozen.path("mapping")));
        frozen.putArray("attemptHistory");
        mutate(job, checkpoint -> {
            check(checkpoint.isEmpty(), "Excel交付检查点已存在，不能覆盖");
            checkpoint.setAll(frozen);
        });
        deliver(job);
    }

    private void deliver(OutlineJob job) throws InterruptedException {
        while (true) {
            OutlineJob current = owned(job);
            ObjectNode checkpoint = verify(current.payload());
            if (!checkpoint.path("fileUrl").asText().isBlank()) {
                store.finish(job, "completed", null, checkpoint.path("result"),
                        checkpoint.path("mapping").isNull() ? null : checkpoint.path("mapping"), checkpoint.path("fileUrl").asText());
                return;
            }
            check(checkpoint.path("attempts").asInt() < MAX_ATTEMPTS,
                    "Excel自动保存已达到3次上限，已核验稿件保留；重试只会重新保存Excel");
            Instant due = Instant.parse(checkpoint.path("nextAttemptAt").asText());
            while (now().isBefore(due)) {
                owned(job);
                pause(Math.min(250L, Math.max(1L, due.toEpochMilli() - now().toEpochMilli())));
            }
            ObjectNode reserved = mutate(job, cp -> {
                verifyPayload(current.payload(), cp);
                check(cp.path("attempts").asInt() < MAX_ATTEMPTS, "Excel自动保存预算已耗尽");
                int attempt = cp.path("attempts").asInt() + 1;
                cp.put("attempts", attempt).put("totalAttempts", cp.path("totalAttempts").asInt() + 1)
                        .put("nextAttemptAt", now().plusSeconds(delay(attempt)).toString());
                cp.withArray("attemptHistory").addObject().put("attempt", cp.path("totalAttempts").asInt())
                        .put("startedAt", now().toString()).put("status", "started").put("window", cp.path("manualWindows").asInt());
            });
            store.progress(job, "正在保存Excel（" + reserved.path("attempts").asInt() + "/3）");
            try {
                byte[] template;
                if (reserved.has("templateBase64")) template = decode(reserved.path("templateBase64").asText());
                else {
                    // Read the typed I/O cause here: Files.read intentionally hides it for ordinary API callers.
                    try { template = Files.readAllBytes(files.path(reserved.path("templateReference").asText())); }
                    catch (IOException failure) { throw new UncheckedIOException(failure); }
                    check(OutlineCodexHashes.bytes(template).equals(reserved.path("templateSha256").asText()),
                            "Excel交付模板与核验输入不一致");
                    String encoded = Base64.getEncoder().encodeToString(template);
                    mutate(job, cp -> cp.put("templateBase64", encoded));
                }
                byte[] bytes = workbooks.export(template, documents.toExport(reserved.path("result")));
                owned(job);
                String url = storage.storeBytes(bytes, "outline/" + job.userId() + "/" + job.projectId() + "/workflow/results", "xlsx");
                check(url != null && !url.isBlank(), "Excel存储未返回文件地址");
                mutate(job, cp -> {
                    cp.put("fileUrl", url).put("workbookSha256", OutlineCodexHashes.bytes(bytes));
                    lastAttempt(cp).put("status", "saved").put("finishedAt", now().toString())
                            .put("fileUrl", url).put("workbookSha256", OutlineCodexHashes.bytes(bytes));
                });
            } catch (RuntimeException failure) {
                OutlineJob latest = owned(job); // User stop or lease loss always wins over recovery.
                ObjectNode committed = verify(latest.payload());
                // A commit may succeed before its acknowledgement is lost. Preserve the saved receipt;
                // overwriting that receipt as failed would make a completed upload unrecoverable.
                if (!committed.path("fileUrl").asText().isBlank()) continue;
                boolean retryable = transientFailure(failure);
                ObjectNode failed = mutate(job, cp -> lastAttempt(cp).put("status", "failed")
                        .put("finishedAt", now().toString()).put("retryable", retryable)
                        .put("failureType", failure.getClass().getSimpleName()));
                if (!retryable || failed.path("attempts").asInt() >= MAX_ATTEMPTS) throw failure;
                store.progress(job, "Excel保存暂时失败，正在自动重试；已核验稿件已保留");
            }
        }
    }

    /** Explicit foreground retry alone starts a new export window; native revision stays frozen. */
    static boolean prepareExplicitRetry(ObjectNode payload) {
        if (!payload.has(FIELD)) return false;
        ObjectNode cp = verify(payload);
        cp.put("attempts", 0).put("manualWindows", cp.path("manualWindows").asInt() + 1)
                .put("nextAttemptAt", Instant.now().toString());
        return true;
    }

    /**
     * The v1 writer used MySQL JSON_SET on a LONGTEXT column. MySQL's JSON
     * number conversion can round a double while rewriting unrelated state.
     * Recover only when the immutable native state matches the ORIGINAL
     * checkpoint digest, and replaying that exact SQL conversion explains
     * the entire observed state. No new digest or completion is invented.
     */
    static void restoreMysqlNormalizedState(ObjectNode payload, OutlineCodexClient client,
            JdbcTemplate jdbc, ObjectMapper mapper) {
        if (!payload.has(FIELD)) return;
        check(payload.path(FIELD).isObject(), "Excel交付检查点无效");
        ObjectNode cp = (ObjectNode) payload.path(FIELD);
        JsonNode execution = payload.path("codexExecution");
        String observedHash = OutlineCodexHashes.json(execution.path("lastState"));
        if (cp.path("stateSha256").asText().equals(observedHash)) return;
        check(client != null && execution.path("request").isObject()
                && cp.path("requestSha256").asText().equals(OutlineCodexHashes.json(execution.path("request")))
                && cp.path("runId").asText().equals(execution.path("runId").asText())
                && !cp.has("storageNormalizationRecovery"), "Excel交付原始状态不能安全恢复");
        JsonNode nativeState = client.forRequest(execution.path("request")).get(execution.path("runId").asText());
        ObjectNode original = payload.deepCopy();
        ((ObjectNode) original.path("codexExecution")).set("lastState", OutlineCodexEngine.meaningfulState(nativeState));
        verify(original); // Includes the unchanged frozen state digest and every prior binding.
        String converted = jdbc.queryForObject(
                "SELECT JSON_EXTRACT(JSON_SET(?, '$.workbookDelivery', CAST(? AS JSON)), '$.codexExecution.lastState')",
                String.class, original.toString(), cp.toString());
        JsonNode normalized;
        try { normalized = mapper.readTree(converted); }
        catch (IOException | IllegalArgumentException malformed) {
            throw new BusinessException(409, "Excel交付数据库转换证明无效");
        }
        check(observedHash.equals(OutlineCodexHashes.json(normalized)), "Excel交付状态变化不能由数据库转换解释");
        ((ObjectNode) payload.path("codexExecution")).set("lastState", original.path("codexExecution").path("lastState"));
        cp.putObject("storageNormalizationRecovery")
                .put("version", "mysql-json-roundtrip-v1").put("restoredAt", Instant.now().toString())
                .put("runId", execution.path("runId").asText())
                .put("frozenStateSha256", cp.path("stateSha256").asText())
                .put("observedStateSha256", observedHash)
                .put("normalizedStateSha256", OutlineCodexHashes.json(normalized));
        verify(payload);
    }

    static ObjectNode verify(JsonNode payload) {
        check(payload.path(FIELD).isObject(), "Excel交付检查点无效");
        ObjectNode cp = (ObjectNode) payload.path(FIELD);
        verifyPayload(payload, cp);
        return cp;
    }

    private static void verifyPayload(JsonNode payload, ObjectNode cp) {
        JsonNode execution = payload.path("codexExecution");
        check(VERSION.equals(cp.path("version").asText())
                && cp.path("jobId").asText().equals(execution.path("request").path("jobId").asText())
                && !cp.path("jobId").asText().isBlank()
                && "original".equals(cp.path("kind").asText())
                && "original".equals(execution.path("request").path("kind").asText())
                && !cp.path("runId").asText().isBlank()
                && cp.path("runId").asText().equals(execution.path("runId").asText())
                && cp.path("revision").asInt(-1) == payload.path("codexRevision").asInt()
                && "completed".equals(execution.path("lastState").path("status").asText())
                && execution.path("lastState").path("quiescent").asBoolean(false)
                && cp.path("requestSha256").asText().equals(OutlineCodexHashes.json(execution.path("request")))
                && cp.path("stateSha256").asText().equals(OutlineCodexHashes.json(execution.path("lastState")))
                && cp.path("result").isObject()
                && cp.path("resultSha256").asText().equals(OutlineCodexHashes.json(cp.path("result")))
                && cp.path("resultSha256").asText().equals(execution.path("lastState").path("receipt").path("resultSha256").asText())
                && cp.path("mappingSha256").asText().equals(OutlineCodexHashes.json(cp.path("mapping")))
                && cp.path("templateReference").asText().equals(payload.path("template").asText())
                && (!cp.has("templateBase64") || cp.path("templateSha256").asText().equals(OutlineCodexHashes.bytes(decode(cp.path("templateBase64").asText()))))
                && cp.path("templateSha256").asText().equals(execution.path("request").path("input").path("template").path("sha256").asText())
                && cp.path("attempts").isIntegralNumber() && cp.path("attempts").asInt() >= 0
                && cp.path("attempts").asInt() <= MAX_ATTEMPTS && cp.path("attemptHistory").isArray()
                && budgetValid(cp),
                "Excel交付检查点与已核验执行不一致，禁止重新生成或交付");
    }


    private static boolean budgetValid(ObjectNode cp) {
        if (!cp.path("totalAttempts").isIntegralNumber() || cp.path("totalAttempts").asInt() != cp.path("attemptHistory").size()
                || !cp.path("manualWindows").isIntegralNumber() || cp.path("manualWindows").asInt() < 0) return false;
        int current = 0, sequence = 0;
        for (JsonNode attempt : cp.path("attemptHistory")) {
            if (attempt.path("attempt").asInt(-1) != ++sequence || !attempt.path("window").isIntegralNumber()
                    || attempt.path("window").asInt() < 0 || attempt.path("window").asInt() > cp.path("manualWindows").asInt()) return false;
            if (attempt.path("window").asInt() == cp.path("manualWindows").asInt()) current++;
        }
        if (current != cp.path("attempts").asInt()) return false;
        if (!cp.path("fileUrl").asText().isBlank()) {
            if (cp.path("attemptHistory").isEmpty()) return false;
            ObjectNode last = lastAttempt(cp);
            return "saved".equals(last.path("status").asText()) && cp.path("fileUrl").equals(last.path("fileUrl"))
                    && cp.path("workbookSha256").asText().matches("[0-9a-f]{64}")
                    && cp.path("workbookSha256").equals(last.path("workbookSha256"));
        }
        return true;
    }

    private OutlineJob owned(OutlineJob job) {
        if (Thread.currentThread().isInterrupted()) throw new BusinessException(409, "Excel交付已中断，检查点保留");
        OutlineJob current = store.get(job.id());
        check("running".equals(current.status()) && Objects.equals(job.workerToken(), current.workerToken()),
                "Excel交付已停止或执行权已变更");
        return current;
    }

    private ObjectNode mutate(OutlineJob job, Consumer<ObjectNode> operation) {
        return transactions.execute(tx -> {
            jdbc.queryForMap("SELECT id FROM afv_outline_job WHERE id=? FOR UPDATE", job.id());
            OutlineJob current = owned(job);
            ObjectNode cp = current.payload().path(FIELD).isObject()
                    ? (ObjectNode) current.payload().path(FIELD).deepCopy() : mapper.createObjectNode();
            if (!cp.isEmpty()) verifyPayload(current.payload(), cp);
            operation.accept(cp);
            // payload_json is LONGTEXT. Preserve Jackson's exact numeric values;
            // JSON_SET would reparse and round unrelated certified state.
            ObjectNode payload = current.payload().deepCopy();
            payload.set(FIELD, cp);
            int changed = jdbc.update("UPDATE afv_outline_job SET payload_json=?,updated_at=NOW(3) "
                    + "WHERE id=? AND status='running' AND worker_token=?", payload.toString(), job.id(), job.workerToken());
            check(changed == 1, "Excel交付已停止或执行权已变更");
            return cp;
        });
    }

    static boolean transientFailure(Throwable failure) {
        for (Throwable value = failure; value != null; value = value.getCause()) {
            if (value instanceof BusinessException || value instanceof SecurityException) return false;
            if (value instanceof SocketTimeoutException || value instanceof SocketException) return true;
            if (value instanceof AwsServiceException service)
                return service.statusCode() == 429 || service.statusCode() == 502 || service.statusCode() == 503 || service.statusCode() == 504;
            if (value instanceof FileSystemException fs) {
                String reason = Objects.toString(fs.getReason(), "").toLowerCase(Locale.ROOT);
                return reason.contains("resource temporarily unavailable") || reason.contains("resource busy")
                        || reason.contains("temporarily unavailable") || reason.contains("interrupted system call");
            }
        }
        return false;
    }

    private static ObjectNode lastAttempt(ObjectNode cp) {
        return (ObjectNode) cp.path("attemptHistory").get(cp.path("attemptHistory").size() - 1);
    }
    private static byte[] decode(String encoded) {
        try { return Base64.getDecoder().decode(encoded); }
        catch (IllegalArgumentException malformed) { throw new BusinessException(409, "Excel交付模板检查点损坏"); }
    }
    private static void check(boolean condition, String message) { if (!condition) throw new BusinessException(409, message); }
    private static long delay(int attempt) { return attempt == 1 ? 15L : 45L; }
    Instant now() { return Instant.now(); }
    void pause(long milliseconds) throws InterruptedException { Thread.sleep(milliseconds); }
}
