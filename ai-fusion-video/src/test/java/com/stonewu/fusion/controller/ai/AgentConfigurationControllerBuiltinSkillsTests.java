package com.stonewu.fusion.controller.ai;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.config.AgentScopeV2Properties;
import com.stonewu.fusion.config.CorsProperties;
import com.stonewu.fusion.security.SecurityConfig;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.security.SecurityUserDetailsService;
import com.stonewu.fusion.security.TokenAuthenticationFilter;
import com.stonewu.fusion.security.TokenService;
import com.stonewu.fusion.service.ai.agentscope.mcp.AgentMcpServerService;
import com.stonewu.fusion.service.ai.agentscope.mcp.AgentUserMcpRuntimeRegistry;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentScopeSkillRegistry;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentSkillImportService;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentUserSkillService;
import com.stonewu.fusion.service.ai.agentscope.state.AgentStateCleanupPolicyService;
import com.stonewu.fusion.service.ai.agentscope.workspace.AgentWorkspaceConfigService;
import com.stonewu.fusion.service.ai.agentscope.workspace.AgentWorkspaceMigrationService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Import;
import org.springframework.mock.web.MockServletContext;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.context.support.AnnotationConfigWebApplicationContext;
import org.springframework.web.servlet.config.annotation.EnableWebMvc;

import java.nio.file.Path;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.user;
import static org.springframework.security.test.web.servlet.setup.SecurityMockMvcConfigurers.springSecurity;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class AgentConfigurationControllerBuiltinSkillsTests {
    private static final String ENDPOINT = "/api/ai/agent-config/skills/builtin";
    private AnnotationConfigWebApplicationContext context;
    private MockMvc mvc;

    @BeforeEach
    void initialize() {
        context = new AnnotationConfigWebApplicationContext();
        context.setServletContext(new MockServletContext());
        context.register(TestConfiguration.class);
        context.refresh();
        mvc = MockMvcBuilders.webAppContextSetup(context).apply(springSecurity()).build();
    }

    @AfterEach
    void close() { SecurityContextHolder.clearContext(); context.close(); }

    @Test
    void anonymousRequestIsRejectedByTheProductionSecurityFilter() throws Exception {
        mvc.perform(get(ENDPOINT)).andExpect(status().isUnauthorized());
        verifyNoWorkspaceAccess();
    }

    @Test
    void authenticatedReaderReceivesThreeRealRuntimeDocumentsWithoutCreatingPersonalCopies() throws Exception {
        AgentScopeSkillRegistry registry = context.getBean(AgentScopeSkillRegistry.class);
        AgentUserSkillService personal = context.getBean(AgentUserSkillService.class);
        when(personal.list(42L)).thenReturn(List.of(new AgentUserSkillService.UserSkill(
                "personal", "video-outline-extract", "个人同名覆盖", "个人描述", "个人内容不得替代内置预览", "user")));
        SecurityUserDetails reader = new SecurityUserDetails(42L, "reader", "", 1, null, List.of());
        var response = mvc.perform(get(ENDPOINT).with(user(reader)))
                .andExpect(status().isOk()).andReturn().getResponse();
        var result = new ObjectMapper().readTree(response.getContentAsByteArray());
        assertThat(result.path("code").asInt()).isZero();
        assertThat(result.path("data")).hasSize(3);
        assertThat(result.path("data").findValuesAsText("name")).containsExactly(
                "video-outline-extract", "video-outline-replace", "video-outline-workflow");
        for (var document : result.path("data")) {
            var runtime = registry.skills().stream().filter(skill -> skill.getName().equals(document.path("name").asText())).findFirst().orElseThrow();
            var catalog = registry.catalog().stream().filter(skill -> skill.name().equals(runtime.getName())).findFirst().orElseThrow();
            assertThat(document.path("id").asText()).isEqualTo(runtime.getSkillId());
            assertThat(document.path("displayName").asText()).isEqualTo(catalog.displayName());
            assertThat(document.path("content").asText()).isEqualTo(runtime.getSkillContent()).isNotBlank();
            assertThat(document.path("description").asText()).isEqualTo(runtime.getDescription());
            assertThat(document.path("source").asText()).isEqualTo("bundled");
        }
        assertThat(result.path("data").get(0).path("content").asText()).contains("按照模板提取内容");
        assertThat(result.path("data").get(1).path("content").asText()).contains("原文大纲", "替换表");
        assertThat(result.path("data").toString()).doesNotContain("个人内容不得替代内置预览");
        verifyNoWorkspaceAccess();
    }

    private void verifyNoWorkspaceAccess() {
        verifyNoInteractions(context.getBean(AgentUserSkillService.class),
                context.getBean(AgentWorkspaceConfigService.class), context.getBean(AgentWorkspaceMigrationService.class),
                context.getBean(AgentSkillImportService.class));
    }

    @Configuration(proxyBeanMethods = false)
    @EnableWebMvc
    @Import(SecurityConfig.class)
    static class TestConfiguration {
        @Bean ObjectMapper objectMapper() { return new ObjectMapper(); }
        @Bean CorsProperties corsProperties() { return new CorsProperties(); }
        @Bean TokenAuthenticationFilter tokens() {
            return new TokenAuthenticationFilter(mock(TokenService.class), mock(SecurityUserDetailsService.class));
        }
        @Bean AgentWorkspaceConfigService workspace() { return mock(AgentWorkspaceConfigService.class); }
        @Bean AgentWorkspaceMigrationService migrations() { return mock(AgentWorkspaceMigrationService.class); }
        @Bean AgentUserSkillService personal() { return mock(AgentUserSkillService.class); }
        @Bean AgentSkillImportService imports() { return mock(AgentSkillImportService.class); }
        @Bean AgentScopeSkillRegistry registry() throws Exception {
            // Production-only resources avoid the intentionally shadowing test skill repository.
            Path classes = Path.of(AgentScopeSkillRegistry.class.getProtectionDomain().getCodeSource().getLocation().toURI());
            AgentScopeV2Properties properties = new AgentScopeV2Properties();
            AgentScopeV2Properties.SkillRepository repository = new AgentScopeV2Properties.SkillRepository();
            repository.setLocation(classes.resolve("agentscope/skills").toString());
            properties.getSkills().setEnabled(true);
            properties.getSkills().setRepositories(Map.of("bundled", repository));
            properties.getSkills().setDisplayNames(Map.of("video-outline-extract", "按模板提取大纲", "video-outline-replace", "按对应表替换大纲", "video-outline-workflow", "视频大纲提取与替换"));
            return new AgentScopeSkillRegistry(properties);
        }
        @Bean AgentConfigurationController controller(AgentWorkspaceConfigService workspace,
                AgentWorkspaceMigrationService migrations, AgentUserSkillService personal,
                AgentSkillImportService imports, AgentScopeSkillRegistry registry) {
            return new AgentConfigurationController(workspace, migrations, personal, imports,
                    mock(AgentMcpServerService.class), mock(AgentUserMcpRuntimeRegistry.class),
                    mock(AgentStateCleanupPolicyService.class), registry);
        }
    }
}
