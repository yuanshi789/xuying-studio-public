package com.stonewu.fusion.controller.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.common.CommonResult;
import com.stonewu.fusion.controller.outline.vo.OutlineExportReqVO;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.security.SecurityUtils;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.http.ContentDisposition;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Locale;
import java.util.Set;

@Tag(name = "视频大纲工作簿")
@RestController
@RequestMapping("/api/outline")
@RequiredArgsConstructor
public class OutlineWorkbookController {

    private static final MediaType XLSX = MediaType.parseMediaType(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    private static final Set<String> PURPOSES = Set.of("template", "source", "replacements");

    private final OutlineWorkbookProcessor processor;
    private final MediaStorageService storage;
    private final ProjectService projects;

    @Operation(summary = "保留原文件并解析大纲模板、原稿或替换表")
    @PostMapping(value = "/import", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public CommonResult<OutlineWorkbookRespVO> importWorkbook(
            @RequestPart("file") MultipartFile file,
            @RequestParam("projectId") Long projectId,
            @RequestParam("purpose") String purpose) {
        long userId = authorize(projectId);
        if (!PURPOSES.contains(purpose)) {
            throw new BusinessException(400, "请选择模板、原稿或替换表");
        }
        byte[] bytes = read(file);
        OutlineWorkbookRespVO.Canonical canonical = processor.parseCanonical(bytes);
        List<OutlineWorkbookRespVO.Sheet> sheets = canonical.sheets();
        String original = storage.storeBytes(bytes,
                "outline/" + userId + "/" + projectId + "/" + purpose, "xlsx");
        return CommonResult.success(new OutlineWorkbookRespVO(
                file.getOriginalFilename(), original, sheets, canonical));
    }

    @Operation(summary = "在模板副本中导出大纲，保留原模板")
    @PostMapping(value = "/export", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public ResponseEntity<byte[]> exportWorkbook(
            @RequestPart("template") MultipartFile template,
            @RequestParam("projectId") Long projectId,
            @Valid @RequestPart("request") OutlineExportReqVO request) {
        authorize(projectId);
        byte[] result = processor.export(read(template), request);
        String filename = ContentDisposition.attachment()
                .filename("大纲导出.xlsx", StandardCharsets.UTF_8).build().toString();
        return ResponseEntity.ok()
                .contentType(XLSX)
                .header(HttpHeaders.CONTENT_DISPOSITION, filename)
                .header(HttpHeaders.CACHE_CONTROL, "no-store")
                .body(result);
    }

    private long authorize(Long projectId) {
        long userId = SecurityUtils.requireCurrentUserId();
        if (projectId == null || !projects.canAccessProject(projectId, userId)) {
            throw new BusinessException(403, "无权访问此项目");
        }
        return userId;
    }

    private byte[] read(MultipartFile file) {
        String filename = file.getOriginalFilename();
        if (filename == null || !filename.toLowerCase(Locale.ROOT).endsWith(".xlsx")) {
            throw new BusinessException(400, "请上传 XLSX 工作簿");
        }
        if (file.isEmpty() || file.getSize() > 10 * 1024 * 1024) {
            throw new BusinessException(400, "XLSX 文件大小必须在 1B 到 10MB 之间");
        }
        try {
            return file.getBytes();
        } catch (IOException exception) {
            throw new BusinessException(400, "无法读取上传文件");
        }
    }
}
