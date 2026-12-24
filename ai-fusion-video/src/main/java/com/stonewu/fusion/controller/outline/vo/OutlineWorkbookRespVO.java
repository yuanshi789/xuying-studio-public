package com.stonewu.fusion.controller.outline.vo;

import java.util.List;
import java.util.Map;

/** 原始文件与完整工作表预览；所有行列坐标从 1 开始。 */
public record OutlineWorkbookRespVO(
        String fileName,
        String sourceUrl,
        List<Sheet> sheets,
        Canonical workbookCanonical) {

    public OutlineWorkbookRespVO(String fileName, String sourceUrl, List<Sheet> sheets) {
        this(fileName, sourceUrl, sheets, null);
    }

    public record Canonical(String version, String sourceSha256, List<Sheet> sheets) { }

    public record Sheet(String name, List<Row> rows, List<MergedRegion> mergedRegions, List<SourceCell> sourceCells) {
        public Sheet(String name, List<Row> rows, List<MergedRegion> mergedRegions) {
            this(name, rows, mergedRegions, List.of());
        }
    }

    public record Row(int rowNumber, List<String> cells, List<String> cellOrigins, String rowRoleHint, List<String> cellRoleHints) {
        public Row(int rowNumber, List<String> cells) { this(rowNumber, cells, List.of(), "unclassified", List.of()); }
    }

    public record SourceCell(String address, int rowNumber, int columnNumber, String kind, String text,
            String rawValue, String formulaExpression, Map<String, String> formulaAttributes,
            boolean cachePresent, String cachedKind, String cachedValue, String comment) { }

    public record MergedRegion(int firstRow, int lastRow, int firstColumn, int lastColumn) {
    }
}
