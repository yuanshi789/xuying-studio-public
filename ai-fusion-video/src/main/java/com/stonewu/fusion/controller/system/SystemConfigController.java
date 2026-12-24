package com.stonewu.fusion.controller.system;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.common.CommonResult;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.entity.system.SystemConfig;
import com.stonewu.fusion.security.SecurityUtils;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.outline.workflow.OutlineProjectVideoModels;
import com.stonewu.fusion.service.system.SystemConfigService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

/**
 * 系统配置 Controller
 */
@Tag(name = "系统配置")
@RestController
@RequestMapping("/api/system/config")
@RequiredArgsConstructor
public class SystemConfigController {

    private final SystemConfigService systemConfigService;
    private final AiModelService models;
    private final ApiConfigService services;
    private final OutlineProjectVideoModels videoModels;
    @Value("${OUTLINE_EXTRACTION_ENGINE:native}")
    private String extractionEngine = "native";
    private static final String EXTRACT_MODEL = "outline_extract_model_id";
    private static final String REPLACE_MODEL = "outline_replace_model_id";
    private static final List<String> WORKSPACE_KEYS = List.of(
            SystemConfigService.RESOURCE_BASE_URL_KEY, EXTRACT_MODEL, REPLACE_MODEL);

    @Operation(summary = "获取当前角色可见的系统配置")
    @GetMapping
    public CommonResult<List<SystemConfig>> list() {
        if (SecurityUtils.isAdmin()) return CommonResult.success(systemConfigService.getAll());
        return CommonResult.success(WORKSPACE_KEYS.stream()
                .map(key -> SystemConfig.builder().configKey(key).configValue(systemConfigService.getValue(key)).build())
                .filter(entry -> entry.getConfigValue() != null)
                .toList());
    }

    @Operation(summary = "获取单个配置值")
    @GetMapping("/{key}")
    public CommonResult<String> get(@PathVariable String key) {
        if (!WORKSPACE_KEYS.contains(key) && !SecurityUtils.isAdmin()) {
            throw new AccessDeniedException("无权查看此系统设置");
        }
        return CommonResult.success(systemConfigService.getValue(key));
    }

    @Operation(summary = "保存配置（批量）")
    @PutMapping
    @PreAuthorize("hasRole('ADMIN')")
    public CommonResult<Boolean> save(@RequestBody Map<String, String> configs) {
        return saveChecked(configs);
    }

    @Operation(summary = "为旧模型启用图片输入并保存大纲默认模型")
    @PutMapping(params = "enableFrameInput=true")
    @PreAuthorize("hasRole('ADMIN')")
    @Transactional
    public CommonResult<Boolean> saveWithFrameInput(@RequestBody Map<String, String> configs) {
        if (!configs.containsKey(EXTRACT_MODEL) || !List.of(EXTRACT_MODEL, REPLACE_MODEL).containsAll(configs.keySet())) {
            throw new BusinessException(400, "请仅提交原文提取模型和可选的替换模型");
        }
        models.enableFrameInputForAssignment(requireModelId(configs.get(EXTRACT_MODEL)));
        return saveChecked(configs);
    }

    private CommonResult<Boolean> saveChecked(Map<String, String> configs) {
        if (configs.containsKey(EXTRACT_MODEL)) validateModel(configs.get(EXTRACT_MODEL), true);
        if (configs.containsKey(REPLACE_MODEL)) validateModel(configs.get(REPLACE_MODEL), false);
        systemConfigService.saveValues(configs);
        return CommonResult.success(true);
    }

    private long requireModelId(String value) {
        if (value == null || !value.matches("[1-9][0-9]{0,15}")) {
            throw new BusinessException(400, "模型编号无效");
        }
        return Long.parseLong(value);
    }

    private void validateModel(String value, boolean extract) {
        if ("".equals(value)) return; // 清空默认值，改为在创建任务时选择。
        long modelId = requireModelId(value);
        if (extract && "project-video".equalsIgnoreCase(extractionEngine.trim())) {
            videoModels.require(modelId);
            return;
        }
        AiModel model = models.getById(modelId);
        if (model == null || !Integer.valueOf(1).equals(model.getStatus()) || !Integer.valueOf(1).equals(model.getModelType())) {
            throw new BusinessException(400, "请选择已启用的文本模型");
        }
        if (extract && (model.getMultimodalInputTypes() == null || !model.getMultimodalInputTypes().contains("image")
                || model.getMultimodalInputTransports() == null
                || !model.getMultimodalInputTransports().getOrDefault("image", List.of()).contains("base64"))) {
            throw new BusinessException(400, "原文提取需要支持图片输入的模型");
        }
        ApiConfig service = model.getApiConfigId() == null ? null : services.getById(model.getApiConfigId());
        if (service == null || !Integer.valueOf(1).equals(service.getStatus())) {
            throw new BusinessException(400, "模型服务不存在或已停用");
        }
    }
}
