package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineSourceReuseTests {
    private final ObjectMapper mapper = new ObjectMapper();
    @TempDir Path root;
    @AfterEach void clearAuthentication() { SecurityContextHolder.clearContext(); }

    @Test void clonedBytesSurviveSourceCleanupAndCannotShareAnInode() throws Exception {
        var files = new OutlineWorkflowFiles(mapper, root.toString());
        Files.createDirectories(root.resolve("source"));
        Files.write(root.resolve("source/1.mp4"), new byte[]{1,2,3,4});
        String ref = files.cloneVideo("source", "source/1.mp4", 4, "target", 1);
        assertThat(ref).isEqualTo("target/source-test-1.mp4");
        assertThat(files.fileSha256(ref)).isEqualTo(files.fileSha256("source/1.mp4"));
        assertThat(Files.isSameFile(root.resolve(ref), root.resolve("source/1.mp4"))).isFalse();
        files.deleteJobDirectory("source");
        assertThat(Files.readAllBytes(root.resolve(ref))).containsExactly(1,2,3,4);
    }

    @Test void rejectsForeignJobTraversalSymlinkWrongSizeAndExistingTarget() throws Exception {
        var files = new OutlineWorkflowFiles(mapper, root.toString());
        Files.createDirectories(root.resolve("source"));
        Files.createDirectories(root.resolve("other"));
        Files.write(root.resolve("source/1.mp4"), new byte[]{1,2});
        Files.write(root.resolve("other/1.mp4"), new byte[]{1,2});
        assertThatThrownBy(() -> files.cloneVideo("source", "other/1.mp4", 2, "target", 1)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> files.cloneVideo("source", "source/../other/1.mp4", 2, "target", 1)).isInstanceOf(BusinessException.class);
        assertThatThrownBy(() -> files.cloneVideo("source", "source/1.mp4", 3, "target", 1)).isInstanceOf(BusinessException.class);
        Files.createSymbolicLink(root.resolve("source/link.mp4"), root.resolve("source/1.mp4"));
        assertThatThrownBy(() -> files.cloneVideo("source", "source/link.mp4", 2, "target", 1)).isInstanceOf(BusinessException.class);
        files.cloneVideo("source", "source/1.mp4", 2, "target", 1);
        assertThatThrownBy(() -> files.cloneVideo("source", "source/1.mp4", 2, "target", 1)).isInstanceOf(BusinessException.class);
        assertThat(Files.readAllBytes(root.resolve("source/1.mp4"))).containsExactly(1,2);
    }

    @Test void sourceTestQueuesFreshGptMaxJobWithoutGeneratedFactsOrSourceMutation() throws Exception {
        var fixture = fixture("failed", null);
        JsonNode original = fixture.source.payload().deepCopy();
        JsonNode result = fixture.app.createSourceTest("source", new OutlineWorkflowApplication.SourceTest(2));
        assertThat(result.path("status").asText()).isEqualTo("queued");
        assertThat(result.path("projectId").asLong()).isEqualTo(35);
        assertThat(result.path("id").asText()).isNotEqualTo("source");
        assertThat(result.path("executionModel").asText()).isEqualTo("gpt-6.1-sol");
        assertThat(result.path("executionEffort").asText()).isEqualTo("max");
        assertThat(result.path("createdAt").asText()).isNotEqualTo("old-start");
        var created = fixture.jobs.get(result.path("id").asText());
        assertThat(created.payload().path("sourceReuse").path("sourceRevision").asInt()).isEqualTo(8);
        assertThat(created.payload().path("sourceReuse").path("sourceFactsCopied").asBoolean(true)).isFalse();
        assertThat(created.payload().has("codexExecution")).isFalse();
        assertThat(created.result()).isNull();
        assertThat(created.payload().path("videos").path("1").has("generatedFacts")).isFalse();
        assertThat(created.payload().path("videos").path("1").path("path").asText()).startsWith(created.id() + "/");
        assertThat(created.payload().path("template").asText()).isEqualTo(created.id() + "/source-test-template.xlsx");
        assertThat(Files.readAllBytes(root.resolve(created.payload().path("template").asText()))).containsExactly(7,8);
        assertThat(fixture.source.payload()).isEqualTo(original);
        assertThat(fixture.source.status()).isEqualTo("failed");
        verify(fixture.store, never()).savePayload(eq("source"), any());
        verify(fixture.store, times(1)).draftUpdate(eq(created.id()), any());
    }

    @Test void sourceTestRefusesLiveSourceAndUnavailableOrOversizedPrefixBeforeCreatingJob() throws Exception {
        for (String status : List.of("draft", "queued", "running", "stopping", "needs_review")) {
            var fixture = fixture(status, null);
            assertThatThrownBy(() -> fixture.app.createSourceTest("source", new OutlineWorkflowApplication.SourceTest(1))).isInstanceOf(BusinessException.class);
            verify(fixture.store, never()).create(anyString(), anyLong(), anyLong(), anyString(), any(), any(), any(), anyString(), any(), any());
        }
        for (int count : List.of(0,3,7)) {
            var fixture = fixture("failed", null);
            assertThatThrownBy(() -> fixture.app.createSourceTest("source", new OutlineWorkflowApplication.SourceTest(count))).isInstanceOf(BusinessException.class);
            verify(fixture.store, never()).create(anyString(), anyLong(), anyLong(), anyString(), any(), any(), any(), anyString(), any(), any());
        }
        var leased = fixture("failed", "lease");
        assertThatThrownBy(() -> leased.app.createSourceTest("source", new OutlineWorkflowApplication.SourceTest(1))).isInstanceOf(BusinessException.class);
    }

    @Test void sourceTestRejectsChangedBytesAgainstFrozenOriginalInputBeforeNewJob() throws Exception {
        var fixture = fixture("failed", null);
        ObjectNode request = (ObjectNode) fixture.source.payload().path("codexExecution").path("request");
        ObjectNode input = request.putObject("input");
        input.putObject("template").put("sha256", OutlineCodexHashes.file(root.resolve("source/template.xlsx")));
        input.putArray("videos").addObject().put("episode", 1)
                .put("sha256", OutlineCodexHashes.file(root.resolve("source/1.mp4")));
        request.put("inputFingerprint", OutlineCodexHashes.json(input));
        Files.write(root.resolve("source/1.mp4"), new byte[]{9,9,9});
        assertThatThrownBy(() -> fixture.app.createSourceTest("source", new OutlineWorkflowApplication.SourceTest(1)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("冻结输入指纹");
        verify(fixture.store, never()).create(anyString(), anyLong(), anyLong(), anyString(), any(), any(), any(), anyString(), any(), any());
    }

    private Fixture fixture(String status, String worker) throws Exception {
        var store = mock(OutlineWorkflowStore.class);
        var projects = mock(ProjectService.class);
        var models = mock(AiModelService.class);
        var files = new OutlineWorkflowFiles(mapper, root.toString());
        var app = new OutlineWorkflowApplication(store, files, new OutlineWorkbookProcessor(),
                new OutlineWorkflowDocuments(), mock(MediaStorageService.class), projects, models,
                mapper, mock(OutlineWorkflowCancellation.class));
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "codexNativeRuntimeFingerprint", "f".repeat(64));
        when(projects.canAccessProject(35L, 1L)).thenReturn(true);
        when(models.getById(1L)).thenReturn(AiModel.builder().id(1L).code("gpt-6.1-sol").modelType(1).status(1).build());
        Files.createDirectories(root.resolve("source"));
        Files.write(root.resolve("source/1.mp4"), new byte[]{1,2,3});
        Files.write(root.resolve("source/2.mp4"), new byte[]{4,5,6});
        Files.write(root.resolve("source/template.xlsx"), new byte[]{7,8});
        ObjectNode payload = mapper.createObjectNode().put("title", "原片测试剧").put("template", "source/template.xlsx")
                .put("codexRevision", 8).put("createdAt", "old-start");
        payload.putArray("expectedEpisodes").add(1).add(2);
        ObjectNode videos = payload.putObject("videos");
        for (int i = 1; i <= 2; i++) videos.putObject(Integer.toString(i))
                .put("path", "source/" + i + ".mp4").put("name", "第" + i + "集.mp4").put("size", 3).put("generatedFacts", "不可复制");
        payload.putObject("codexExecution").putObject("request").put("inputFingerprint", "a".repeat(64));
        JsonNode generated = mapper.createObjectNode().put("title", "不采用生成稿标题").put("content", "禁止注入测试的新事实");
        OutlineJob source = new OutlineJob("source", 35, 1, "original", status, "old", "old failure", null, 1L,
                payload, generated, null, null, worker, LocalDateTime.now());
        Map<String,OutlineJob> jobs = new HashMap<>(); jobs.put("source", source);
        when(store.get(anyString())).thenAnswer(call -> jobs.get(call.getArgument(0)));
        when(store.create(anyString(), eq(35L), eq(1L), eq("original"), isNull(), eq(1L), any(), eq("draft"), isNull(), isNull()))
                .thenAnswer(call -> {
                    OutlineJob created = new OutlineJob(call.getArgument(0), 35, 1, "original", "draft", "new", null, null, 1L,
                            call.getArgument(6), null, null, null, null, LocalDateTime.now()); jobs.put(created.id(),created); return created;
                });
        doAnswer(call -> {
            String id=call.getArgument(0); var old=jobs.get(id);
            jobs.put(id,new OutlineJob(id,35,1,"original",old.status(),"new",null,null,1L,call.getArgument(1),null,null,null,null,LocalDateTime.now()));
            return null;
        }).when(store).savePayload(anyString(), any());
        when(store.draftUpdate(anyString(), any())).thenAnswer(call -> {
            String id=call.getArgument(0); Consumer<OutlineJob> operation=call.getArgument(1); operation.accept(jobs.get(id));
            var old=jobs.get(id); var next=new OutlineJob(id,35,1,"original","queued","queued",null,null,1L,old.payload(),null,null,null,null,LocalDateTime.now());
            jobs.put(id,next); return next;
        });
        var principal=new SecurityUserDetails(1L,"synthetic","",1,null,List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(principal,"",List.of()));
        return new Fixture(app,store,source,jobs);
    }

    private record Fixture(OutlineWorkflowApplication app, OutlineWorkflowStore store, OutlineJob source, Map<String,OutlineJob> jobs) { }
}
