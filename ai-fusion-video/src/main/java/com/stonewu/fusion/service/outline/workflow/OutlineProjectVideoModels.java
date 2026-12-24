package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.AiModelMultimodalCapabilities;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.ai.provider.AiProviderContextFactory;
import com.stonewu.fusion.service.ai.provider.AiProviderRegistry;
import com.stonewu.fusion.service.ai.provider.DashScopeAiProvider;
import com.stonewu.fusion.service.ai.provider.GeminiAiProvider;
import com.stonewu.fusion.service.ai.provider.OpenAiCompatibleAiProvider;
import com.stonewu.fusion.service.ai.provider.VertexAiProvider;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.Locale;
import java.util.function.Function;
import java.util.stream.Collectors;

/** 模型列表、管理员分配与执行器使用同一条视频输入准入规则，不向客户端发送服务参数。 */
@Component
@RequiredArgsConstructor
public class OutlineProjectVideoModels {
    private final AiModelService catalog;
    private final ApiConfigService services;
    private final AiProviderContextFactory contexts;
    private final AiProviderRegistry providers;

    public AiModel require(Long id) {
        if (id == null) throw new BusinessException(400, "请选择视频提取模型");
        AiModel model = catalog.getById(id);
        if (!supportsFrames(model)) OutlineProjectVideoExtraction.validateModel(model);
        if (!id.equals(model.getId())) throw new BusinessException(409, "视频提取模型已变化，请重新选择");
        requireProtocol(model, model.getApiConfigId() == null ? null : services.getById(model.getApiConfigId()));
        return model;
    }

    static boolean supportsFrames(AiModel model) {
        String image = AiModelMultimodalCapabilities.TYPE_IMAGE;
        return model != null && model.getId() != null && model.getCode() != null && !model.getCode().isBlank()
                && Integer.valueOf(1).equals(model.getStatus()) && Integer.valueOf(1).equals(model.getModelType())
                && model.getMultimodalInputTypes() != null && model.getMultimodalInputTypes().contains(image)
                && model.getMultimodalInputTransports() != null && model.getMultimodalInputTransports().get(image) != null
                && model.getMultimodalInputTransports().get(image).contains(AiModelMultimodalCapabilities.TRANSPORT_BASE64);
    }

    List<Long> availableIds() { return availableIds(false); }
    List<Long> availableFrameIds() { return availableIds(true); }

    private List<Long> availableIds(boolean frames) {
        var apis = services.getEnabledList().stream().collect(Collectors.toMap(ApiConfig::getId, Function.identity()));
        return catalog.getListByType(1).stream()
                .filter(m -> frames ? supportsFrames(m) : !supportsFrames(m) && OutlineProjectVideoExtraction.supportsModel(m))
                .filter(model -> {
                    try {
                        requireProtocol(model, apis.get(model.getApiConfigId()));
                        return true;
                    } catch (BusinessException unavailable) {
                        return false;
                    }
                }).map(AiModel::getId).toList();
    }

    private void requireProtocol(AiModel model, ApiConfig api) {
        if (api == null || model.getApiConfigId() == null || !model.getApiConfigId().equals(api.getId())
                || !Integer.valueOf(1).equals(api.getStatus()))
            throw new BusinessException(400, "视频提取模型绑定的 API 未配置或已停用，请联系管理员");
        var context = contexts.createForModel(model, api);
        boolean frames = supportsFrames(model);
        if (!frames && "openai_responses".equals(context.getPlatform())) throw unsupportedResponses();
        var provider = providers.getProvider(context);
        if (frames) return;
        if (provider instanceof OpenAiCompatibleAiProvider openAi) {
            if (openAi.shouldUseResponsesApi(context)) throw unsupportedResponses();
            if (model.getCode().toLowerCase(Locale.ROOT).startsWith("gpt-"))
                throw new BusinessException(400, "该模型请使用图片 Base64 输入，由本机抽帧和转写，不能直接提交 MP4");
        } else if (!(provider instanceof GeminiAiProvider || provider instanceof VertexAiProvider
                || provider instanceof DashScopeAiProvider)) {
            throw new BusinessException(400, "当前对话协议不能发送视频，请更换支持视频输入的模型");
        }
    }

    private static BusinessException unsupportedResponses() {
        return new BusinessException(400, "OpenAI Responses 协议不支持视频输入，请更换模型");
    }
}
