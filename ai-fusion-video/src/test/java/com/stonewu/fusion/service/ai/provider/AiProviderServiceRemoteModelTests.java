package com.stonewu.fusion.service.ai.provider;

import cn.hutool.json.JSONUtil;
import com.stonewu.fusion.controller.ai.vo.RemoteModelVO;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.ai.ModelPresetService;
import com.stonewu.fusion.service.ai.model.AiModelMetadataResolver;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class AiProviderServiceRemoteModelTests {
    @ParameterizedTest
    @ValueSource(strings = {"gpt-6.2-astra", "gpt-6.3-astra"})
    void untypedDirectoryEntryEnablesOnlyVerifiedFrameInput(String id) {
        var presets = new ModelPresetService();
        presets.init();
        var contexts = mock(AiProviderContextFactory.class);
        var provider = mock(AiProvider.class);
        var context = AiProviderContext.builder().platform("openai_compatible").build();
        when(contexts.createForApiConfig(7L)).thenReturn(context);
        when(provider.supports("openai_compatible")).thenReturn(true);
        when(provider.listRemoteModels(context)).thenReturn(List.of(
                RemoteModelVO.builder().id(id).displayName(id).build(),
                RemoteModelVO.builder().id(id + "-custom").displayName(id).build(),
                RemoteModelVO.builder().id(id).modelType(2).build()));
        var service = new AiProviderService(contexts, new AiProviderRegistry(List.of(provider)),
                new AiModelMetadataResolver(mock(ApiConfigService.class)), presets);
        var rows = service.listRemoteModels(7L);
        assertThat(rows.getFirst().getModelType()).isOne();
        assertThat(rows.getFirst().getModelProtocol()).isNull();
        assertThat(rows.getFirst().getCapabilityPresetCode()).isEqualTo(id);
        var preset = presets.getPreset(id);
        assertThat(JSONUtil.toList(preset.getJSONArray("multimodalInputTypes"), String.class)).containsExactly("image");
        assertThat(JSONUtil.toList(preset.getJSONObject("multimodalInputTransports").getJSONArray("image"), String.class))
                .containsExactly("base64");
        assertThat(rows.get(1).getModelType()).isNull();
        assertThat(rows.get(1).getCapabilityPresetCode()).isNull();
        assertThat(rows.get(2).getModelType()).isEqualTo(2);
        assertThat(rows.get(2).getCapabilityPresetCode()).isNull();
        assertThat(presets.allowsFrameInputOptIn("ollama", id)).isFalse();
        assertThat(presets.findRemotePresetCode("ollama", id, 1)).isNull();
        assertThat(presets.findRemotePresetCode("openai_compatible", id, 1)).isEqualTo(id);
        assertThat(presets.findRemotePresetCode("openai_compatible", id + " ", 1)).isNull();
    }
}
