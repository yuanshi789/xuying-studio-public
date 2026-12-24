package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.workflow.OutlineWorkflowController;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.AutoReplacement;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.apache.poi.util.XMLHelper;
import org.apache.poi.xssf.usermodel.XSSFRelation;
import org.apache.poi.xssf.usermodel.XSSFWorkbook;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.ArgumentCaptor;
import org.springframework.http.MediaType;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.w3c.dom.Element;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.UnaryOperator;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class OutlineAutomaticReplacementTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowDocuments documents = new OutlineWorkflowDocuments();
    private final OutlineWorkbookProcessor workbooks = new OutlineWorkbookProcessor();
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final AiModelService catalog = mock(AiModelService.class);
    private final ApiConfigService configs = mock(ApiConfigService.class);
    private final OutlineWorkflowModelRunner models = mock(OutlineWorkflowModelRunner.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkflowCancellation cancellation = mock(OutlineWorkflowCancellation.class);
    private final AtomicReference<OutlineJob> current = new AtomicReference<>();
    private OutlineWorkflowFiles files;
    private OutlineWorkflowApplication app;
    private OutlineAutomaticReplacement planner;
    private OutlineProjectReplacement projectReplacement;
    private ObjectNode source;

    @BeforeEach
    void setUp(@TempDir Path storageRoot) {
        var user = new SecurityUserDetails(7L, "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", List.of()));
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        AiModel model = new AiModel();
        model.setId(8L);
        model.setStatus(1);
        model.setModelType(1);
        model.setCode("project-chat-model");
        model.setApiConfigId(17L);
        when(configs.getById(17L)).thenReturn(ApiConfig.builder().id(17L).status(1).build());
        when(catalog.getById(8L)).thenReturn(model);
        files = new OutlineWorkflowFiles(mapper, storageRoot.toString());
        app = new OutlineWorkflowApplication(store, files, workbooks, documents, storage, projects, catalog, mapper, cancellation);
        planner = new OutlineAutomaticReplacement(models, store, documents, storage);
        projectReplacement = new OutlineProjectReplacement(catalog, configs, store, files, workbooks, documents);
        ReflectionTestUtils.setField(app, "projectReplacement", projectReplacement);
        source = body("original", "林青");
        when(store.get("source")).thenReturn(original(11L, "completed"));
        when(store.current(11L)).thenReturn(Map.of("original_job_id", "source"));
        when(store.create(anyString(), eq(11L), eq(7L), eq("replacement"), eq("source"), eq(8L), any(), eq("queued"), isNull(), isNull()))
                .thenAnswer(call -> {
                    String id = call.getArgument(0);
                    OutlineJob job = new OutlineJob(id, 11L, 7L, "replacement", "queued", "等待处理", null,
                            "source", 8L, call.getArgument(6), null, null, null, null, LocalDateTime.now());
                    current.set(job);
                    return job;
                });
    }

    @AfterEach
    void clearSecurity() { SecurityContextHolder.clearContext(); }

    @Test
    void jsonEndpointQueuesSelectedProjectModelWithoutAnyRunnerOrUploadedTable() throws Exception {
        var mvc = MockMvcBuilders.standaloneSetup(new OutlineWorkflowController(app)).build();
        mvc.perform(post("/api/outline/workflow/projects/11/replacements/auto")
                .contentType(MediaType.APPLICATION_JSON).content("""
                        {"originalJobId":"source","modelId":8}
                        """))
                .andExpect(status().isOk()).andExpect(jsonPath("$.code").value(0))
                .andExpect(jsonPath("$.data.kind").value("replacement"))
                .andExpect(jsonPath("$.data.status").value("queued"))
                .andExpect(jsonPath("$.data.replacementMode").value("auto"))
                .andExpect(jsonPath("$.data.executionModel").value("project-chat-model"))
                .andExpect(jsonPath("$.data.direction").value(""))
                .andExpect(jsonPath("$.data.expectedEpisodes[0]").value(1));
        OutlineJob job = current.get();
        assertThat(OutlineAutomaticReplacement.enabled(job)).isTrue();
        assertThat(OutlineCodexClient.enabled(job)).isFalse();
        assertThat(job.payload().has("replacementPath")).isFalse();
        assertThat(job.payload().path("tolerancePercent").intValue()).isEqualTo(10);
        verifyNoInteractions(models, storage);
    }

    @Test
    void rejectsUnauthorizedStaleIncompleteOrInvalidRequestsBeforeCallingTheModel() {
        AutoReplacement request = new AutoReplacement("source", 8L, 10, "");
        assertThatThrownBy(() -> app.autoReplace(44L, request)).hasMessageContaining("无权访问");
        verifyNoInteractions(store, catalog);
        assertThatThrownBy(() -> app.autoReplace(11L, new AutoReplacement("source", 8L, 10, "长".repeat(501))))
                .hasMessageContaining("500");
        assertThatThrownBy(() -> app.autoReplace(11L, new AutoReplacement("source", 4L, 10, "")))
                .hasMessageContaining("已启用的对话模型");
        when(store.get("source")).thenReturn(original(12, "completed"), original(11, "running"), original(11, "completed"));
        for (int i = 0; i < 2; i++) assertThatThrownBy(() -> app.autoReplace(11, request)).hasMessageContaining("当前项目已完成");
        when(store.current(11)).thenReturn(Map.of("original_job_id", "newer"));
        assertThatThrownBy(() -> app.autoReplace(11, request)).hasMessageContaining("版本已变化");
        assertThat(current.get()).isNull();
        verifyNoInteractions(models, storage);
    }

    @Test
    void scopeComesFromTheActualTextAndRejectsMissingEpisodesOrConflictingRules() {
        ObjectNode next = body("original", "沈梅");
        source.withArray("episodes").add(((ObjectNode) next.at("/episodes/0")).put("episode", 3));
        ObjectNode plan = plan();
        assertThatThrownBy(() -> OutlineAutomaticReplacement.validate(plan, source)).hasMessageContaining("未覆盖原稿集数：[3]");
        plan.withArray("rules").addObject().put("source", "沈梅").put("target", "陆敏").put("reason", "保留同事身份")
                .putArray("episodes").add(99);
        JsonNode verified = OutlineAutomaticReplacement.validate(plan, source);
        assertThat(verified.at("/rules/1/episodes").toString()).isEqualTo("[3]");
        ObjectNode row = (ObjectNode) plan.at("/rules/1");
        row.put("source", "无此人");
        assertThatThrownBy(() -> OutlineAutomaticReplacement.validate(plan, source)).hasMessageContaining("大纲中不存在");
        row.put("source", "林青");
        assertThatThrownBy(() -> OutlineAutomaticReplacement.validate(plan, source)).hasMessageContaining("冲突");
        row.put("source", "沈梅").put("target", "林青");
        assertThatThrownBy(() -> OutlineAutomaticReplacement.validate(plan, source)).hasMessageContaining("冲突");
        assertThatThrownBy(() -> OutlineAutomaticReplacement.validate(mapper.createObjectNode(), source))
                .isInstanceOf(BusinessException.class).hasMessageContaining("自动替换方案未通过校验");
    }

    @Test
    void identicalEpisodeTextCannotPassAsAnAutomaticRewrite() {
        ObjectNode copied = body("replacement", "林青");
        assertThatThrownBy(() -> OutlineAutomaticReplacement.requireRewrite(copied, source))
                .isInstanceOf(BusinessException.class).hasMessageContaining("第1集未实际改写");
    }

    @Test
    void stopAndResumeKeepTheSameAutomaticTaskAndRespectProjectVisibility() {
        OutlineJob job = runningJob();
        OutlineJob stopped = new OutlineJob(job.id(), job.projectId(), job.userId(), "replacement", "stopped", "已停止", null,
                job.sourceJobId(), job.modelId(), job.payload(), null, null, null, null, LocalDateTime.now());
        when(cancellation.stop(job.id())).thenReturn(stopped);
        assertThat(app.stop(job.id()).path("status").asText()).isEqualTo("stopped");
        current.set(stopped);
        when(store.enqueue(eq(job.id()), anyList(), isNull())).thenReturn(job);
        assertThat(app.retry(job.id()).path("id").asText()).isEqualTo(job.id());
        when(projects.canAccessProject(11L, 7L)).thenReturn(false);
        assertThatThrownBy(() -> app.retry(job.id())).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> app.stop(job.id())).hasMessageContaining("无权访问");
        verify(cancellation).stop(job.id());
        verify(store).enqueue(eq(job.id()), anyList(), isNull());
        verifyNoInteractions(models, storage);
    }

    @Test
    void planWorkbookIncludesNormalStyleInSchemaOrderAndKeepsCellFormatting() throws Exception {
        OutlineJob job = runningJob();
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenReturn(plan());
        when(storage.storeBytes(any(), anyString(), eq("xlsx"))).thenReturn("/plans/job.xlsx");
        planner.prepare(job, source, "fixture-model-config");
        var saved = ArgumentCaptor.forClass(byte[].class);
        verify(storage).storeBytes(saved.capture(), contains("/workflow/replacements"), eq("xlsx"));

        try (var workbook = new XSSFWorkbook(new ByteArrayInputStream(saved.getValue()));
             var xml = workbook.getStylesSource().getPackagePart().getInputStream()) {
            var root = XMLHelper.newDocumentBuilder().parse(xml).getDocumentElement();
            var order = new ArrayList<String>();
            for (var node = root.getFirstChild(); node != null; node = node.getNextSibling()) {
                if (node instanceof Element) order.add(node.getLocalName());
            }
            assertThat(order).containsSubsequence("cellStyleXfs", "cellXfs", "cellStyles").endsWith("cellStyles");
            var styles = root.getElementsByTagNameNS(XSSFRelation.NS_SPREADSHEETML, "cellStyles");
            assertThat(styles.getLength()).isOne();
            var named = (Element) styles.item(0);
            assertThat(named.getAttribute("count")).isEqualTo("1");
            var entries = named.getElementsByTagNameNS(XSSFRelation.NS_SPREADSHEETML, "cellStyle");
            assertThat(entries.getLength()).isOne();
            var normal = (Element) entries.item(0);
            assertThat(normal.getAttribute("name")).isEqualTo("Normal");
            assertThat(normal.getAttribute("xfId")).isEqualTo("0");
            assertThat(normal.getAttribute("builtinId")).isEqualTo("0");
            assertThat(workbook.getStylesSource().getCellStyleXfAt(0)).isNotNull();
            var sheet = workbook.getSheet("自动替换方案");
            assertThat(sheet.getRow(0).getCell(0).getCellStyle().getFont().getBold()).isTrue();
            assertThat(sheet.getRow(1).getCell(2).getStringCellValue()).isEqualTo("许澄");
            assertThat(sheet.getRow(1).getCell(3).getCellStyle().getWrapText()).isTrue();
        }
    }

    @Test
    void workerGeneratesPlanReviewsRewritesAndExportsBothWorkbooksWithoutMutatingOriginal() throws Exception {
        JsonNode original = source.deepCopy();
        OutlineJob job = runningJob();
        when(models.configurationFingerprint(job)).thenReturn("fixture-model-config");
        when(storage.storeBytes(any(), contains("/workflow/replacements"), eq("xlsx"))).thenReturn("/plans/job.xlsx");
        when(storage.storeBytes(any(), contains("/workflow/results"), eq("xlsx"))).thenReturn("/results/job.xlsx");
        doAnswer(call -> {
            ObjectNode payload = job.payload().deepCopy();
            payload.set("replacementPlan", call.getArgument(1, JsonNode.class));
            payload.putObject("replacementFile").put("name", "自动替换方案.xlsx").put("url", call.getArgument(2, String.class));
            current.set(withPlan(job, payload, call.getArgument(3)));
            return null;
        }).when(store).saveReplacementPlan(eq(job), any(), anyString(), any());
        when(models.run(eq(job), anyString(), anyString(), anyList(), any())).thenAnswer(call -> {
            String key = call.getArgument(1), prompt = call.getArgument(2);
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            if (key.startsWith("replacement-plan-")) {
                assertThat(prompt).contains("林青", "改为现代职场背景").doesNotContain("private-original-proof");
                return validator.apply(plan());
            }
            assertThat(key).startsWith("replacement-generate-");
            assertThat(prompt).contains("林青", "许澄", "第1集", "自动替换方案");
            return validator.apply(body("replacement", "许澄"));
        });
        when(models.run(eq(job), anyString(), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String key = call.getArgument(1), prompt = call.getArgument(2);
            UnaryOperator<JsonNode> validator = call.getArgument(4);
            if (key.startsWith("replacement-consolidate-")) {
                ObjectNode result = body("consolidation", "许澄");
                result.remove("episodes");
                return validator.apply(result);
            }
            return validator.apply(OutlineReplacementReviewFixtures.fromPrompt(prompt));
        });
        var workflow = new OutlineReplacementWorkflow(store, files, documents, models, workbooks,
                new OutlineReplacementQuality(models, documents, store));
        ReflectionTestUtils.setField(workflow, "automatic", planner);
        ReflectionTestUtils.setField(workflow, "projectReplacement", projectReplacement);
        var worker = new OutlineWorkflowWorker(store, files, documents, models, null, null, null, workbooks,
                storage, projects, mapper, cancellation, null, null, null, null, null, null);
        ReflectionTestUtils.setField(worker, "replacementWorkflow", workflow);
        try { worker.execute(job); } finally { worker.close(); }
        ArgumentCaptor<JsonNode> finished = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("completed"), isNull(), finished.capture(), eq(current.get().mapping()), eq("/results/job.xlsx"));
        assertThat(OutlineReplacementQuality.passed(finished.getValue(), true)).isTrue();
        ArgumentCaptor<byte[]> saved = ArgumentCaptor.forClass(byte[].class);
        verify(storage, times(2)).storeBytes(saved.capture(), startsWith("outline/7/11/workflow/"), eq("xlsx"));
        var planSheet = workbooks.parse(saved.getAllValues().getFirst()).getFirst();
        assertThat(planSheet.rows().get(1).cells()).containsExactly("第1集", "林青", "许澄", "保留原有职业关系");
        var result = documents.importOriginal(workbooks.parse(saved.getAllValues().getLast()));
        assertThat(result.at("/episodes/0/content").asText()).startsWith("许澄").doesNotContain("林青");
        assertThat(result.at("/characters/0/name").asText()).isEqualTo("许澄");
        assertThat(result.at("/events/0/characters").asText()).isEqualTo("许澄");
        assertThat(source).isEqualTo(original);
        JsonNode detail = app.detail(job.id());
        assertThat(detail.at("/replacementPlan/rules/0/target").asText()).isEqualTo("许澄");
        assertThat(detail.at("/replacementFile/url").asText()).isEqualTo("/plans/job.xlsx");
        // A resumed job reuses the same approved scope and file without a second planning request.
        clearInvocations(models, storage);
        var resumed = planner.prepare(current.get(), original, "fixture-model-config");
        assertThat(resumed.mapping()).isEqualTo(current.get().mapping());
        verifyNoInteractions(models, storage);
        ((ObjectNode) current.get().payload().at("/replacementPlan/rules/0")).putArray("episodes").add(77);
        assertThatThrownBy(() -> planner.prepare(current.get(), original, "fixture-model-config"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("已保存的替换方案");
    }

    @Test
    void staleOriginalAndRevokedAccessCannotStartAnAutomaticGeneration() {
        OutlineJob job = runningJob();
        source.put("title", "另一稿");
        assertThatThrownBy(() -> projectReplacement.source(job, original(11L, "completed"))).hasMessageContaining("原稿版本已变化");
        when(projects.canAccessProject(11L, 7L)).thenReturn(false);
        var worker = new OutlineWorkflowWorker(store, files, documents, models, null, null, null, workbooks,
                storage, projects, mapper, cancellation, null, null, null, null, null, null);
        try { assertThatThrownBy(() -> worker.execute(job)).hasMessageContaining("已无权访问"); }
        finally { worker.close(); }
        verifyNoInteractions(models, storage);
    }

    @Test
    void manualWorkbookStillQueuesTheOriginalNativeRoute() throws Exception {
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "replacementNativeProfile", OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE);
        ReflectionTestUtils.setField(app, "replacementNativeRuntimeFingerprint", "a".repeat(64));
        String ref = files.template("source");
        var file = new MockMultipartFile("file", "原手工规则.xlsx", "application/octet-stream", files.read(ref));
        when(storage.storeFile(any(), anyString(), eq("xlsx"))).thenReturn("/manual.xlsx");
        JsonNode view = app.replace(11L, file, 8L, "source", 10);
        assertThat(view.path("replacementMode").asText()).isEqualTo("manual");
        assertThat(view.at("/replacementFile/url").asText()).isEqualTo("/manual.xlsx");
        assertThat(OutlineCodexClient.enabled(current.get())).isTrue();
        assertThat(OutlineAutomaticReplacement.enabled(current.get())).isFalse();
        verifyNoInteractions(models);
    }

    @Test
    void disabledOrChangedApiCannotStartOrResumeAProjectModelTask() throws Exception {
        OutlineJob job = runningJob();
        when(configs.getById(17L)).thenReturn(ApiConfig.builder().id(17L).status(0).build());
        assertThatThrownBy(() -> app.autoReplace(11, new AutoReplacement("source", 8L, 10, "")))
                .hasMessageContaining("API 未配置或已停用");
        assertThatThrownBy(() -> workflow().replace(job)).hasMessageContaining("API 未配置或已停用");
        assertThatThrownBy(this::manualJob).hasMessageContaining("API 未配置或已停用");
        when(configs.getById(18L)).thenReturn(ApiConfig.builder().id(18L).status(1).build());
        catalog.getById(8L).setApiConfigId(18L);
        assertThatThrownBy(() -> workflow().replace(job)).hasMessageContaining("已变化");
        verifyNoInteractions(models, storage);
    }

    @Test
    void locallySelectedManualModeRequiresAnExplicitReviewForUnclearScope() throws Exception {
        OutlineJob job = manualJob();
        assertThat(OutlineProjectReplacement.manual(job)).isTrue();
        assertThat(OutlineCodexClient.enabled(job)).isFalse();
        when(models.configurationFingerprint(job)).thenReturn("local-config");
        when(models.run(eq(job), startsWith("replacement-mapping-"), anyString(), anyList(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            assertThat(prompt).contains("林青", "许澄").doesNotContain("private-original-proof");
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(mapping(false));
        });
        assertThat(workflow().replace(job)).isNull();
        var pending = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(job), eq("needs_review"), contains("核对集数"), isNull(), pending.capture(), isNull());
        verify(models, never()).run(any(), startsWith("replacement-generate-"), anyString(), anyList(), any());
        current.set(new OutlineJob(job.id(), 11L, 7L, "replacement", "needs_review", "待核对", "核对集数",
                "source", 8L, job.payload(), null, pending.getValue(), null, null, LocalDateTime.now()));
        assertThat(app.detail(job.id()).path("mappingReviewRequired").asBoolean()).isTrue();
        assertThatThrownBy(() -> app.retry(job.id())).hasMessageContaining("请先核对");
        assertThatThrownBy(() -> app.review(job.id(), mapping(false))).hasMessageContaining("明确对应集数");
        ObjectNode invalid = mapping(true);
        ((ObjectNode) invalid.at("/rows/1")).putArray("episodes").add(47);
        assertThatThrownBy(() -> app.review(job.id(), invalid)).hasMessageContaining("不存在的集数");
        when(store.enqueue(eq(job.id()), eq(List.of("needs_review")), any())).thenAnswer(call ->
                withPlan(job, job.payload(), call.getArgument(2)));
        ObjectNode submission = staleReviewedMapping();
        submission.remove("userReviewed");
        JsonNode confirmed = app.review(job.id(), submission).path("mapping");
        assertThat(confirmed.path("userReviewed").asBoolean()).isTrue();
        assertThat(confirmed.at("/rows/1/reason").asText()).contains("用户", "[1]");
        assertThat(confirmed.path("notes")).isEmpty();
        assertThat(confirmed.toString()).doesNotContain("旧推断");
        assertThat(OutlineProjectReplacement.reviewedMapping(confirmed)).isEqualTo(confirmed);
        Files.write(files.path(job.payload().path("replacementPath").asText()), files.read(job.payload().path("template").asText()));
        assertThatThrownBy(() -> app.review(job.id(), mapping(true))).hasMessageContaining("替换表文件已变化");
        verify(store).enqueue(eq(job.id()), eq(List.of("needs_review")), any());
    }

    @Test
    void retryUsesConfirmedScopeForGenerationAndReviewButStillRejectsRealConflicts() throws Exception {
        source.withArray("notes").add("原稿证据限制");
        OutlineJob job = manualJob();
        ObjectNode prior = staleReviewedMapping();
        OutlineJob resumed = withPlan(job, job.payload(), prior);
        when(models.configurationFingerprint(any())).thenReturn("local-config");
        when(models.run(any(), startsWith("replacement-generate-"), anyString(), anyList(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            assertThat(prompt).contains("林青替换为许澄", "原稿证据限制", "用户已逐行核对").doesNotContain("旧推断");
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(body("replacement", "许澄"));
        });
        when(models.run(any(), startsWith("replacement-review-"), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            JsonNode context = OutlineReplacementReviewFixtures.promptValue(prompt, "context", "currentDraft");
            assertThat(context.path("mapping")).isEqualTo(OutlineProjectReplacement.reviewedMapping(prior));
            assertThat(context.toString()).doesNotContain("旧推断").contains("原稿证据限制", "林青替换为许澄");
            ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
            JsonNode draft = OutlineReplacementReviewFixtures.promptValue(prompt, "currentDraft", "previousReview");
            OutlineReplacementReviewFixtures.problem(review, draft, context, "/mapping", "mapping_conflict");
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(review);
        });
        assertThat(workflow().replace(resumed)).isNull();
        verify(store).finish(eq(resumed), eq("failed"), contains("测试定位问题"), any(), any(), isNull());
        assertThat(prior.toString()).contains("旧推断");
        verify(models, never()).run(any(), startsWith("replacement-mapping-"), anyString(), anyList(), any());
    }

    private ObjectNode staleReviewedMapping() {
        ObjectNode confirmed = mapping(true).put("userReviewed", true);
        ((ObjectNode) confirmed.at("/rows/1")).put("reason", "旧推断：集号缺失，无法确定适用集数");
        confirmed.withArray("notes").add("旧推断：尚待核对第2行");
        return confirmed;
    }

    @Test
    void failedManualReviewStopsAndRetryMakesANewDraftOnlyForTheRejectedEpisode() throws Exception {
        OutlineJob job = manualJob();
        OutlineJob first = withPlan(job, job.payload(), mapping(true));
        when(models.configurationFingerprint(any())).thenReturn("local-config");
        when(models.run(any(), startsWith("replacement-generate-"), anyString(), anyList(), any())).thenAnswer(call -> {
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(body("replacement", "许澄"));
        });
        when(models.run(any(), startsWith("replacement-review-"), anyString(), anyList(), any(), any())).thenAnswer(call -> {
            String prompt = call.getArgument(2);
            ObjectNode review = OutlineReplacementReviewFixtures.fromPrompt(prompt);
            JsonNode draft = OutlineReplacementReviewFixtures.promptValue(prompt, "currentDraft", "previousReview");
            JsonNode context = OutlineReplacementReviewFixtures.promptValue(prompt, "context", "currentDraft");
            OutlineReplacementReviewFixtures.problem(review, draft, context, "/mapping", "mapping_conflict");
            UnaryOperator<JsonNode> validate = call.getArgument(4);
            return validate.apply(review);
        });
        var workflow = workflow();
        assertThat(workflow.replace(first)).isNull();
        var rejected = ArgumentCaptor.forClass(JsonNode.class);
        verify(store).finish(eq(first), eq("failed"), contains("测试定位问题"), rejected.capture(), any(), isNull());
        OutlineJob failed = new OutlineJob(job.id(), 11L, 7L, "replacement", "failed", "失败", "待重试", "source",
                8L, job.payload(), rejected.getValue(), mapping(true), null, null, LocalDateTime.now());
        ObjectNode payload = failed.payload().deepCopy();
        OutlineProjectReplacement.prepareRetry(failed, payload);
        OutlineProjectReplacement.prepareRetry(failed, payload);
        assertThat(payload.at("/replacementReviewRevisions/1").intValue()).isOne();
        assertThat(payload.at("/replacementReviewRevisions/core").isMissingNode()).isTrue();
        assertThat(workflow.replace(withPlan(job, payload, failed.mapping()))).isNull();
        var keys = ArgumentCaptor.forClass(String.class);
        verify(models, times(2)).run(any(), keys.capture(), anyString(), anyList(), any());
        assertThat(keys.getAllValues()).doesNotHaveDuplicates();
        verify(storage, never()).storeBytes(any(), anyString(), anyString());
    }

    @Test
    void automaticFinalReviewRejectsDeliveryAndReopensOnlyTheCoreStage() {
        OutlineJob job = runningJob();
        ObjectNode rejected = body("replacement", "许澄");
        rejected.putArray("qualityWarnings").add("核心人物与正文不符");
        rejected.putObject("replacementReviewReceipt").put("scope", "final-core").put("passed", false);
        workflow().needsReview(job, rejected, mapping(true));
        verify(store).finish(eq(job), eq("failed"), contains("核心人物与正文不符"), eq(rejected), any(), isNull());
        OutlineJob failed = new OutlineJob(job.id(), 11L, 7L, "replacement", "failed", "失败", "待重试", "source",
                8L, job.payload(), rejected, mapping(true), null, null, LocalDateTime.now());
        ObjectNode payload = job.payload().deepCopy();
        OutlineProjectReplacement.prepareRetry(failed, payload);
        assertThat(payload.at("/replacementReviewRevisions/core").intValue()).isOne();
        assertThat(payload.at("/replacementReviewRevisions/1").isMissingNode()).isTrue();
        verifyNoInteractions(storage);
    }

    private OutlineReplacementWorkflow workflow() {
        var workflow = new OutlineReplacementWorkflow(store, files, documents, models, workbooks,
                new OutlineReplacementQuality(models, documents, store));
        ReflectionTestUtils.setField(workflow, "projectReplacement", projectReplacement);
        ReflectionTestUtils.setField(workflow, "automatic", planner);
        return workflow;
    }

    private OutlineJob manualJob() throws Exception {
        ReflectionTestUtils.setField(app, "manualReplacementEngine", "project-model");
        ReflectionTestUtils.setField(projectReplacement, "manualEngine", "project-model");
        byte[] data;
        try (var wb = new XSSFWorkbook(); var bytes = new ByteArrayOutputStream()) {
            var sheet = wb.createSheet("替换规则");
            sheet.createRow(0).createCell(0).setCellValue("人物对应");
            sheet.createRow(1).createCell(0).setCellValue("林青替换为许澄");
            wb.write(bytes);
            data = bytes.toByteArray();
        }
        var file = new MockMultipartFile("file", "人物规则.xlsx", "application/octet-stream", data);
        when(storage.storeFile(any(), anyString(), eq("xlsx"))).thenReturn("/manual.xlsx");
        app.replace(11L, file, 8L, "source", 10);
        OutlineJob job = current.get();
        current.set(withPlan(job, job.payload(), null));
        when(store.get(job.id())).thenAnswer(call -> current.get());
        return current.get();
    }

    private ObjectNode mapping(boolean resolved) {
        ObjectNode value = mapper.createObjectNode().put("kind", "mapping");
        var rows = value.putArray("rows");
        rows.addObject().put("sheetName", "替换规则").put("rowNumber", 1).put("type", "header")
                .put("reason", "表头").put("confidence", "clear").putArray("episodes");
        var episodes = rows.addObject().put("sheetName", "替换规则").put("rowNumber", 2).put("type", "rule")
                .put("reason", "人物对应").put("confidence", resolved ? "clear" : "ambiguous").putArray("episodes");
        if (resolved) episodes.add(1);
        value.putArray("notes");
        return value;
    }

    private OutlineJob original(long project, String status) {
        return new OutlineJob("source", project, 7L, "original", status, "", null, null, null, mapper.createObjectNode(),
                source, null, "/source.xlsx", null, LocalDateTime.now());
    }

    private OutlineJob runningJob() {
        app.autoReplace(11, new AutoReplacement("source", 8L, 10, "  改为现代职场背景  "));
        OutlineJob job = current.get();
        current.set(withPlan(job, job.payload(), null));
        when(store.get(job.id())).thenAnswer(call -> current.get());
        return current.get();
    }

    private OutlineJob withPlan(OutlineJob job, JsonNode payload, JsonNode mapping) {
        return new OutlineJob(job.id(), job.projectId(), job.userId(), "replacement", "running", "处理中", null,
                job.sourceJobId(), job.modelId(), payload, null, mapping, null, "lease", LocalDateTime.now());
    }

    private ObjectNode plan() {
        ObjectNode result = mapper.createObjectNode().put("kind", "replacement_plan");
        result.putArray("rules").addObject().put("source", "林青").put("target", "许澄").put("reason", "保留原有职业关系");
        return result;
    }

    private ObjectNode body(String kind, String name) {
        ObjectNode result = mapper.createObjectNode().put("kind", kind).put("title", "工作日");
        result.putArray("episodes").addObject().put("episode", 1).put("summary", name + "简".repeat(48))
                .put("synopsis", name + "梗".repeat(198)).put("content", name + "文".repeat(498));
        result.putArray("events").addObject().put("id", 1).put("event", "赴约").put("episodes", "第1集")
                .put("characters", name).put("description", name + "如约前往").put("result", "等候对方");
        result.putArray("characters").addObject().put("id", 1).put("name", name).put("identity", "职员")
                .put("traits", "守时").put("arc", "赴约").put("outcome", "正在等候");
        result.putArray("notes");
        if (kind.equals("original")) result.put("internalReceipt", "private-original-proof");
        return result;
    }
}
