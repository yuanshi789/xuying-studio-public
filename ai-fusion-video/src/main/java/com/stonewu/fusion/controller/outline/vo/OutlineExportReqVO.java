package com.stonewu.fusion.controller.outline.vo;

import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.List;

/** 替换显式指定的工作表正文，列从 A 列开始；空 rows 清空正文，原模板始终不变。 */
public record OutlineExportReqVO(
        @NotEmpty @Size(max = 20) List<@Valid Sheet> sheets) {

    public record Sheet(
            @NotBlank String sheetName,
            @Size(max = 200) String title,
            @Min(1) @Max(5000) int startRow,
            @NotNull @Size(max = 5000) List<@NotEmpty @Size(max = 100) List<@Size(max = 32767) String>> rows) {
    }
}
