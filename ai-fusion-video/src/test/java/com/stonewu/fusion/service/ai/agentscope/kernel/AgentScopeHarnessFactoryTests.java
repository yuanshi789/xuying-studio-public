package com.stonewu.fusion.service.ai.agentscope.kernel;

import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.config.AgentScopeRuntimeProperties;
import com.stonewu.fusion.config.AgentScopeV2Properties;
import com.stonewu.fusion.service.ai.agentscope.runtime.AgentRuntimeSchedulers;
import com.stonewu.fusion.service.ai.agentscope.state.AgentScopeShutdownRecoveryBridge;
import com.stonewu.fusion.service.ai.agentscope.state.InMemoryStateStoreFailureGuard;
import com.stonewu.fusion.service.ai.agentscope.state.StateStoreFailureGuard;
import com.stonewu.fusion.service.ai.agentscope.skill.AgentScopeSkillRegistry;
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.event.AgentEvent;
import io.agentscope.core.event.AgentEventType;
import io.agentscope.core.message.ImageBlock;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.MsgRole;
import io.agentscope.core.message.TextBlock;
import io.agentscope.core.message.ToolResultBlock;
import io.agentscope.core.message.ToolUseBlock;
import io.agentscope.core.message.URLSource;
import io.agentscope.core.model.ChatModelBase;
import io.agentscope.core.model.ChatResponse;
import io.agentscope.core.model.GenerateOptions;
import io.agentscope.core.model.ModelException;
import io.agentscope.core.model.ToolSchema;
import io.agentscope.core.skill.DynamicSkillMiddleware;
import io.agentscope.core.state.AgentStateStore;
import io.agentscope.core.state.InMemoryAgentStateStore;
import io.agentscope.core.tool.ToolBase;
import io.agentscope.core.tool.ToolCallParam;
import io.agentscope.core.tool.Toolkit;
import io.agentscope.harness.agent.middleware.HarnessSkillMiddleware;
import io.agentscope.harness.agent.middleware.CompactionMiddleware;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;
import reactor.test.StepVerifier;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

class AgentScopeHarnessFactoryTests {

    @Test
    void keyAndCollectionContractsAreStableAndImmutable() {
        AgentKernelToolManifest alpha = manifest("alpha", "schema-a");
        AgentKernelToolManifest beta = manifest("beta", "schema-b");
        String whitelistVersion = AgentKernelKey.whitelistVersion("tools-v1", Set.of("beta", "alpha"));
        AgentKernelKey base = AgentKernelKey.create(
                "writer", "model-a", "prompt-v1", List.of(alpha, beta), whitelistVersion);

        assertThat(base.toolManifestFingerprint())
                .isEqualTo("b0a5e724a5889243a5ecb68004caeafee985f98e1bf77e171277c079c27788ee");
        assertThat(base).isEqualTo(AgentKernelKey.create(
                "writer", "model-a", "prompt-v1", List.of(beta, alpha), whitelistVersion));
        assertThat(AgentKernelKey.whitelistVersion("tools-v1", Set.of("alpha", "beta")))
                .isEqualTo(whitelistVersion);
        assertThat(Set.of(
                base,
                AgentKernelKey.create("reviewer", "model-a", "prompt-v1", List.of(alpha, beta), whitelistVersion),
                AgentKernelKey.create("writer", "model-b", "prompt-v1", List.of(alpha, beta), whitelistVersion),
                AgentKernelKey.create("writer", "model-a", "prompt-v2", List.of(alpha, beta), whitelistVersion),
                AgentKernelKey.create("writer", "model-a", "prompt-v1", List.of(alpha), whitelistVersion),
                AgentKernelKey.create("writer", "model-a", "prompt-v1", List.of(alpha, beta), "tools-v2")))
                .hasSize(6);

        AgentKernelSpec spec = spec(base, List.of(alpha, beta), Set.of("alpha", "beta"), whitelistVersion);
        assertThatThrownBy(() -> spec.toolManifest().add(alpha))
                .isInstanceOf(UnsupportedOperationException.class);
        assertThatThrownBy(() -> spec.toolWhitelist().add("gamma"))
                .isInstanceOf(UnsupportedOperationException.class);
        AiModel exposedModel = spec.model();
        exposedModel.setCode("mutated");
        assertThat(spec.model().getCode()).isEqualTo("model-a");
        assertThatThrownBy(() -> spec(
                base, List.of(alpha, beta), Set.of("alpha", "beta"), "mismatched"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> spec(
                base, List.of(alpha, beta), Set.of("alpha"), whitelistVersion))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("exactly match");
    }

    @Test
    void rejectsKeysThatDoNotMatchThePromptContent() {
        AgentKernelToolManifest alpha = manifest("alpha", "schema-a");
        String whitelistVersion = AgentKernelKey.whitelistVersion("tools-v1", Set.of("alpha"));
        AiModel model = AiModel.builder().id(7L).code("model-a").build();
        AgentKernelKey validKey = AgentKernelKey.create(
                "writer",
                AgentKernelKey.modelRecordFingerprint(model),
                AgentKernelKey.promptVersion("You are a writer"),
                List.of(alpha),
                whitelistVersion);

        assertThatThrownBy(() -> new AgentKernelSpec(
                new AgentKernelKey(
                        validKey.agentDefinitionStableKey(),
                        validKey.modelConfigFingerprint(),
                        "wrong-prompt",
                        validKey.toolManifestFingerprint(),
                        validKey.toolWhitelistVersion()),
                model, "writer", "Writer", "Writes", "You are a writer", 10,
                List.of(alpha), Set.of("alpha"), whitelistVersion))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("prompt");
    }

    @Test
    void buildsMinimalHarnessOnlyThroughRegistryAndNeverClosesSharedStore() {
        CloseableModel delegate = new CloseableModel();
        AtomicInteger registryCalls = new AtomicInteger();
        AtomicInteger resourceCloses = new AtomicInteger();
        AgentKernelToolRegistry registry = (spec, toolkit) -> {
            registryCalls.incrementAndGet();
            toolkit.registerAgentTool(new TestTool());
            return resourceCloses::incrementAndGet;
        };
        AgentStateStore store = mock(AgentStateStore.class);
        StateStoreFailureGuard failures = mock(StateStoreFailureGuard.class);
        AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                ignored -> OwnedChatModel.owned(delegate),
                registry,
                store,
                failures,
                recoveryBridge());

        AgentKernelToolManifest testTool = manifest("test_tool", "{}");
        String whitelistVersion = AgentKernelKey.whitelistVersion("tools-v1", Set.of("test_tool"));
        AgentKernelKey key = AgentKernelKey.create(
                "writer", "model-a", "prompt-v1", List.of(testTool), whitelistVersion);
        AgentKernelResource resource = factory.create(
                spec(key, List.of(testTool), Set.of("test_tool"), whitelistVersion));

        assertThat(registryCalls).hasValue(1);
        assertThat(resource.agent().getToolkit().getToolNames()).containsExactly("test_tool");
        assertThat(resource.agent().getStateStore()).isSameAs(store);
        assertThat(resource.agent().getCompactionHook()).isNotNull();

        resource.close();
        resource.close();

        assertThat(resourceCloses).hasValue(1);
        assertThat(delegate.closeCount).isOne();
        verify(store, never()).close();
    }

    @Test
    void configuresConversationCompactionAtEightyPercentOfTheModelWindow() {
        var configured = AgentScopeHarnessFactory.compactionConfig(262_144);

        assertThat(configured.getTriggerMessages()).isZero();
        assertThat(configured.getTriggerTokens()).isEqualTo(209_715);

        var fallback = AgentScopeHarnessFactory.compactionConfig(null);
        assertThat(fallback.getTriggerMessages()).isEqualTo(50);
        assertThat(fallback.getTriggerTokens()).isZero();

        assertThat(AgentScopeHarnessFactory.resolveContextWindow(1_000_000, 8_192))
                .isEqualTo(1_000_000);
        assertThat(AgentScopeHarnessFactory.resolveContextWindow(null, 8_192))
                .isEqualTo(8_192);
        assertThat(AgentScopeHarnessFactory.resolveContextWindow(null, 0)).isNull();
    }

    @Test
    void attachesConfiguredNativeSkillRepositories() {
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(true);
        AgentScopeV2Properties.SkillRepository bundled =
                new AgentScopeV2Properties.SkillRepository();
        bundled.setLocation("classpath:agentscope/skills");
        properties.getSkills().setRepositories(Map.of("bundled", bundled));
        AgentScopeSkillRegistry skills = new AgentScopeSkillRegistry(properties);
        AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                ignored -> OwnedChatModel.owned(new CloseableModel()),
                (ignored, toolkit) -> AgentKernelToolkitResources.none(),
                mock(AgentStateStore.class),
                mock(StateStoreFailureGuard.class),
                recoveryBridge(),
                skills);
        AgentKernelKey key = AgentKernelKey.create(
                "writer", "model-a", "prompt-v1", List.of(), "afv-tools-v1");

        try (AgentKernelResource resource = factory.create(
                spec(key, List.of(), Set.of(), "afv-tools-v1"))) {
            assertThat(resource.agent().getSkillRepositories())
                    .hasSize(1)
                    .allSatisfy(repository -> assertThat(repository.getAllSkillNames())
                            .contains("test-skill"));
            assertThat(resource.agent().getCompactionHook()).isNotNull();
        } finally {
            skills.destroy();
        }
    }

    @ParameterizedTest
    @CsvSource({"video_outline,true,false", "video_outline,false,true", "writer,true,true"})
    void onlyFixedOutlineStepsAvoidSkillReloadWhileKeepingInjectedTextAndRepositories(
            String agentType, boolean preloaded, boolean dynamicLoading) {
        AgentScopeV2Properties properties = new AgentScopeV2Properties();
        properties.getSkills().setEnabled(true);
        AgentScopeV2Properties.SkillRepository bundled = new AgentScopeV2Properties.SkillRepository();
        bundled.setLocation("classpath:agentscope/skills");
        properties.getSkills().setRepositories(Map.of("bundled", bundled));
        AgentScopeSkillRegistry skills = new AgentScopeSkillRegistry(properties);
        AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                ignored -> OwnedChatModel.owned(new CloseableModel()),
                (ignored, toolkit) -> AgentKernelToolkitResources.none(),
                mock(AgentStateStore.class), mock(StateStoreFailureGuard.class), recoveryBridge(), skills);
        AiModel model = AiModel.builder().id(7L).code("model-a").build();
        Map<String, String> variables = preloaded ? Map.of(
                AgentKernelSpecFactory.OUTLINE_PRELOADED_SKILLS_VARIABLE,
                AgentKernelSpecFactory.OUTLINE_PRELOADED_SKILLS_VERSION) : Map.of();
        String prompt = "已主动激活的 Skills：用户覆盖后的提取规则正文";
        AgentKernelKey key = AgentKernelKey.create(agentType, AgentKernelKey.modelRecordFingerprint(model),
                AgentKernelKey.promptVersion(prompt, variables), List.of(), "afv-tools-v1");
        AgentKernelSpec spec = new AgentKernelSpec(key, model, agentType, "测试智能体", "测试技能加载",
                prompt, variables, 10, List.of(), Set.of(), "afv-tools-v1");

        try (AgentKernelResource resource = factory.create(spec)) {
            assertThat(resource.agent().getDelegate().getSysPrompt()).isEqualTo(prompt);
            assertThat(resource.agent().getSkillRepositories()).hasSize(1);
            assertThat(resource.agent().getCompactionHook() != null).isEqualTo(dynamicLoading);
            assertThat(resource.agent().getDelegate().getMiddlewares().stream()
                    .anyMatch(CompactionMiddleware.class::isInstance)).isEqualTo(dynamicLoading);
            List<HarnessSkillMiddleware> loaders = resource.agent().getDelegate().getMiddlewares().stream()
                    .filter(HarnessSkillMiddleware.class::isInstance).map(HarnessSkillMiddleware.class::cast).toList();
            assertThat(loaders).hasSize(dynamicLoading ? 1 : 0);
            // 真实 SDK 在生成系统提示词时才挂载读取工具，不能只检查刚 build 完的工具白名单。
            for (HarnessSkillMiddleware loader : loaders) {
                String expanded = loader.onSystemPrompt(resource.agent(), RuntimeContext.empty(), prompt)
                        .block(Duration.ofSeconds(5));
                assertThat(expanded).contains(prompt, "test-skill");
            }
            assertThat(resource.agent().getToolkit().getToolNames().contains("load_skill_through_path"))
                    .isEqualTo(dynamicLoading);
            if (!dynamicLoading) assertThat(resource.agent().getDelegate().getMiddlewares())
                    .noneMatch(DynamicSkillMiddleware.class::isInstance);
        } finally {
            skills.destroy();
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"Model request timeout after PT5M", "context_length_exceeded"})
    void fixedOutlineStepPropagatesModelFailureOnceWithAllInputIntact(String failureMessage) {
        ModelException failure = new ModelException(failureMessage);
        AtomicInteger modelCalls = new AtomicInteger();
        List<Msg> received = new ArrayList<>();
        ChatModelBase model = new ChatModelBase() {
            @Override
            protected Flux<ChatResponse> doStream(
                    List<Msg> messages, List<ToolSchema> tools, GenerateOptions options) {
                modelCalls.incrementAndGet();
                received.addAll(messages);
                return Flux.just(ChatResponse.builder()
                                .id("partial-reply")
                                .content(List.of(TextBlock.builder().text("未完成的大纲片段").build()))
                                .build())
                        .concatWith(Flux.error(failure));
            }

            @Override
            public String getModelName() {
                return "failing-outline-test";
            }
        };
        String systemPrompt = "已主动激活的 Skills：保留全部视频证据，按模板提取大纲";
        Map<String, String> variables = Map.of(
                AgentKernelSpecFactory.OUTLINE_PRELOADED_SKILLS_VARIABLE,
                AgentKernelSpecFactory.OUTLINE_PRELOADED_SKILLS_VERSION);
        AiModel record = AiModel.builder().id(7L).code("model-a").contextWindow(262_144).build();
        AgentKernelKey key = AgentKernelKey.create("video_outline", AgentKernelKey.modelRecordFingerprint(record),
                AgentKernelKey.promptVersion(systemPrompt, variables), List.of(), "afv-tools-v1");
        AgentKernelSpec spec = new AgentKernelSpec(key, record, "video_outline", "大纲步骤", "固定工作流",
                systemPrompt, variables, 10, List.of(), Set.of(), "afv-tools-v1");
        String fullEvidence = "字幕与时间戳。".repeat(2_000) + "不得丢失的末尾证据";
        ImageBlock frame = ImageBlock.builder()
                .source(URLSource.builder().url("https://example.test/frame.jpg").mimeType("image/jpeg").build())
                .build();
        Msg input = Msg.builder().role(MsgRole.USER)
                .content(TextBlock.builder().text(fullEvidence).build(), frame).build();
        RuntimeContext context = RuntimeContext.builder().userId("42")
                .sessionId("afv:v2:fixed-outline-failure").build();
        AgentScopeRuntimeProperties properties = new AgentScopeRuntimeProperties();
        properties.setStateThreads(1);
        properties.setJournalThreads(1);
        properties.setModelThreads(1);
        properties.setToolThreads(1);
        InMemoryAgentStateStore store = new InMemoryAgentStateStore();
        try (AgentRuntimeSchedulers schedulers = new AgentRuntimeSchedulers(properties)) {
            AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                    ignored -> OwnedChatModel.owned(model),
                    (ignored, toolkit) -> AgentKernelToolkitResources.none(), store,
                    new InMemoryStateStoreFailureGuard(), new AgentScopeShutdownRecoveryBridge(store, schedulers));
            try (AgentKernelResource resource = factory.create(spec)) {
                List<AgentEvent> events = new ArrayList<>();
                StepVerifier.create(resource.agent().streamEvents(List.of(input), context).doOnNext(events::add))
                        .thenConsumeWhile(event -> true)
                        .expectErrorSatisfies(actual -> assertThat(actual).isSameAs(failure))
                        .verify(Duration.ofSeconds(5));

                assertThat(modelCalls).hasValue(1);
                assertThat(events).filteredOn(event -> event.getType() == AgentEventType.MODEL_CALL_START)
                        .hasSize(1);
                assertThat(received).filteredOn(message -> message.getRole() == MsgRole.SYSTEM)
                        .singleElement().extracting(Msg::getTextContent).isEqualTo(systemPrompt);
                assertThat(received).filteredOn(message -> message.getRole() == MsgRole.USER)
                        .singleElement().satisfies(message -> {
                            assertThat(message.getTextContent()).isEqualTo(fullEvidence);
                            assertThat(message.getContentBlocks(ImageBlock.class)).containsExactly(frame);
                        });
            }
        } finally {
            store.close();
        }
    }

    @Test
    void harnessToolkitRunsRepeatedConcurrencySafeToolsInParallel() {
        AtomicInteger active = new AtomicInteger();
        AtomicInteger maxActive = new AtomicInteger();
        AgentKernelToolRegistry registry = (spec, toolkit) -> {
            toolkit.registerAgentTool(new ConcurrentTestTool(active, maxActive));
            return AgentKernelToolkitResources.none();
        };
        AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                ignored -> OwnedChatModel.owned(new CloseableModel()),
                registry,
                mock(AgentStateStore.class),
                mock(StateStoreFailureGuard.class),
                recoveryBridge());
        AgentKernelToolManifest concurrentTool = new AgentKernelToolManifest(
                "concurrent_tool",
                AgentKernelToolManifest.schemaSha256("{}"),
                false,
                true);
        String whitelistVersion = AgentKernelKey.whitelistVersion(
                "tools-v1", Set.of("concurrent_tool"));
        AgentKernelKey key = AgentKernelKey.create(
                "writer", "model-a", "prompt-v1",
                List.of(concurrentTool), whitelistVersion);

        try (AgentKernelResource resource = factory.create(spec(
                key,
                List.of(concurrentTool),
                Set.of("concurrent_tool"),
                whitelistVersion))) {
            List<ToolResultBlock> results = resource.agent().getToolkit().callTools(
                            List.of(
                                    toolCall("call-1", "concurrent_tool"),
                                    toolCall("call-2", "concurrent_tool")),
                            null,
                            resource.agent(),
                            RuntimeContext.builder().build())
                    .block(Duration.ofSeconds(2));

            assertThat(results).hasSize(2);
            assertThat(maxActive).hasValue(2);
        }
    }

    @Test
    void closesAcquiredResourcesWhenRegistryResultViolatesWhitelist() {
        CloseableModel delegate = new CloseableModel();
        AtomicInteger resourceCloses = new AtomicInteger();
        AgentKernelToolRegistry registry = (spec, toolkit) -> {
            toolkit.registerAgentTool(new TestTool());
            return resourceCloses::incrementAndGet;
        };
        AgentScopeHarnessFactory factory = new AgentScopeHarnessFactory(
                ignored -> OwnedChatModel.owned(delegate),
                registry,
                mock(AgentStateStore.class),
                mock(StateStoreFailureGuard.class),
                recoveryBridge());
        AgentKernelKey key = AgentKernelKey.create(
                "writer", "model-a", "prompt-v1", List.of(), "afv-tools-v1");

        assertThatThrownBy(() -> factory.create(
                spec(key, List.of(), Set.of(), "afv-tools-v1")))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("does not match kernel whitelist");
        assertThat(resourceCloses).hasValue(1);
        assertThat(delegate.closeCount).isOne();
    }

    private static AgentKernelSpec spec(
            AgentKernelKey key,
            List<AgentKernelToolManifest> manifest,
            Set<String> whitelist,
            String whitelistVersion) {
        AiModel model = AiModel.builder().id(7L).code("model-a").build();
        AgentKernelKey contentKey = new AgentKernelKey(
                key.agentDefinitionStableKey(),
                AgentKernelKey.modelRecordFingerprint(model),
                AgentKernelKey.promptVersion("You are a writer"),
                key.toolManifestFingerprint(),
                key.toolWhitelistVersion());
        return new AgentKernelSpec(
                contentKey,
                model,
                "writer",
                "Writer",
                "Writes content",
                "You are a writer",
                10,
                manifest,
                whitelist,
                whitelistVersion);
    }

    private static AgentKernelToolManifest manifest(String name, String schema) {
        return new AgentKernelToolManifest(
                name, AgentKernelToolManifest.schemaSha256(schema), false, false);
    }

    private static AgentScopeShutdownRecoveryBridge recoveryBridge() {
        return mock(AgentScopeShutdownRecoveryBridge.class);
    }

    private static ToolUseBlock toolCall(String id, String name) {
        return ToolUseBlock.builder()
                .id(id)
                .name(name)
                .input(Map.of())
                .content("{}")
                .build();
    }

    private static final class TestTool extends ToolBase {
        private TestTool() {
            super(ToolBase.builder()
                    .name("test_tool")
                    .description("test")
                    .inputSchema(Map.of("type", "object"))
                    .readOnly(true)
                    .concurrencySafe(true));
        }

        @Override
        public Mono<ToolResultBlock> callAsync(ToolCallParam param) {
            return Mono.just(ToolResultBlock.text("ok"));
        }
    }

    private static final class ConcurrentTestTool extends ToolBase {
        private final AtomicInteger active;
        private final AtomicInteger maxActive;

        private ConcurrentTestTool(
                AtomicInteger active,
                AtomicInteger maxActive) {
            super(ToolBase.builder()
                    .name("concurrent_tool")
                    .description("concurrent test")
                    .inputSchema(Map.of("type", "object"))
                    .readOnly(false)
                    .concurrencySafe(true));
            this.active = active;
            this.maxActive = maxActive;
        }

        @Override
        public Mono<ToolResultBlock> callAsync(ToolCallParam param) {
            return Mono.defer(() -> {
                        int current = active.incrementAndGet();
                        maxActive.accumulateAndGet(current, Math::max);
                        return Mono.delay(Duration.ofMillis(75))
                                .map(ignored -> ToolResultBlock.text("ok")
                                        .withIdAndName(
                                                param.getToolUseBlock().getId(),
                                                param.getToolUseBlock().getName()));
                    })
                    .doFinally(ignored -> active.decrementAndGet());
        }
    }

    private static final class CloseableModel extends ChatModelBase implements AutoCloseable {
        private int closeCount;

        @Override
        protected reactor.core.publisher.Flux<io.agentscope.core.model.ChatResponse> doStream(
                List<io.agentscope.core.message.Msg> messages,
                List<io.agentscope.core.model.ToolSchema> tools,
                io.agentscope.core.model.GenerateOptions options) {
            return reactor.core.publisher.Flux.empty();
        }

        @Override
        public String getModelName() {
            return "harness-test";
        }

        @Override
        public void close() {
            closeCount++;
        }
    }
}
