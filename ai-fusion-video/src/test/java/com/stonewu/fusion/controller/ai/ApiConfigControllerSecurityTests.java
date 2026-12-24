package com.stonewu.fusion.controller.ai;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.PageResult;
import com.stonewu.fusion.controller.ai.vo.ApiConfigPageReqVO;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.ai.comfyui.ComfyUiWorkflowValidationService;
import com.stonewu.fusion.service.ai.provider.AiProviderService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class ApiConfigControllerSecurityTests {

    private AnnotationConfigApplicationContext context;
    private ApiConfigService configs;
    private ApiConfigController controller;

    @BeforeEach
    void initializeMethodSecurity() {
        context = new AnnotationConfigApplicationContext(TestConfiguration.class);
        configs = context.getBean(ApiConfigService.class);
        controller = context.getBean(ApiConfigController.class);
    }

    @AfterEach
    void closeContext() {
        SecurityContextHolder.clearContext();
        context.close();
    }

    @Test
    void ordinaryUserCannotReadSecretDetailOrAdminPage() {
        authenticate("USER");

        assertThatThrownBy(() -> controller.get(9L)).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> controller.page(new ApiConfigPageReqVO()))
                .isInstanceOf(AccessDeniedException.class);
        verifyNoInteractions(configs);
    }

    @Test
    void enabledListRedactsSecretsForAllRolesWithoutMutatingStoredConfiguration() throws Exception {
        ApiConfig entity = secretConfiguration();
        when(configs.getEnabledList()).thenReturn(List.of(entity));
        for (String role : List.of("USER", "ADMIN")) {
            authenticate(role);
            var result = controller.list();
            var safe = result.getData().getFirst();

            assertThat(safe.getId()).isEqualTo(9L);
            assertThat(safe.getName()).isEqualTo("测试平台");
            assertThat(safe.getApiUrl()).isEqualTo("https://example.invalid/v1");
            assertThat(safe.getApiKey()).isNull();
            assertThat(safe.getAppSecret()).isNull();
            assertThat(safe.getProxyPassword()).isNull();
            assertThat(new ObjectMapper().writeValueAsString(result))
                    .doesNotContain("fixture-api-key", "fixture-app-secret", "fixture-proxy-password");
        }
        assertThat(entity.getApiKey()).isEqualTo("fixture-api-key");
        assertThat(entity.getAppSecret()).isEqualTo("fixture-app-secret");
        assertThat(entity.getProxyPassword()).isEqualTo("fixture-proxy-password");
    }

    @Test
    void adminCanReadDetailAndPageForConfigurationEditing() {
        authenticate("ADMIN");
        ApiConfig entity = secretConfiguration();
        var pageRequest = new ApiConfigPageReqVO();
        when(configs.getById(9L)).thenReturn(entity);
        when(configs.getPage(null, null, null, pageRequest.getPageNo(), pageRequest.getPageSize()))
                .thenReturn(new PageResult<>(List.of(entity), 1L));

        var detail = controller.get(9L).getData();
        var page = controller.page(pageRequest).getData().getList().getFirst();

        assertThat(detail.getApiKey()).isEqualTo("fixture-api-key");
        assertThat(detail.getAppSecret()).isEqualTo("fixture-app-secret");
        assertThat(detail.getProxyPassword()).isEqualTo("fixture-proxy-password");
        assertThat(page.getApiKey()).isEqualTo(detail.getApiKey());
        assertThat(page.getAppSecret()).isEqualTo(detail.getAppSecret());
        assertThat(page.getProxyPassword()).isEqualTo(detail.getProxyPassword());
    }

    private void authenticate(String role) {
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(
                "fixture-user", "", List.of(new SimpleGrantedAuthority("ROLE_" + role))));
    }

    private ApiConfig secretConfiguration() {
        return ApiConfig.builder().id(9L).name("测试平台").platform("openai_compatible")
                .apiUrl("https://example.invalid/v1").apiKey("fixture-api-key")
                .appSecret("fixture-app-secret").proxyPassword("fixture-proxy-password")
                .status(1).build();
    }

    @Configuration(proxyBeanMethods = false)
    @EnableMethodSecurity
    static class TestConfiguration {
        @Bean
        ApiConfigService apiConfigService() {
            return mock(ApiConfigService.class);
        }

        @Bean
        ApiConfigController apiConfigController(ApiConfigService service) {
            return new ApiConfigController(service, mock(AiProviderService.class),
                    mock(ComfyUiWorkflowValidationService.class));
        }
    }
}
