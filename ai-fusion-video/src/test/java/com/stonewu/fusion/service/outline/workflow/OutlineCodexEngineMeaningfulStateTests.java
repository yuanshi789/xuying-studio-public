package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** Regression checks for the lightweight backend checkpoint projection. */
public final class OutlineCodexEngineMeaningfulStateTests {
    private OutlineCodexEngineMeaningfulStateTests() { }

    public static void main(String[] args) throws Exception {
        ObjectNode state = new ObjectMapper().createObjectNode();
        state.put("runId", "run").put("status", "needs_review").put("updatedAt", "now");
        state.putObject("pipelineProgress").put("stage", "writing");
        state.putObject("executionManifest").put("model", "gpt-6.1-sol");
        state.putObject("receipt").put("engine", "codex-v1").put("passed", false)
                .put("priorRunHistory", "large-history");
        state.putObject("result").put("episodes", 10);
        state.putObject("preview").put("episodes", 10);
        state.putObject("mapping").put("rules", 10);
        state.putObject("sessions").put("raw", "large");
        state.putObject("runtimeSources").put("raw", "large");

        ObjectNode projected = OutlineCodexEngine.meaningfulState(state);
        require(!projected.has("updatedAt"), "updatedAt must not be checkpointed");
        require(projected.has("runId") && projected.has("pipelineProgress")
                && projected.has("executionManifest"), "control fields were dropped");
        require(projected.path("receipt").path("engine").asText().equals("codex-v1")
                && !projected.path("receipt").has("priorRunHistory"), "receipt projection is unsafe");
        require(!projected.has("result") && !projected.has("preview")
                && !projected.has("mapping") && !projected.has("sessions")
                && !projected.has("runtimeSources"), "heavy terminal fields were copied");
        require(state.path("receipt").has("priorRunHistory") && state.has("result"),
                "source state was mutated");
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
