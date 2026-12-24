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
import java.util.Map;
import java.util.Set;

/** 替换审校必须完整覆盖当前字段和实际规则，并把判断定位到输入中的真实文字。 */
final class OutlineReplacementReviewContract {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final Set<String> CODES = Set.of("missing_rule", "wrong_replacement", "fact_changed",
            "missing_fact", "attribution", "note_in_content", "core_inconsistent", "mapping_conflict", "length");
    private static final Set<String> OMISSIONS = Set.of("missing_rule", "missing_fact", "mapping_conflict");
    private static final Map<String, Integer> TARGETS = Map.of("summary", 50, "synopsis", 200, "content", 500);

    private OutlineReplacementReviewContract() { }

    static List<String> fields(JsonNode draft, boolean coreOnly) {
        List<String> fields = new ArrayList<>();
        for (int i = 0; !coreOnly && i < draft.path("episodes").size(); i++)
            for (String name : List.of("summary", "synopsis", "content")) fields.add("/episodes/" + i + "/" + name);
        fields.addAll(List.of("/events", "/characters", "/notes", "/mapping"));
        return List.copyOf(fields);
    }

    static ArrayNode rules(JsonNode context, List<Integer> episodes) {
        ArrayNode rules = JSON.arrayNode();
        for (JsonNode row : context.path("mapping").path("rows")) {
            if (!row.path("type").asText().equals("rule")) continue;
            boolean applies = false;
            for (JsonNode episode : row.path("episodes")) if (episodes.contains(episode.asInt())) applies = true;
            if (applies) rules.add(row.deepCopy());
        }
        return rules;
    }

    static ObjectNode validate(JsonNode value, JsonNode draft, JsonNode context, List<Integer> episodes, int tolerance, boolean coreOnly) {
        exact(value, Set.of("kind", "passed", "checks", "ruleChecks", "issues"), "替换审校");
        if (!value.path("kind").asText().equals("replacement_quality_review") || !value.path("passed").isBoolean())
            throw invalid("替换审校缺少正确类型或通过状态");
        List<String> targets = fields(draft, coreOnly);
        JsonNode issues = array(value.path("issues"), "替换审校问题");
        if (issues.size() > 120) throw invalid("替换审校问题超过单次处理上限");
        for (JsonNode issue : issues) {
            exact(issue, Set.of("field", "code", "draftQuote", "detail", "references"), "替换审校问题");
            String field = text(issue.path("field")), code = text(issue.path("code"));
            if (!targets.contains(field) || !CODES.contains(code)) throw invalid("替换问题未定位到当前字段或有效问题类型");
            if (field.equals("/mapping") != code.equals("mapping_conflict"))
                throw invalid("对应关系冲突必须定位/mapping，不能通过改写稿件隐藏映射问题");
            String quote = textAllowEmpty(issue.path("draftQuote"));
            if (quote.isBlank() && !OMISSIONS.contains(code)) throw invalid("替换问题必须引用当前稿原句");
            if (!quote.isBlank() && !containsQuote(field.equals("/mapping") ? context.path("mapping") : draft.at(field), quote))
                throw invalid("替换问题引用不属于当前字段，不能引用旧稿或其他字段");
            text(issue.path("detail"));
            references(issue.path("references"), context);
        }
        Set<Integer> linked = new HashSet<>();
        Set<String> checked = new HashSet<>();
        boolean allSupported = true;
        for (JsonNode check : array(value.path("checks"), "替换字段审查")) {
            exact(check, Set.of("field", "status", "evidence", "references", "issueIndexes"), "替换字段审查");
            String field = text(check.path("field"));
            if (!targets.contains(field) || !checked.add(field)) throw invalid("替换审校包含不存在或重复的字段");
            Set<String> referenced = references(check.path("references"), context);
            if (!referenced.contains(coreOnly && !field.equals("/mapping") ? "approvedEpisodes" : "source"))
                throw invalid(field + " 的 references 必须引用 " + (coreOnly && !field.equals("/mapping")
                        ? "approvedEpisodes 中的已审正文，例如 /0/content" : "source 中的原句，例如 /episodes/0/content")
                        + (field.equals("/mapping") ? "，并同时引用 replacementRows 的真实单元格" : ""));
            if (field.equals("/mapping") && !referenced.contains("replacementRows"))
                throw invalid("映射复核须对照实际替换表");
            allSupported &= check(check, issues, linked, field);
        }
        if (!checked.equals(new HashSet<>(targets))) throw invalid("替换审校未完整覆盖三档正文、核心表、备注及对应关系");
        if (linked.size() != issues.size()) throw invalid("替换问题必须由同字段检查项引用，不能只列入规则检查");
        ArrayNode requiredRules = rules(context, episodes);
        Set<String> required = new HashSet<>(), seen = new HashSet<>();
        for (JsonNode row : requiredRules) required.add(address(row));
        for (JsonNode check : array(value.path("ruleChecks"), "替换规则审查")) {
            exact(check, Set.of("sheetName", "rowNumber", "status", "evidence", "references", "issueIndexes"), "替换规则审查");
            String address = address(check);
            if (!required.contains(address) || !seen.add(address)) throw invalid("规则审校引用未应用或重复的替换表行");
            references(check.path("references"), context);
            boolean actualRow = false;
            for (JsonNode reference : check.path("references")) {
                if (!reference.path("document").asText().equals("replacementRows")) continue;
                String path = reference.path("path").asText();
                String[] parts = path.split("/");
                if (parts.length == 4 && parts[2].equals("cells") && parts[1].matches("0|[1-9][0-9]*")) {
                    int index;
                    try { index = Integer.parseInt(parts[1]); }
                    catch (NumberFormatException overflow) { throw invalid("替换规则依据的行索引无效"); }
                    JsonNode row = context.path("replacementRows").path(index);
                    if (address(row).equals(address)) actualRow = true;
                }
            }
            if (!actualRow) throw invalid("规则审校必须引用对应替换表行的实际单元格文字");
            allSupported &= check(check, issues, linked, null);
        }
        if (!seen.equals(required)) throw invalid("替换审校遗漏本次已应用的规则行");
        if (linked.size() != issues.size()) throw invalid("替换审校问题未由对应检查项完整引用");
        if (value.path("passed").asBoolean() != (allSupported && issues.isEmpty()))
            throw invalid("替换审校的通过状态与逐项结论不一致");
        ObjectNode result = value.deepCopy();
        ArrayNode lengths = lengthIssues(draft, tolerance);
        for (JsonNode issue : lengths) ((ArrayNode) result.path("issues")).add(issue);
        if (!lengths.isEmpty()) result.put("passed", false);
        return result;
    }

    private static boolean check(JsonNode check, JsonNode issues, Set<Integer> linked, String field) {
        String status = text(check.path("status"));
        if (!Set.of("supported", "needs_revision").contains(status)) throw invalid("替换检查状态无效");
        text(check.path("evidence"));
        JsonNode indexes = array(check.path("issueIndexes"), "替换检查问题编号");
        if (status.equals("supported") != indexes.isEmpty()) throw invalid("替换检查状态须与问题编号一致");
        Set<Integer> seen = new HashSet<>();
        for (JsonNode index : indexes) {
            if (!index.isIntegralNumber() || !index.canConvertToInt() || index.asInt() < 0 || index.asInt() >= issues.size()
                    || !seen.add(index.asInt())) throw invalid("替换检查引用无效或重复问题编号");
            if (field != null && !issues.get(index.asInt()).path("field").asText().equals(field))
                throw invalid("字段检查不能用其他字段的问题代替本字段定位");
            linked.add(index.asInt());
        }
        return status.equals("supported");
    }

    static ArrayNode lengthIssues(JsonNode draft, int tolerance) {
        ArrayNode issues = JSON.arrayNode();
        for (int i = 0; i < draft.path("episodes").size(); i++) {
            JsonNode row = draft.path("episodes").get(i);
            for (String field : List.of("summary", "synopsis", "content")) {
                long count = OutlineWorkflowLengthRepair.count(row.path(field).asText());
                int target = TARGETS.get(field);
                long min = OutlineWorkflowLengthRepair.minimum(target, tolerance), max = OutlineWorkflowLengthRepair.maximum(target, tolerance);
                if (count >= min && count <= max) continue;
                ObjectNode issue = issues.addObject().put("field", "/episodes/" + i + "/" + field).put("code", "length")
                        .put("draftQuote", row.path(field).asText()).put("detail", "第" + row.path("episode").asInt()
                                + "集" + field + "实际" + count + "字，要求" + min + "–" + max + "字；只补证实内容，不编造或重复凑字");
                issue.putArray("references");
            }
        }
        return issues;
    }

    static Set<String> repairFields(JsonNode review) {
        Set<String> fields = new LinkedHashSet<>();
        for (JsonNode issue : review.path("issues")) fields.add(issue.path("field").asText());
        return fields;
    }

    static JsonNode merge(JsonNode response, JsonNode before, JsonNode review, List<Integer> episodes,
            OutlineWorkflowDocuments documents) {
        exact(response, Set.of("kind", "patches"), "替换修订");
        if (!response.path("kind").asText().equals("replacement_quality_repair")) throw invalid("替换修订类型无效");
        Set<String> expected = repairFields(review), seen = new HashSet<>();
        if (expected.contains("/mapping")) throw invalid("对应关系冲突不能通过改稿绕过");
        ObjectNode merged = before.deepCopy();
        for (JsonNode patch : array(response.path("patches"), "替换修订字段")) {
            exact(patch, Set.of("field", "value"), "替换修订字段");
            String field = text(patch.path("field"));
            if (!expected.contains(field) || !seen.add(field)) throw invalid("替换修订改动了未定位字段或重复改动");
            int slash = field.lastIndexOf('/');
            JsonNode parent = slash == 0 ? merged : merged.at(field.substring(0, slash));
            if (!(parent instanceof ObjectNode object)) throw invalid("替换修订字段无法定位");
            object.set(field.substring(slash + 1), patch.path("value").deepCopy());
        }
        if (!seen.equals(expected)) throw invalid("替换修订未覆盖所有已定位问题字段");
        return documents.validateResult(merged, episodes, "replacement");
    }

    static JsonNode validateRepairCheckpoint(JsonNode saved, JsonNode before, JsonNode review,
            List<Integer> episodes, OutlineWorkflowDocuments documents) {
        JsonNode checked = documents.validateResult(saved, episodes, "replacement");
        ObjectNode unchanged = checked.deepCopy();
        for (String field : repairFields(review)) {
            if (field.equals("/mapping")) throw invalid("映射冲突不应存在修订检查点");
            int slash = field.lastIndexOf('/');
            ObjectNode parent = slash == 0 ? unchanged : (ObjectNode) unchanged.at(field.substring(0, slash));
            parent.set(field.substring(slash + 1), before.at(field));
        }
        if (!unchanged.equals(before)) throw invalid("替换修订检查点改变了未授权字段");
        return checked;
    }

    private static Set<String> references(JsonNode values, JsonNode context) {
        JsonNode references = array(values, "原文/替换表依据");
        if (references.isEmpty() || references.size() > 12) throw invalid("替换判断须提供1至12项真实输入引用");
        Set<String> documents = new HashSet<>();
        for (JsonNode reference : references) {
            exact(reference, Set.of("document", "path", "quote"), "替换依据引用");
            String document = text(reference.path("document")), path = text(reference.path("path")), quote = text(reference.path("quote"));
            if (!Set.of("source", "replacementRows", "mapping", "approvedEpisodes").contains(document) || !path.startsWith("/"))
                throw invalid("替换依据只能引用本轮原文、替换表或映射");
            JsonNode actual;
            try { actual = context.path(document).at(path); }
            catch (IllegalArgumentException invalidPath) { throw invalid("替换依据路径无效"); }
            if (!actual.isTextual() || !actual.asText().contains(quote)) throw invalid("替换依据引用不存在或与原文不一致");
            documents.add(document);
        }
        return documents;
    }

    private static boolean containsQuote(JsonNode value, String quote) {
        if (value.isTextual()) return value.asText().contains(quote);
        for (JsonNode child : value) if (containsQuote(child, quote)) return true;
        return false;
    }

    static String address(JsonNode row) {
        if (!row.path("rowNumber").isIntegralNumber() || !row.path("rowNumber").canConvertToInt()
                || row.path("rowNumber").asInt() <= 0) throw invalid("替换表行号无效");
        return text(row.path("sheetName")) + "\u0000" + row.path("rowNumber").asInt();
    }

    private static String text(JsonNode node) {
        String value = textAllowEmpty(node);
        if (value.isBlank()) throw invalid("替换审校字段不能是空文字");
        return value;
    }
    private static String textAllowEmpty(JsonNode node) {
        if (!node.isTextual()) throw invalid("替换审校字段必须是文字");
        return node.asText();
    }
    private static JsonNode array(JsonNode node, String label) {
        if (!node.isArray()) throw invalid(label + "必须是数组");
        return node;
    }
    private static void exact(JsonNode value, Set<String> fields, String label) {
        Set<String> actual = new HashSet<>();
        if (value != null && value.isObject()) value.fieldNames().forEachRemaining(actual::add);
        if (!actual.equals(fields)) throw invalid(label + "字段与本阶段契约不一致");
    }
    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
