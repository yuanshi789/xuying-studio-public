package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** 补证仍未辨明的次要言语可不转述；原疑点及取舍必须保留，并由原片独审逐项核对。 */
final class OutlineWholeEpisodeAttributionScope {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    static final String FIELD = "attributionScopeDecisions";
    private static final Set<String> IMPACTS = Set.of("identity", "agency", "negation", "decision",
            "relationship", "causality", "ending");

    private OutlineWholeEpisodeAttributionScope() { }

    static String instructions() {
        return """
                先用本轮原始材料判断每个剩余疑点对大纲主线的重要性，不能因为发话人未知或初次理解声称关键就直接阻断。判断标准是：不转述该句后，是否会实质改变读者对主要发展、关键选择、责任主体、重要关系、否定含义、因果或结果的理解。大纲不是逐句保留信息；日常提醒、过渡称呼、重复安排包含一个要求、关系词或先后用语，不自动等于关键决定或因果。也不能仅因画面已有行动，就略去改变责任、拒绝、承诺、解释或结果的重要言语。先后顺序与因果须分别核实，不能把原本已在进行的行动写成听到要求后才发生。
                scopeDecisions记录可不转述的现场次要言语。若去掉该句仍完整保留重要发展，可保留原时间和已证实行动/其他已核对白，在unitReplacements中按保留内容写supported；原未知由程序另存，不声称已辨明。每项恰为unitId/omittedUtterance/retainedDevelopment/reason/criticalImpact。omittedUtterance明确不再引用的具体话语及未知归属，retainedDevelopment逐字等于替换单元development，reason说明谁的哪些关键发展仍完整。criticalImpact恰为identity/agency/negation/decision/relationship/causality/ending七个JSON布尔，表示省略是否实质改变相应主线事实，不能把任意信息损失都标true；仅全false才可取舍。本方案不适用于回忆、转述、独白或时点未知，不得把未核言语改成旁白或客观事实。只保留实际行动时voiceKind=none、speaker=null；保留已核重要回应时写其实际speaker。不能删除整个单元、改变时间或以无关细节取代必要解释。取舍单元不得作为causalLinks端点，避免被省略的话语继续成为因果依据；其他确证单元仍可建立有依据的联系。
                blockingDecisions必须逐一覆盖本轮替换后仍为uncertain且voiceKind=dialogue、timeline=present的目标单元，每个unitId一次；无此类残留才填[]。每项恰为unitId/criticalImpact/reason，criticalImpact仍为上述七个JSON布尔且至少一项true；reason须具体说明省略会改变谁的什么关键选择、责任、关系或主要发展，以及本轮原材料依据。“声源不明”“没有口型”“原来列为关键”只解释为何未辨认，不能单独作为阻断理由。若七项均false，采用scopeDecisions保留已核事实，不能未经重要性评估直接保留uncertain；确实影响主线则保留原疑点与补证请求，不为通过而编口型或把七项硬写false。blockingDecisions不可与scopeDecisions重叠，不适用于回忆、转述或内心归属；这些关键来源仍按原合同保留未解问题。
                原单元、原疑点和取舍决定全部留存。scopeDecisions仍须后续原片独审的scopeCheck逐项检查遗漏是否非关键、保留事实是否成立；本轮重要性判断不能授予最终质量通过。
                """;
    }

    static ArrayNode validate(JsonNode patch, JsonNode initial, JsonNode merged, Set<Integer> targets) {
        JsonNode decisions = patch.path("scopeDecisions");
        if (!decisions.isArray() || decisions.size() > targets.size()) throw invalid("scopeDecisions必须是目标单元范围内的数组");
        ArrayNode result = JSON.arrayNode();
        Set<Integer> ids = new HashSet<>();
        for (JsonNode decision : decisions) {
            exact(decision, Set.of("unitId", "omittedUtterance", "retainedDevelopment", "reason", "criticalImpact"));
            JsonNode idNode = decision.path("unitId");
            if (!idNode.isIntegralNumber() || !idNode.canConvertToInt()) throw invalid("取舍单元编号必须是整数");
            int id = idNode.asInt();
            if (!targets.contains(id) || !ids.add(id)) throw invalid("言语取舍必须引用不同的实际目标单元");
            JsonNode original = initial.path("units").get(id - 1), replacement = merged.path("units").get(id - 1);
            if (!original.path("status").asText().equals("uncertain")
                    || !original.path("voiceKind").asText().equals("dialogue")
                    || !original.path("timeline").asText().equals("present")
                    || !original.path("originOwner").isNull()
                    || !replacement.path("timeline").asText().equals("present")
                    || !replacement.path("originOwner").isNull()
                    || !Set.of("none", "dialogue").contains(replacement.path("voiceKind").asText())
                    || !replacement.path("status").asText().equals("supported"))
                throw invalid("仅当前现场次要言语可取舍，不能消除回忆、转述或关键未定归属");
            String retained = text(decision.path("retainedDevelopment"));
            text(decision.path("omittedUtterance")); text(decision.path("reason"));
            if (!retained.equals(replacement.path("development").asText())) throw invalid("取舍必须与实际保留的发展逐字一致");
            exact(decision.path("criticalImpact"), IMPACTS);
            for (String impact : IMPACTS) {
                JsonNode value = decision.path("criticalImpact").path(impact);
                if (!value.isBoolean() || value.asBoolean()) throw invalid("影响关键主体、否定、因果或结尾的言语不能作为次要内容省略");
            }
            for (JsonNode link : merged.path("causalLinks"))
                if (link.path("fromUnit").asInt() == id || link.path("toUnit").asInt() == id)
                    throw invalid("言语取舍单元不能继续作为事实因果边的依据");
            ObjectNode item = decision.deepCopy();
            item.set("originalUnit", original.deepCopy());
            ArrayNode questions = item.putArray("originalIssues");
            for (JsonNode issue : initial.path("issues")) if (issue.path("unitId").asInt(-1) == id) questions.add(issue.deepCopy());
            if (questions.isEmpty()) throw invalid("言语取舍缺少原始待核问题，不能静默删去疑点");
            result.add(item);
        }
        for (int id : targets) {
            JsonNode original = initial.path("units").get(id - 1), replacement = merged.path("units").get(id - 1);
            if (original.path("status").asText().equals("uncertain")
                    && original.path("voiceKind").asText().equals("dialogue")
                    && replacement.path("status").asText().equals("supported")
                    && replacement.path("voiceKind").asText().equals("none") && !ids.contains(id))
                throw invalid("撤去未核对白只保留行动时必须保存取舍记录，不能用空scopeDecisions删除疑点");
        }
        return result;
    }

    static ArrayNode validateBlocking(JsonNode patch, JsonNode merged, Set<Integer> targets) {
        JsonNode decisions = patch.path("blockingDecisions");
        if (!decisions.isArray() || decisions.size() > targets.size())
            throw invalid("blockingDecisions必须逐项评估仍未解决的现场对白");
        Set<Integer> expected = new HashSet<>(), covered = new HashSet<>(), omitted = new HashSet<>();
        for (JsonNode unit : merged.path("units"))
            if (targets.contains(unit.path("id").asInt()) && unit.path("status").asText().equals("uncertain")
                    && unit.path("voiceKind").asText().equals("dialogue") && unit.path("timeline").asText().equals("present"))
                expected.add(unit.path("id").asInt());
        for (JsonNode scope : patch.path("scopeDecisions")) omitted.add(scope.path("unitId").asInt());
        for (JsonNode decision : decisions) {
            exact(decision, Set.of("unitId", "criticalImpact", "reason"));
            JsonNode idNode = decision.path("unitId");
            if (!idNode.isIntegralNumber() || !idNode.canConvertToInt() || !expected.contains(idNode.asInt())
                    || !covered.add(idNode.asInt()) || omitted.contains(idNode.asInt()))
                throw invalid("阻断重要性评估必须引用不同的仍未解现场对白，不能与取舍记录重叠");
            text(decision.path("reason"));
            exact(decision.path("criticalImpact"), IMPACTS);
            boolean critical = false;
            for (String impact : IMPACTS) {
                JsonNode value = decision.path("criticalImpact").path(impact);
                if (!value.isBoolean()) throw invalid("阻断影响必须为JSON布尔值");
                critical |= value.asBoolean();
            }
            if (!critical) throw invalid("七项主线影响均为false时不能直接阻断，须按取舍合同保留已核事实");
        }
        if (!covered.equals(expected)) throw invalid("剩余未解现场对白必须逐项说明对主线的实质影响，不能未经评估直接阻断");
        return decisions.deepCopy();
    }

    static JsonNode decision(JsonNode understanding, int unitId) {
        for (JsonNode item : understanding.path(FIELD)) if (item.path("unitId").asInt() == unitId) return item;
        return null;
    }

    static void validatePersisted(JsonNode understanding) {
        JsonNode decisions = understanding.path(FIELD);
        if (!decisions.isArray() || decisions.size() > understanding.path("units").size())
            throw invalid("缺少完整的归属取舍记录");
        ObjectNode initial = understanding.deepCopy(), patch = JSON.objectNode();
        ArrayNode questions = initial.putArray("issues"), raw = patch.putArray("scopeDecisions");
        Set<Integer> targets = new HashSet<>();
        for (JsonNode item : decisions) {
            exact(item, Set.of("unitId", "omittedUtterance", "retainedDevelopment", "reason", "criticalImpact",
                    "originalUnit", "originalIssues"));
            int id = item.path("unitId").asInt(-1);
            if (id < 1 || id > understanding.path("units").size() || !targets.add(id))
                throw invalid("保存的归属取舍编号无效或重复");
            JsonNode original = item.path("originalUnit"), replacement = understanding.path("units").get(id - 1);
            if (!original.isObject() || !original.path("id").isIntegralNumber() || original.path("id").asInt() != id
                    || !item.path("originalIssues").isArray() || item.path("originalIssues").isEmpty())
                throw invalid("保存的归属取舍缺少原单元及原始疑点");
            for (String field : List.of("startSeconds", "endSeconds"))
                if (!original.path(field).isNumber() || !replacement.path(field).isNumber()
                        || Double.compare(original.path(field).asDouble(), replacement.path(field).asDouble()) != 0)
                    throw invalid("取舍记录不能改变原单元时间");
            ((ArrayNode) initial.path("units")).set(id - 1, original.deepCopy());
            for (JsonNode issue : item.path("originalIssues")) {
                exact(issue, Set.of("unitId", "question"));
                if (!issue.path("unitId").isIntegralNumber() || issue.path("unitId").asInt() != id)
                    throw invalid("取舍原疑点必须指向其原单元");
                text(issue.path("question")); questions.add(issue.deepCopy());
            }
            ObjectNode decision = item.deepCopy(); decision.remove(List.of("originalUnit", "originalIssues"));
            raw.add(decision);
        }
        if (!validate(patch, initial, understanding, targets).equals(decisions))
            throw invalid("保存的归属取舍与保留事实不一致");
    }

    /** 独审只见待核断言及原始疑点，不接收前序模型的通过结论和自述图像证据。 */
    static ObjectNode reviewProjection(JsonNode understanding) {
        ObjectNode result = understanding.deepCopy();
        result.remove(List.of("independentlyReviewed", "attributionSupplementReceipt", "characterSummaryPolicy"));
        for (JsonNode character : result.path("characters"))
            ((ObjectNode) character).remove(List.of("traits", "arc", "outcome"));
        for (JsonNode unit : result.path("units")) ((ObjectNode) unit).remove(List.of("status", "evidence"));
        for (JsonNode link : result.path("causalLinks")) ((ObjectNode) link).remove("evidence");
        for (JsonNode original : result.path("attributionOriginalUnits"))
            ((ObjectNode) original.path("unit")).remove(List.of("status", "evidence"));
        for (JsonNode item : result.path(FIELD)) {
            ((ObjectNode) item).remove(List.of("reason", "criticalImpact"));
            ((ObjectNode) item.path("originalUnit")).remove(List.of("status", "evidence"));
        }
        return result;
    }

    static void validateCheck(JsonNode check, boolean supported) {
        exact(check, Set.of("omissionIsNonessential", "retainedFactsSupported", "evidence"));
        text(check.path("evidence"));
        for (String field : List.of("omissionIsNonessential", "retainedFactsSupported"))
            if (!check.path(field).isBoolean() || supported && !check.path(field).asBoolean())
                throw invalid("次要言语取舍必须经原片独审确认未遗漏重要内容且保留事实成立");
    }

    private static String text(JsonNode value) {
        if (!value.isTextual() || value.asText().isBlank() || value.asText().length() > 2400)
            throw invalid("言语取舍说明必须为不超过2400字的非空文本");
        return value.asText();
    }

    private static void exact(JsonNode value, Set<String> fields) {
        Set<String> actual = new HashSet<>();
        if (value.isObject()) value.fieldNames().forEachRemaining(actual::add);
        if (!value.isObject() || !fields.equals(actual)) throw invalid("言语取舍或复核字段不符合协议");
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
