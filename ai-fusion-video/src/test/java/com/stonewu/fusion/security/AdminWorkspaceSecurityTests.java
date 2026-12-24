package com.stonewu.fusion.security;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.AgentConfigurationController;
import com.stonewu.fusion.controller.ai.AiModelController;
import com.stonewu.fusion.controller.storage.StorageConfigController;
import com.stonewu.fusion.controller.system.RoleController;
import com.stonewu.fusion.controller.system.SystemConfigController;
import com.stonewu.fusion.controller.system.UserController;
import com.stonewu.fusion.controller.system.vo.RegisterReqVO;
import com.stonewu.fusion.controller.system.vo.UserPageReqVO;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.entity.storage.StorageConfig;
import com.stonewu.fusion.entity.system.User;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.outline.workflow.OutlineProjectVideoModels;
import com.stonewu.fusion.service.storage.StorageConfigService;
import com.stonewu.fusion.service.system.SystemConfigService;
import com.stonewu.fusion.service.system.UserService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Configuration;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.SimpleTransactionStatus;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class AdminWorkspaceSecurityTests {
    private final SystemConfigService settings = mock(SystemConfigService.class);
    private final StorageConfigService storage = mock(StorageConfigService.class);
    private final UserService accounts = mock(UserService.class);
    private final AiModelService models = mock(AiModelService.class);
    private final ApiConfigService services = mock(ApiConfigService.class);
    private final OutlineProjectVideoModels videoModels = mock(OutlineProjectVideoModels.class);
    private final PlatformTransactionManager transactions = mock(PlatformTransactionManager.class);
    private AnnotationConfigApplicationContext context;

    @BeforeEach
    void initialize() {
        context = new AnnotationConfigApplicationContext();
        context.register(MethodSecurity.class);
        context.registerBean(PlatformTransactionManager.class, () -> transactions);
        context.registerBean(SystemConfigController.class, () -> new SystemConfigController(settings, models, services, videoModels));
        context.registerBean(StorageConfigController.class, () -> new StorageConfigController(storage, null));
        context.registerBean(AiModelController.class, () -> new AiModelController(models, null));
        context.registerBean(AgentConfigurationController.class, () ->
                new AgentConfigurationController(null, null, null, null, null, null, null, null));
        context.registerBean(RoleController.class, () -> new RoleController(null));
        context.registerBean(UserController.class, () -> new UserController(accounts));
        context.refresh();
    }

    @AfterEach
    void close() {
        SecurityContextHolder.clearContext();
        context.close();
    }

    @Test
    void ordinaryMemberCannotReadOrModifyManagementResources() {
        authenticate("USER");
        var users = context.getBean(UserController.class);
        var system = context.getBean(SystemConfigController.class);
        var agents = context.getBean(AgentConfigurationController.class);
        assertThatThrownBy(() -> users.createUser(new RegisterReqVO())).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> users.getUserPage(new UserPageReqVO())).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> users.assignRole(7L, 1L)).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> context.getBean(RoleController.class).getRoleList()).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> system.get("mail_password")).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> system.save(Map.of("allow_register", "true"))).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> system.saveWithFrameInput(Map.of("outline_extract_model_id", "7")))
                .isInstanceOf(AccessDeniedException.class);
        verifyNoInteractions(models, transactions);
        assertThatThrownBy(agents::workspace).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(agents::stateCleanupPolicy).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> context.getBean(StorageConfigController.class).get(1L)).isInstanceOf(AccessDeniedException.class);
        assertThatThrownBy(() -> context.getBean(AiModelController.class).get(1L)).isInstanceOf(AccessDeniedException.class);
        verifyNoInteractions(accounts, settings, storage, models);
    }

    @Test
    void ordinaryMemberCanChooseModelsAndSeeStorageAvailabilityButNotConnectionDetails() {
        authenticate("USER");
        var system = context.getBean(SystemConfigController.class);
        when(settings.getValue("outline_extract_model_id")).thenReturn("7");
        when(settings.getValue("outline_replace_model_id")).thenReturn("8");
        when(settings.getValue("resource_base_url")).thenReturn("https://example.invalid");
        when(models.getListByType(1)).thenReturn(List.of(AiModel.builder().id(7L).build()));
        assertThat(system.get("outline_extract_model_id").getData()).isEqualTo("7");
        assertThat(system.get("outline_replace_model_id").getData()).isEqualTo("8");
        assertThat(system.list().getData()).extracting("configKey")
                .containsExactlyInAnyOrder("resource_base_url", "outline_extract_model_id", "outline_replace_model_id");
        verify(settings, never()).getAll();
        assertThat(context.getBean(AiModelController.class).listByType(1).getData().getFirst().getId()).isEqualTo(7L);
        when(storage.getEnabledList()).thenReturn(List.of(StorageConfig.builder().type("s3").isDefault(true)
                .bucketName("private-bucket").basePath("/private").endpoint("https://example.invalid").build()));
        var item = context.getBean(StorageConfigController.class).list().getData().getFirst();
        assertThat(item.getType()).isEqualTo("s3");
        assertThat(item.getIsDefault()).isTrue();
        assertThat(item.getStatus()).isOne();
        assertThat(item.getBucketName()).isNull();
        assertThat(item.getBasePath()).isNull();
        assertThat(item.getEndpoint()).isNull();
    }

    @Test
    void adminCanAddMemberAndAssignDefaultsButCannotLockOutOwnAccount() {
        authenticate("ADMIN");
        var users = context.getBean(UserController.class);
        var request = new RegisterReqVO();
        request.setUsername("newmember");
        request.setPassword("fixture");
        request.setConfirmPassword("fixture");
        when(accounts.createMember("newmember", "fixture", null)).thenReturn(User.builder().id(27L).build());
        assertThat(users.createUser(request).getData()).isEqualTo(27L);
        users.assignRole(27L, 2L);
        verify(accounts).assignRole(27L, 2L);
        assertThatThrownBy(() -> users.updateUser(7L, null, null, null, null, 0)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> users.removeRole(7L, 1L)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> users.deleteUser(7L)).isInstanceOf(BusinessException.class);
        var assignments = Map.of("outline_extract_model_id", "7", "outline_replace_model_id", "8");
        when(services.getById(12L)).thenReturn(ApiConfig.builder().status(1).build());
        when(models.getById(7L)).thenReturn(AiModel.builder().id(7L).modelType(1).apiConfigId(12L)
                .multimodalInputTypes(List.of("image")).multimodalInputTransports(Map.of("image", List.of("base64"))).build());
        when(models.getById(8L)).thenReturn(AiModel.builder().id(8L).modelType(1).apiConfigId(12L).build());
        context.getBean(SystemConfigController.class).save(assignments);
        verify(settings).saveValues(assignments);
    }

    @Test
    void invalidModelOrDisabledServiceCannotChangeEitherAssignment() {
        authenticate("ADMIN");
        var system = context.getBean(SystemConfigController.class);
        when(services.getById(12L)).thenReturn(ApiConfig.builder().status(0).build());
        when(models.getById(8L)).thenReturn(AiModel.builder().id(8L).modelType(1).apiConfigId(12L).build());
        assertThatThrownBy(() -> system.save(Map.of("outline_replace_model_id", "8")))
                .isInstanceOf(BusinessException.class).hasMessageContaining("已停用");
        assertThatThrownBy(() -> system.save(Map.of("outline_extract_model_id", "8", "outline_replace_model_id", "")))
                .isInstanceOf(BusinessException.class).hasMessageContaining("图片输入");
        verifyNoInteractions(settings);
    }

    @Test
    void frameInputRequestRequiresAnExtractionIdAndAllowsNoOtherSettings() {
        authenticate("ADMIN");
        var system = context.getBean(SystemConfigController.class);
        for (var payload : List.of(Map.of("outline_replace_model_id", "7"), Map.of("outline_extract_model_id", ""),
                Map.of("outline_extract_model_id", "7", "allow_register", "true"))) {
            assertThatThrownBy(() -> system.saveWithFrameInput(payload)).isInstanceOf(BusinessException.class);
        }
        verifyNoInteractions(models, settings, videoModels);
    }

    @Test
    void onlyExplicitAdminPutCanEnableFramesAndPersistBothAssignments() throws Exception {
        authenticate("ADMIN");
        var system = context.getBean(SystemConfigController.class);
        ReflectionTestUtils.setField(system, "extractionEngine", "project-video");
        var mvc = MockMvcBuilders.standaloneSetup(system).build();
        var transaction = new SimpleTransactionStatus();
        when(transactions.getTransaction(any())).thenReturn(transaction);
        String body = """
                {"outline_extract_model_id":"7", "outline_replace_model_id":""}
                """;
        mvc.perform(put("/api/system/config").contentType("application/json").content(body))
                .andExpect(status().isOk());
        verifyNoInteractions(models, transactions);
        mvc.perform(put("/api/system/config?enableFrameInput=true").contentType("application/json").content(body))
                .andExpect(status().isOk());
        verify(models).enableFrameInputForAssignment(7L);
        verify(transactions).commit(transaction);
        verify(settings, times(2)).saveValues(Map.of(
                "outline_extract_model_id", "7", "outline_replace_model_id", ""));
    }

    @Test
    void explicitFrameInputSaveRechecksEligibilityAndRollsBackWhenReplacementIsInvalid() {
        authenticate("ADMIN");
        var system = context.getBean(SystemConfigController.class);
        ReflectionTestUtils.setField(system, "extractionEngine", "project-video");
        var transaction = new SimpleTransactionStatus();
        when(transactions.getTransaction(any())).thenReturn(transaction);
        assertThatThrownBy(() -> system.saveWithFrameInput(Map.of(
                "outline_extract_model_id", "7", "outline_replace_model_id", "404")))
                .isInstanceOf(BusinessException.class).hasMessageContaining("文本模型");
        verify(models).enableFrameInputForAssignment(7L);
        verify(videoModels).require(7L);
        verify(transactions).rollback(transaction);
        verify(transactions, never()).commit(any());
        verifyNoInteractions(settings);
    }

    @Test
    void disabledAccountOrDifferentIdentityCannotContinueAnExistingSession() throws Exception {
        var tokens = mock(TokenService.class);
        var details = mock(SecurityUserDetailsService.class);
        var filter = new TokenAuthenticationFilter(tokens, details);
        when(tokens.getAccessTokenSession("fixture")).thenReturn(new TokenService.TokenSession(7L, "member", 5L));
        when(details.loadUserByUsername("member", 5L)).thenReturn(
                new SecurityUserDetails(7L, "member", "", 0, 5L, List.of()),
                new SecurityUserDetails(8L, "member", "", 1, 5L, List.of()),
                new SecurityUserDetails(7L, "member", "", 1, 5L, List.of()));
        for (boolean enabled : List.of(false, false, true)) {
            var request = new MockHttpServletRequest();
            request.addHeader("Authorization", "Bearer fixture");
            filter.doFilter(request, new MockHttpServletResponse(), (req, res) ->
                    assertThat(SecurityUtils.getCurrentUserId()).isEqualTo(enabled ? 7L : null));
        }
    }

    private void authenticate(String role) {
        var authorities = List.of(new SimpleGrantedAuthority("ROLE_" + role));
        var user = new SecurityUserDetails(7L, "member", "", 1, 5L, authorities);
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", authorities));
    }

    @Configuration(proxyBeanMethods = false)
    @EnableMethodSecurity
    @EnableTransactionManagement
    static class MethodSecurity {}
}
