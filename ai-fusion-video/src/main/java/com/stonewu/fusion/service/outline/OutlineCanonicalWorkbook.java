package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import org.apache.poi.ss.usermodel.CellType;
import org.apache.poi.ss.usermodel.Row;
import org.apache.poi.ss.util.CellReference;
import org.apache.poi.ss.util.CellRangeAddress;
import org.apache.poi.xssf.usermodel.XSSFCell;
import org.apache.poi.xssf.usermodel.XSSFSheet;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.w3c.dom.NamedNodeMap;
import org.w3c.dom.Node;

import java.math.BigDecimal;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HexFormat;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/** Shared source-cell contract; never evaluates formulas or expands external links. */
final class OutlineCanonicalWorkbook {
    static final String VERSION = "canonical-xlsx-v1";
    private static final Set<String> NOTE_SHEETS = Set.of("备注", "说明", "填写说明", "使用说明", "模板说明", "备注说明");
    private static final Pattern NOTE_LABEL = Pattern.compile(
            "^(?:备注|说明|填写说明|使用说明|资料来源|内容来源|素材来源|版本核验|字数口径)(?:\\s*[：:]\\s*.*)?$", Pattern.DOTALL);

    private OutlineCanonicalWorkbook() { }

    static OutlineWorkbookRespVO.Canonical parse(byte[] bytes, XSSFWorkbook workbook) {
        if (workbook.getNumberOfSheets() > 20) throw invalid("最多支持20个工作表");
        List<OutlineWorkbookRespVO.Sheet> sheets = new ArrayList<>();
        int totalCells = 0, totalText = 0;
        for (int index = 0; index < workbook.getNumberOfSheets(); index++) {
            XSSFSheet sheet = workbook.getSheetAt(index);
            List<OutlineWorkbookRespVO.SourceCell> source = new ArrayList<>();
            int maximumRow = 0, maximumColumn = 0;
            for (Row row : sheet) for (var generic : row) {
                XSSFCell cell = (XSSFCell) generic;
                maximumRow = Math.max(maximumRow, cell.getRowIndex() + 1);
                maximumColumn = Math.max(maximumColumn, cell.getColumnIndex() + 1);
                OutlineWorkbookRespVO.SourceCell item = sourceCell(cell);
                if (!item.text().isEmpty() || item.formulaExpression() != null || item.comment() != null) source.add(item);
            }
            List<CellRangeAddress> merged = sheet.getMergedRegions().stream().sorted(
                    Comparator.comparingInt(CellRangeAddress::getFirstRow).thenComparingInt(CellRangeAddress::getFirstColumn)
                            .thenComparingInt(CellRangeAddress::getLastRow).thenComparingInt(CellRangeAddress::getLastColumn)).toList();
            for (CellRangeAddress region : merged) {
                maximumRow = Math.max(maximumRow, region.getLastRow() + 1);
                maximumColumn = Math.max(maximumColumn, region.getLastColumn() + 1);
            }
            if (maximumRow > 5000 || maximumColumn > 100) throw invalid("工作簿超过5000行或100列限制");
            totalCells += maximumRow * maximumColumn;
            if (totalCells > 100000) throw invalid("工作簿有效区域最多支持100000个单元格");
            String[][] display = new String[maximumRow][maximumColumn];
            String[][] origins = new String[maximumRow][maximumColumn];
            for (int row = 0; row < maximumRow; row++) for (int column = 0; column < maximumColumn; column++) {
                display[row][column] = ""; origins[row][column] = address(row + 1, column + 1);
            }
            for (var cell : source) display[cell.rowNumber() - 1][cell.columnNumber() - 1] = cell.text();
            for (CellRangeAddress region : merged) {
                String anchor = address(region.getFirstRow() + 1, region.getFirstColumn() + 1);
                String value = display[region.getFirstRow()][region.getFirstColumn()];
                for (int row = region.getFirstRow(); row <= region.getLastRow(); row++)
                    for (int column = region.getFirstColumn(); column <= region.getLastColumn(); column++) {
                        if (display[row][column].isEmpty()) display[row][column] = value;
                        if (display[row][column].equals(value)) origins[row][column] = anchor;
                    }
            }
            Set<Integer> retained = source.stream().map(OutlineWorkbookRespVO.SourceCell::rowNumber).collect(Collectors.toSet());
            List<OutlineWorkbookRespVO.Row> rows = new ArrayList<>();
            Set<Integer> noteColumns = new HashSet<>();
            for (int row = 0; row < maximumRow; row++) {
                List<String> cells = List.of(display[row]);
                for (String value : cells) totalText += value.length();
                if (cells.stream().allMatch(String::isBlank) && !retained.contains(row + 1)) continue;
                String first = cells.stream().filter(value -> !value.isBlank()).map(String::strip).findFirst().orElse("");
                boolean note = NOTE_SHEETS.contains(sheet.getSheetName()) || NOTE_LABEL.matcher(first).matches();
                if (row < 20 && cells.stream().filter(value -> !value.isBlank()).count() >= 2)
                    for (int column = 0; column < maximumColumn; column++)
                        if (Set.of("备注", "说明", "填写说明").contains(cells.get(column).strip())) noteColumns.add(column);
                List<String> hints = new ArrayList<>();
                if (!noteColumns.isEmpty()) for (int column = 0; column < maximumColumn; column++)
                    hints.add(noteColumns.contains(column) ? "note" : "unclassified");
                boolean inherited = false;
                for (int column = 0; column < maximumColumn; column++)
                    inherited |= !origins[row][column].equals(address(row + 1, column + 1));
                rows.add(new OutlineWorkbookRespVO.Row(row + 1, cells,
                        inherited ? List.of(origins[row]) : List.of(), note ? "note" : "unclassified", List.copyOf(hints)));
            }
            for (var cell : source) totalText += cell.text().length() + length(cell.formulaExpression())
                    + length(cell.cachedValue()) + length(cell.comment());
            if (totalText > 2000000) throw invalid("工作簿文本过长，请分批上传");
            List<OutlineWorkbookRespVO.MergedRegion> regions = merged.stream().map(region -> new OutlineWorkbookRespVO.MergedRegion(
                    region.getFirstRow() + 1, region.getLastRow() + 1, region.getFirstColumn() + 1, region.getLastColumn() + 1)).toList();
            source.sort(Comparator.comparingInt(OutlineWorkbookRespVO.SourceCell::rowNumber)
                    .thenComparingInt(OutlineWorkbookRespVO.SourceCell::columnNumber));
            sheets.add(new OutlineWorkbookRespVO.Sheet(sheet.getSheetName(), List.copyOf(rows), regions, List.copyOf(source)));
        }
        try {
            return new OutlineWorkbookRespVO.Canonical(VERSION,
                    HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)), List.copyOf(sheets));
        } catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }

    private static OutlineWorkbookRespVO.SourceCell sourceCell(XSSFCell cell) {
        var xml = cell.getCTCell();
        String raw = xml.isSetV() ? xml.getV() : null;
        String type = xml.isSetT() ? xml.getT().toString() : "";
        boolean formula = xml.isSetF();
        boolean present = xml.isSetV() && (raw != null && !raw.isEmpty() || "str".equals(type));
        String text;
        if (formula) text = present ? value(type, raw) : "";
        else if (cell.getCellType() == CellType.STRING) text = cell.getStringCellValue();
        else text = value(type, raw);
        String comment = cell.getCellComment() == null ? null : cell.getCellComment().getString().getString();
        Map<String, String> attributes = new TreeMap<>();
        if (formula) {
            NamedNodeMap nodes = xml.getF().getDomNode().getAttributes();
            if (nodes != null) for (int index = 0; index < nodes.getLength(); index++) {
                Node attribute = nodes.item(index);
                if (!attribute.getNodeName().startsWith("xmlns")) attributes.put(attribute.getNodeName(), attribute.getNodeValue());
            }
        }
        return new OutlineWorkbookRespVO.SourceCell(address(cell.getRowIndex() + 1, cell.getColumnIndex() + 1),
                cell.getRowIndex() + 1, cell.getColumnIndex() + 1, formula ? "formula" : kind(type, !text.isEmpty()),
                text, raw, formula ? xml.getF().getStringValue() : null, Map.copyOf(attributes),
                formula && present, formula ? kind(type, present) : null, formula && present ? raw : null, comment);
    }

    private static String value(String type, String raw) {
        if (raw == null) return "";
        if ("b".equals(type)) {
            if (!Set.of("0", "1").contains(raw)) throw invalid("工作簿布尔值无效");
            return "1".equals(raw) ? "TRUE" : "FALSE";
        }
        if ((type.isEmpty() || "n".equals(type)) && !raw.isEmpty()) {
            try { return new BigDecimal(raw).stripTrailingZeros().toPlainString(); }
            catch (NumberFormatException invalid) { throw invalid("工作簿数值无效"); }
        }
        return raw;
    }

    private static String kind(String type, boolean present) {
        if (!present) return "blank";
        return switch (type) {
            case "s", "str", "inlineStr" -> "string";
            case "b" -> "boolean";
            case "e" -> "error";
            case "d" -> "date";
            default -> "number";
        };
    }

    private static String address(int row, int column) { return CellReference.convertNumToColString(column - 1) + row; }
    private static int length(String value) { return value == null ? 0 : value.length(); }
    private static BusinessException invalid(String message) { return new BusinessException(400, message); }
}
