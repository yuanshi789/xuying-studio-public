package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Window;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 前置归属补证的纯协议校验与计划投影，不执行抽帧、转写或其他 I/O。 */
final class OutlineWholeEpisodeAttributionEvidence {
    private static final Set<String> FIELDS = Set.of("unitId", "kind", "startSeconds", "endSeconds", "question");

    private OutlineWholeEpisodeAttributionEvidence() { }

    static void validate(JsonNode understanding, double duration, double videoEnd) {
        if (!Double.isFinite(duration) || duration <= 0 || !Double.isFinite(videoEnd) || videoEnd <= 0
                || videoEnd > duration + 0.1) throw invalid("归属补证缺少有效原片时长或画面结束时间");
        JsonNode requests = requests(understanding);
        if (requests.size() > 3) throw invalid("归属补证至多请求两个画面窗口和一次语音转写");
        JsonNode units = understanding.path("units");
        if (!units.isArray() || units.isEmpty()) throw invalid("归属补证缺少可定位的剧情单元");
        Map<Integer, JsonNode> byId = new HashMap<>();
        Set<Integer> uncertain = new HashSet<>();
        for (JsonNode unit : units) {
            int id = integer(unit.path("id"));
            double start = number(unit.path("startSeconds")), end = number(unit.path("endSeconds"));
            if (id < 1 || byId.put(id, unit) != null || start < 0 || end < start || end > duration)
                throw invalid("归属补证引用的单元编号或原片时间无效");
            if (unit.path("status").asText().equals("uncertain")) uncertain.add(id);
            else if (!unit.path("status").asText().equals("supported")) throw invalid("归属补证单元状态无效");
        }
        Set<Integer> covered = new HashSet<>();
        Set<String> unique = new HashSet<>();
        boolean globalIssue = false, globalRequest = false;
        for (JsonNode issue : understanding.path("issues"))
            if (issue.path("unitId").isNull()
                    && OutlineWholeEpisodeUnknownState.hasBlockingIssue(issue, units)) globalIssue = true;
        int frames = 0, transcripts = 0;
        for (JsonNode request : requests) {
            Set<String> fields = new HashSet<>();
            if (request.isObject()) request.fieldNames().forEachRemaining(fields::add);
            if (!request.isObject() || !fields.equals(FIELDS)) throw invalid("归属补证请求字段不完整或含额外字段");
            String kind = text(request.path("kind"));
            if (kind.equals("frames")) frames++;
            else if (kind.equals("transcript")) transcripts++;
            else throw invalid("归属补证类型只能为frames或transcript");
            double start = number(request.path("startSeconds")), end = number(request.path("endSeconds"));
            if (start < 0 || end <= start || end > duration
                    || kind.equals("frames") && (end - start > 6.00001 || end > videoEnd + 0.00001))
                throw invalid("归属补证时间必须位于本集内，画面窗口不得超过6秒或实际画面结束时间");
            String question = text(request.path("question"));
            if (question.length() > 1000) throw invalid("归属补证的具体问题不得超过1000字");
            Integer unitId = request.path("unitId").isNull() ? null : integer(request.path("unitId"));
            if (!unique.add(kind + ":" + unitId + ":" + start + ":" + end)) throw invalid("归属补证请求不能重复");
            if (unitId != null) {
                JsonNode unit = byId.get(unitId);
                if (unit == null || !uncertain.contains(unitId) || !overlaps(start, end, unit))
                    throw invalid("具体补证请求必须定位对应的未确定单元，且时间与该单元相交");
                covered.add(unitId);
            } else {
                globalRequest = true;
                boolean relevant = false;
                for (int id : uncertain) if (overlaps(start, end, byId.get(id))) {
                    covered.add(id);
                    relevant = true;
                }
                if (globalIssue) relevant = true;
                if (!relevant) throw invalid("全局补证请求必须对应全局疑点或该时段未确定单元");
            }
        }
        if (frames > 2 || transcripts > 1) throw invalid("归属补证至多请求两个画面窗口和一次语音转写");
        if (!covered.containsAll(uncertain)) throw invalid("每个未确定归属单元必须有时间可定位的补证请求");
        if (globalIssue && !globalRequest) throw invalid("全局未解归属问题必须有unitId为null的具体补证请求");
    }

    static List<Window> windows(JsonNode understanding) {
        List<Window> result = new ArrayList<>();
        for (JsonNode request : requests(understanding)) if (request.path("kind").asText().equals("frames"))
            result.add(new Window(request.path("startSeconds").asDouble(), request.path("endSeconds").asDouble(),
                    request.path("question").asText()));
        return List.copyOf(result);
    }

    static boolean needsAudio(JsonNode understanding) {
        for (JsonNode request : requests(understanding)) if (request.path("kind").asText().equals("transcript")) return true;
        return false;
    }

    static boolean hasRequests(JsonNode understanding) { return !requests(understanding).isEmpty(); }

    /** 补证后仍有未解决归属时，停止进入写稿；保留理解结果供工作流记录。 */
    static void requireResolved(JsonNode understanding) {
        boolean unresolved = hasRequests(understanding) || !understanding.path("issues").isArray()
                || hasBlockingIssues(understanding) || !understanding.path("units").isArray()
                || understanding.path("units").isEmpty();
        for (JsonNode unit : understanding.path("units"))
            if (!unit.path("status").asText().equals("supported")) unresolved = true;
        if (unresolved) throw new BusinessException(422, "本集人物、言语或回忆归属补证后仍未确定，请查看已保留的证据和待核问题");
    }

    private static boolean hasBlockingIssues(JsonNode understanding) {
        JsonNode units = understanding.path("units");
        for (JsonNode issue : understanding.path("issues"))
            if (OutlineWholeEpisodeUnknownState.hasBlockingIssue(issue, units)) return true;
        return false;
    }

    private static boolean overlaps(double start, double end, JsonNode unit) {
        double unitStart = unit.path("startSeconds").asDouble(), unitEnd = unit.path("endSeconds").asDouble();
        return unitStart == unitEnd ? start <= unitStart && end >= unitEnd : start < unitEnd && end > unitStart;
    }

    private static JsonNode requests(JsonNode understanding) {
        JsonNode value = understanding.path("evidenceRequests");
        if (!value.isArray()) throw invalid("evidenceRequests必须为补证请求数组，无需补证时返回空数组");
        return value;
    }

    private static int integer(JsonNode value) {
        if (!value.isIntegralNumber() || !value.canConvertToInt()) throw invalid("补证单元编号必须为整数或null");
        return value.asInt();
    }

    private static double number(JsonNode value) {
        double result = value.asDouble(Double.NaN);
        if (!value.isNumber() || !Double.isFinite(result)) throw invalid("归属补证秒数必须为有限数值");
        return result;
    }

    private static String text(JsonNode value) {
        if (!value.isTextual() || value.asText().isBlank()) throw invalid("归属补证类型和具体问题必须为非空文字");
        return value.asText();
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
