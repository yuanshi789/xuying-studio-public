package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.stereotype.Component;

import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 独立于代理和 Python 的发布门禁；完成状态不能代替真实字段、净字数和阶段凭证。 */
@Component
public class OutlineCodexDeliveryGate {
    private static final Map<String, Integer> TARGETS = Map.of("summary", 50, "synopsis", 200, "content", 500);
    private final OutlineWorkflowDocuments documents;
    public OutlineCodexDeliveryGate(OutlineWorkflowDocuments documents) { this.documents = documents; }

    public JsonNode validate(OutlineJob job, JsonNode request, JsonNode state, List<Integer> expected) {
        check(state.path("status").asText().equals("completed") && state.path("quiescent").asBoolean(), "执行器尚未确认全部工具退出");
        JsonNode result = state.path("result"), receipt = state.path("receipt");
        check(result.path("title").asText().equals(request.path("title").asText()), "剧名与本次任务不一致");
        check(receipt.isObject() && receipt.path("passed").asBoolean(), "缺少有效交付凭证");
        for (String key : List.of("jobId", "revision", "inputFingerprint", "model", "effort"))
            check(receipt.path(key).equals(request.path(key)), "交付凭证与本次任务不一致：" + key);
        check(receipt.path("engine").asText().equals("codex-v1"), "执行引擎凭证不一致");
        check(receipt.path("configVersion").asText().equals(request.path("configVersion").asText()), "技能配置版本不一致");
        check(receipt.path("templateSha256").asText().equals(request.path("input").path("template").path("sha256").asText()), "模板凭证不一致");
        check(receipt.path("expectedEpisodes").isArray() && OutlineWorkflowApplication.integerList(receipt.path("expectedEpisodes")).equals(expected), "凭证集数与明确选定范围不一致");
        JsonNode normalized = documents.validateResult(result, expected, job.kind());
        check(normalized.equals(result), "结果包含非约定字段或未经规范化的结构");
        check(!result.path("events").isEmpty() && !result.path("characters").isEmpty(), "核心事件或核心人物尚未完成");
        check(OutlineCodexHashes.json(result).equals(receipt.path("resultSha256").asText()), "成稿内容与审核凭证不一致");
        JsonNode passes = receipt.path("bodyPasses");
        check(passes.isArray() && passes.size() == expected.size(), "正文审核凭证不完整");
        Set<Integer> seen = new HashSet<>();
        long lastBodySequence = 0;
        int tolerance = job.payload().path("tolerancePercent").asInt(10);
        for (JsonNode pass : passes) {
            int episode = pass.path("episode").asInt(-1);
            check(expected.contains(episode) && seen.add(episode), "正文凭证集数重复或越界");
            JsonNode body = null;
            for (JsonNode row : result.path("episodes")) if (row.path("episode").asInt() == episode) body = row;
            check(body != null && pass.path("passed").asBoolean() && !pass.path("reviewSession").asText().isBlank(), "正文缺少审核会话");
            String reviewSession = pass.path("reviewSession").asText();
            check(!pass.path("writerSession").asText().isBlank() && !reviewSession.equals(pass.path("writerSession").asText()), "正文作者与独审未隔离");
            check(pass.path("repairSessions").isArray(), "正文缺少修订会话凭证");
            for (JsonNode repair : pass.path("repairSessions")) check(!reviewSession.equals(repair.asText()), "正文修订与独审未隔离");
            check(pass.path("reviewSha256").asText().matches("[a-f0-9]{64}"), "正文缺少审核内容指纹");
            check(OutlineCodexHashes.json(body).equals(pass.path("bodySha256").asText()), "第" + episode + "集正文在审核后发生变化");
            for (var target : TARGETS.entrySet()) {
                long actual = OutlineWorkflowLengthRepair.count(body.path(target.getKey()).asText());
                check(actual >= OutlineWorkflowLengthRepair.minimum(target.getValue(), tolerance)
                        && actual <= OutlineWorkflowLengthRepair.maximum(target.getValue(), tolerance), "第" + episode + "集" + target.getKey() + "净字数不达标：" + actual);
                check(pass.path("counts").path(target.getKey()).isIntegralNumber()
                        && pass.path("counts").path(target.getKey()).asLong() == actual, "正文净字统计凭证不一致");
            }
            long sequence = pass.path("sequence").asLong(-1);
            check(sequence > 0, "正文审核顺序凭证无效");
            lastBodySequence = Math.max(lastBodySequence, sequence);
        }
        String bodySetHash = OutlineCodexHashes.json(result.path("episodes"));
        JsonNode core = receipt.path("coreTables");
        check(bodySetHash.equals(receipt.path("bodySetSha256").asText()) && bodySetHash.equals(core.path("bodySetSha256").asText()), "核心表依赖的正文版本不一致");
        check(core.path("startedAfterBodiesPassed").asBoolean() && core.path("reviewPassed").asBoolean()
                && core.path("bodyPassSequence").asLong(-1) == lastBodySequence
                && core.path("startSequence").asLong(-1) > lastBodySequence, "核心表必须在全部正文通过后生成并核对");
        ObjectNode coreResult = ((ObjectNode) result).deepCopy();
        coreResult.remove(List.of("kind", "title", "episodes"));
        check(core.path("resultSha256").asText().equals(OutlineCodexHashes.json(coreResult)), "核心表与最终成稿凭证不一致");
        check(!core.path("authorSession").asText().isBlank() && !core.path("reviewSession").asText().isBlank()
                && !core.path("authorSession").asText().equals(core.path("reviewSession").asText())
                && core.path("reviewSha256").asText().matches("[a-f0-9]{64}"), "核心表缺少独立审核会话凭证");
        return normalized;
    }

    private void check(boolean condition, String message) {
        if (!condition) throw new BusinessException(422, "Codex 交付核验未通过：" + message);
    }
}
