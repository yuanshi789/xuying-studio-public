package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.List;
import java.util.function.Supplier;

/** 完整审校的输入/产出凭据；恢复相同输入时不能重新获得修订预算。 */
final class OutlineEpisodeReviewCheckpoints {
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowDocuments documents;

    OutlineEpisodeReviewCheckpoints(OutlineWorkflowFiles files, OutlineWorkflowStore store,
            OutlineWorkflowDocuments documents) {
        this.files = files;
        this.store = store;
        this.documents = documents;
    }

    OutlineWorkflowQuality.ReviewOutcome review(OutlineJob job, String baseKey, JsonNode seed, JsonNode material,
            Supplier<OutlineWorkflowQuality.ReviewOutcome> operation) {
        ObjectNode identity = JsonNodeFactory.instance.objectNode().put("baseKey", baseKey)
                .put("reviewRevision", job.payload().path("lengthRevision").asInt(0))
                .put("rules", OutlineWorkflowQuality.REVIEW_RULES_VERSION)
                .put("finishRules", OutlineWorkflowQuality.EXPRESSION_FINISH_RULES_VERSION)
                .put("seed", digest(seed)).put("material", digest(material));
        String reference = job.id() + "/episode-review-" + digest(identity) + ".json";
        JsonNode saved = files.json(reference);
        if (saved != null) {
            if (!saved.path("identity").equals(identity)) throw invalid();
            return validate(saved.path("receipt"), material);
        }
        var outcome = operation.get();
        ObjectNode receipt = receipt(outcome, material);
        validate(receipt, material);
        ObjectNode envelope = JsonNodeFactory.instance.objectNode();
        envelope.set("identity", identity);
        envelope.set("receipt", receipt);
        store.saveMediaCheckpoint(job, () -> files.writeJson(reference, envelope));
        return outcome;
    }

    /** 保存完成稿时附上同一真实审查结果；只排除写入器添加的元数据，正文和告警均参与绑定。 */
    static ObjectNode receipt(OutlineWorkflowQuality.ReviewOutcome outcome, JsonNode material) {
        ObjectNode receipt = JsonNodeFactory.instance.objectNode().put("version", 1)
                .put("material", digest(material));
        JsonNode draft = content(outcome.draft());
        receipt.set("draft", draft);
        receipt.set("factualReview", outcome.factualReview());
        receipt.put("integrity", digest(draft) + ":" + digest(outcome.factualReview()));
        return receipt;
    }

    OutlineWorkflowQuality.ReviewOutcome restored(JsonNode receipt, JsonNode result, JsonNode material) {
        var outcome = validate(receipt, material);
        if (!content(result).equals(outcome.draft())) throw invalid();
        return new OutlineWorkflowQuality.ReviewOutcome(result, outcome.factualReview());
    }

    private OutlineWorkflowQuality.ReviewOutcome validate(JsonNode receipt, JsonNode material) {
        JsonNode draft = receipt.path("draft");
        JsonNode factual = receipt.path("factualReview");
        if (receipt.path("version").asInt() != 1 || !receipt.path("material").asText().equals(digest(material))
                || !receipt.path("integrity").asText().equals(digest(draft) + ":" + digest(factual))) throw invalid();
        int episode = material.path("episode").asInt();
        documents.validateResult(draft, List.of(episode), "original");
        OutlineWorkflowQuality.validateReview(factual, episode);
        OutlineQualityIssueGrounding.validate(factual, draft);
        return new OutlineWorkflowQuality.ReviewOutcome(draft, factual);
    }

    private static ObjectNode content(JsonNode draft) {
        ObjectNode copy = draft.deepCopy();
        copy.remove(List.of("originalCheckpoint", "dependencyFingerprint", "generationCheckpoint", "verifiedStateFingerprint"));
        return copy;
    }

    private static String digest(JsonNode value) {
        return OutlineWorkflowCheckpoints.key("receipt", value);
    }

    private static BusinessException invalid() {
        return new BusinessException(500, "分集审校凭据与稿件或证据不一致，已保留原文件");
    }
}
