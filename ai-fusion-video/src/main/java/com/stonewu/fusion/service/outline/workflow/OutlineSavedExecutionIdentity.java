package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;

/** Resolve older stopped requests that were saved before the runner identity was registered. */
final class OutlineSavedExecutionIdentity {
    private OutlineSavedExecutionIdentity() { }

    static String runId(OutlineJob job) {
        JsonNode execution = job.payload().path("codexExecution"), request = execution.path("request");
        check(request.isObject() && request.path("input").isObject()
                && job.id().equals(request.path("jobId").asText())
                && job.kind().equals(request.path("kind").asText())
                && request.path("revision").isIntegralNumber() && request.path("revision").canConvertToInt()
                && request.path("revision").asInt() >= 0
                && request.path("revision").equals(job.payload().path("codexRevision"))
                && request.path("inputFingerprint").isTextual()
                && request.path("inputFingerprint").asText().matches("[a-f0-9]{64}")
                && OutlineCodexHashes.json(request.path("input")).equals(request.path("inputFingerprint").asText()));
        String calculated = OutlineCodexHashes.runId(request);
        JsonNode saved = execution.get("runId");
        check(saved == null || saved.isTextual() && calculated.equals(saved.asText()));
        return calculated;
    }

    private static void check(boolean valid) {
        if (!valid) throw new BusinessException(409, "内容确认未通过：已保存运行身份或输入指纹不同");
    }
}
