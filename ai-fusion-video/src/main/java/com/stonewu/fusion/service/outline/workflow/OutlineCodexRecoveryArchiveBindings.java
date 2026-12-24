package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.List;

/** Exact original-video lineage binding for immutable deployment-recovery proofs. */
final class OutlineCodexRecoveryArchiveBindings {
    private OutlineCodexRecoveryArchiveBindings() { }

    static boolean sourceMatches(JsonNode entry, JsonNode request, JsonNode recovery, JsonNode source) {
        // Preserve old source-only archives. Retried Gemini input includes its
        // predecessor identity, so its SHA intentionally differs from the source.
        if (request.path("inputFingerprint").equals(source.path("inputFingerprint"))) return true;
        if (!"original".equals(request.path("kind").asText())
                || !OutlineCodexNativeVideoProfile.isGeminiWriterProfile(request.path("nativeWorkflowProfile").asText())
                || !"desktop-agent-v1".equals(request.path("desktopAgentWorkflow").asText())
                || !"gemini-native".equals(request.path("actualEngine").asText())
                || !recovery.path("rejectedRuns").isArray() || recovery.path("rejectedRuns").isEmpty()
                || recovery.path("rejectedRuns").size() >= 6
                || !entry.path("executionElapsedRunId").equals(source.path("runId"))) return false;
        try {
            ObjectNode cursor = request.deepCopy();
            for (JsonNode rejected : recovery.path("rejectedRuns")) {
                OutlineCodexRuntimeUpgrade.zeroCallDeploymentProof(cursor, rejected,
                        recovery.path("targetRuntimeFingerprint").asText());
                cursor = OutlineCodexRuntimeUpgrade.deploymentPredecessor(cursor);
            }
            if (!OutlineCodexHashes.runId(cursor).equals(source.path("runId").asText())
                    || !cursor.path("jobId").equals(source.path("jobId"))
                    || !cursor.path("revision").equals(source.path("revision"))
                    || !cursor.path("inputFingerprint").equals(source.path("inputFingerprint"))
                    || !"original".equals(source.path("kind").asText())
                    || !List.of("failed", "needs_review", "stopped").contains(source.path("status").asText())) return false;
            OutlineCodexNativeVideoProfile.verifyRuntime(cursor, source);
            return true;
        } catch (RuntimeException rejected) {
            return false;
        }
    }
}
