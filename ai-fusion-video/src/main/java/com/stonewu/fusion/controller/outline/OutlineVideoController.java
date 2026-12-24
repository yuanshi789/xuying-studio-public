package com.stonewu.fusion.controller.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.common.CommonResult;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.security.SecurityUtils;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

@Tag(name = "视频大纲证据")
@RestController
@RequestMapping("/api/outline")
@RequiredArgsConstructor
public class OutlineVideoController {

    private final ProjectService projects;
    private final OutlineVideoEvidenceProcessor evidence;

    @PostMapping(value = "/prepare-video", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @Operation(summary = "保留单集视频并生成带时间戳的抽帧与语音转写证据")
    public CommonResult<OutlineVideoEvidenceRespVO> prepare(
            @RequestPart("file") MultipartFile file,
            @RequestParam("projectId") Long projectId) {
        long userId = SecurityUtils.requireCurrentUserId();
        if (projectId == null || !projects.canAccessProject(projectId, userId)) {
            throw new BusinessException(403, "无权访问此项目");
        }
        // The former synchronous frame/ASR endpoint is kept only as a
        // compatibility route for old clients.  New extraction must enter
        // the native MP4 workflow so that the frozen evidence profile,
        // source provenance and delivery gate cannot be bypassed.
        throw new BusinessException(410, "旧视频证据接口已停用，请使用视频大纲工作流");
    }
}
