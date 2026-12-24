package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;

/** 从汇总前的分集指纹还原末次审校稿，绝不把合并后的全剧事件、人物倒灌到单集。 */
final class OutlineProjectVideoResume {
    private OutlineProjectVideoResume() { }

    static ObjectNode restore(OutlineJob job, int episode, String inputKey, String configuration,
            OutlineWorkflowStore store, OutlineWorkflowDocuments documents) {
        JsonNode prior = job.result();
        int revision = job.payload().path("lengthRevision").asInt(0);
        if (prior == null || revision < 1 || !exactInt(job.payload().path("lengthRevision"), revision)
                || !exactInt(prior.path("rejectedReviewRevision"), revision - 1)
                || !OutlineProjectVideoExtraction.ENGINE.equals(prior.path("projectVideoEngine").asText())
                || !OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION.equals(prior.path("rulesVersion").asText())
                || !OutlineWorkflowQuality.REVIEW_RULES_VERSION.equals(prior.path("qualityRules").asText())
                || !exactInt(prior.path("wordTolerancePercent"), job.payload().path("tolerancePercent").asInt(10))
                || prior.has("reviewConfiguration") && !configuration.equals(prior.path("reviewConfiguration").asText()))
            throw invalid(episode);
        // inputKey 由已重验的原片 SHA、集号、模型配置、媒体证据计算。只读已存在的初稿，禁止在恢复时重新生成。
        var initial = store.step(job.id(), inputKey);
        if (initial == null || !"completed".equals(initial.status()) || initial.result() == null) throw invalid(episode);
        String expected = prior.path("originalCheckpoints").path(Integer.toString(episode)).asText();
        ObjectNode original = (ObjectNode) documents.validateResult(initial.result(), List.of(episode), "original");
        ObjectNode restored = verifiedPart(original, prior, episode, expected);
        if (restored != null) return restored;

        // 旧收据无前件 ID，数据库时间也可能相同。只从本次输入的初稿向前推导，
        // 不以任意历史稿作起点；每份收据至多加入一次，重复稿或环不会触发无限重放。
        int tolerance = prior.path("wordTolerancePercent").intValue();
        var pending = new ArrayList<>(store.completedEpisodeEdits(job.id(), episode));
        var parents = new ArrayDeque<ObjectNode>();
        var seen = new HashSet<ObjectNode>();
        parents.add(original);
        seen.add(original);
        while (!parents.isEmpty() && !pending.isEmpty()) {
            ObjectNode before = parents.remove();
            var iterator = pending.iterator();
            while (iterator.hasNext()) {
                JsonNode receipt = iterator.next();
                if (!OutlineProjectVideoEditCheck.reproduces(receipt, before, episode, tolerance)) continue;
                iterator.remove();
                ObjectNode edited = (ObjectNode) receipt.get("draft");
                ObjectNode normalized = (ObjectNode) documents.validateResult(edited, List.of(episode), "original");
                restored = verifiedPart(normalized, prior, episode, expected);
                if (restored != null) return restored;
                // 同轮编辑继续使用原稿；跨轮恢复则先经过正式分集规范化。
                if (seen.add(edited)) parents.add(edited);
                if (seen.add(normalized)) parents.add(normalized);
            }
        }
        throw invalid(episode);
    }

    private static boolean exactInt(JsonNode value, int expected) {
        return value.isIntegralNumber() && value.canConvertToInt() && value.intValue() == expected;
    }

    private static ObjectNode verifiedPart(ObjectNode draft, JsonNode prior, int episode, String expected) {
        ObjectNode part = draft.deepCopy();
        ArrayNode issues = part.putArray("qualityIssues");
        ArrayNode warnings = part.putArray("qualityWarnings");
        for (JsonNode issue : prior.path("qualityIssues")) {
            if (!exactInt(issue.path("episode"), episode)) continue;
            issues.add(issue.deepCopy());
            warnings.add(issue.path("warningText").asText());
        }
        if (!expected.equals(OutlineCodexHashes.json(part))) return null;
        for (JsonNode row : prior.path("episodes")) if (row.equals(part.path("episodes").path(0))) return part;
        return null;
    }

    private static BusinessException invalid(int episode) {
        return new BusinessException(409, "第" + episode + "集原片、模型配置或修订稿与上次审校不符，已保留阶段稿，请核对后重新提取");
    }
}
