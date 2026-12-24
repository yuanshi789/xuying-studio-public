package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineCanonicalWorkbookTests {
    private final OutlineWorkbookProcessor processor = new OutlineWorkbookProcessor();

    @Test
    void canonicalCellsPreserveActualRowsMergedScopesFormulaCachesAndSeparateNotes() throws Exception {
        byte[] bytes = fixture();
        var canonical = processor.parseCanonical(bytes);
        var sheet = canonical.sheets().getFirst();
        assertThat(canonical.version()).isEqualTo("canonical-xlsx-v1");
        assertThat(sheet.rows()).extracting(OutlineWorkbookRespVO.Row::rowNumber).containsExactly(1, 2, 4, 5, 7, 8, 9, 11);
        var fifth = sheet.rows().stream().filter(row -> row.rowNumber() == 5).findFirst().orElseThrow();
        assertThat(fifth.cells()).containsExactly("第1至2集", "京城", "洛阳", "只改地点，保留其他剧情");
        assertThat(fifth.cellOrigins()).containsExactly("A4", "B5", "C5", "D5");
        assertThat(fifth.cellRoleHints()).containsExactly("unclassified", "unclassified", "unclassified", "note");
        var formula = sheet.sourceCells().stream().filter(cell -> cell.address().equals("A7")).findFirst().orElseThrow();
        assertThat(formula.formulaExpression()).isEqualTo("1+1");
        assertThat(formula.formulaAttributes()).containsEntry("t", "shared").containsEntry("si", "0").containsEntry("ref", "A7:A8");
        assertThat(formula.cachePresent()).isTrue();
        assertThat(formula.cachedValue()).isEqualTo("2.0");
        assertThat(formula.text()).isEqualTo("2");
        assertThat(sheet.sourceCells().stream().filter(cell -> cell.address().equals("C4")).findFirst().orElseThrow().comment())
                .isEqualTo("单元格注释，不是替换正文");
        assertThat(sheet.rows().stream().filter(row -> row.rowNumber() == 9).findFirst().orElseThrow().rowRoleHint()).isEqualTo("note");
        var notes = canonical.sheets().get(1);
        assertThat(notes.sourceCells().stream().filter(cell -> cell.address().equals("A3")).findFirst().orElseThrow().cachePresent()).isFalse();
        assertThat(notes.rows().stream().filter(row -> row.rowNumber() == 3).findFirst().orElseThrow().cells()).containsExactly("");
        processor.requireExecutableCanonical(canonical);
        assertThat(bytes).isEqualTo(fixture());
        String output = System.getProperty("canonical.snapshot.output");
        if (output != null) Files.writeString(Path.of(output), new ObjectMapper().writerWithDefaultPrettyPrinter().writeValueAsString(canonical));
    }

    @Test
    void missingFormulaCacheIsVisibleAndBlocksExecutionWithoutEvaluation() throws Exception {
        byte[] updated;
        try (var workbook = new XSSFWorkbook(new ByteArrayInputStream(fixture())); var output = new ByteArrayOutputStream()) {
            workbook.getSheetAt(0).createRow(14).createCell(0).setCellFormula("40+2");
            workbook.write(output); updated = output.toByteArray();
        }
        var canonical = processor.parseCanonical(updated);
        var source = canonical.sheets().getFirst().sourceCells().stream().filter(cell -> cell.address().equals("A15")).findFirst().orElseThrow();
        assertThat(source.formulaExpression()).isEqualTo("40+2");
        assertThat(source.cachePresent()).isFalse();
        assertThat(source.text()).isEmpty();
        assertThatThrownBy(() -> processor.requireExecutableCanonical(canonical)).hasMessageContaining("A15").hasMessageContaining("缓存");
    }

    private byte[] fixture() throws Exception {
        try (var stream = getClass().getResourceAsStream("/outline/canonical-contract.xlsx")) {
            return stream.readAllBytes();
        }
    }
}
