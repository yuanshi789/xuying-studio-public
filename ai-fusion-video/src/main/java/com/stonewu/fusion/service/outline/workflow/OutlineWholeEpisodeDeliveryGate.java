package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/** 逐集凭证与实际正文均通过后，才能进入全剧事件、人物归并和文件交付。 */
final class OutlineWholeEpisodeDeliveryGate {
    static final String VERSION = "whole-delivery-gate-v3";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final List<String> FIELDS = List.of("summary", "synopsis", "content");
    private static final List<String> LABELS = List.of("剧情简介", "剧情梗概", "本集内容");

    private OutlineWholeEpisodeDeliveryGate() { }

    static Assessment inspect(List<JsonNode> parts, List<Integer> expected, int tolerance, String configuration) {
        List<String> warnings = new ArrayList<>();
        ObjectNode checks = JSON.objectNode();
        Set<Integer> seen = new HashSet<>();
        for (JsonNode part : parts) {
            JsonNode rows = part.path("episodes");
            int episode = rows.path(0).path("episode").asInt();
            if (!rows.isArray() || rows.size() != 1 || !rows.path(0).path("episode").isIntegralNumber()
                    || !expected.contains(episode) || !seen.add(episode)) {
                warnings.add("分集稿包含缺失、重复或不属于本任务的集号，暂不能归并全剧");
                continue;
            }
            ObjectNode check = checks.putObject(String.valueOf(episode));
            ArrayNode issues = check.putArray("issues");
            ObjectNode lengths = OutlineWholeEpisodeContract.lengths(part, tolerance);
            check.set("lengthChecks", lengths);
            for (int index = 0; index < FIELDS.size(); index++) {
                JsonNode length = lengths.path(FIELDS.get(index));
                if (!length.path("passed").asBoolean()) issues.add(LABELS.get(index) + "为" + length.path("count").asLong()
                        + "字，要求" + length.path("minimum").asLong() + "–" + length.path("maximum").asLong() + "字");
            }
            JsonNode receipt = part.path("wholeReviewReceipt");
            String draftHash = hash(contentOnly(part));
            if (!receipt.path("version").asText().equals(OutlineWholeEpisodeContract.VERSION)
                    || receipt.path("episode").asInt() != episode
                    || !receipt.path("configuration").asText().equals(configuration)
                    || !receipt.path("draftSha256").asText().equals(draftHash)
                    || !receipt.path("sourceSha256").asText().matches("[0-9a-f]{64}"))
                issues.add("独立审校凭证与当前正文或配置不一致");
            if (!receipt.path("passed").isBoolean() || !receipt.path("passed").asBoolean()
                    || !receipt.path("independentRawMaterialReview").isBoolean()
                    || !receipt.path("independentRawMaterialReview").asBoolean())
                issues.add("原片独立审校尚未通过");
            JsonNode stages = receipt.path("stages");
            JsonNode last = stages.path(stages.size() - 1);
            if (!stages.isArray() || stages.isEmpty() || !last.path("passed").asBoolean()
                    || !last.path("draftSha256").asText().equals(draftHash)
                    || !receipt.path("reviewSha256").asText().matches("[0-9a-f]{64}")
                    || !last.path("reviewSha256").equals(receipt.path("reviewSha256"))
                    || !receipt.path("lengthChecks").toString().equals(lengths.toString()))
                issues.add("最终审校记录未通过或与当前正文不一致");
            if (!OutlineWholeEpisodeIdentities.certified(part)) issues.add("人物身份与姓名归属未取得有效核对凭证");
            if (!understandingPassed(receipt)) issues.add("人物、旁白和回忆归属的逐项复核未完整通过");
            if (!narrativePassed(part, receipt)) issues.add("三档正文的逐集因果审校未完整通过");
            JsonNode qualityWarnings = part.path("qualityWarnings");
            if (!qualityWarnings.isArray()) issues.add("缺少质量检查结果");
            else for (JsonNode warning : qualityWarnings)
                issues.add(warning.isTextual() && !warning.asText().isBlank() ? warning.asText() : "质量问题记录无效");
            check.put("passed", issues.isEmpty());
            for (JsonNode issue : issues) warnings.add(issue.asText().startsWith("第" + episode + "集")
                    ? issue.asText() : "第" + episode + "集：" + issue.asText());
        }
        for (int episode : expected) if (!seen.contains(episode)) warnings.add("第" + episode + "集尚无可核对的完整分集稿");
        return new Assessment(List.copyOf(new LinkedHashSet<>(warnings)), checks);
    }

    private static boolean understandingPassed(JsonNode receipt) {
        // 旧任务已保存的检查点没有前置归属协议；新协议的任何残缺部分均不能按旧稿放行。
        if (!receipt.has("understanding") && !receipt.has("understandingPolicy") && !receipt.has("understandingChecks")
                && !receipt.has("understandingSha256") && !receipt.has("understandingChecksSha256")) return true;
        JsonNode understanding = receipt.path("understanding"), units = understanding.path("units");
        String protocol = OutlineWholeEpisodeUnderstanding.VERSION;
        if (receipt.has("understandingPolicy") && !receipt.path("understandingPolicy").asText().equals(protocol)
                || !understanding.path("protocol").asText().equals(protocol)
                || !understanding.path("episode").isIntegralNumber()
                || understanding.path("episode").asInt() != receipt.path("episode").asInt()
                || !understanding.path("evidenceRequests").isArray() || !understanding.path("evidenceRequests").isEmpty()
                || !units.isArray() || units.isEmpty() || units.size() > 12) return false;
        Set<Integer> expected = new HashSet<>();
        for (JsonNode unit : units) {
            JsonNode id = unit.path("id");
            if (!id.isIntegralNumber() || !id.canConvertToInt() || id.asInt() < 1 || !expected.add(id.asInt())
                    || !unit.path("status").asText().equals("supported")) return false;
        }
        JsonNode checks = receipt.path("understandingChecks");
        if (!checks.isArray() || checks.size() != expected.size()) return false;
        Set<Integer> covered = new HashSet<>();
        for (JsonNode check : checks) {
            JsonNode id = check.path("unitId"), issue = check.path("issueIndex");
            if (!id.isIntegralNumber() || !id.canConvertToInt() || !expected.contains(id.asInt()) || !covered.add(id.asInt())
                    || !check.path("status").asText().equals("supported")
                    || !issue.isIntegralNumber() || !issue.canConvertToInt() || issue.asInt() != -1
                    || !check.path("evidence").isTextual() || check.path("evidence").asText().isBlank()) return false;
        }
        try {
            OutlineWholeEpisodeAttributionScope.validatePersisted(understanding);
            ObjectNode review = JSON.objectNode().put("passed", true);
            review.putArray("issues"); review.set("understandingChecks", checks);
            OutlineWholeEpisodeUnderstanding.validateReviewChecks(review, understanding);
        } catch (BusinessException invalidScope) {
            return false;
        }
        JsonNode stages = receipt.path("stages"), last = stages.path(stages.size() - 1);
        return receipt.path("understandingSha256").asText().equals(hash(understanding))
                && receipt.path("understandingChecksSha256").asText().equals(hash(checks))
                && last.path("understandingSha256").equals(receipt.path("understandingSha256"))
                && last.path("understandingChecksSha256").equals(receipt.path("understandingChecksSha256"));
    }

    private static boolean narrativePassed(JsonNode part, JsonNode receipt) {
        JsonNode checks = receipt.path("narrativeChecks");
        if (!receipt.path("narrativeProtocol").asText().equals(OutlineWholeEpisodeNarrativeReview.VERSION)
                || !checks.isArray() || checks.size() != FIELDS.size()) return false;
        Set<String> seen = new HashSet<>();
        for (JsonNode check : checks) {
            String field = check.path("field").asText(), quote = check.path("draftQuote").asText();
            if (!FIELDS.contains(field) || !seen.add(field) || !check.path("status").asText().equals("supported")
                    || quote.isBlank() || !part.path("episodes").path(0).path(field).asText().contains(quote)
                    || check.path("evidence").asText().isBlank()) return false;
        }
        return true;
    }

    static ObjectNode pending(OutlineJob job, List<JsonNode> parts, Assessment assessment) {
        ObjectNode result = JSON.objectNode().put("kind", "original").put("title", job.payload().path("title").asText())
                .put("executionMode", "whole-episode-v1").put("materialStrategy", "subtitle-first-native-v1")
                .put("deliveryGateVersion", VERSION).put("deliveryStage", "episode-review")
                .put("rulesVersion", OutlineWholeEpisodePrompts.VERSION).put("qualityRules", OutlineWholeEpisodeContract.VERSION);
        ArrayNode episodes = result.putArray("episodes"), notes = result.putArray("notes");
        result.putArray("events"); result.putArray("characters");
        ObjectNode receipts = result.putObject("wholeEpisodeReceipts");
        Set<Integer> seen = new HashSet<>();
        for (JsonNode part : parts) {
            for (JsonNode episode : part.path("episodes")) if (seen.add(episode.path("episode").asInt())) episodes.add(episode.deepCopy());
            receipts.set(part.path("episodes").path(0).path("episode").asText(), part.path("wholeReviewReceipt").deepCopy());
            for (JsonNode note : part.path("notes")) if (note.isTextual()) notes.add(note.asText());
        }
        ArrayNode issues = result.putArray("qualityWarnings");
        assessment.warnings().forEach(warning -> { issues.add(warning); notes.add(warning); });
        result.set("wholeEpisodeDeliveryChecks", assessment.episodeChecks().deepCopy());
        return result;
    }

    private static ObjectNode contentOnly(JsonNode part) {
        ObjectNode body = JSON.objectNode();
        for (String field : List.of("kind", "title", "episodes", "events", "characters", "notes")) body.set(field, part.path(field));
        return body;
    }

    private static String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(value.toString()); }

    record Assessment(List<String> warnings, ObjectNode episodeChecks) {
        boolean passed() { return warnings.isEmpty(); }
    }
}
