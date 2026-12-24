package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.HashSet;
import java.util.Set;
import java.util.TreeSet;

/** 替换生成后独审，内容/字数合并修订；至多两轮，未经复检的稿件不能交付。 */
@Component
@RequiredArgsConstructor
public class OutlineReplacementQuality {
    public static final String VERSION = "replacement-quality-v1";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private final OutlineWorkflowModelRunner models;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkflowStore store;

    public JsonNode review(OutlineJob job, JsonNode draft, JsonNode inputs, List<Integer> episodes, boolean coreOnly) {
        int tolerance = job.payload().path("tolerancePercent").asInt(10);
        JsonNode current = documents.validateResult(draft, episodes, "replacement");
        ObjectNode context = inputs.deepCopy();
        context.put("rulesVersion", VERSION).put("tolerancePercent", tolerance).put("coreOnly", coreOnly)
                .put("revision", job.payload().path("revision").asInt(0)).put("lengthRevision", job.payload().path("lengthRevision").asInt(0));
        ArrayNode expected = context.putArray("expectedEpisodes");
        episodes.forEach(expected::add);
        JsonNode certificates = JSON.nullNode();
        if (coreOnly) {
            certificates = episodeCertificates(context.path("approvedParts"), current);
            context.remove("approvedParts");
            context.set("approvedEpisodes", current.path("episodes").deepCopy());
            context.put("episodeReceiptsSha256", hash(certificates));
        }
        JsonNode previous = JSON.nullNode();
        ArrayNode stages = JSON.arrayNode();
        for (int round = 0; round <= 2; round++) {
            store.requireRunning(job);
            store.progress(job, coreOnly ? "核对替换后的核心事件与人物" : "核对第" + episodes.getFirst() + "集替换规则与原文事实");
            JsonNode before = current;
            String reviewKey = key(coreOnly ? "final-review" : "review", context, before, previous);
            String prompt = OutlineReplacementPrompts.review(before, context, episodes, tolerance, coreOnly, previous);
            JsonNode review = models.run(job, reviewKey, prompt, List.of(),
                    value -> OutlineReplacementReviewContract.validate(value, before, context, episodes, tolerance, coreOnly),
                    value -> validateSavedReview(value, before, context, episodes, tolerance, coreOnly));
            stages.addObject().put("round", round).put("draftSha256", hash(before)).put("reviewKey", reviewKey)
                    .put("reviewSha256", hash(review)).put("passed", review.path("passed").asBoolean());
            if (review.path("passed").asBoolean() || round == 2 || OutlineReplacementReviewContract.repairFields(review).contains("/mapping")
                    || coreOnly && !OutlineReplacementReviewContract.lengthIssues(before, tolerance).isEmpty())
                return receipt(before, context, review, stages, coreOnly, round, certificates);
            store.requireRunning(job);
            store.progress(job, (coreOnly ? "修订替换核心表" : "修订第" + episodes.getFirst() + "集替换内容") + "（" + (round + 1) + "/2）");
            String repairKey = key(coreOnly ? "final-repair" : "repair", context, before, review);
            current = models.run(job, repairKey, OutlineReplacementPrompts.repair(before, context, review, tolerance, coreOnly), List.of(),
                    value -> OutlineReplacementReviewContract.merge(value, before, review, episodes, documents),
                    value -> OutlineReplacementReviewContract.validateRepairCheckpoint(value, before, review, episodes, documents));
            previous = review;
        }
        throw new IllegalStateException("Unreachable replacement review state");
    }

    /** 完成检查点含程序追加的字数问题；回放时先重建模型审查部分，再独立重算字数。 */
    private JsonNode validateSavedReview(JsonNode saved, JsonNode draft, JsonNode context,
            List<Integer> episodes, int tolerance, boolean coreOnly) {
        ObjectNode raw = saved.deepCopy();
        ArrayNode issues = JSON.arrayNode();
        for (JsonNode issue : saved.path("issues"))
            if (!(issue.path("code").asText().equals("length") && issue.path("references").isArray() && issue.path("references").isEmpty()))
                issues.add(issue);
        raw.set("issues", issues);
        raw.put("passed", issues.isEmpty());
        JsonNode verified = OutlineReplacementReviewContract.validate(raw, draft, context, episodes, tolerance, coreOnly);
        if (!verified.equals(saved)) throw new BusinessException(502, "替换审校检查点与本轮原文、规则或字数不一致");
        return verified;
    }

    private JsonNode receipt(JsonNode draft, JsonNode context, JsonNode review, ArrayNode stages, boolean coreOnly, int rounds, JsonNode certificates) {
        ObjectNode result = draft.deepCopy();
        ObjectNode receipt = result.putObject("replacementReviewReceipt").put("version", VERSION).put("scope", coreOnly ? "final-core" : "episode")
                .put("contextSha256", hash(context)).put("sourceSha256", hash(context.path("source")))
                .put("replacementRowsSha256", hash(context.path("replacementRows"))).put("mappingSha256", hash(context.path("mapping")))
                .put("draftSha256", hash(draft)).put("reviewSha256", hash(review)).put("passed", review.path("passed").asBoolean())
                .put("repairRounds", rounds).put("tolerancePercent", context.path("tolerancePercent").asInt());
        receipt.set("expectedEpisodes", context.path("expectedEpisodes").deepCopy());
        receipt.set("stages", stages.deepCopy()); receipt.set("review", review.deepCopy());
        if (coreOnly) {
            receipt.put("episodeReceiptsSha256", hash(certificates));
            result.set("replacementEpisodeReceipts", certificates.deepCopy());
        }
        ArrayNode warnings = result.putArray("qualityWarnings");
        for (JsonNode issue : review.path("issues")) warnings.add(issue.path("field").asText() + "：" + issue.path("detail").asText());
        result.set("qualityIssues", review.path("issues").deepCopy());
        return result;
    }

    public static boolean passed(JsonNode result, boolean finalCore) {
        JsonNode receipt = result.path("replacementReviewReceipt");
        if (!receipt.path("version").asText().equals(VERSION) || !receipt.path("passed").asBoolean()
                || !receipt.path("scope").asText().equals(finalCore ? "final-core" : "episode")) return false;
        if (!result.isObject()) return false;
        if (finalCore && !validEpisodeCertificates(result.path("replacementEpisodeReceipts"), result, receipt)) return false;
        ObjectNode draft = plain(result);
        return hash(draft).equals(receipt.path("draftSha256").asText())
                && hash(receipt.path("review")).equals(receipt.path("reviewSha256").asText())
                && receipt.path("review").path("passed").asBoolean() && receipt.path("review").path("issues").isEmpty()
                && OutlineReplacementReviewContract.lengthIssues(draft, receipt.path("tolerancePercent").asInt()).isEmpty();
    }

    private static ObjectNode plain(JsonNode result) {
        ObjectNode draft = result.deepCopy();
        draft.remove(List.of("replacementReviewReceipt", "replacementEpisodeReceipts", "qualityWarnings", "qualityIssues"));
        return draft;
    }

    private static ArrayNode episodeCertificates(JsonNode parts, JsonNode current) {
        if (!parts.isArray() || parts.size() != current.path("episodes").size())
            throw new BusinessException(502, "核心终审缺少完整的逐集替换审校凭证");
        ArrayNode certificates = JSON.arrayNode();
        for (JsonNode part : parts) {
            if (!passed(part, false) || part.path("episodes").size() != 1)
                throw new BusinessException(502, "尚未独审通过的替换稿不能进入核心终审");
            ObjectNode certificate = certificates.addObject();
            certificate.set("draft", plain(part));
            certificate.set("receipt", part.path("replacementReviewReceipt").deepCopy());
        }
        ObjectNode receipt = JSON.objectNode().put("episodeReceiptsSha256", hash(certificates));
        if (!validEpisodeCertificates(certificates, current, receipt))
            throw new BusinessException(502, "核心汇总改动了已审逐集正文或集数");
        return certificates;
    }

    private static boolean validEpisodeCertificates(JsonNode certificates, JsonNode current, JsonNode receipt) {
        if (!certificates.isArray() || certificates.size() != current.path("episodes").size()
                || !hash(certificates).equals(receipt.path("episodeReceiptsSha256").asText())) return false;
        Set<Integer> checked = new HashSet<>();
        for (JsonNode certificate : certificates) {
            if (!certificate.path("draft").isObject()) return false;
            ObjectNode part = certificate.path("draft").deepCopy();
            part.set("replacementReviewReceipt", certificate.path("receipt").deepCopy());
            if (!passed(part, false) || part.path("episodes").size() != 1) return false;
            JsonNode row = part.path("episodes").get(0);
            if (!checked.add(row.path("episode").asInt())) return false;
            boolean found = false;
            for (JsonNode actual : current.path("episodes")) if (actual.equals(row)) found = true;
            if (!found) return false;
        }
        return true;
    }

    public static String key(String stage, JsonNode... values) {
        ObjectNode material = JSON.objectNode().put("rulesVersion", VERSION);
        ArrayNode inputs = material.putArray("inputs");
        for (JsonNode value : values) inputs.add(canonical(value));
        return "replacement-" + stage + "-" + hash(material).substring(0, 32);
    }

    static String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(canonical(value).toString()); }

    private static JsonNode canonical(JsonNode value) {
        if (value == null || value.isNull()) return JSON.nullNode();
        if (value.isObject()) {
            ObjectNode result = JSON.objectNode(); TreeSet<String> keys = new TreeSet<>();
            value.fieldNames().forEachRemaining(keys::add);
            for (String key : keys) result.set(key, canonical(value.get(key)));
            return result;
        }
        if (value.isArray()) { ArrayNode result = JSON.arrayNode(); value.forEach(item -> result.add(canonical(item))); return result; }
        return value.deepCopy();
    }
}
