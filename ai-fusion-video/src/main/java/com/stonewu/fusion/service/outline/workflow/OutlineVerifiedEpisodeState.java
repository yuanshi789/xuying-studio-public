package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

/**
 * 独立事实审查通过时发布的本集上下文快照，不是待交付的最终文稿。
 * 调用者必须把真正接受 factualReview 审查的同一 draft/material 传入；现有审查 JSON 不携带输入指纹，
 * 本类型不能从一个孤立的 issues=[] 证明模型实际审查了哪个稿件。
 * 时间关系原样保留于已核实的简介、梗概与核心字段，不用关键词推断婚前/婚后、回忆或重生。
 */
public final class OutlineVerifiedEpisodeState {
    public static final String RULES_VERSION = "verified-episode-state-v1";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final Set<String> EXPRESSION_CODES = Set.of(
            "repeated_background", "audit_language", "fragmented_narrative");
    private static final Set<String> REVIEW_FIELDS = Set.of("summary", "synopsis", "content", "events", "characters");
    private static final Set<String> SOURCE_EPISODE_FIELDS = Set.of("episode", "sourceEpisode",
            "firstSourceEpisode", "lastSourceEpisode");
    private static final List<String> EVENT_FIELDS = List.of("event", "episodes", "characters", "description", "result");
    private static final List<String> CHARACTER_FIELDS = List.of("name", "identity", "traits", "arc", "outcome");

    private final int episode;
    private final ObjectNode contextResult;
    private final ObjectNode identityMaterial;
    private final String evidenceFingerprint;
    private final String reviewFingerprint;
    private final String fingerprint;

    private OutlineVerifiedEpisodeState(int episode, ObjectNode contextResult, ObjectNode identityMaterial,
            String evidenceFingerprint, String reviewFingerprint) {
        this.episode = episode;
        this.contextResult = contextResult.deepCopy();
        this.identityMaterial = identityMaterial.deepCopy();
        this.evidenceFingerprint = evidenceFingerprint;
        this.reviewFingerprint = reviewFingerprint;
        ObjectNode identity = JSON.objectNode().put("rules", RULES_VERSION).put("episode", episode)
                .put("evidenceFingerprint", evidenceFingerprint);
        identity.set("publishedContext", contextResult);
        fingerprint = digest(identity);
    }

    /** 允许尚未完成的字数/表达修正；任何事实类、未知类型或结构不合法的审查问题都阻止发布。 */
    public static OutlineVerifiedEpisodeState capture(int episode, JsonNode draft, JsonNode material, JsonNode factualReview) {
        requireEpisode(episode);
        requirePassedFacts(episode, factualReview);
        ObjectNode context = contextResult(episode, draft);
        requireMaterial(episode, material);
        ObjectNode identityMaterial = JSON.objectNode();
        identityMaterial.set("subtitles", material.path("subtitles").deepCopy());
        identityMaterial.set("evidence", material.path("evidence").deepCopy());
        return new OutlineVerifiedEpisodeState(episode, context, identityMaterial, digest(material), digest(factualReview));
    }

    public int episode() { return episode; }

    /** 整份输入材料（含已有前情）的规范化 SHA-256，供追溯和上游依赖变化检查。 */
    public String evidenceFingerprint() { return evidenceFingerprint; }

    public String reviewFingerprint() { return reviewFingerprint; }

    /** 只绑定发布给后续集的上下文和原始材料，不绑定正文长度、展示备注或行号。 */
    public String fingerprint() { return fingerprint; }

    /** 兼容 Continuity/IdentityReferences 的只读输入形状；不含 content、notes、title 或最终完成标记。 */
    public ObjectNode resultForContext() { return contextResult.deepCopy(); }

    /** 只返回人物注册实际需要的当前集字幕和证据，不传播 material.previousContext 或无关元数据。 */
    public ObjectNode materialForIdentity() { return identityMaterial.deepCopy(); }

    /**
     * 比较的是后续集实际依赖的文本，不是中文语义等价性。
     * finalFactualReview 必须是对同一 finalDraft/finalMaterial 完成的最终独立事实审查；
     * content-only 调整只有满足此前置条件且已发布字段未变，才可视为未改变已发布上下文。
     * 简介、梗概、事件或人物文本的任何变化（即使可能只是润色）都只报告需重验；
     * 未取得额外核实结论前，调用者应失效依赖该快照的后续结果，不能把它当作确定事实变更或语义等价。
     */
    public Comparison compareFinal(JsonNode finalDraft, JsonNode finalMaterial, JsonNode finalFactualReview) {
        requirePassedFacts(episode, finalFactualReview);
        ObjectNode finalContext = contextResult(episode, finalDraft);
        requireMaterial(episode, finalMaterial);
        List<String> changedPaths = new ArrayList<>();
        compare(contextResult, finalContext, "", changedPaths);
        if (!evidenceFingerprint.equals(digest(finalMaterial))) {
            changedPaths.add("/material");
            return new Comparison(Status.SOURCE_CHANGED, changedPaths);
        }
        return new Comparison(changedPaths.isEmpty() ? Status.UNCHANGED_DEPENDENCIES : Status.REQUIRES_REVALIDATION,
                changedPaths);
    }

    public enum Status { UNCHANGED_DEPENDENCIES, REQUIRES_REVALIDATION, SOURCE_CHANGED }

    public record Comparison(Status status, List<String> changedPaths) {
        public Comparison { changedPaths = List.copyOf(changedPaths); }
        public boolean requiresRevalidation() { return status != Status.UNCHANGED_DEPENDENCIES; }
    }

    private static ObjectNode contextResult(int episode, JsonNode draft) {
        JsonNode normalized = new OutlineWorkflowDocuments().validateResult(draft, List.of(episode), "original");
        ObjectNode result = JSON.objectNode().put("kind", "original")
                .put("continuityStatus", "facts-verified").put("verifiedStateRules", RULES_VERSION);
        JsonNode source = normalized.path("episodes").get(0);
        result.putArray("episodes").addObject().put("episode", episode)
                .put("summary", source.path("summary").asText()).put("synopsis", source.path("synopsis").asText());
        copyRows(normalized.path("events"), result.putArray("events"), EVENT_FIELDS);
        copyRows(normalized.path("characters"), result.putArray("characters"), CHARACTER_FIELDS);
        return result;
    }

    private static void copyRows(JsonNode source, ArrayNode target, List<String> fields) {
        for (JsonNode row : source) {
            ObjectNode value = target.addObject();
            for (String field : fields) value.put(field, row.path(field).asText());
        }
    }

    private static void requirePassedFacts(int episode, JsonNode review) {
        if (review == null || !review.isObject() || !review.path("kind").asText().equals("quality_review")
                || !isEpisode(review.path("episode"), episode) || !review.path("issues").isArray())
            throw invalid("已核实剧情状态需要本集独立事实审查结果");
        for (JsonNode issue : review.path("issues")) {
            if (!issue.isObject() || !issue.path("code").isTextual()
                    || !EXPRESSION_CODES.contains(issue.path("code").asText())
                    || !issue.path("field").isTextual() || !REVIEW_FIELDS.contains(issue.path("field").asText())
                    || !issue.path("draftQuote").isTextual()
                    || !issue.path("detail").isTextual() || issue.path("detail").asText().isBlank()
                    || !issue.path("evidence").isTextual() || issue.path("evidence").asText().isBlank())
                throw invalid("事实缺陷尚未通过或审查问题无效，不能发布已核实剧情状态");
        }
    }

    private static void requireMaterial(int episode, JsonNode material) {
        if (material == null || !material.isObject() || !material.path("subtitles").isArray()
                || !material.path("evidence").isArray() || material.path("evidence").isEmpty())
            throw invalid("已核实剧情状态需要当前集字幕及原始证据");
        if (material.has("episode") && !isEpisode(material.path("episode"), episode))
            throw invalid("材料集号与当前集不一致");
        for (JsonNode chunk : material.path("evidence")) {
            if (!chunk.isObject() || !chunk.path("kind").asText().equals("evidence")
                    || !isEpisode(chunk.path("episode"), episode) || !chunk.path("facts").isArray()
                    || !chunk.path("identities").isArray() || !chunk.path("notes").isArray())
                throw invalid("剧情状态不能包含其他集或无来源的证据块");
        }
        requireSourceBound(material, episode, false);
        if (material.has("previousContext")) {
            JsonNode previous = material.path("previousContext");
            if (!previous.isObject() || !isEpisode(previous.path("beforeEpisode"), episode))
                throw invalid("前情上下文必须绑定当前集");
            requireSourceBound(previous, episode, true);
        }
    }

    /** 只校验显式来源集号；不以字符串关键词猜测正文中的年份或剧集叙事。 */
    private static void requireSourceBound(JsonNode value, int episode, boolean strictlyEarlier) {
        if (value.isObject()) {
            value.fields().forEachRemaining(entry -> {
                if (SOURCE_EPISODE_FIELDS.contains(entry.getKey())) {
                    JsonNode number = entry.getValue();
                    if (!number.isIntegralNumber() || !number.canConvertToInt() || number.asInt() <= 0
                            || number.asInt() > episode || strictlyEarlier && number.asInt() == episode)
                        throw invalid("剧情状态来源不能包含当前前情或未来集");
                }
                requireSourceBound(entry.getValue(), episode, strictlyEarlier);
            });
        } else if (value.isArray()) {
            value.forEach(item -> requireSourceBound(item, episode, strictlyEarlier));
        }
    }

    private static void compare(JsonNode before, JsonNode after, String path, List<String> changed) {
        if (before.equals(after)) return;
        if (before.isObject() && after.isObject()) {
            TreeSet<String> names = new TreeSet<>();
            before.fieldNames().forEachRemaining(names::add);
            after.fieldNames().forEachRemaining(names::add);
            for (String name : names) compare(before.path(name), after.path(name), path + "/" + name, changed);
        } else if (before.isArray() && after.isArray() && before.size() == after.size()) {
            for (int index = 0; index < before.size(); index++) compare(before.get(index), after.get(index), path + "/" + index, changed);
        } else {
            changed.add(path);
        }
    }

    private static String digest(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(canonical(value).toString()); }

    private static JsonNode canonical(JsonNode value) {
        if (value.isObject()) {
            ObjectNode sorted = JSON.objectNode();
            TreeSet<String> names = new TreeSet<>();
            value.fieldNames().forEachRemaining(names::add);
            for (String name : names) sorted.set(name, canonical(value.get(name)));
            return sorted;
        }
        if (value.isArray()) {
            ArrayNode array = JSON.arrayNode();
            value.forEach(item -> array.add(canonical(item)));
            return array;
        }
        return value.deepCopy();
    }

    private static boolean isEpisode(JsonNode number, int episode) {
        return number.isIntegralNumber() && number.canConvertToInt() && number.asInt() == episode;
    }

    private static void requireEpisode(int episode) {
        if (episode < 1) throw invalid("已核实剧情状态的集号必须大于零");
    }

    private static IllegalArgumentException invalid(String message) { return new IllegalArgumentException(message); }
}
