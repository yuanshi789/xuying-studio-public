package com.stonewu.fusion.controller.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.CommonResult;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.AutoReplacement;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.CreateExtraction;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.RuntimeUpgrade;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.SourceTest;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

@RestController
@RequestMapping("/api/outline/workflow")
@RequiredArgsConstructor
public class OutlineWorkflowController {
    private final OutlineWorkflowApplication application;
    @GetMapping("/rows")
    public CommonResult<JsonNode> rows() { return CommonResult.success(application.rows()); }
    @GetMapping("/capabilities")
    public CommonResult<JsonNode> capabilities() { return CommonResult.success(application.capabilities()); }
    @GetMapping("/jobs/{id}")
    public CommonResult<JsonNode> get(@PathVariable String id) { return CommonResult.success(application.detail(id)); }
    @PostMapping("/projects/{projectId}/extractions")
    public CommonResult<JsonNode> create(@PathVariable long projectId, @RequestBody CreateExtraction request) {
        return CommonResult.success(application.createExtraction(projectId, request));
    }
    @PostMapping("/jobs/{id}/videos/{episode}")
    public CommonResult<JsonNode> video(@PathVariable String id, @PathVariable int episode, @RequestPart("file") MultipartFile file) {
        return CommonResult.success(application.uploadVideo(id, episode, file));
    }
    @PostMapping("/jobs/{id}/start")
    public CommonResult<JsonNode> start(@PathVariable String id) { return CommonResult.success(application.start(id)); }
    @PostMapping("/jobs/{id}/source-test")
    public CommonResult<JsonNode> sourceTest(@PathVariable String id, @RequestBody(required = false) SourceTest request) {
        return CommonResult.success(application.createSourceTest(id, request));
    }
    @PostMapping("/projects/{projectId}/original")
    public CommonResult<JsonNode> original(@PathVariable long projectId, @RequestPart("file") MultipartFile file) {
        return CommonResult.success(application.importOriginal(projectId, file));
    }
    @PostMapping("/projects/{projectId}/replacements")
    public CommonResult<JsonNode> replace(@PathVariable long projectId, @RequestPart("file") MultipartFile file,
            @RequestParam long modelId, @RequestParam String originalJobId, @RequestParam(required = false) Integer tolerancePercent) {
        return CommonResult.success(application.replace(projectId, file, modelId, originalJobId, tolerancePercent));
    }
    @PostMapping("/projects/{projectId}/replacements/auto")
    public CommonResult<JsonNode> autoReplace(@PathVariable long projectId, @RequestBody AutoReplacement request) {
        return CommonResult.success(application.autoReplace(projectId, request));
    }
    @PostMapping("/jobs/{id}/stop")
    public CommonResult<JsonNode> stop(@PathVariable String id) { return CommonResult.success(application.stop(id)); }
    @PostMapping("/jobs/{id}/retry")
    public CommonResult<JsonNode> retry(@PathVariable String id) { return CommonResult.success(application.retry(id)); }
    @PostMapping("/jobs/{id}/runtime-upgrade")
    public CommonResult<JsonNode> upgradeRuntime(@PathVariable String id, @RequestBody RuntimeUpgrade upgrade) {
        return CommonResult.success(application.upgradeRuntime(id, upgrade));
    }
    @PostMapping("/jobs/{id}/review")
    public CommonResult<JsonNode> review(@PathVariable String id, @RequestBody JsonNode mapping) {
        return CommonResult.success(application.review(id, mapping));
    }
    @PostMapping("/jobs/{id}/discard")
    public CommonResult<JsonNode> discard(@PathVariable String id) { return CommonResult.success(application.discard(id)); }
    @PostMapping("/jobs/{id}/accept")
    public CommonResult<JsonNode> accept(@PathVariable String id) { return CommonResult.success(application.accept(id)); }
}
