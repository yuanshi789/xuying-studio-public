package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import org.apache.poi.ss.usermodel.Row;
import org.apache.poi.ss.util.CellRangeAddress;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineWorkflowDocumentsTests {
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final JsonNodeFactory json = JsonNodeFactory.instance;

    @Test
    void importsThreeSheetsWithoutMutatingInputsAndPreservesSourceFootnotes() {
        List<OutlineWorkbookRespVO.Sheet> sheets = workbook();
        String before = sheets.toString();

        JsonNode result = documents.importOriginal(sheets);

        assertThat(result.path("kind").asText()).isEqualTo("original");
        assertThat(result.path("title").asText()).isEqualTo("《测试剧名》原文大纲");
        assertThat(documents.episodeNumbers(result)).containsExactly(1, 2, 3);
        assertThat(result.path("episodes").get(0).path("summary").asText()).isEqualTo("简介 1");
        assertThat(result.path("events").get(0).path("episodes").asText()).isEqualTo("第1—3集");
        assertThat(result.path("characters").get(0).path("name").asText()).isEqualTo("甲");
        assertThat(result.path("notes").get(0).asText()).isEqualTo("原文大纲：资料来源：源视频");
        assertThat(sheets.toString()).isEqualTo(before);
    }

    @Test
    void requiresAllThreeSheetsAndCompleteSecondRowHeaders() {
        List<OutlineWorkbookRespVO.Sheet> missing = new ArrayList<>(workbook());
        missing.remove(2);
        assertThatThrownBy(() -> documents.importOriginal(missing)).isInstanceOf(BusinessException.class).hasMessageContaining("核心人物");
        List<OutlineWorkbookRespVO.Sheet> header = replaceRow(workbook(), 0, row(2, "集数", "简介", "", "内容"));
        assertThatThrownBy(() -> documents.importOriginal(header)).hasMessageContaining("第 2 行");
        List<OutlineWorkbookRespVO.Sheet> shortRow = replaceRow(workbook(), 0, row(3, "第1集", "简介", "梗概"));
        assertThatThrownBy(() -> documents.importOriginal(shortRow)).hasMessageContaining("缺列");
    }

    @Test
    void importsExplicitFlashbackAndEchoReferencesWithoutLosingTheirOriginalLabels() {
        var sheets = replaceRow(workbook(), 1,
                row(3, "1", "事件", "背景／第2集回忆、第3集呼应", "甲", "经过", "结果"));
        String before = sheets.toString();
        JsonNode imported = documents.importOriginal(sheets);
        assertThat(imported.path("events").get(0).path("episodes").asText()).isEqualTo("第2集、第3集");
        assertThat(imported.path("importedEventReferenceLabels").get(0).path("originalReference").asText())
                .isEqualTo("背景／第2集回忆、第3集呼应");
        assertThat(imported.path("importedEventReferenceLabels").get(0).path("eventId").asInt()).isEqualTo(1);
        assertThat(sheets.toString()).isEqualTo(before);
        // 模型输出不能靠导入兼容跳过既有严格校验。
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("第2集回忆", List.of(1, 2, 3)))
                .hasMessageContaining("无法识别");
    }

    @ParameterizedTest
    @ValueSource(strings = {"背景", "第2集回忆2次", "第2集或第3集", "第4集回忆", "第3至2集回忆", "第2集回忆、"})
    void neverGuessesImportedEpisodeReferencesFromUnknownTextOrOutOfRangeNumbers(String reference) {
        var sheets = replaceRow(workbook(), 1, row(3, "1", "事件", reference, "甲", "经过", "结果"));
        assertThatThrownBy(() -> documents.importOriginal(sheets)).isInstanceOf(BusinessException.class);
    }

    @Test
    void importsActualSourceLabelWithoutTreatingItAsAnEpisodeOrHidingOtherCells() {
        String footnote = "来源：《离婚后，前夫全家都慌了》60集视频，01.mp4—60.mp4；集数按视频文件编号。";
        var sheets = replaceRow(workbook(), 0, row(6, footnote, footnote, footnote, footnote));
        JsonNode result = documents.importOriginal(sheets);
        assertThat(documents.episodeNumbers(result)).containsExactly(1, 2, 3);
        assertThat(result.path("notes").get(0).asText()).isEqualTo("原文大纲：" + footnote);
        var mixed = replaceRow(workbook(), 0, row(6, footnote, "另有正文，不能默默丢弃", "", ""));
        assertThatThrownBy(() -> documents.importOriginal(mixed)).hasMessageContaining("格式无效");
    }

    @ParameterizedTest
    @ValueSource(strings = {"来源", "资料来源", "内容来源", "素材来源", "版本核验", "字数口径", "备注", "说明"})
    void separatesExplicitMetadataTailLabelsFromAllThreeBodySheets(String label) {
        String note = label + "：保留这段元说明，不作为故事正文。";
        var sheets = replaceRow(workbook(), 0, row(6, note, note, note, note));
        sheets = replaceRow(sheets, 1, row(4, note, note, note, note, note, note));
        sheets = replaceRow(sheets, 2, row(4, label, "保留这段元说明，不作为故事正文。", "", "", "", ""));

        JsonNode result = documents.importOriginal(sheets);

        assertThat(documents.episodeNumbers(result)).containsExactly(1, 2, 3);
        assertThat(result.path("events")).hasSize(1);
        assertThat(result.path("characters")).hasSize(1);
        assertThat(result.path("notes")).hasSize(3);
        assertThat(result.path("notes").get(0).asText()).isEqualTo("原文大纲：" + note);
        assertThat(result.path("notes").get(1).asText()).isEqualTo("核心事件：" + note);
        assertThat(result.path("notes").get(2).asText()).isEqualTo("核心人物：" + note);
    }

    @Test
    void neverClassifiesNumberedEpisodeTextOrIntermediateRowsAsMetadata() {
        var sheets = replaceRow(workbook(), 0, row(5, "第3集", "说明：人物正在交代任务。", "内容来源：信中消息引发冲突。", "字数口径：是信中暗号，随后众人离开。"));
        JsonNode result = documents.importOriginal(sheets);
        assertThat(result.path("episodes").get(2).path("summary").asText()).isEqualTo("说明：人物正在交代任务。");
        assertThat(result.path("episodes").get(2).path("synopsis").asText()).isEqualTo("内容来源：信中消息引发冲突。");
        assertThat(result.path("episodes").get(2).path("content").asText()).contains("随后众人离开");
        assertThat(result.path("notes")).hasSize(1);

        var intermediate = replaceRow(workbook(), 0, row(4, "说明：正文中间的未知行不能跳过", "", "", ""));
        assertThatThrownBy(() -> documents.importOriginal(intermediate)).hasMessageContaining("格式无效");
        var unknown = replaceRow(workbook(), 0, row(6, "", "", "内容按人物命令归还，下一集继续。", ""));
        assertThatThrownBy(() -> documents.importOriginal(unknown)).hasMessageContaining("格式无效");
    }

    @Test
    void preservesSplitMetadataValuesWithoutDroppingDistinctCells() {
        var sheets = replaceRow(workbook(), 0, row(6, "来源：", "第一份明确来源", "第二份明确来源", "第二份明确来源"));
        JsonNode result = documents.importOriginal(sheets);
        assertThat(result.path("notes").get(0).asText()).isEqualTo("原文大纲：来源：第一份明确来源；第二份明确来源");
        var emptyLabel = replaceRow(workbook(), 0, row(6, "说明：", "", "", ""));
        assertThatThrownBy(() -> documents.importOriginal(emptyLabel)).hasMessageContaining("格式无效");
    }

    @Test
    void preservesVersionVerificationTailAndNeverRemovesNumberedStoryText() {
        String note = "版本核验：https://example.com/series（官方标注102集）；分集内容依据公开整片时间轴"
                + "https://example.com/video按剧情顺序近似还原，平台实际切点可能略有差异。";
        var sheets = replaceRow(workbook(), 0, row(6, note, note, note, note));
        sheets = replaceRow(sheets, 0, row(5, "第3集", "版本核验：主角正在辨认真伪。", "众人核对报告版本。", "报告的版本核验暴露了伪造，主角留下证据。"));

        JsonNode result = documents.importOriginal(sheets);

        assertThat(result.path("notes")).hasSize(1);
        assertThat(result.path("notes").get(0).asText()).isEqualTo("原文大纲：" + note);
        assertThat(result.path("episodes").get(2).path("summary").asText()).isEqualTo("版本核验：主角正在辨认真伪。");
        assertThat(result.path("episodes").get(2).path("content").asText()).isEqualTo("报告的版本核验暴露了伪造，主角留下证据。");
        assertThat(documents.episodeNumbers(result)).containsExactly(1, 2, 3);
    }

    @ParameterizedTest
    @ValueSource(strings = {"repeated", "merged", "partial", "split"})
    void importsAndExportsRepresentativeRealWorkbookMetadataAndContainedTitleMerges(String layout) throws Exception {
        byte[] bytes = representativeWorkbook(layout);
        byte[] unchanged = bytes.clone();
        OutlineWorkbookProcessor processor = new OutlineWorkbookProcessor();

        JsonNode imported = documents.importOriginal(processor.parse(bytes));

        assertThat(imported.path("title").asText()).isEqualTo("《结构验收》原文大纲");
        assertThat(documents.episodeNumbers(imported)).containsExactly(1);
        assertThat(imported.path("episodes").get(0).path("content").asText()).isEqualTo("正文中的消息来源：人物所述内容必须保留。");
        assertThat(imported.path("notes")).hasSize(3);
        if (layout.equals("partial")) {
            assertThat(imported.path("notes").get(1).asText()).contains("字数口径");
            assertThat(imported.path("notes").get(2).asText()).contains("内容按各集画面及对白归纳");
        }
        JsonNode roundTrip = documents.importOriginal(processor.parse(processor.export(bytes, documents.toExport(imported))));
        assertThat(roundTrip.path("episodes")).isEqualTo(imported.path("episodes"));
        assertThat(roundTrip.path("events")).isEqualTo(imported.path("events"));
        assertThat(roundTrip.path("characters")).isEqualTo(imported.path("characters"));
        assertThat(bytes).isEqualTo(unchanged);
    }

    private byte[] representativeWorkbook(String layout) throws Exception {
        try (XSSFWorkbook workbook = new XSSFWorkbook(); ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            for (String name : List.of("原文大纲", "核心事件", "核心人物")) {
                var sheet = workbook.createSheet(name);
                int width = name.equals("原文大纲") ? 4 : 6;
                sheet.createRow(0).createCell(0).setCellValue("《结构验收》" + name);
                sheet.addMergedRegionUnsafe(new CellRangeAddress(0, 0, 0, width - 1));
                if (layout.equals("partial") && name.equals("核心事件"))
                    sheet.addMergedRegionUnsafe(new CellRangeAddress(0, 0, 0, 4));
                Row header = sheet.createRow(1);
                for (int column = 0; column < width; column++) header.createCell(column).setCellValue(column == 0 && width == 4 ? "" : "表头" + column);
                List<String> values = name.equals("原文大纲")
                        ? List.of("第1集", "简介", "梗概", "正文中的消息来源：人物所述内容必须保留。")
                        : name.equals("核心事件") ? List.of("1", "核心事件", "第1集", "人物甲", "事件经过", "本集结果")
                        : List.of("1", "人物甲", "身份", "特征", "行动", "状态");
                Row body = sheet.createRow(2);
                for (int column = 0; column < width; column++) body.createCell(column).setCellValue(values.get(column));
                if (layout.equals("partial")) {
                    if (!name.equals("原文大纲")) continue;
                    List<String> notes = List.of("来源：用户提供的第1集视频。", "字数口径：不计标点、空格及换行。",
                            "内容按各集画面及对白归纳；人物身份与事件先后以剧中已呈现信息为依据。");
                    for (int index = 0; index < notes.size(); index++) {
                        sheet.createRow(62 + index).createCell(2).setCellValue(notes.get(index));
                        sheet.addMergedRegion(new CellRangeAddress(62 + index, 62 + index, 2, 3));
                    }
                } else {
                    Row note = sheet.createRow(8);
                    if (layout.equals("split")) {
                        note.createCell(0).setCellValue("来源");
                        note.createCell(1).setCellValue("用户提供的第1集视频。");
                        sheet.addMergedRegion(new CellRangeAddress(8, 8, 1, width - 1));
                    } else {
                        String text = layout.equals("repeated") ? "内容来源：用户提供的第1集视频。" : "素材来源：用户提供的第1集视频。";
                        int copies = layout.equals("repeated") ? width : 1;
                        for (int column = 0; column < copies; column++) note.createCell(column).setCellValue(text);
                        sheet.addMergedRegion(new CellRangeAddress(8, 8, 0, width - 1));
                    }
                }
            }
            workbook.write(output);
            return output.toByteArray();
        }
    }

    @Test
    void rejectsMergedEpisodeRangesAndDuplicateEpisodesRatherThanGuessing() {
        List<OutlineWorkbookRespVO.Sheet> range = replaceRow(workbook(), 0, row(3, "第1—3集", "简介", "梗概", "内容"));
        assertThatThrownBy(() -> documents.importOriginal(range)).hasMessageContaining("格式无效");
        List<OutlineWorkbookRespVO.Sheet> duplicate = replaceRow(workbook(), 0, row(4, "第1集", "简介", "梗概", "内容"));
        assertThatThrownBy(() -> documents.importOriginal(duplicate)).hasMessageContaining("重复");
        List<OutlineWorkbookRespVO.Sheet> eventId = replaceRow(workbook(), 1, row(3, "第1集", "事件", "1", "甲", "经过", "结果"));
        assertThatThrownBy(() -> documents.importOriginal(eventId)).hasMessageContaining("序号");
    }

    @Test
    void rejectsUnknownBodyRowsAndDuplicateExcelCoordinates() {
        List<OutlineWorkbookRespVO.Sheet> unknown = replaceRow(workbook(), 0, row(6, "其他说明", "", "", ""));
        assertThatThrownBy(() -> documents.importOriginal(unknown)).hasMessageContaining("格式无效");
        List<OutlineWorkbookRespVO.Sheet> sheets = new ArrayList<>(workbook());
        List<OutlineWorkbookRespVO.Row> rows = new ArrayList<>(sheets.getFirst().rows());
        rows.add(row(3, "第4集", "简介", "梗概", "内容"));
        sheets.set(0, sheet("原文大纲", rows));
        assertThatThrownBy(() -> documents.importOriginal(sheets)).hasMessageContaining("重复 Excel 行号");
    }

    @Test
    void validatesExactEpisodeSetAndCanonicalizesOrderWithoutEditingSource() {
        ObjectNode source = result();
        ArrayNode episodes = (ArrayNode) source.get("episodes");
        JsonNode first = episodes.remove(0);
        episodes.add(first);
        String unchanged = source.toString();

        JsonNode normalized = documents.validateResult(source, List.of(3, 1, 2), "original");

        assertThat(documents.episodeNumbers(normalized)).containsExactly(1, 2, 3);
        assertThat(normalized.path("episodes").get(0).path("episode").asInt()).isEqualTo(1);
        assertThat(source.toString()).isEqualTo(unchanged);
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2), "original")).hasMessageContaining("预期集数");
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3, 4), "original")).hasMessageContaining("预期集数");
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3), "replacement")).hasMessageContaining("类型");
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3), null)).isInstanceOf(BusinessException.class).hasMessageContaining("类型");
    }

    @Test
    void rejectsBlankBodyMissingEntityFieldsAndNonIntegerEpisodeNumbers() {
        ObjectNode blank = result();
        ((ObjectNode) blank.path("episodes").get(0)).put("summary", " \n ");
        assertThatThrownBy(() -> documents.validateResult(blank, List.of(1, 2, 3), "original")).hasMessageContaining("不能为空");
        ObjectNode incomplete = result();
        ((ObjectNode) incomplete.path("characters").get(0)).remove("outcome");
        assertThatThrownBy(() -> documents.validateResult(incomplete, List.of(1, 2, 3), "original")).hasMessageContaining("outcome");
        ObjectNode decimal = result();
        ((ObjectNode) decimal.path("episodes").get(0)).put("episode", 1.5);
        assertThatThrownBy(() -> documents.validateResult(decimal, List.of(1, 2, 3), "original")).hasMessageContaining("正整数");
        ObjectNode emptyEvents = result();
        emptyEvents.putArray("events");
        emptyEvents.putArray("characters");
        assertThat(documents.validateResult(emptyEvents, List.of(1, 2, 3), "original").path("events")).isEmpty();
    }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void acceptsExplicitEmptyTraitsWithoutInventingTextOrChangingOtherCharacterFields(String kind) {
        ObjectNode source = result().put("kind", kind);
        ObjectNode character = (ObjectNode) source.path("characters").get(0);
        character.put("traits", "");
        JsonNode unchanged = source.deepCopy();

        JsonNode normalized = documents.validateResult(source, List.of(1, 2, 3), kind);

        assertThat(normalized.path("characters")).isEqualTo(unchanged.path("characters"));
        assertThat(normalized.path("characters").get(0).path("traits").isTextual()).isTrue();
        assertThat(normalized.path("characters").get(0).path("traits").asText()).isEmpty();
        assertThat(source).isEqualTo(unchanged);
        assertThat(documents.toExport(normalized).sheets().get(2).rows().getFirst())
                .containsExactly("1", "甲", "主角", "", "解决困难", "完成目标");
    }

    @ParameterizedTest
    @ValueSource(strings = {"missing", "null", "number", "boolean", "array", "object"})
    void stillRequiresTraitsFieldToBeAnExplicitString(String invalidType) {
        ObjectNode source = result();
        ObjectNode character = (ObjectNode) source.path("characters").get(0);
        switch (invalidType) {
            case "missing" -> character.remove("traits");
            case "null" -> character.putNull("traits");
            case "number" -> character.put("traits", 1);
            case "boolean" -> character.put("traits", false);
            case "array" -> character.putArray("traits");
            case "object" -> character.putObject("traits");
            default -> throw new AssertionError("unexpected case");
        }
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3), "original"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("traits必须是文本");
    }

    @ParameterizedTest
    @ValueSource(strings = {"name", "identity", "arc", "outcome"})
    void doesNotRelaxOtherRequiredCharacterFieldsWhenTraitsAreEmpty(String field) {
        ObjectNode source = result();
        ObjectNode character = (ObjectNode) source.path("characters").get(0);
        character.put("traits", "").put(field, " \n ");
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3), "original"))
                .isInstanceOf(BusinessException.class).hasMessageContaining(field + "不能为空");
        character.remove(field);
        assertThatThrownBy(() -> documents.validateResult(source, List.of(1, 2, 3), "original"))
                .isInstanceOf(BusinessException.class).hasMessageContaining(field + "必须是文本");
    }

    @Test
    void preservesEmptyTraitsDuringAnUnrelatedAuthorizedQualityPatch() {
        ObjectNode source = result();
        ((ArrayNode) source.path("episodes")).remove(2);
        ((ArrayNode) source.path("episodes")).remove(1);
        ((ObjectNode) source.path("events").get(0)).put("episodes", "第1集");
        ((ObjectNode) source.path("characters").get(0)).put("traits", "");
        ObjectNode response = json.objectNode().put("kind", "quality_repair").put("episode", 1);
        response.putObject("fields").put("content", "人物甲为解决困难采取行动，最终完成目标。");
        response.putArray("notes");

        JsonNode repaired = OutlineQualityPatch.merge(response, 1, source, Set.of("content"));

        assertThat(repaired.path("characters")).isEqualTo(source.path("characters"));
        assertThat(repaired.path("characters").get(0).path("traits").asText()).isEmpty();
        assertThat(OutlineQualityPatch.validateCheckpoint(repaired, source, Set.of("content"))).isEqualTo(repaired);
    }

    @ParameterizedTest
    @ValueSource(strings = {"original", "replacement"})
    void exportsAndReimportsEmptyTraitsUsingRealTemplateWithoutFillerOrSourceChanges(String kind) throws Exception {
        byte[] template = Files.readAllBytes(Path.of("../ai-fusion-video-web/public/templates/outline-template.xlsx"));
        byte[] unchanged = template.clone();
        OutlineWorkbookProcessor processor = new OutlineWorkbookProcessor();
        // 导入已有原文的空特征与模型生成的空特征采用同一文档契约。
        var inputSheets = replaceRow(workbook(), 2, row(3, "1", "甲", "主角", "", "解决困难", "完成目标"));
        ObjectNode source = ((ObjectNode) documents.importOriginal(inputSheets)).put("kind", kind);

        byte[] exported = processor.export(template, documents.toExport(source));
        JsonNode roundTrip = documents.importOriginal(processor.parse(exported));

        assertThat(roundTrip.path("characters")).isEqualTo(source.path("characters"));
        assertThat(roundTrip.path("characters").get(0).path("traits").asText()).isEmpty();
        assertThat(roundTrip.path("events")).isEqualTo(source.path("events"));
        assertThat(roundTrip.path("episodes")).isEqualTo(source.path("episodes"));
        assertThat(template).isEqualTo(unchanged);
        try (XSSFWorkbook original = new XSSFWorkbook(new ByteArrayInputStream(template));
             XSSFWorkbook output = new XSSFWorkbook(new ByteArrayInputStream(exported))) {
            var blankTraits = output.getSheet("核心人物").getRow(2).getCell(3);
            assertThat(blankTraits.getStringCellValue()).isEmpty();
            assertThat(blankTraits.getCellStyle().getIndex())
                    .isEqualTo(original.getSheet("核心人物").getRow(2).getCell(3).getCellStyle().getIndex());
            assertThat(output.getSheet("核心人物").getRow(2).getCell(4).getStringCellValue()).isEqualTo("解决困难");
            assertThat(output.getSheet("核心人物").getRow(2).getCell(5).getStringCellValue()).isEqualTo("完成目标");
        }
    }

    @Test
    void checksEventReferencesAndEntityIdsIndependently() {
        ObjectNode invalid = result();
        ((ObjectNode) invalid.path("events").get(0)).put("id", 99).put("episodes", "第4集");
        assertThatThrownBy(() -> documents.validateResult(invalid, List.of(1, 2, 3), "original")).hasMessageContaining("第4集");
        ((ObjectNode) invalid.path("events").get(0)).put("episodes", "第1集");
        assertThat(documents.validateResult(invalid, List.of(1, 2, 3), "original").path("events").get(0).path("id").asInt()).isEqualTo(99);
        ((ArrayNode) invalid.get("events")).add(invalid.path("events").get(0).deepCopy());
        assertThatThrownBy(() -> documents.validateResult(invalid, List.of(1, 2, 3), "original")).hasMessageContaining("重复编号");
    }

    @Test
    void parsesExplicitReferencesAndRejectsUnboundedOrUnavailableRanges() {
        assertThat(documents.resolveEpisodeReferences("第1—3集、第5集", List.of(1, 2, 3, 5))).containsExactly(1, 2, 3, 5);
        assertThat(documents.resolveEpisodeReferences("1,2,3；第2至3集", List.of(1, 2, 3))).containsExactly(1, 2, 3);
        assertThat(documents.resolveEpisodeReferences("第 1 集 至 第 3 集", List.of(1, 2, 3))).containsExactly(1, 2, 3);
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("1-2147483647", List.of(1, 2))).hasMessageContaining("范围以外");
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("1-99999999999999", List.of(1, 2))).hasMessageContaining("正整数范围");
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("第1至3集", List.of(1, 3, 4))).hasMessageContaining("第2集");
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("第3—1集", List.of(1, 2, 3))).hasMessageContaining("无效范围");
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("全剧", List.of(1, 2, 3))).hasMessageContaining("无法识别");
        assertThatThrownBy(() -> documents.resolveEpisodeReferences("1,", List.of(1))).hasMessageContaining("无法识别");
    }

    @Test
    void exportsAllThreeSheetsWithTitlesAndPreservesRealTemplateBytes() throws Exception {
        byte[] template = Files.readAllBytes(Path.of("../ai-fusion-video-web/public/templates/outline-template.xlsx"));
        byte[] unchanged = template.clone();
        OutlineWorkbookProcessor processor = new OutlineWorkbookProcessor();
        var request = documents.toExport(result());
        assertThat(request.sheets()).extracting(value -> value.sheetName()).containsExactly("原文大纲", "核心事件", "核心人物");
        assertThat(request.sheets()).allSatisfy(value -> {
            assertThat(value.startRow()).isEqualTo(3);
            assertThat(value.title()).isEqualTo("《测试剧名》" + value.sheetName());
        });

        byte[] exported = processor.export(template, request);
        JsonNode roundTrip = documents.importOriginal(processor.parse(exported));

        assertThat(template).isEqualTo(unchanged);
        assertThat(roundTrip.get("episodes")).isEqualTo(result().get("episodes"));
        assertThat(roundTrip.get("events")).isEqualTo(result().get("events"));
        assertThat(roundTrip.get("characters")).isEqualTo(result().get("characters"));
    }

    @Test
    void allowsBlankSourceTitleAndEmptyCoreSheetsWhileBoundingExportTitle() {
        ObjectNode source = result();
        source.put("title", "《》原文大纲");
        source.putArray("events");
        source.putArray("characters");
        var exported = documents.toExport(source);
        assertThat(exported.sheets().getFirst().title()).isNull();
        assertThat(exported.sheets().get(1).rows()).isEmpty();
        source.put("title", "长".repeat(195));
        assertThatThrownBy(() -> documents.toExport(source)).hasMessageContaining("194");
    }

    @Test
    void retainsEveryReplacementRowWithoutAssumingTemplateOrEpisodeFromOrdinal() {
        List<OutlineWorkbookRespVO.Sheet> sheets = replacements();
        JsonNode rows = documents.replacementRows(sheets);
        assertThat(rows.size()).isEqualTo(3);
        assertThat(rows.get(2).path("rowNumber").asInt()).isEqualTo(12);
        JsonNode mapped = documents.validateMapping(mapping(), sheets, List.of(2, 3));
        assertThat(mapped.path("rows").get(2).path("episodes").get(0).asInt()).isEqualTo(2);
        assertThat(mapped.path("rows").get(2).path("rowNumber").asInt()).isEqualTo(12);
    }

    @Test
    void retainsAmbiguousAndEmptyRuleMappingsForReviewWithoutInventingEpisodes() {
        ObjectNode mapping = mapping();
        ObjectNode rule = (ObjectNode) mapping.path("rows").get(2);
        rule.put("confidence", "ambiguous").putArray("episodes");
        JsonNode normalized = documents.validateMapping(mapping, replacements(), List.of(2, 3));
        assertThat(normalized.path("rows").get(2).path("confidence").asText()).isEqualTo("ambiguous");
        assertThat(normalized.path("rows").get(2).path("episodes")).isEmpty();
        rule.put("confidence", "clear");
        assertThat(documents.validateMapping(mapping, replacements(), List.of(2, 3)).path("rows").get(2).path("episodes")).isEmpty();
    }

    @Test
    void rejectsOmittedDuplicateUnknownAndEmptyReplacementCoordinates() {
        ObjectNode missing = mapping();
        ((ArrayNode) missing.get("rows")).remove(0);
        assertThatThrownBy(() -> documents.validateMapping(missing, replacements(), List.of(2, 3))).hasMessageContaining("全部非空行");
        ObjectNode duplicate = mapping();
        ((ArrayNode) duplicate.get("rows")).add(duplicate.path("rows").get(2).deepCopy());
        assertThatThrownBy(() -> documents.validateMapping(duplicate, replacements(), List.of(2, 3))).hasMessageContaining("重复分类");
        ObjectNode nonexistent = mapping();
        ((ObjectNode) nonexistent.path("rows").get(2)).put("rowNumber", 10);
        assertThatThrownBy(() -> documents.validateMapping(nonexistent, replacements(), List.of(2, 3))).hasMessageContaining("不存在或为空");
    }

    @Test
    void rejectsOutOfSourceMappingEpisodesAndTreatingHeaderAsRuleScope() {
        ObjectNode outside = mapping();
        ((ObjectNode) outside.path("rows").get(2)).putArray("episodes").add(12);
        assertThatThrownBy(() -> documents.validateMapping(outside, replacements(), List.of(2, 3))).hasMessageContaining("原稿不存在");
        ObjectNode header = mapping();
        ((ObjectNode) header.path("rows").get(1)).putArray("episodes").add(2);
        assertThatThrownBy(() -> documents.validateMapping(header, replacements(), List.of(2, 3))).hasMessageContaining("不能分配");
        ObjectNode unsupported = mapping();
        ((ObjectNode) unsupported.path("rows").get(2)).put("confidence", "likely");
        assertThatThrownBy(() -> documents.validateMapping(unsupported, replacements(), List.of(2, 3))).hasMessageContaining("置信度");
    }

    private ObjectNode result() {
        return (ObjectNode) documents.importOriginal(workbook());
    }

    private List<OutlineWorkbookRespVO.Sheet> workbook() {
        return List.of(
                sheet("原文大纲", List.of(
                        row(1, "《测试剧名》原文大纲"), row(2, "", "剧情简介", "剧情梗概", "本集内容"),
                        row(3, "第1集", "简介 1", "梗概 1", "正文 1"), row(4, "2", "简介 2", "梗概 2", "正文 2"),
                        row(5, "第 3 集", "简介 3", "梗概 3", "正文 3"),
                        row(6, "资料来源：源视频", "资料来源：源视频", "资料来源：源视频", "资料来源：源视频"))),
                sheet("核心事件", List.of(row(2, "序号", "事件", "涉及集数", "人物", "概述", "结果"),
                        row(3, "1", "相遇", "第1—3集", "甲", "发生的事件", "结成伙伴"))),
                sheet("核心人物", List.of(row(2, "序号", "人物", "身份", "特征", "弧光", "状态"),
                        row(3, "1", "甲", "主角", "勇敢", "解决困难", "完成目标"))));
    }

    private List<OutlineWorkbookRespVO.Sheet> replacements() {
        return List.of(sheet("自定义替换方案", List.of(
                row(1, "替换方案"), row(7, "编号", "原故事", "替换要求"), row(10, "", "", ""),
                row(12, "99", "甲在第二集相遇", "改成乙"))));
    }

    private ObjectNode mapping() {
        ObjectNode result = json.objectNode().put("kind", "mapping");
        ArrayNode rows = result.putArray("rows");
        mappingRow(rows, 1, "title");
        mappingRow(rows, 7, "header");
        mappingRow(rows, 12, "rule").putArray("episodes").add(2);
        result.putArray("notes");
        return result;
    }

    private ObjectNode mappingRow(ArrayNode target, int rowNumber, String type) {
        ObjectNode row = target.addObject().put("sheetName", "自定义替换方案").put("rowNumber", rowNumber)
                .put("type", type).put("reason", "依据原文第二集相遇事件").put("confidence", "clear");
        row.putArray("episodes");
        return row;
    }

    private OutlineWorkbookRespVO.Row row(int number, String... cells) {
        return new OutlineWorkbookRespVO.Row(number, List.of(cells));
    }

    private OutlineWorkbookRespVO.Sheet sheet(String name, List<OutlineWorkbookRespVO.Row> rows) {
        return new OutlineWorkbookRespVO.Sheet(name, rows, List.of());
    }

    private List<OutlineWorkbookRespVO.Sheet> replaceRow(List<OutlineWorkbookRespVO.Sheet> source, int sheetIndex, OutlineWorkbookRespVO.Row row) {
        List<OutlineWorkbookRespVO.Sheet> sheets = new ArrayList<>(source);
        OutlineWorkbookRespVO.Sheet sheet = sheets.get(sheetIndex);
        List<OutlineWorkbookRespVO.Row> rows = new ArrayList<>(sheet.rows());
        rows.removeIf(existing -> existing.rowNumber() == row.rowNumber());
        rows.add(row);
        sheets.set(sheetIndex, sheet(sheet.name(), rows));
        return sheets;
    }
}
