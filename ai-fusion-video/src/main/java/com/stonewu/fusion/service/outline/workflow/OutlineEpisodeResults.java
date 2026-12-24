package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.List;

/** 逐集完整完成稿，不从汇总核心表反推；各审校轮次单独存档，旧稿和媒体文件均保留。 */
final class OutlineEpisodeResults {
    private static final int SCHEMA_VERSION = 1;
    private static final String CORE_GUARD_RULES_VERSION = "episode-core-guard-v2";
    private static final String PREVIOUS_CORE_GUARD_RULES_VERSION = "episode-core-guard-v1";
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowDocuments documents;

    OutlineEpisodeResults(OutlineWorkflowFiles files, OutlineWorkflowStore store, OutlineWorkflowDocuments documents) {
        this.files = files;
        this.store = store;
        this.documents = documents;
    }

    static ObjectNode identity(OutlineJob job, int episode, String originalKey, String configuration) {
        if (configuration == null || configuration.isBlank()) throw new IllegalArgumentException("Missing model/skill fingerprint");
        ObjectNode value = JsonNodeFactory.instance.objectNode().put("episode", episode).put("originalKey", originalKey)
                .put("tolerancePercent", job.payload().path("tolerancePercent").asInt(10))
                .put("qualityRules", OutlineWorkflowQuality.REVIEW_RULES_VERSION).put("configuration", configuration)
                .put("textEditRules", OutlineQualityTextEdits.VERSION);
        // ID使用十进制文本：JSON回读会将小Long变成IntNode，不能让节点实现类型改变缓存身份。
        if (job.modelId() == null) value.putNull("modelId"); else value.put("modelId", job.modelId().toString());
        return value;
    }

    Saved load(OutlineJob job, ObjectNode identity) {
        Saved current = loadIdentity(job, identity);
        if (current != null) return current;
        // 明确兼容上一版完整稿：仅作为本轮修订起点，不能绕过新规则或退回未修正初稿。
        if (!identity.path("textEditRules").asText().equals(OutlineQualityTextEdits.VERSION)) return null;
        ObjectNode previousIdentity = identity.deepCopy();
        previousIdentity.remove("textEditRules");
        Saved previous = loadIdentity(job, previousIdentity);
        return previous == null ? null : new Saved(previous.result(), false, false);
    }

    private Saved loadIdentity(OutlineJob job, ObjectNode identity) {
        int current = revision(job);
        for (int revision = current; revision >= 0; revision--) {
            JsonNode saved = files.json(reference(job, identity, revision));
            boolean currentEvidenceQuestionRules = saved != null;
            if (saved == null) saved = files.json(priorEvidenceReference(job, identity, revision));
            boolean currentCoreGuardRules = saved != null;
            // v1完整稿仍是修订起点；新增分集编排规则只重审命中的旧稿，不退回模型初稿。
            if (saved == null) saved = files.json(previousGuardReference(job, identity, revision));
            boolean hasCoreGuardRules = saved != null;
            if (saved == null) saved = files.json(expressionReference(job, identity, revision));
            boolean currentFinishRules = saved != null;
            if (saved == null) saved = files.json(legacyReference(job, identity, revision));
            if (saved == null) continue;
            if (!saved.isObject() || !saved.path("schemaVersion").isIntegralNumber() || !saved.path("schemaVersion").canConvertToInt()
                    || saved.path("schemaVersion").asInt(-1) != SCHEMA_VERSION
                    || !saved.path("identity").equals(identity) || !saved.path("reviewRevision").isIntegralNumber()
                    || !saved.path("reviewRevision").canConvertToInt() || saved.path("reviewRevision").asInt(-1) != revision
                    || currentEvidenceQuestionRules && !saved.path("evidenceQuestionRules").asText()
                            .equals(OutlineEvidenceQuestionReview.RULES_VERSION)
                    || currentFinishRules && !saved.path("expressionFinishRules").asText()
                            .equals(OutlineWorkflowQuality.EXPRESSION_FINISH_RULES_VERSION)
                    || hasCoreGuardRules && !saved.path("episodeCoreGuardRules").asText().equals(
                            currentCoreGuardRules ? CORE_GUARD_RULES_VERSION : PREVIOUS_CORE_GUARD_RULES_VERSION))
                throw new BusinessException(500, "逐集完成稿检查点身份不一致，已保留原文件");
            JsonNode result = validate(saved.path("result"), identity);
            // 只检查旧稿的实际核心字段；命中新规则时从完整保存稿重审，不能丢掉已有修正退回初稿。
            // 当前guard版本的完成稿仍受原有轮次预算约束，停止后恢复不能再次获得修订轮次。
            if (!currentCoreGuardRules && !OutlineWorkflowQuality.withCoreAuditIssues(
                    JsonNodeFactory.instance.objectNode(), result).path("issues").isEmpty())
                return new Saved(result, false, false);
            // 升级仅重新核对有事实告警的旧完整稿；已合格集不重识别/生成，当前版本告警稿不续预算。
            if (!currentEvidenceQuestionRules && OutlineWorkflowQuality.hasFactualIssues(result.path("qualityIssues")))
                return new Saved(result, false, false);
            boolean passed = OutlineWorkflowWorker.qualityWarnings(result).isEmpty()
                    && OutlineWorkflowWorker.lengthWarnings(result, identity.path("tolerancePercent").asInt()).isEmpty();
            // 已通过旧稿仍复用。仅首轮旧告警稿可从原初稿重放旧审校缓存再收尾；
            // 后续旧轮次的起稿包含用户之前接受的修正，缺少该轮种子时不能退回原初稿。
            return new Saved(result, passed || revision == current && (currentFinishRules || revision > 0),
                    !passed && revision == 0 && current == 0 && !currentFinishRules,
                    saved.has("reviewReceipt") ? saved.path("reviewReceipt").deepCopy() : null);
        }
        return null;
    }

    JsonNode save(OutlineJob job, ObjectNode identity, JsonNode result) {
        return save(job, identity, result, null);
    }

    JsonNode save(OutlineJob job, ObjectNode identity, JsonNode result, JsonNode reviewReceipt) {
        JsonNode checked = validate(result, identity);
        ObjectNode saved = JsonNodeFactory.instance.objectNode().put("schemaVersion", SCHEMA_VERSION)
                .put("reviewRevision", revision(job))
                .put("expressionFinishRules", OutlineWorkflowQuality.EXPRESSION_FINISH_RULES_VERSION)
                .put("episodeCoreGuardRules", CORE_GUARD_RULES_VERSION)
                .put("evidenceQuestionRules", OutlineEvidenceQuestionReview.RULES_VERSION);
        saved.set("identity", identity.deepCopy());
        saved.set("result", checked.deepCopy());
        if (reviewReceipt != null) saved.set("reviewReceipt", reviewReceipt.deepCopy());
        store.saveMediaCheckpoint(job, () -> files.writeJson(reference(job, identity, revision(job)), saved));
        return checked;
    }

    private JsonNode validate(JsonNode result, ObjectNode identity) {
        documents.validateResult(result, List.of(identity.path("episode").asInt()), "original");
        OutlineWorkflowWorker.qualityWarnings(result);
        if (!result.path("originalCheckpoint").isTextual()
                || !result.path("originalCheckpoint").asText().equals(identity.path("originalKey").asText()))
            throw new BusinessException(500, "逐集完成稿与原稿检查点不一致，已保留原文件");
        return result.deepCopy();
    }

    static String reference(OutlineJob job, ObjectNode identity, int revision) {
        String original = priorEvidenceReference(job, identity, revision);
        return original.substring(0, original.length() - ".json".length()) + "-"
                + OutlineEvidenceQuestionReview.RULES_VERSION + ".json";
    }

    static String priorEvidenceReference(OutlineJob job, ObjectNode identity, int revision) {
        return guardReference(job, identity, revision, CORE_GUARD_RULES_VERSION);
    }

    static String previousGuardReference(OutlineJob job, ObjectNode identity, int revision) {
        return guardReference(job, identity, revision, PREVIOUS_CORE_GUARD_RULES_VERSION);
    }

    private static String guardReference(OutlineJob job, ObjectNode identity, int revision, String rulesVersion) {
        String original = expressionReference(job, identity, revision);
        return original.substring(0, original.length() - ".json".length()) + "-" + rulesVersion + ".json";
    }

    static String expressionReference(OutlineJob job, ObjectNode identity, int revision) {
        String original = legacyReference(job, identity, revision);
        return original.substring(0, original.length() - ".json".length()) + "-"
                + OutlineWorkflowQuality.EXPRESSION_FINISH_RULES_VERSION + ".json";
    }

    static String legacyReference(OutlineJob job, ObjectNode identity, int revision) {
        return job.id() + "/episode-final-" + identity.path("episode").asInt() + "-"
                + OutlineWorkflowCheckpoints.fingerprint(identity.toString()) + "-r" + revision + ".json";
    }

    private static int revision(OutlineJob job) {
        int revision = job.payload().path("lengthRevision").asInt(0);
        if (revision < 0) throw new BusinessException(500, "无效的大纲审校轮次");
        return revision;
    }

    /** reusable表示当前审校轮次无需再次处理；warning稿在用户开启下一轮时成为完整修正起点。 */
    record Saved(JsonNode result, boolean reusable, boolean resumeOriginalReview, JsonNode reviewReceipt) {
        Saved(JsonNode result, boolean reusable, boolean resumeOriginalReview) {
            this(result, reusable, resumeOriginalReview, null);
        }
    }
}
