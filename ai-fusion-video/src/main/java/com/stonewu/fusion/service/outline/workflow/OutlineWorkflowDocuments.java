package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineExportReqVO;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 大纲工作流的纯文档边界；不修改导入材料，不推测行号与集号的关系。 */
@Component
public class OutlineWorkflowDocuments {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final List<String> SHEETS = List.of("原文大纲", "核心事件", "核心人物");
    private static final List<String> EPISODE_FIELDS = List.of("summary", "synopsis", "content");
    private static final List<String> EVENT_FIELDS = List.of("event", "episodes", "characters", "description", "result");
    private static final List<String> CHARACTER_FIELDS = List.of("name", "identity", "traits", "arc", "outcome");
    private static final Pattern SINGLE_EPISODE = Pattern.compile("^(?:第\\s*)?([1-9]\\d*)(?:\\s*集)?$");
    private static final Pattern ENTITY_NUMBER = Pattern.compile("^([1-9]\\d*)$");
    private static final String METADATA_LABEL = "(?:资料来源|内容来源|素材来源|来源|版本核验|字数口径|备注|说明)";
    private static final Pattern INLINE_METADATA = Pattern.compile("^" + METADATA_LABEL + "\\s*[：:]\\s*\\S[\\s\\S]*$");
    private static final Pattern METADATA_LABEL_CELL = Pattern.compile("^" + METADATA_LABEL + "\\s*[：:]?$");
    private static final Pattern EXTRACTION_METHOD_NOTE = Pattern.compile(
            "^内容按各集画面及对白归纳[；;。][\\s\\S]*$");
    private static final Pattern EPISODE_REFERENCE = Pattern.compile(
            "^(?:第\\s*)?(\\d+)(?:\\s*集)?(?:\\s*[-—–~～至到]\\s*(?:第\\s*)?(\\d+)(?:\\s*集)?)?$");
    private static final Pattern IMPORT_REFERENCE_ANNOTATION = Pattern.compile(
            "(?:回忆|闪回|呼应|前情回顾|背景|（(?:回忆|闪回|呼应|前情回顾|背景)）|\\((?:回忆|闪回|呼应|前情回顾|背景)\\))$");

    public void validateTemplate(List<OutlineWorkbookRespVO.Sheet> sheets) {
        Map<String, OutlineWorkbookRespVO.Sheet> indexed = indexSheets(sheets);
        for (String name : SHEETS) {
            OutlineWorkbookRespVO.Sheet sheet = indexed.get(name);
            if (sheet == null) throw invalid("Excel 缺少“" + name + "”工作表");
            int columns = name.equals("原文大纲") ? 4 : 6;
            OutlineWorkbookRespVO.Row header = sheet.rows().stream()
                    .filter(row -> row.rowNumber() == 2).findFirst().orElse(null);
            if (header == null || header.cells().size() < columns
                    || header.cells().subList(name.equals("原文大纲") ? 1 : 0, columns).stream().anyMatch(String::isBlank)) {
                throw invalid("“" + name + "”第 2 行必须含有完整的 " + columns + " 列模板表头");
            }
        }
    }

    public JsonNode importOriginal(List<OutlineWorkbookRespVO.Sheet> sheets) {
        validateTemplate(sheets);
        Map<String, OutlineWorkbookRespVO.Sheet> indexed = indexSheets(sheets);
        ObjectNode result = JSON.objectNode().put("kind", "original");
        String title = indexed.get("原文大纲").rows().stream().filter(row -> row.rowNumber() == 1)
                .filter(row -> !row.cells().isEmpty()).map(row -> row.cells().getFirst()).findFirst().orElse("");
        result.put("title", title);
        ArrayNode notes = result.putArray("notes");
        ArrayNode episodes = result.putArray("episodes");
        for (OutlineWorkbookRespVO.Row row : bodyRows(indexed.get("原文大纲"), 4, notes)) {
            ObjectNode episode = episodes.addObject().put("episode", readNumber(row.cells().getFirst(), true, "集数"));
            copyCells(episode, row.cells(), EPISODE_FIELDS);
        }
        for (String name : List.of("核心事件", "核心人物")) {
            ArrayNode output = result.putArray(name.equals("核心事件") ? "events" : "characters");
            for (OutlineWorkbookRespVO.Row row : bodyRows(indexed.get(name), 6, notes)) {
                ObjectNode item = output.addObject().put("id", readNumber(row.cells().getFirst(), false, name + "序号"));
                copyCells(item, row.cells(), name.equals("核心事件") ? EVENT_FIELDS : CHARACTER_FIELDS);
            }
        }
        List<Integer> available = episodeNumbers(result);
        ArrayNode referenceLabels = JSON.arrayNode();
        for (JsonNode event : result.path("events")) {
            String original = event.path("episodes").asText();
            String normalized = normalizeImportedReferences(original, available);
            if (!original.equals(normalized)) {
                ((ObjectNode) event).put("episodes", normalized);
                referenceLabels.addObject().put("eventId", event.path("id").asInt())
                        .put("originalReference", original).put("normalizedReference", normalized);
            }
        }
        ObjectNode checked = (ObjectNode) validateResult(result, available, "original");
        if (!referenceLabels.isEmpty()) checked.set("importedEventReferenceLabels", referenceLabels);
        return checked;
    }

    /** 导入兼容明确的回忆/呼应标注；仅规范集号，原标注单独保留，生成稿仍用严格集数协议。 */
    private String normalizeImportedReferences(String original, List<Integer> available) {
        List<String> references = new ArrayList<>();
        boolean annotated = false;
        for (String part : original.strip().split("[,，、;；]", -1)) {
            String value = part.strip();
            String reference = value.replaceFirst("^背景\\s*[／/：:]\\s*", "");
            reference = IMPORT_REFERENCE_ANNOTATION.matcher(reference).replaceFirst("").strip();
            annotated |= !reference.equals(value);
            // 不能只抓字符串里的数字：未知注释、缺集号、反向范围及范围外集数必须继续拒绝。
            resolveEpisodeReferences(reference, available);
            references.add(reference);
        }
        if (!annotated) return original;
        return String.join("、", resolveEpisodeReferences(String.join("、", references), available)
                .stream().map(episode -> "第" + episode + "集").toList());
    }

    public JsonNode validateResult(JsonNode result, List<Integer> expectedEpisodes, String kind) {
        object(result, "大纲结果");
        if ((!"original".equals(kind) && !"replacement".equals(kind)) || !kind.equals(result.path("kind").asText())) {
            throw invalid("大纲类型与本次操作不符");
        }
        Set<Integer> expected = validEpisodeSet(expectedEpisodes, "预期集数");
        ObjectNode normalized = JSON.objectNode().put("kind", kind).put("title", text(result.get("title"), "标题", false));
        ArrayNode episodes = normalized.putArray("episodes");
        Map<Integer, ObjectNode> indexed = new LinkedHashMap<>();
        for (JsonNode row : array(result.get("episodes"), "剧集")) {
            object(row, "剧集行");
            int episode = integer(row.get("episode"), "集数");
            ObjectNode copy = JSON.objectNode().put("episode", episode);
            copyText(row, copy, EPISODE_FIELDS, "第 " + episode + " 集", true);
            if (indexed.putIfAbsent(episode, copy) != null) throw invalid("大纲包含重复集号：第 " + episode + " 集");
        }
        if (!indexed.keySet().equals(expected)) throw invalid("结果集数与本次预期集数不一致，必须且只能包含：" + expected);
        indexed.entrySet().stream().sorted(Map.Entry.comparingByKey()).forEach(entry -> episodes.add(entry.getValue()));
        copyEntities(result, normalized, "events", EVENT_FIELDS, "核心事件", expectedEpisodes);
        copyEntities(result, normalized, "characters", CHARACTER_FIELDS, "核心人物", expectedEpisodes);
        normalized.set("notes", textArray(result.get("notes"), "备注"));
        return normalized;
    }

    /** 只解析显式的集数列，不从事件序号或 Excel 行号推导集数。 */
    public List<Integer> resolveEpisodeReferences(String value, List<Integer> availableEpisodes) {
        Set<Integer> available = validEpisodeSet(availableEpisodes, "可用集数");
        if (value == null || value.isBlank()) throw invalid("核心事件缺少涉及集数");
        Set<Integer> resolved = new TreeSet<>();
        for (String token : value.strip().split("[,，、;；]", -1)) {
            Matcher matcher = EPISODE_REFERENCE.matcher(token.strip());
            if (!matcher.matches()) throw invalid("核心事件集数“" + value + "”无法识别，请使用“第1集、第3集”或“第1至3集”");
            int start = parsePositive(matcher.group(1), "涉及集数");
            int end = matcher.group(2) == null ? start : parsePositive(matcher.group(2), "涉及集数");
            if (end < start) throw invalid("核心事件集数“" + value + "”包含无效范围");
            if ((long) end - start + 1 > available.size()) throw invalid("核心事件“" + value + "”引用了本次范围以外的集数");
            for (long episode = start; episode <= end; episode++) {
                if (!available.contains((int) episode)) throw invalid("核心事件引用第" + episode + "集，但该集不在本次结果范围内");
                resolved.add((int) episode);
            }
        }
        return List.copyOf(resolved);
    }

    public List<Integer> episodeNumbers(JsonNode result) {
        List<Integer> numbers = new ArrayList<>();
        for (JsonNode row : array(result == null ? null : result.get("episodes"), "剧集")) {
            object(row, "剧集行");
            numbers.add(integer(row.get("episode"), "集数"));
        }
        validEpisodeSet(numbers, "剧集");
        return numbers.stream().sorted().toList();
    }

    public OutlineExportReqVO toExport(JsonNode result) {
        JsonNode normalized = validateResult(result, episodeNumbers(result), result.path("kind").asText());
        String title = normalized.get("title").asText().strip()
                .replaceFirst("(?:原文大纲|核心事件|核心人物)$", "").strip()
                .replaceFirst("^《(.*)》$", "$1").strip();
        if (title.length() > 194) throw invalid("大纲标题过长，请将剧名限制在 194 字符以内");
        List<OutlineExportReqVO.Sheet> sheets = new ArrayList<>();
        for (String name : SHEETS) {
            boolean isEpisodes = name.equals("原文大纲");
            String key = isEpisodes ? "episodes" : name.equals("核心事件") ? "events" : "characters";
            List<String> fields = isEpisodes ? EPISODE_FIELDS : name.equals("核心事件") ? EVENT_FIELDS : CHARACTER_FIELDS;
            List<List<String>> rows = new ArrayList<>();
            for (JsonNode item : normalized.get(key)) {
                List<String> cells = new ArrayList<>();
                cells.add(isEpisodes ? "第" + item.get("episode").asInt() + "集" : item.get("id").asText());
                fields.forEach(field -> cells.add(item.get(field).asText()));
                rows.add(cells);
            }
            sheets.add(new OutlineExportReqVO.Sheet(name, title.isBlank() ? null : "《" + title + "》" + name, 3, rows));
        }
        return new OutlineExportReqVO(sheets);
    }

    /** 完整列出非空材料行，分类由模型显式返回，不能用固定表头行数悄悄丢弃规则。 */
    public JsonNode replacementRows(List<OutlineWorkbookRespVO.Sheet> sheets) {
        ArrayNode result = JSON.arrayNode();
        for (OutlineWorkbookRespVO.Sheet sheet : indexSheets(sheets).values()) {
            for (OutlineWorkbookRespVO.Row row : sheet.rows()) {
                if (row.cells().stream().allMatch(String::isBlank)) continue;
                ObjectNode item = result.addObject().put("sheetName", sheet.name()).put("rowNumber", row.rowNumber());
                ArrayNode cells = item.putArray("cells");
                row.cells().forEach(cells::add);
                item.put("rowRoleHint", row.rowRoleHint());
                ArrayNode origins = item.putArray("cellOrigins");
                row.cellOrigins().forEach(origins::add);
                ArrayNode hints = item.putArray("cellRoleHints");
                row.cellRoleHints().forEach(hints::add);
            }
        }
        if (result.isEmpty()) throw invalid("替换表没有非空内容");
        return result;
    }

    public JsonNode validateMapping(JsonNode mapping, List<OutlineWorkbookRespVO.Sheet> sheets, List<Integer> availableEpisodes) {
        object(mapping, "替换映射");
        if (!"mapping".equals(mapping.path("kind").asText())) throw invalid("模型未返回替换映射");
        Set<Integer> available = validEpisodeSet(availableEpisodes, "原稿集数");
        Set<RowAddress> required = new HashSet<>();
        Set<RowAddress> explicitNotes = new HashSet<>();
        for (JsonNode row : replacementRows(sheets)) {
            RowAddress address = new RowAddress(row.get("sheetName").asText(), row.get("rowNumber").asInt());
            required.add(address);
            if ("note".equals(row.path("rowRoleHint").asText())) explicitNotes.add(address);
        }
        ObjectNode normalized = JSON.objectNode().put("kind", "mapping");
        ArrayNode rows = normalized.putArray("rows");
        Set<RowAddress> seen = new HashSet<>();
        boolean hasRule = false;
        for (JsonNode row : array(mapping.get("rows"), "映射行")) {
            object(row, "映射行");
            String sheetName = text(row.get("sheetName"), "工作表名称", true);
            int rowNumber = integer(row.get("rowNumber"), "Excel 行号");
            RowAddress address = new RowAddress(sheetName, rowNumber);
            if (!required.contains(address)) throw invalid("映射引用不存在或为空的替换表行：" + address);
            if (!seen.add(address)) throw invalid("替换表行重复分类：" + address);
            String type = text(row.get("type"), "行类型", true);
            if (!Set.of("rule", "header", "title", "note").contains(type)) throw invalid("替换表行类型无效：" + address);
            if (explicitNotes.contains(address) && !type.equals("note")) throw invalid("明确备注不能作为剧情或替换规则：" + address);
            String confidence = text(row.get("confidence"), "映射置信度", true);
            if (!Set.of("clear", "ambiguous").contains(confidence)) throw invalid("替换表映射置信度无效：" + address);
            ObjectNode item = rows.addObject().put("sheetName", sheetName).put("rowNumber", rowNumber)
                    .put("type", type).put("confidence", confidence).put("reason", text(row.get("reason"), "映射依据", true));
            Set<Integer> episodes = new TreeSet<>();
            for (JsonNode episode : array(row.get("episodes"), "对应集数")) {
                int number = integer(episode, "对应集数");
                if (!available.contains(number)) throw invalid("替换表映射包含原稿不存在的集数：第 " + number + " 集");
                if (!episodes.add(number)) throw invalid("替换表映射包含重复集数：第 " + number + " 集");
            }
            if (!type.equals("rule") && !episodes.isEmpty()) throw invalid("表头、标题和备注不能分配替换集数：" + address);
            ArrayNode selected = item.putArray("episodes");
            episodes.forEach(selected::add);
            hasRule |= type.equals("rule");
        }
        if (!seen.equals(required)) throw invalid("替换映射未覆盖替换表的全部非空行，不能遗漏规则");
        if (!hasRule) throw invalid("替换表未识别出实际替换规则");
        normalized.set("notes", textArray(mapping.get("notes"), "映射备注"));
        return normalized;
    }

    private void copyEntities(JsonNode source, ObjectNode target, String key, List<String> fields, String label, List<Integer> expected) {
        ArrayNode rows = target.putArray(key);
        Set<Integer> seen = new HashSet<>();
        for (JsonNode row : array(source.get(key), label)) {
            object(row, label + "行");
            int id = integer(row.get("id"), label + "序号");
            if (!seen.add(id)) throw invalid(label + "包含重复编号：" + id);
            ObjectNode copy = rows.addObject().put("id", id);
            for (String field : fields) {
                // 缺少特征依据时允许明确的空字符串，不迫使模型用姿态或虚构性格填格。
                // 字段本身仍须存在且为文本；姓名、身份、行动、结果和事件各栏继续必填。
                boolean nonempty = !key.equals("characters") || !field.equals("traits");
                copy.put(field, text(row.get(field), label + " " + field, nonempty));
            }
            if (key.equals("events")) resolveEpisodeReferences(copy.get("episodes").asText(), expected);
        }
    }

    private List<OutlineWorkbookRespVO.Row> bodyRows(OutlineWorkbookRespVO.Sheet sheet, int columns, ArrayNode notes) {
        List<OutlineWorkbookRespVO.Row> result = new ArrayList<>();
        Pattern numbering = sheet.name().equals("原文大纲") ? SINGLE_EPISODE : ENTITY_NUMBER;
        int lastNumberedRow = sheet.rows().stream().filter(row -> row.rowNumber() >= 3 && !row.cells().isEmpty())
                .filter(row -> numbering.matcher(row.cells().getFirst().strip()).matches())
                .mapToInt(OutlineWorkbookRespVO.Row::rowNumber).max().orElse(2);
        for (OutlineWorkbookRespVO.Row row : sheet.rows()) {
            if (row.rowNumber() < 3 || row.cells().stream().allMatch(String::isBlank)) continue;
            // 只识别独立尾行；编号正文即使以“说明”“来源”等开头也必须完整导入。
            String metadata = row.rowNumber() > lastNumberedRow ? metadata(row.cells()) : null;
            if (metadata != null) {
                notes.add(sheet.name() + "：" + metadata);
                continue;
            }
            if (row.cells().size() < columns) throw invalid("“" + sheet.name() + "”第 " + row.rowNumber() + " 行缺列");
            result.add(row);
        }
        return result.stream().sorted(Comparator.comparingInt(OutlineWorkbookRespVO.Row::rowNumber)).toList();
    }

    private String metadata(List<String> cells) {
        // 解析器会展开合并单元格，部分真实工作簿还在合并区内实际重复存值；同值只记录一次。
        List<String> values = cells.stream().map(String::strip).filter(value -> !value.isBlank()).distinct().toList();
        if (values.size() == 1) {
            String value = values.getFirst();
            return INLINE_METADATA.matcher(value).matches() || EXTRACTION_METHOD_NOTE.matcher(value).matches() ? value : null;
        }
        if (values.size() > 1 && METADATA_LABEL_CELL.matcher(values.getFirst()).matches()) {
            String label = values.getFirst().replaceFirst("\\s*[：:]$", "");
            return label + "：" + String.join("；", values.subList(1, values.size()));
        }
        // 未知非空行及“来源：完整说明”旁混有其他内容的行继续交给编号校验，不能悄悄丢弃。
        return null;
    }

    private Map<String, OutlineWorkbookRespVO.Sheet> indexSheets(List<OutlineWorkbookRespVO.Sheet> sheets) {
        if (sheets == null || sheets.isEmpty()) throw invalid("Excel 缺少工作表");
        Map<String, OutlineWorkbookRespVO.Sheet> indexed = new LinkedHashMap<>();
        for (OutlineWorkbookRespVO.Sheet sheet : sheets) {
            if (sheet == null || sheet.name() == null || sheet.name().isBlank() || sheet.rows() == null) throw invalid("Excel 工作表结构无效");
            if (indexed.putIfAbsent(sheet.name(), sheet) != null) throw invalid("Excel 工作表名称重复：" + sheet.name());
            Set<Integer> seen = new HashSet<>();
            for (OutlineWorkbookRespVO.Row row : sheet.rows()) {
                if (row == null || row.rowNumber() < 1 || row.cells() == null || row.cells().stream().anyMatch(value -> value == null)) {
                    throw invalid("“" + sheet.name() + "”包含无效单元格或行号");
                }
                if (!seen.add(row.rowNumber())) throw invalid("“" + sheet.name() + "”包含重复 Excel 行号");
            }
        }
        return indexed;
    }

    private Set<Integer> validEpisodeSet(List<Integer> episodes, String label) {
        if (episodes == null || episodes.isEmpty()) throw invalid(label + "不能为空");
        Set<Integer> result = new TreeSet<>();
        for (Integer episode : episodes) {
            if (episode == null || episode < 1) throw invalid(label + "必须是正整数");
            if (!result.add(episode)) throw invalid(label + "包含重复编号");
        }
        return result;
    }

    private int readNumber(String value, boolean episode, String label) {
        Matcher matcher = (episode ? SINGLE_EPISODE : ENTITY_NUMBER).matcher(value.strip());
        if (!matcher.matches()) throw invalid(label + "“" + value + "”格式无效，请使用正整数" + (episode ? "或“第1集”" : ""));
        return parsePositive(matcher.group(1), label);
    }

    private int parsePositive(String value, String label) {
        try {
            int parsed = Integer.parseInt(value);
            if (parsed < 1) throw invalid(label + "必须是正整数");
            return parsed;
        } catch (NumberFormatException exception) {
            throw invalid(label + "超出支持的正整数范围");
        }
    }

    private void copyCells(ObjectNode row, List<String> cells, List<String> fields) {
        for (int index = 0; index < fields.size(); index++) row.put(fields.get(index), cells.get(index + 1));
    }

    private void copyText(JsonNode source, ObjectNode target, List<String> fields, String label, boolean nonempty) {
        for (String field : fields) target.put(field, text(source.get(field), label + " " + field, nonempty));
    }

    private ArrayNode textArray(JsonNode value, String label) {
        ArrayNode result = JSON.arrayNode();
        for (JsonNode item : array(value, label)) result.add(text(item, label, false));
        return result;
    }

    private ArrayNode array(JsonNode value, String label) {
        if (value == null || !value.isArray()) throw invalid(label + "必须是数组");
        return (ArrayNode) value;
    }

    private void object(JsonNode value, String label) {
        if (value == null || !value.isObject()) throw invalid(label + "必须是对象");
    }

    private String text(JsonNode value, String label, boolean nonempty) {
        if (value == null || !value.isTextual()) throw invalid(label + "必须是文本");
        if (nonempty && value.asText().isBlank()) throw invalid(label + "不能为空");
        return value.asText();
    }

    private int integer(JsonNode value, String label) {
        if (value == null || !value.isIntegralNumber() || !value.canConvertToInt() || value.intValue() < 1) throw invalid(label + "必须是正整数");
        return value.intValue();
    }

    private BusinessException invalid(String message) {
        return new BusinessException(400, message);
    }

    private record RowAddress(String sheetName, int rowNumber) {
        @Override
        public String toString() {
            return sheetName + " 第 " + rowNumber + " 行";
        }
    }
}
