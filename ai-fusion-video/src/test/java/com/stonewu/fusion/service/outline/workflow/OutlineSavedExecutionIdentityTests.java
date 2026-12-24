package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.LocalDateTime;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineSavedExecutionIdentityTests {
    private static final ObjectMapper JSON = new ObjectMapper();

    private OutlineJob fixture() {
        ObjectNode payload = JSON.createObjectNode().put("codexRevision", 3);
        ObjectNode request = payload.putObject("codexExecution").putObject("request")
                .put("jobId", "same-job").put("kind", "original").put("revision", 3);
        request.putObject("input").putArray("expectedEpisodes").add(1);
        request.put("inputFingerprint", OutlineCodexHashes.json(request.path("input")));
        return new OutlineJob("same-job", 96, 7, "original", "stopped", "", null, null, 1L,
                payload, null, null, null, null, LocalDateTime.now());
    }

    @Test void derivesOnlyTheDeterministicIdWhenRegistrationIsAbsentAndLeavesPayloadUnchanged() {
        OutlineJob job = fixture(); ObjectNode before = job.payload().deepCopy();
        assertThat(OutlineSavedExecutionIdentity.runId(job)).isEqualTo(OutlineCodexHashes.runId(
                job.payload().path("codexExecution").path("request")));
        assertThat(job.payload()).isEqualTo(before);
    }

    @Test void acceptsTheSamePreviouslyRegisteredIdentity() {
        OutlineJob job = fixture(); String calculated = OutlineSavedExecutionIdentity.runId(job);
        ((ObjectNode) job.payload().path("codexExecution")).put("runId", calculated);
        assertThat(OutlineSavedExecutionIdentity.runId(job)).isEqualTo(calculated);
    }

    @ParameterizedTest @ValueSource(strings = {"registeredRun", "explicitNull", "inputSHA", "revision", "job", "kind", "changedInput"})
    void rejectsConflictingRegistrationAndIncompleteOrChangedRequests(String mutation) {
        OutlineJob job = fixture(); ObjectNode execution = (ObjectNode) job.payload().path("codexExecution");
        ObjectNode request = (ObjectNode) execution.path("request");
        switch (mutation) {
            case "registeredRun" -> execution.put("runId", "f".repeat(32));
            case "explicitNull" -> execution.putNull("runId");
            case "inputSHA" -> request.put("inputFingerprint", "f".repeat(64));
            case "revision" -> request.put("revision", 4);
            case "job" -> request.put("jobId", "other-job");
            case "kind" -> request.put("kind", "replacement");
            case "changedInput" -> ((ObjectNode) request.path("input")).put("unexpected", true);
        }
        assertThatThrownBy(() -> OutlineSavedExecutionIdentity.runId(job)).isInstanceOf(BusinessException.class);
    }
}
