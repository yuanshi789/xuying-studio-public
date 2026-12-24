package com.stonewu.fusion.service.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineExportReqVO;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import org.apache.poi.ss.usermodel.Cell;
import org.apache.poi.ss.usermodel.CellType;
import org.apache.poi.ss.usermodel.Font;
import org.apache.poi.ss.usermodel.Row;
import org.apache.poi.ss.usermodel.Sheet;
import org.apache.poi.ss.util.CellRangeAddress;
import org.apache.poi.xssf.usermodel.XSSFSheet;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.springframework.stereotype.Component;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/** 无状态的 XLSX 处理器，不缓存用户文件，也不读取单元格中的外部链接。 */
@Component
public class OutlineWorkbookProcessor {

    private static final int MAX_ROWS = 5000;
    private static final int MAX_COLUMNS = 100;
    private static final int MAX_CELLS = 100000;
    private static final int MAX_TEXT_LENGTH = 2000000;
    private static final long MAX_EXPANDED_BYTES = 64L * 1024 * 1024;

    public List<OutlineWorkbookRespVO.Sheet> parse(byte[] bytes) {
        return parseCanonical(bytes).sheets();
    }

    public OutlineWorkbookRespVO.Canonical parseCanonical(byte[] bytes) {
        validateArchive(bytes);
        try (XSSFWorkbook workbook = new XSSFWorkbook(new ByteArrayInputStream(bytes))) {
            return OutlineCanonicalWorkbook.parse(bytes, workbook);
        } catch (BusinessException exception) {
            throw exception;
        } catch (IOException | RuntimeException exception) {
            throw invalid("无法读取 XLSX 文件，请检查文件是否损坏或加密");
        }
    }

    /** Formula cache absence/error is explicit; never substitute formula text or invented values. */
    public void requireExecutableCanonical(OutlineWorkbookRespVO.Canonical canonical) {
        for (OutlineWorkbookRespVO.Sheet sheet : canonical.sheets()) {
            Set<Integer> notes = sheet.rows().stream().filter(row -> "note".equals(row.rowRoleHint()))
                    .map(OutlineWorkbookRespVO.Row::rowNumber).collect(Collectors.toSet());
            for (OutlineWorkbookRespVO.SourceCell cell : sheet.sourceCells()) {
                boolean noteColumn = sheet.rows().stream().filter(row -> row.rowNumber() == cell.rowNumber())
                        .anyMatch(row -> row.cellRoleHints().size() >= cell.columnNumber()
                                && "note".equals(row.cellRoleHints().get(cell.columnNumber() - 1)));
                if ("formula".equals(cell.kind()) && !notes.contains(cell.rowNumber()) && !noteColumn
                        && (!cell.cachePresent() || "error".equals(cell.cachedKind())))
                    throw invalid(sheet.name() + "!" + cell.address() + "公式没有有效的已有缓存值；禁止自行计算或把公式当内容");
            }
        }
    }

    public byte[] export(byte[] template, OutlineExportReqVO request) {
        validateArchive(template);
        validateExport(request);
        try (XSSFWorkbook workbook = new XSSFWorkbook(new ByteArrayInputStream(template));
             ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            for (OutlineExportReqVO.Sheet target : request.sheets()) {
                XSSFSheet sheet = workbook.getSheet(target.sheetName());
                if (sheet == null) {
                    throw invalid("模板中不存在工作表：" + target.sheetName());
                }
                normalizeContainedMerges(sheet);
                int start = target.startRow() - 1;
                int end = Math.max(sheet.getLastRowNum(), start + target.rows().size() - 1);
                for (CellRangeAddress merged : sheet.getMergedRegions()) {
                    end = Math.max(end, merged.getLastRow());
                }
                if (end >= MAX_ROWS) {
                    throw invalid("模板正文超出 5000 行限制");
                }
                int width = exportWidth(sheet, target);
                if (end >= start) {
                    removeOutputMerges(sheet, new CellRangeAddress(start, end, 0, width - 1));
                }
                Row styleRow = sheet.getRow(start);
                short templateRowHeight = styleRow == null ? sheet.getDefaultRowHeight() : styleRow.getHeight();
                // 正文是替换区：清除模板示例或旧原稿，避免导出未匹配到的集数。
                // 写入前保留样式行；目标列以外的公式和备注保持不变。
                for (Row row : sheet) {
                    if (row.getRowNum() < start) {
                        continue;
                    }
                    for (int column = 0; column < width; column++) {
                        Cell cell = row.getCell(column);
                        if (cell != null) {
                            cell.setBlank();
                        }
                    }
                }
                for (int index = 0; index < target.rows().size(); index++) {
                    int rowNumber = start + index;
                    Row row = sheet.getRow(rowNumber);
                    if (row == null) {
                        row = sheet.createRow(rowNumber);
                        if (styleRow != null) {
                            row.setHeight(templateRowHeight);
                            if (styleRow.isFormatted()) {
                                row.setRowStyle(styleRow.getRowStyle());
                            }
                        }
                    }
                    List<String> values = target.rows().get(index);
                    for (int column = 0; column < values.size(); column++) {
                        Cell cell = row.getCell(column);
                        if (cell == null) {
                            cell = row.createCell(column, CellType.STRING);
                            Cell styleCell = styleRow == null ? null : styleRow.getCell(column);
                            if (styleCell != null) {
                                cell.setCellStyle(styleCell.getCellStyle());
                            }
                        }
                        // 字符串写入防止以 =、+、- 或 @ 开头的剧情被解释成公式。
                        cell.setBlank();
                        cell.setCellValue(values.get(column) == null ? "" : values.get(column));
                    }
                    expandTextRow(sheet, row, values.size());
                }
                if (target.title() != null && !target.title().isBlank()) {
                    Row titleRow = sheet.getRow(0);
                    if (titleRow == null) {
                        titleRow = sheet.createRow(0);
                    }
                    Cell titleCell = titleRow.getCell(0);
                    if (titleCell == null) {
                        titleCell = titleRow.createCell(0, CellType.STRING);
                    }
                    titleCell.setBlank();
                    titleCell.setCellValue(target.title());
                }
                trimBlankTail(sheet, start + Math.max(1, target.rows().size()) - 1);
            }
            workbook.write(output);
            return output.toByteArray();
        } catch (BusinessException exception) {
            throw exception;
        } catch (IOException | RuntimeException exception) {
            throw invalid("无法导出工作簿，请检查模板是否有效");
        }
    }

    /** 仅扩高新正文的输出行；按显示宽度保守估算，保留模板字号、列宽及原行高下限。 */
    private void expandTextRow(XSSFSheet sheet, Row row, int columns) {
        double requiredHeight = row.getHeightInPoints();
        for (int column = 0; column < columns; column++) {
            Cell cell = row.getCell(column);
            if (cell == null || cell.getStringCellValue().isBlank()) continue;
            Font font = sheet.getWorkbook().getFontAt(cell.getCellStyle().getFontIndex());
            double fontPoints = Math.max(1, font.getFontHeightInPoints());
            double availableWidth = Math.max(fontPoints, sheet.getColumnWidthInPixels(column) * 0.75
                    - 8 - cell.getCellStyle().getIndention() * fontPoints * 1.5);
            int lines = 0;
            for (String paragraph : cell.getStringCellValue().split("\\R", -1)) {
                int paragraphLines = 1;
                double usedWidth = 0;
                if (cell.getCellStyle().getWrapText()) for (int codePoint : paragraph.codePoints().toArray()) {
                    double characterWidth = displayWidth(codePoint) * fontPoints;
                    if (usedWidth > 0 && usedWidth + characterWidth > availableWidth) {
                        paragraphLines++;
                        usedWidth = 0;
                    }
                    usedWidth += characterWidth;
                }
                lines += paragraphLines;
            }
            requiredHeight = Math.max(requiredHeight, lines * fontPoints * 1.35 + 6);
        }
        if (requiredHeight <= row.getHeightInPoints()) return;
        float height = (float) Math.min(409, Math.ceil(requiredHeight));
        if (height > row.getHeightInPoints()) row.setHeightInPoints(height);
    }

    private double displayWidth(int codePoint) {
        int type = Character.getType(codePoint);
        if (type == Character.NON_SPACING_MARK || type == Character.ENCLOSING_MARK
                || type == Character.FORMAT) return 0;
        if (codePoint == '\t') return 2.4;
        if (Character.isWhitespace(codePoint)) return 0.4;
        Character.UnicodeScript script = Character.UnicodeScript.of(codePoint);
        if (script == Character.UnicodeScript.HAN || script == Character.UnicodeScript.HIRAGANA
                || script == Character.UnicodeScript.KATAKANA || script == Character.UnicodeScript.HANGUL
                || (codePoint >= 0x3000 && codePoint <= 0x303f)
                || (codePoint >= 0xff01 && codePoint <= 0xff60) || codePoint >= 0x1f000) return 1.05;
        return 0.65;
    }

    /** 只裁剪输出副本的空白尾行，避免两集结果仍带着全集模板的空白页。 */
    private void trimBlankTail(XSSFSheet sheet, int lastOutputRow) {
        int lastRequired = lastOutputRow;
        for (Row row : sheet) {
            for (Cell cell : row) {
                if (cell.getCellComment() != null || cell.getHyperlink() != null
                        || (cell.getCellType() != CellType.BLANK
                        && (cell.getCellType() != CellType.STRING || !cell.getStringCellValue().isBlank()))) {
                    lastRequired = Math.max(lastRequired, row.getRowNum());
                }
            }
        }
        // 剩余合并区属于未改写的模板内容，不能裁掉它们。
        for (CellRangeAddress region : sheet.getMergedRegions()) {
            lastRequired = Math.max(lastRequired, region.getLastRow());
        }
        for (int index = sheet.getLastRowNum(); index > lastRequired; index--) {
            Row row = sheet.getRow(index);
            if (row != null) sheet.removeRow(row);
        }
        for (int rowBreak : sheet.getRowBreaks()) {
            if (rowBreak > lastRequired) sheet.removeRowBreak(rowBreak);
        }
    }

    private void validateExport(OutlineExportReqVO request) {
        if (request == null || request.sheets() == null || request.sheets().isEmpty()
                || request.sheets().size() > 20) {
            throw invalid("请选择要导出的工作表");
        }
        Set<String> names = new HashSet<>();
        int cells = 0;
        int textLength = 0;
        for (OutlineExportReqVO.Sheet sheet : request.sheets()) {
            if (sheet == null || sheet.sheetName() == null || !names.add(sheet.sheetName())
                    || sheet.rows() == null
                    || sheet.startRow() < 1 || sheet.startRow() + (long) sheet.rows().size() - 1 > MAX_ROWS) {
                throw invalid("工作表、起始行或导出行数无效，工作表不可重复");
            }
            if (sheet.title() != null && sheet.title().length() > 200) {
                throw invalid("工作表标题不能超过 200 个字符");
            }
            for (List<String> row : sheet.rows()) {
                if (row == null || row.isEmpty() || row.size() > MAX_COLUMNS) {
                    throw invalid("每行必须包含 1 到 100 个单元格");
                }
                cells += row.size();
                for (String value : row) {
                    if (value != null && value.length() > 32767) {
                        throw invalid("单个单元格文本不能超过 32767 个字符");
                    }
                    textLength += value == null ? 0 : value.length();
                }
            }
        }
        if (cells > MAX_CELLS || textLength > MAX_TEXT_LENGTH) {
            throw invalid("导出内容过多，请分批导出");
        }
    }

    private int exportWidth(XSSFSheet sheet, OutlineExportReqVO.Sheet target) {
        int width = target.rows().stream().mapToInt(List::size).max().orElse(0);
        if (width == 0) {
            Row header = sheet.getRow(target.startRow() - 2);
            width = header == null ? 0 : header.getLastCellNum();
        }
        if (width <= 0 || width > MAX_COLUMNS) {
            throw invalid("空正文导出需要起始行前一行包含有效表头");
        }
        return width;
    }

    private void normalizeContainedMerges(XSSFSheet sheet) {
        List<CellRangeAddress> regions = sheet.getMergedRegions().stream()
                .sorted(Comparator.comparingLong(this::area).reversed())
                .toList();
        List<CellRangeAddress> kept = new ArrayList<>();
        for (CellRangeAddress region : regions) {
            if (kept.stream().anyMatch(outer -> contains(outer, region))) {
                continue;
            }
            if (kept.stream().anyMatch(other -> other.intersects(region))) {
                throw invalid("模板“" + sheet.getSheetName() + "”存在交叉合并单元格，请先修正模板");
            }
            kept.add(region);
        }
        if (kept.size() == regions.size()) {
            return;
        }
        for (int index = sheet.getNumMergedRegions() - 1; index >= 0; index--) {
            sheet.removeMergedRegion(index);
        }
        kept.forEach(sheet::addMergedRegion);
    }

    private void removeOutputMerges(XSSFSheet sheet, CellRangeAddress output) {
        for (int index = sheet.getNumMergedRegions() - 1; index >= 0; index--) {
            CellRangeAddress merged = sheet.getMergedRegion(index);
            if (!merged.intersects(output)) {
                continue;
            }
            if (!contains(output, merged)) {
                throw invalid("导出区域与模板合并单元格 " + merged.formatAsString() + " 相交，请调整起始行");
            }
            sheet.removeMergedRegion(index);
        }
    }

    private boolean contains(CellRangeAddress outer, CellRangeAddress inner) {
        return outer.getFirstRow() <= inner.getFirstRow() && outer.getLastRow() >= inner.getLastRow()
                && outer.getFirstColumn() <= inner.getFirstColumn()
                && outer.getLastColumn() >= inner.getLastColumn();
    }

    private long area(CellRangeAddress region) {
        return (region.getLastRow() - region.getFirstRow() + 1L)
                * (region.getLastColumn() - region.getFirstColumn() + 1L);
    }

    private void validateArchive(byte[] bytes) {
        if (bytes == null || bytes.length == 0 || bytes.length > 10 * 1024 * 1024) {
            throw invalid("XLSX 文件大小必须在 1B 到 10MB 之间");
        }
        try (ZipInputStream archive = new ZipInputStream(new ByteArrayInputStream(bytes))) {
            long total = 0;
            int entries = 0;
            byte[] buffer = new byte[8192];
            ZipEntry entry;
            while ((entry = archive.getNextEntry()) != null) {
                if (++entries > 2000) {
                    throw invalid("工作簿内部文件过多");
                }
                if (entry.getName().toLowerCase(Locale.ROOT).endsWith("vbaproject.bin")) {
                    throw invalid("请上传不含宏的 XLSX 文件");
                }
                int count;
                while ((count = archive.read(buffer)) != -1) {
                    total += count;
                    if (total > MAX_EXPANDED_BYTES) {
                        throw invalid("工作簿解压后超过 64MB，请精简后上传");
                    }
                }
            }
            if (entries == 0) {
                throw invalid("文件不是有效的 XLSX 工作簿");
            }
        } catch (IOException exception) {
            throw invalid("文件不是有效的 XLSX 工作簿");
        }
    }

    private BusinessException invalid(String message) {
        return new BusinessException(400, message);
    }
}
