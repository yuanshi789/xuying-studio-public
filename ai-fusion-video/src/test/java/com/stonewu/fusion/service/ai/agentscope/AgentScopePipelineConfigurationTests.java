package com.stonewu.fusion.service.ai.agentscope;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.config.AgentScopeRuntimeProperties;
import com.stonewu.fusion.config.AgentScopeV2Properties;
import com.stonewu.fusion.config.ai.AiAgentDefinition;
import com.stonewu.fusion.controller.ai.vo.AiChatReqVO;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.service.ai.AgentConversationService;
import com.stonewu.fusion.service.ai.AgentMessageService;
import com.stonewu.fusion.service.ai.AiAgentService;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.AiToolConfigService;
import com.stonewu.fusion.service.ai.agentscope.kernel.AgentKernelKey;
import com.stonewu.fusion.service.ai.agentscope.kernel.AgentKernelSpecFactory;
import com.stonewu.fusion.service.ai.agentscope.message.AgentScopeMessageMapper;
import com.stonewu.fusion.service.ai.agentscope.runtime.AgentRuntimeSchedulers;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentScopeSkillRegistry;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentUserSkillService;
import com.stonewu.fusion.service.ai.run.AgentExecutionFactory;
import com.stonewu.fusion.service.ai.run.AgentExecutionRuntimeContextRequests;
import com.stonewu.fusion.service.ai.run.AgentRunCoordinator;
import com.stonewu.fusion.service.ai.run.AgentRunQueryService;
import com.stonewu.fusion.service.ai.run.AgentRunReplayService;
import com.stonewu.fusion.service.ai.run.AgentRuntimeInstanceIdentity;
import com.stonewu.fusion.service.ai.run.AgentRuntimeMetrics;
import com.stonewu.fusion.service.ai.run.RunExecutionSupervisor;
import com.stonewu.fusion.service.ai.run.kernel.AgentKernelSnapshotBuilder;
import io.agentscope.core.skill.util.SkillUtil;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import reactor.test.StepVerifier;

import java.util.List;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class AgentScopePipelineConfigurationTests {
    private final AiModelService models = mock(AiModelService.class);
    private final AiAgentService agents = mock(AiAgentService.class);
    private final AgentScopeSkillRegistry skills = mock(AgentScopeSkillRegistry.class);
    private final AgentUserSkillService userSkills = mock(AgentUserSkillService.class);
    private final AgentConversationService conversations = mock(AgentConversationService.class);
    private final AgentRunCoordinator coordinator = mock(AgentRunCoordinator.class);
    private final AgentKernelSnapshotBuilder snapshots = mock(AgentKernelSnapshotBuilder.class);
    private final RunExecutionSupervisor supervisor = mock(RunExecutionSupervisor.class);
    private final AtomicReference<String> providerFingerprint = new AtomicReference<>("provider-config-v1");
    private final AgentRuntimeSchedulers schedulers = schedulers();
    private final AiModel model = AiModel.builder().id(3L).code("model-a").status(1).build();
    private final AgentScopePipelineRunService service = service();

    @AfterEach void close() { schedulers.close(); }

    @Test
    void effectiveUserSkillBodyControlsFingerprintWithoutMutatingRequestOrCreatingConversation() {
        AiChatReqVO request = request().setEnabledSkills(List.of(" video-outline-workflow ", "video-outline-extract", "video-outline-extract"));
        List<String> originalNames = request.getEnabledSkills();
        userSkill("用户修订正文一");
        String first = service.configurationFingerprint(request, 7L);
        assertThat(request.getEnabledSkills()).isEqualTo(originalNames);
        assertThat(request.getConversationId()).isNull();
        // 被用户覆盖的内置正文不是有效执行配置。
        bundled("不会生效的内置修改");
        assertThat(service.configurationFingerprint(request, 7L)).isEqualTo(first);
        userSkill("用户修订正文二，保留结尾关键行动");
        assertThat(service.configurationFingerprint(request, 7L)).isNotEqualTo(first);
        String second = service.configurationFingerprint(request, 7L);
        request.setMessage("下一阶段的材料").setTitle("不同阶段").setConversationId("other-conversation");
        assertThat(service.configurationFingerprint(request, 7L)).isEqualTo(second);
        verifyNoInteractions(conversations, coordinator, snapshots, supervisor);
    }

    @Test
    void actualModelAndProviderConfigurationInvalidateFingerprintEvenWhenRequestedModelIdIsUnchanged() {
        String first = service.configurationFingerprint(request(), 7L);
        model.setCode("model-b");
        String second = service.configurationFingerprint(request(), 7L);
        assertThat(second).isNotEqualTo(first);
        providerFingerprint.set("provider-config-v2");
        assertThat(service.configurationFingerprint(request(), 7L)).isNotEqualTo(second);
        verifyNoInteractions(conversations, coordinator, snapshots, supervisor);
    }

    @Test
    void configurationChangeIsRejectedAgainstTheActualPreparedKernelBeforeAdmissionOrConversationWrites() {
        String expected = service.configurationFingerprint(request(), 7L);
        userSkill("开始执行前刚修改的用户正文");
        StepVerifier.create(service.start(request().setMessage("处理材料"), 7L, expected))
                .expectErrorSatisfies(failure -> assertThat(failure).isInstanceOf(BusinessException.class)
                        .hasMessageContaining("配置已变更"))
                .verify();
        verifyNoInteractions(conversations, coordinator, snapshots, supervisor);
    }

    @Test
    void missingRequiredSkillNeverFallsBackToAnUnversionedFingerprint() {
        when(skills.skills()).thenReturn(List.of());
        assertThatThrownBy(() -> service.configurationFingerprint(request(), 7L))
                .isInstanceOf(BusinessException.class).hasMessageContaining("Skill 不可用");
        verifyNoInteractions(conversations, coordinator, snapshots, supervisor);
    }

    private AgentScopePipelineRunService service() {
        ObjectMapper mapper = new ObjectMapper();
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        AgentScopeModelFactory modelFactory = mock(AgentScopeModelFactory.class);
        when(modelFactory.modelConfigFingerprint(any())).thenAnswer(invocation ->
                AgentKernelKey.contentFingerprint("effective-provider", AgentKernelKey.modelRecordFingerprint(invocation.getArgument(0)),
                        providerFingerprint.get()));
        when(models.getById(3L)).thenReturn(model);
        when(agents.getRequiredByType("video_outline")).thenReturn(AiAgentDefinition.builder().type("video_outline")
                .name("大纲助手").systemPrompt("按真实材料提取大纲").enableTools(0).build());
        when(userSkills.list(7L)).thenReturn(List.of());
        bundled("内置提取规则");
        return new AgentScopePipelineRunService(models, agents, conversations, mock(AgentMessageService.class),
                new AgentKernelSpecFactory(agents, mock(AiToolConfigService.class), modelFactory, properties, mapper),
                snapshots, new AgentScopeMessageMapper(), coordinator, mock(AgentExecutionRuntimeContextRequests.class),
                mock(AgentExecutionFactory.class), supervisor, mock(AgentRunQueryService.class), mock(AgentRunReplayService.class),
                mock(AgentRuntimeInstanceIdentity.class), properties, schedulers, mapper, skills, userSkills);
    }

    private AiChatReqVO request() {
        return new AiChatReqVO().setModelId(3L).setAgentType("video_outline").setCategory("outline-workflow")
                .setProjectId(11L).setEnabledSkills(List.of("video-outline-workflow", "video-outline-extract"))
                .setEnabledTools(List.of()).setToolExecutionMode("DEFAULT");
    }

    private void bundled(String extractBody) {
        when(skills.skills()).thenReturn(List.of(
                SkillUtil.createFrom("---\nname: video-outline-workflow\ndescription: 通用大纲规则\n---\n通用正文规则", null, "bundled"),
                SkillUtil.createFrom("---\nname: video-outline-extract\ndescription: 提取规则\n---\n" + extractBody, null, "bundled")));
    }

    private void userSkill(String body) {
        when(userSkills.list(7L)).thenReturn(List.of(new AgentUserSkillService.UserSkill("extract_workspace:user",
                "video-outline-extract", "提取规则", "按模板提取", body, "workspace:user")));
    }

    private static AgentRuntimeSchedulers schedulers() {
        AgentScopeRuntimeProperties properties = new AgentScopeRuntimeProperties();
        properties.setStateThreads(1); properties.setJournalThreads(1);
        properties.setModelThreads(1); properties.setToolThreads(1);
        return new AgentRuntimeSchedulers(properties, AgentRuntimeMetrics.noop());
    }
}
