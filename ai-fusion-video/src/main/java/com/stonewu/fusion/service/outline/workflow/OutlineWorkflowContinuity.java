package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/** 只提供之前已完成原稿中的有来源候选信息，不推断不同称谓是否指向同一人。 */
public final class OutlineWorkflowContinuity {
    private static final int CHARACTER_LIMIT = 64;
    private static final int TEXT_LIMIT = 180;
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    private OutlineWorkflowContinuity() { }

    public static JsonNode context(List<JsonNode> priorResults, int currentEpisode) {
        List<Source> sources = priorResults.stream().map(value -> source(value, currentEpisode))
                .filter(value -> value != null)
                .sorted(Comparator.comparingInt(Source::firstEpisode).thenComparingInt(Source::lastEpisode))
                .toList();
        Map<String, Candidate> candidates = new LinkedHashMap<>();
        TreeMap<Integer, String> summaries = new TreeMap<>();
        TreeMap<Integer, JsonNode> episodeContext = new TreeMap<>();
        for (Source source : sources) {
            for (JsonNode episode : source.value().path("episodes")) {
                if (episode.path("summary").isTextual()) {
                    summaries.put(episode.path("episode").asInt(), episode.path("summary").asText());
                }
                if (episode.path("synopsis").isTextual()) {
                    ObjectNode context = JSON.objectNode().put("sourceEpisode", episode.path("episode").asInt());
                    context.put("summary", episode.path("summary").asText());
                    context.put("synopsis", episode.path("synopsis").asText());
                    episodeContext.put(episode.path("episode").asInt(), context);
                }
            }
            for (JsonNode character : source.value().path("characters")) {
                if (!character.path("name").isTextual() || !character.path("identity").isTextual()) continue;
                String name = character.path("name").asText();
                if (name.isBlank()) continue;
                String identity = character.path("identity").asText();
                Candidate existing = candidates.get(name);
                if (existing == null) {
                    candidates.put(name, new Candidate(name, identity, identity, source.firstEpisode(), source.lastEpisode()));
                } else if (source.lastEpisode() >= existing.lastEpisode()) {
                    candidates.put(name, new Candidate(name, existing.firstIdentity(), identity,
                            existing.firstEpisode(), source.lastEpisode()));
                }
            }
        }

        ObjectNode result = JSON.objectNode();
        result.put("beforeEpisode", currentEpisode);
        result.put("totalCharacterCandidates", candidates.size());
        boolean truncated = candidates.size() > CHARACTER_LIMIT;
        result.put("recentWindowTruncated", summaries.size() > 3 || episodeContext.size() > 3);
        List<Candidate> selected = new ArrayList<>(candidates.values());
        if (selected.size() > CHARACTER_LIMIT) {
            List<Candidate> bounded = new ArrayList<>(selected.subList(0, CHARACTER_LIMIT / 2));
            bounded.addAll(selected.subList(selected.size() - CHARACTER_LIMIT / 2, selected.size()));
            selected = bounded;
        }
        ArrayNode characters = result.putArray("characterCandidates");
        for (Candidate candidate : selected) {
            ObjectNode value = characters.addObject().put("identityScope", "source-episode-only");
            ArrayNode truncatedFields = value.putArray("truncatedFields");
            truncated |= putText(value, "name", candidate.name(), truncatedFields);
            truncated |= putText(value, "firstIdentity", candidate.firstIdentity(), truncatedFields);
            truncated |= putText(value, "latestIdentity", candidate.latestIdentity(), truncatedFields);
            value.put("firstSourceEpisode", candidate.firstEpisode());
            value.put("lastSourceEpisode", candidate.lastEpisode());
        }
        // 提取入口validateEpisodes及Store.hasCompleteUpload限制任务最多200集，历史至多199行。
        // 每集正常50字简介全部保留；异常超长待核对稿沿用180码点上限并逐条标明，不能累积撑爆上下文。
        // 时间跳转可能早于最近三集；不靠关键词猜选时序锚点，也不作新的剧情推断。
        ArrayNode history = result.putArray("summaryHistory");
        boolean historyTruncated = false;
        for (var entry : summaries.entrySet()) {
            ObjectNode value = history.addObject().put("sourceEpisode", entry.getKey());
            historyTruncated |= putText(value, "summary", entry.getValue(), value.putArray("truncatedFields"));
        }
        result.put("summaryHistoryTruncated", historyTruncated);
        truncated |= historyTruncated;
        ArrayNode recent = result.putArray("recentSummaries");
        summaries.entrySet().stream().skip(Math.max(0, summaries.size() - 3)).forEach(entry -> {
            ObjectNode value = recent.addObject().put("sourceEpisode", entry.getKey());
            putText(value, "summary", entry.getValue(), value.putArray("truncatedFields"));
        });
        for (JsonNode summary : recent) truncated |= !summary.path("truncatedFields").isEmpty();
        // 完整保留最近三集的梗概供对照片头回顾；不把50字简介当作全部前情。
        ArrayNode recentEpisodes = result.putArray("recentEpisodes");
        episodeContext.values().stream().skip(Math.max(0, episodeContext.size() - 3))
                .forEach(recentEpisodes::add);
        result.put("truncated", truncated);
        return result;
    }

    private static Source source(JsonNode value, int currentEpisode) {
        if (value == null || !value.path("kind").asText().equals("original")
                || !value.path("episodes").isArray() || value.path("episodes").isEmpty()) return null;
        int first = Integer.MAX_VALUE;
        int last = 0;
        for (JsonNode episode : value.path("episodes")) {
            JsonNode number = episode.path("episode");
            if (!number.isIntegralNumber() || !number.canConvertToInt()
                    || number.asInt() <= 0 || number.asInt() >= currentEpisode) return null;
            first = Math.min(first, number.asInt());
            last = Math.max(last, number.asInt());
        }
        return new Source(value, first, last);
    }

    private static boolean putText(ObjectNode target, String field, String text, ArrayNode truncatedFields) {
        boolean truncated = text.codePointCount(0, text.length()) > TEXT_LIMIT;
        target.put(field, truncated ? text.substring(0, text.offsetByCodePoints(0, TEXT_LIMIT)) : text);
        if (truncated) truncatedFields.add(field);
        return truncated;
    }

    private record Source(JsonNode value, int firstEpisode, int lastEpisode) { }
    private record Candidate(String name, String firstIdentity, String latestIdentity, int firstEpisode, int lastEpisode) { }
}
