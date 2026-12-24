package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.outline.workflow.OutlineWorkflowApplication.RuntimeUpgrade;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlinePreflightRecoveryApplicationTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
    private final OutlineCodexClient client = mock(OutlineCodexClient.class);
    private final OutlineCodexClient selected = mock(OutlineCodexClient.class);
    private final OutlineWorkflowCancellation cancellation = mock(OutlineWorkflowCancellation.class);
    private final OutlineWorkflowApplication app = new OutlineWorkflowApplication(store, files,
            mock(OutlineWorkbookProcessor.class), new OutlineWorkflowDocuments(), mock(MediaStorageService.class),
            projects, mock(AiModelService.class), new ObjectMapper(), cancellation);
    private final OutlineJob job = OutlineCodexPreflightRecoveryTests.fixture();

    @BeforeEach
    void setup() {
        var user = new SecurityUserDetails(job.userId(), "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(user, "", List.of()));
        when(store.get(job.id())).thenReturn(job);
        when(projects.canAccessProject(job.projectId(), job.userId())).thenReturn(true);
        ReflectionTestUtils.setField(app, "codexEnabled", true);
        ReflectionTestUtils.setField(app, "codexClient", client);
        ReflectionTestUtils.setField(app, "codexNativeProfile", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE);
        ReflectionTestUtils.setField(app, "codexModel", persistedRequest().path("model").asText());
        ReflectionTestUtils.setField(app, "codexEffort", persistedRequest().path("effort").asText());
        ReflectionTestUtils.setField(app, "codexConfigVersion", persistedRequest().path("configVersion").asText());
        ReflectionTestUtils.setField(app, "codexNativeRuntimeFingerprint", OutlineCodexPreflightRecoveryTests.NEXT);
        when(client.forRequest(any())).thenReturn(selected);
        when(selected.get(any())).thenReturn(OutlineCodexPreflightRecoveryTests.publicTombstone(job));
        when(selected.preflightRecovery(any())).thenReturn(OutlineCodexPreflightRecoveryTests.recoveryProof(job));
    }

    @AfterEach
    void logout() { SecurityContextHolder.clearContext(); }

    private JsonNode persistedRequest() { return job.payload().path("codexExecution").path("request"); }

    private RuntimeUpgrade request() {
        return new RuntimeUpgrade(true, OutlineCodexRuntimeUpgrade.runId(job),
                persistedRequest().path("expectedRuntimeFingerprint").asText(),
                OutlineCodexPreflightRecoveryTests.NEXT);
    }

    private OutlineJob queued(JsonNode proof) {
        ObjectNode payload = OutlineCodexRuntimeUpgrade.payload(job, proof,
                OutlineCodexPreflightRecoveryTests.NEXT, OutlineCodexPreflightRecoveryTests.NOW);
        return new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), "queued", "等待处理",
                null, null, job.modelId(), payload, null, null, null, null, job.updatedAt());
    }

    private ObjectNode ordinaryProof() {
        ObjectNode state = OutlineCodexPreflightRecoveryTests.recoveryProof(job).path("sourceState").deepCopy();
        state.put("runId", OutlineCodexRuntimeUpgrade.runId(job)).put("jobId", job.id())
                .put("revision", persistedRequest().path("revision").asInt())
                .put("inputFingerprint", persistedRequest().path("inputFingerprint").asText())
                .put("runtimeFingerprint", persistedRequest().path("expectedRuntimeFingerprint").asText())
                .put("runtimeVersion", persistedRequest().path("configVersion").asText())
                .put("status", "failed").put("quiescent", true).put("ownedProcessCount", 0);
        return state;
    }

    private void noRunnerMutation() {
        verify(client, never()).create(any());
        verify(selected, never()).create(any());
        verify(client, never()).quiesce(any());
        verify(selected, never()).quiesce(any());
        verifyNoInteractions(files, cancellation);
    }

    private void noStoreUpgrade() {
        verify(store, never()).upgradeRuntime(any(), any(), isNull(), any(), any(), anyLong());
        noRunnerMutation();
    }

    @Test
    void authenticatedRecoveryFollowsPublicGetThenProofThenSameJobUpgrade() {
        ObjectNode proof = OutlineCodexPreflightRecoveryTests.recoveryProof(job);
        JsonNode original = job.payload().deepCopy();
        when(selected.preflightRecovery(any())).thenReturn(proof);
        when(store.upgradeRuntime(eq(job), eq(proof), isNull(), eq(OutlineCodexPreflightRecoveryTests.NEXT), any(),
                eq(job.userId()))).thenReturn(queued(proof));

        JsonNode view = app.upgradeRuntime(job.id(), request());

        assertThat(view.path("id").asText()).isEqualTo(job.id());
        assertThat(view.path("status").asText()).isEqualTo("queued");
        assertThat(view.path("result").isNull()).isTrue();
        assertThat(view.path("firstStartedAt")).isEqualTo(proof.path("sourceFirstStartedAt"));
        assertThat(view.path("elapsedBeforeCurrentRunSeconds").asDouble())
                .isEqualTo(job.payload().path("codexRuntimeElapsedBeforeSeconds").asDouble(0)
                        + proof.path("sourceElapsedSeconds").asDouble());
        assertThat(job.payload()).isEqualTo(original);
        var order = inOrder(store, projects, client, selected);
        order.verify(store).get(job.id());
        order.verify(projects).canAccessProject(job.projectId(), job.userId());
        order.verify(client).forRequest(eq(persistedRequest()));
        order.verify(selected).get(request().expectedRunId());
        order.verify(selected).preflightRecovery(eq(persistedRequest()));
        order.verify(store).upgradeRuntime(eq(job), eq(proof), isNull(), eq(OutlineCodexPreflightRecoveryTests.NEXT),
                any(), eq(job.userId()));
        noRunnerMutation();
    }

    @Test
    void failedRecoveryAuthenticationCannotWriteOrStopAnything() {
        when(selected.preflightRecovery(any())).thenThrow(new BusinessException(401, "proof authentication failed"));
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("authentication");
        verify(selected).get(request().expectedRunId());
        noStoreUpgrade();
    }

    @Test
    void missingAuthenticatedSourceStateCannotWriteTheJob() {
        ObjectNode proof = OutlineCodexPreflightRecoveryTests.recoveryProof(job);
        proof.remove("sourceState");
        when(selected.preflightRecovery(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request())).isInstanceOf(BusinessException.class);
        noStoreUpgrade();
    }

    @Test
    void recoveryProofForAnotherRejectedRunCannotWriteTheJob() {
        ObjectNode proof = OutlineCodexPreflightRecoveryTests.recoveryProof(job);
        proof.put("rejectedRunId", "0".repeat(32));
        when(selected.preflightRecovery(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("身份");
        noStoreUpgrade();
    }

    @Test
    void changedMediaShaCannotPassThroughTheApplication() {
        ObjectNode proof = OutlineCodexPreflightRecoveryTests.recoveryProof(job);
        ObjectNode binding = (ObjectNode) proof.path("sourceMediaBindings").get(0);
        String sha = binding.path("sha256").asText();
        binding.put("sha256", (sha.startsWith("0") ? "1" : "0") + sha.substring(1));
        when(selected.preflightRecovery(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("SHA");
        noStoreUpgrade();
    }

    @Test
    void rejectedChainWithAnExecutionCannotWriteTheJob() {
        ObjectNode proof = OutlineCodexPreflightRecoveryTests.recoveryProof(job);
        ((ObjectNode) proof.path("rejectedChain").get(0)).put("executionIdPresent", true);
        when(selected.preflightRecovery(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("真实执行");
        noStoreUpgrade();
    }

    @Test
    void authorizationFailurePrecedesBothRunnerReads() {
        when(projects.canAccessProject(job.projectId(), job.userId())).thenReturn(false);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权访问");
        verifyNoInteractions(client, selected);
        noStoreUpgrade();
    }

    @Test
    void ordinaryRealRunUsesItsExistingProofWithoutTheRecoveryEndpoint() {
        ObjectNode input = (ObjectNode) persistedRequest().path("input").deepCopy();
        input.remove(List.of("resumeFromRunId", "previousInputFingerprint"));
        ObjectNode request = (ObjectNode) persistedRequest();
        request.set("input", input);
        request.put("inputFingerprint", OutlineCodexHashes.json(input));
        ((ObjectNode) job.payload()).remove(List.of("codexResumeFromRunId", "codexPreviousInputFingerprint"));
        ((ObjectNode) job.payload().path("codexExecution")).put("runId", OutlineCodexHashes.runId(request));
        ObjectNode proof = ordinaryProof();
        when(selected.get(any())).thenReturn(proof);
        when(store.upgradeRuntime(eq(job), eq(proof), isNull(), eq(OutlineCodexPreflightRecoveryTests.NEXT), any(),
                eq(job.userId()))).thenReturn(queued(proof));
        assertThat(app.upgradeRuntime(job.id(), request()).path("id").asText()).isEqualTo(job.id());
        verify(selected, never()).preflightRecovery(any());
        verify(store).upgradeRuntime(eq(job), eq(proof), isNull(), eq(OutlineCodexPreflightRecoveryTests.NEXT), any(),
                eq(job.userId()));
        noRunnerMutation();
    }

    @Test
    void ordinaryRuntimeMismatchCannotFallBackToRecovery() {
        ObjectNode proof = ordinaryProof().put("runtimeFingerprint", OutlineCodexPreflightRecoveryTests.NEXT);
        when(selected.get(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("版本不匹配");
        verify(selected, never()).preflightRecovery(any());
        noStoreUpgrade();
    }

    @Test
    void ordinaryMissingTimingCannotFallBackToRecovery() {
        ObjectNode proof = ordinaryProof();
        proof.remove("pipelineProgress");
        when(selected.get(any())).thenReturn(proof);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("真实开始时间");
        verify(selected, never()).preflightRecovery(any());
        noStoreUpgrade();
    }

    @Test
    void unchangedRuntimeCannotTriggerRecovery() {
        String original = persistedRequest().path("expectedRuntimeFingerprint").asText();
        RuntimeUpgrade valid = request();
        ReflectionTestUtils.setField(app, "codexNativeRuntimeFingerprint", original);
        RuntimeUpgrade unchanged = new RuntimeUpgrade(true, valid.expectedRunId(), original, original);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), unchanged)).isInstanceOf(BusinessException.class);
        verifyNoInteractions(client, selected);
        noStoreUpgrade();
    }

    @Test
    void resettingThePersistedRevisionCannotTriggerRecovery() {
        RuntimeUpgrade valid = request();
        ((ObjectNode) job.payload()).put("codexRevision", 0);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), valid))
                .isInstanceOf(BusinessException.class).hasMessageContaining("修订号不匹配");
        verifyNoInteractions(client, selected);
        noStoreUpgrade();
    }

    @Test
    void staleExpectedRunCannotTriggerEitherRunnerRead() {
        RuntimeUpgrade valid = request();
        RuntimeUpgrade stale = new RuntimeUpgrade(true, "0".repeat(32), valid.expectedRuntimeFingerprint(),
                valid.targetRuntimeFingerprint());
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), stale))
                .isInstanceOf(BusinessException.class).hasMessageContaining("已变化");
        verifyNoInteractions(client, selected);
        noStoreUpgrade();
    }

    @Test
    void unavailablePublicGetCannotTriggerRecoveryOrWriteTheJob() {
        when(selected.get(any())).thenThrow(new BusinessException(502, "runner unavailable"));
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("unavailable");
        verify(selected, never()).preflightRecovery(any());
        noStoreUpgrade();
    }

    @Test
    void publicTombstoneForAnotherJobCannotSelectTheRecoveryEndpoint() {
        ObjectNode publicState = OutlineCodexPreflightRecoveryTests.publicTombstone(job);
        publicState.put("jobId", "another-job");
        when(selected.get(any())).thenReturn(publicState);
        assertThatThrownBy(() -> app.upgradeRuntime(job.id(), request()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("身份不匹配");
        verify(selected, never()).preflightRecovery(any());
        noStoreUpgrade();
    }
}
