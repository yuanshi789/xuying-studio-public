package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.stream.Stream;

/** 显式版本路由、持久幂等输入、租约接管与发布前核验；旧任务不会进入此引擎。 */
@Component
@RequiredArgsConstructor
public class OutlineCodexEngine {
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkbookProcessor workbooks;
    private final OutlineCodexClient client;
    private final OutlineCodexDeliveryGate gate;
    private final ObjectMapper mapper;

    public JsonNode execute(OutlineJob job) throws InterruptedException {
        store.requireRunning(job);
        check(OutlineCodexNativeVideoProfile.isRunnableNative(job.payload()),
                "历史旧执行器已停用，任务仅可查看；请新建当前原生工作流任务");
        check(!"replacement".equals(job.kind()) || OutlineCodexNativeVideoProfile.NATIVE_REPLACEMENT_ROUTE
                .equals(OutlineCodexNativeVideoProfile.route(job.payload())), "旧替换执行器已关闭，保留原任务检查点");
        ObjectNode execution = store.get(job.id()).payload().path("codexExecution").isObject()
                ? (ObjectNode) store.get(job.id()).payload().path("codexExecution").deepCopy() : mapper.createObjectNode();
        ObjectNode request;
        if (execution.path("request").isObject()) {
            request = (ObjectNode) execution.path("request").deepCopy();
            OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), request);
            verifyInputs(request);
        } else {
            request = request(job);
            execution.set("request", request);
            execution.put("workerToken", job.workerToken());
            store.saveCodexState(job, execution, null, null);
        }
        store.requireRunning(job);
        OutlineCodexClient selectedClient = client.forRequest(request);
        boolean privateLease = OutlineCodexNativeVideoProfile.isDesktopAgent(request)
                || OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request)
                || OutlineCodexNativeVideoProfile.isNativeReplacement(request);
        JsonNode state = execution.path("runId").asText().isBlank()
                ? (privateLease ? selectedClient.findProgress(request) : selectedClient.find(request))
                : (privateLease ? selectedClient.getProgress(execution.path("runId").asText())
                    : selectedClient.get(execution.path("runId").asText()));
        if (state == null) {
            store.requireRunning(job);
            state = selectedClient.create(request);
        }
        bindInitialState(request, state, privateLease);
        if (privateLease) {
            String previousOwner = execution.path("workerToken").asText();
            check(previousOwner.matches("[A-Za-z0-9_-]{1,128}"), "持久执行器租约缺少明确旧身份");
            store.requireRunning(job);
            execution.put("previousWorkerToken", previousOwner).put("workerToken", job.workerToken());
            execution.put("runId", state.path("runId").asText());
            store.saveCodexState(job, execution, null, null);
            // Public state deliberately omits the secret lease. The private
            // compare-and-set endpoint verifies the known persisted owner.
            state = selectedClient.attachProgress(state.path("runId").asText(), job.workerToken(), previousOwner, false);
        } else {
        String oldToken = state.path("workerToken").asText();
        if (!oldToken.equals(job.workerToken())) {
            check(Stream.of(execution.path("workerToken").asText(), execution.path("previousWorkerToken").asText(),
                    request.path("workerToken").asText()).anyMatch(oldToken::equals), "执行器租约已被其他工作线程接管");
            execution.put("previousWorkerToken", oldToken).put("workerToken", job.workerToken());
            execution.put("runId", state.path("runId").asText());
            store.saveCodexState(job, execution, null, null);
            state = selectedClient.attach(state.path("runId").asText(), job.workerToken(), oldToken, false);
        }
        }
        String lastSnapshot = "";
        int resumes = 0;
        while (true) {
            store.requireRunning(job);
            state = fullTerminalState(request, selectedClient, state, privateLease);
            bindState(request, state);
            if (!privateLease)
                check(state.path("workerToken").asText().equals(job.workerToken()), "执行器租约已变化");
            execution.put("runId", state.path("runId").asText()).put("workerToken", job.workerToken());
            execution.put("threadId", state.path("threadId").asText()).put("turnId", state.path("turnId").asText());
            ObjectNode meaningful = meaningfulState(state);
            execution.set("lastState", meaningful);
            String snapshot = meaningful.toString();
            if (!snapshot.equals(lastSnapshot)) {
                store.saveCodexState(job, execution, safePreview(job, state.path("preview")), state.path("progress").asText("Codex 正在处理"));
                lastSnapshot = snapshot;
            }
            String status = state.path("status").asText();
            if (status.equals("recoverable")) {
                check(++resumes <= 3, "执行器连续中断，已保存检查点，停止重复恢复");
                state = privateLease
                        ? selectedClient.attachProgress(state.path("runId").asText(), job.workerToken(), job.workerToken(), true)
                        : selectedClient.attach(state.path("runId").asText(), job.workerToken(), job.workerToken(), true);
                continue;
            }
            if (Set.of("completed", "needs_review", "failed", "stopped").contains(status)) {
                check(state.path("quiescent").asBoolean(), "执行器尚未确认工具全部退出");
                if (status.equals("completed")) {
                    try {
                        verifyInputs(request);
                        List<Integer> selected = expected(job, state);
                        if (OutlineCodexNativeVideoProfile.isDesktopAgent(request))
                            return OutlineCodexDesktopDeliveryGate.validate(documents, job, request, state, selected);
                        if (OutlineCodexNativeVideoProfile.isNativeReplacement(request))
                            return OutlineCodexProgramDeliveryGate.validateReplacement(documents, job, request, state, selected);
                        return OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request)
                                ? OutlineCodexProgramDeliveryGate.validate(documents, job, request, state, selected)
                                : gate.validate(job, request, state, selected);
                    } catch (BusinessException rejected) {
                        ObjectNode pending = state.path("result").isObject() ? (ObjectNode) state.path("result").deepCopy() : mapper.createObjectNode();
                        boolean onePass = OutlineCodexNativeVideoProfile.isDesktopAgent(request)
                                || OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request)
                                || OutlineCodexNativeVideoProfile.isNativeReplacement(request);
                        pending.put("deliveryStage", onePass ? "codex-program-validation" : "codex-validation");
                        store.finish(job, onePass ? "failed" : "needs_review", rejected.getMessage(), pending, store.get(job.id()).mapping(), null);
                        return null;
                    }
                }
                if (status.equals("needs_review")) {
                    JsonNode pending = safePreview(job, state.path("result"));
                    if (state.path("mapping").isObject()) {
                        try { expected(job, state); }
                        catch (BusinessException invalidMapping) { /* 原始问题留在lastState，不将未验证映射发布为明确规则。 */ }
                    }
                    if (pending != null && pending.path("episodes").isEmpty()) pending = null;
                    store.finish(job, OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request) ? "failed" : "needs_review",
                            issue(state), pending, store.get(job.id()).mapping(), null);
                    return null;
                }
                throw new BusinessException(422, issue(state));
            }
            check(Set.of("queued", "running", "stopping").contains(status), "执行器状态不受支持");
            Thread.sleep(2000);
            store.requireRunning(job);
            state = privateLease
                    ? pollProgress(job, selectedClient, state.path("runId").asText())
                    : selectedClient.get(state.path("runId").asText());
        }
    }

    /** Renew only the same owned run. The four-attempt bound includes HTTP timeouts;
     * no create, resume, lease transfer or stop operation is retried here. */
    private JsonNode pollProgress(OutlineJob job, OutlineCodexClient selectedClient, String runId) throws InterruptedException {
        for (int attempt = 1; ; attempt++) {
            try {
                return selectedClient.attachProgress(runId, job.workerToken(), job.workerToken(), false);
            } catch (BusinessException unavailable) {
                if (attempt >= 4 || !transientControlFailure(unavailable)
                        || Thread.currentThread().isInterrupted()) throw unavailable;
                store.requireRunning(job);
                if (Thread.currentThread().isInterrupted()) throw unavailable;
                store.progress(job, "正在重新连接执行器，已完成内容保留（" + attempt + "/3）");
                Thread.sleep(1000L << attempt);
                store.requireRunning(job);
            }
        }
    }

    private static boolean transientControlFailure(BusinessException failure) {
        if (!Integer.valueOf(502).equals(failure.getCode())) return false;
        String message = failure.getMessage();
        if ("Codex 执行器暂时不可达，任务检查点已保留".equals(message)) return true;
        return message != null && message.matches("Codex 执行器请求未完成（HTTP (408|429|500|502|503|504)），任务检查点已保留");
    }

    /** Pure input construction is also used to authenticate a prepared, unstarted retry. */
    ObjectNode request(OutlineJob job) {
        ObjectNode input = mapper.createObjectNode();
        input.set("template", workbookSource(job.payload().path("template").asText()));
        if (job.kind().equals("original")) {
            input.set("expectedEpisodes", job.payload().path("expectedEpisodes"));
            ArrayNode videos = input.putArray("videos");
            for (int episode : OutlineWorkflowApplication.integerList(job.payload().path("expectedEpisodes"))) {
                JsonNode video = job.payload().path("videos").path(Integer.toString(episode));
                ObjectNode item = source(video.path("path").asText()).put("episode", episode).put("name", video.path("name").asText());
                videos.add(item);
            }
        } else {
            OutlineJob original = store.get(job.sourceJobId());
            check(original.kind().equals("original") && original.status().equals("completed") && original.projectId() == job.projectId(), "原文大纲版本无效");
            input.putObject("source").put("kind", "generated-outline").put("jobId", original.id())
                    .put("documentSha256", OutlineCodexHashes.json(original.result())).set("document", original.result());
            input.set("expectedEpisodes", mapper.valueToTree(documents.episodeNumbers(original.result())));
            input.set("replacement", workbookSource(job.payload().path("replacementPath").asText()));
            if (job.mapping() != null) input.set("mapping", job.mapping());
        }
        String resume = job.payload().path("codexResumeFromRunId").asText();
        // The runner only restores compatible desktop checkpoints. An older
        // native task may keep lineage here without importing its plot facts.
        if (!resume.isBlank()) input.put("resumeFromRunId", resume)
                .put("previousInputFingerprint", job.payload().path("codexPreviousInputFingerprint").asText());
        ObjectNode request = mapper.createObjectNode().put("jobId", job.id())
                .put("revision", job.payload().path("codexRevision").asInt(0)).put("workerToken", job.workerToken())
                .put("kind", job.kind()).put("title", job.payload().path("title").asText())
                .put("tolerancePercent", job.payload().path("tolerancePercent").asInt(10))
                .put("model", job.payload().path("codexModel").asText())
                .put("effort", job.payload().path("codexEffort").asText())
                .put("configVersion", job.payload().path("codexConfigVersion").asText())
                .put("inputFingerprint", OutlineCodexHashes.json(input));
        // These fields are intentionally optional for persisted jobs created
        // before the configurable budgets were introduced.  Omitting them
        // keeps the runner's historical 3600s/120-call defaults intact.
        copyOptionalInt(job.payload(), request, "codexBudgetSeconds", "budgetSeconds");
        copyOptionalInt(job.payload(), request, "codexMaxModelCalls", "maxModelCalls");
        OutlineCodexNativeVideoProfile.copyToRequest(job.payload(), job.kind(), request);
        // Only newly created requests use the desktop agent. Frozen old requests
        // retain their original workflow and delivery protocol when resumed.
        if (!OutlineCodexNativeVideoProfile.REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE
                .equals(request.path(OutlineCodexNativeVideoProfile.REQUEST_FIELD).asText()))
            request.put("desktopAgentWorkflow", OutlineCodexNativeVideoProfile.DESKTOP_AGENT_PROFILE);
        if (!OutlineCodexNativeVideoProfile.isGeminiWriter(request)) request.put("effort", "max");
        if (OutlineCodexNativeVideoProfile.isProgramDeliveryProfile(request))
            request.put("nativeGatewayTransportRoute", "direct_https");
        request.set("input", input);
        OutlineCodexBudgetPolicy.copyRuntimeUpgradeProof(job.payload(), request);
        if (OutlineCodexNativeVideoProfile.isNativeReplacement(request))
            request.set("targetEpisodes", input.path("expectedEpisodes").deepCopy());
        return request;
    }

    private void copyOptionalInt(JsonNode payload, ObjectNode request, String payloadField, String requestField) {
        JsonNode value = payload.get(payloadField);
        if (value != null && value.isIntegralNumber()) request.put(requestField, value.intValue());
    }

    private ObjectNode workbookSource(String ref) {
        var canonical = workbooks.parseCanonical(files.read(ref));
        workbooks.requireExecutableCanonical(canonical);
        ObjectNode source = source(ref);
        check(source.path("sha256").asText().equals(canonical.sourceSha256()), "工作簿解析时原文件已变化");
        source.set("workbookCanonical", mapper.valueToTree(canonical));
        source.put("kind", "canonical-xlsx");
        return source;
    }

    private ObjectNode source(String ref) {
        check(!ref.isBlank(), "缺少输入文件引用");
        return mapper.createObjectNode().put("path", ref).put("sha256", OutlineCodexHashes.file(files.path(ref)));
    }

    private void verifyInputs(JsonNode request) {
        JsonNode input = request.path("input");
        check(OutlineCodexHashes.json(input).equals(request.path("inputFingerprint").asText()), "持久输入指纹已变化");
        verifySource(input.path("template"));
        for (JsonNode video : input.path("videos")) verifySource(video);
        if (input.has("replacement")) verifySource(input.path("replacement"));
        if (input.has("source")) check(OutlineCodexHashes.json(input.path("source").path("document"))
                .equals(input.path("source").path("documentSha256").asText()), "原文大纲内容指纹已变化");
        documents.validateTemplate(workbooks.parse(files.read(input.path("template").path("path").asText())));
    }

    private void verifySource(JsonNode source) {
        check(OutlineCodexHashes.file(files.path(source.path("path").asText())).equals(source.path("sha256").asText()), "输入原文件指纹已变化");
    }

    private List<Integer> expected(OutlineJob job, JsonNode state) {
        if (job.kind().equals("original")) return OutlineWorkflowApplication.integerList(job.payload().path("expectedEpisodes"));
        if (OutlineCodexNativeVideoProfile.DESKTOP_AGENT_PROFILE.equals(state.path("desktopAgentWorkflow").asText())) {
            JsonNode mapping = documents.validateMapping(state.path("mapping"),
                    workbooks.parse(files.read(job.payload().path("replacementPath").asText())),
                    documents.episodeNumbers(store.get(job.sourceJobId()).result()));
            check(!OutlineWorkflowApplication.requiresReview(mapping), "替换规则存在未明确的对应集数");
            TreeSet<Integer> selected = new TreeSet<>();
            for (JsonNode row : mapping.path("rows")) if (row.path("type").asText().equals("rule")) {
                check(!row.path("episodes").isEmpty(), "替换规则必须明确适用集数");
                row.path("episodes").forEach(episode -> selected.add(episode.asInt()));
            }
            check(!selected.isEmpty() && state.path("mapping").equals(state.path("receipt").path("mapping")), "替换映射或目标集数凭证不同");
            store.saveMapping(job, mapping);
            return List.copyOf(selected);
        }
        if (OutlineCodexNativeVideoProfile.NATIVE_REPLACEMENT_ROUTE.equals(OutlineCodexNativeVideoProfile.route(job.payload()))) {
            JsonNode target = state.path("receipt").path("targetEpisodes");
            check(target.isArray() && !target.isEmpty(), "替换新流程未交付真实规则目标集");
            return OutlineWorkflowApplication.integerList(target);
        }
        JsonNode mapping = documents.validateMapping(state.path("mapping"),
                workbooks.parse(files.read(job.payload().path("replacementPath").asText())),
                documents.episodeNumbers(store.get(job.sourceJobId()).result()));
        store.saveMapping(job, mapping);
        if (state.path("status").asText().equals("completed")) check(!OutlineWorkflowApplication.requiresReview(mapping), "替换规则存在未明确的对应集数");
        TreeSet<Integer> selected = new TreeSet<>();
        for (JsonNode row : mapping.path("rows")) if (row.path("type").asText().equals("rule"))
            row.path("episodes").forEach(episode -> selected.add(episode.asInt()));
        return List.copyOf(selected);
    }

    private JsonNode safePreview(OutlineJob job, JsonNode preview) {
        if (!preview.isObject() || !preview.path("episodes").isArray()) return null;
        ObjectNode result = mapper.createObjectNode().put("kind", job.kind()).put("title", job.payload().path("title").asText());
        List<Integer> allowed = job.kind().equals("original")
                ? OutlineWorkflowApplication.integerList(job.payload().path("expectedEpisodes"))
                : documents.episodeNumbers(store.get(job.sourceJobId()).result());
        ArrayNode rows = result.putArray("episodes");
        TreeSet<Integer> seen = new TreeSet<>();
        for (JsonNode row : preview.path("episodes")) {
            int episode = row.path("episode").asInt(-1);
            check(allowed.contains(episode) && seen.add(episode), "执行器预览包含无效集数");
            ObjectNode copy = rows.addObject().put("episode", episode);
            for (String field : List.of("summary", "synopsis", "content")) {
                check(row.path(field).isTextual() && !row.path(field).asText().isBlank()
                        && row.path(field).asText().length() <= 10000, "执行器预览字段无效");
                copy.put(field, row.path(field).asText());
            }
        }
        result.putArray("events"); result.putArray("characters"); result.putArray("notes");
        result.put("deliveryStage", "codex-processing");
        return result;
    }

    /** Validate the projection before the private lease; delivery receipts follow after attach. */
    private void bindInitialState(JsonNode request, JsonNode state, boolean privateLease) {
        if (privateLease && "completed".equals(state.path("status").asText()) && !state.has("result")) {
            bindIdentity(request, state);
            check(request.path("expectedRuntimeFingerprint").equals(state.path("runtimeFingerprint"))
                    && request.path("configVersion").equals(state.path("runtimeVersion")),
                    "原视频执行器代码或协议版本不匹配");
        } else {
            bindState(request, state);
        }
    }

    /** Progress responses retain previews but omit terminal delivery evidence. */
    private JsonNode fullTerminalState(JsonNode request, OutlineCodexClient selectedClient,
            JsonNode state, boolean privateLease) {
        if (privateLease && "completed".equals(state.path("status").asText()) && !state.has("result")) {
            bindIdentity(request, state);
            return selectedClient.get(state.path("runId").asText());
        }
        return state;
    }

    private void bindIdentity(JsonNode request, JsonNode state) {
        for (String key : List.of("jobId", "revision", "inputFingerprint"))
            check(state.path(key).equals(request.path(key)), "执行器响应不属于本次任务：" + key);
        check(OutlineCodexHashes.runId(request).equals(state.path("runId").asText()), "执行器持久任务编号与输入不一致");
    }

    private void bindState(JsonNode request, JsonNode state) {
        bindIdentity(request, state);
        OutlineCodexNativeVideoProfile.verifyRuntime(request, state);
    }

    static ObjectNode meaningfulState(JsonNode state) {
        if (!state.isObject()) return JsonNodeFactory.instance.objectNode();
        // Control polling must never copy terminal evidence into the SQL
        // checkpoint. The native runner keeps the complete immutable state;
        // the backend only needs the small identity/progress projection and
        // the receipt fields used by bounded review recovery. In particular,
        // priorRunHistory can grow to tens of megabytes and was previously
        // copied and stringified on every poll, causing concurrent heap OOMs.
        ObjectNode snapshot = JsonNodeFactory.instance.objectNode();
        state.fields().forEachRemaining(field -> {
            String name = field.getKey();
            if (Set.of("updatedAt", "result", "mapping", "preview", "sessions", "runtimeSources").contains(name)) return;
            if (name.equals("receipt") && field.getValue().isObject()) {
                ObjectNode receipt = JsonNodeFactory.instance.objectNode();
                field.getValue().fields().forEachRemaining(receiptField -> {
                    if (!receiptField.getKey().equals("priorRunHistory"))
                        receipt.set(receiptField.getKey(), receiptField.getValue().deepCopy());
                });
                snapshot.set(name, receipt);
                return;
            }
            snapshot.set(name, field.getValue().deepCopy());
        });
        return snapshot;
    }

    private String issue(JsonNode state) {
        JsonNode issues = state.path("issues");
        if (issues.isArray() && !issues.isEmpty()) {
            JsonNode issue = issues.get(0);
            if (issue.isTextual() && !issue.asText().isBlank()) return issue.asText();
            if (issue.isObject()) {
                for (String field : List.of("message", "detail", "error", "reason")) {
                    JsonNode value = issue.get(field);
                    if (value != null && value.isTextual() && !value.asText().isBlank()) return value.asText();
                }
            }
        }
        return "Codex 任务未能完成，检查点已保留";
    }

    private void check(boolean condition, String message) {
        if (!condition) throw new BusinessException(409, message);
    }
}
