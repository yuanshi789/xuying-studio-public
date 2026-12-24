package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.time.LocalDateTime;

public record OutlineJob(String id, long projectId, long userId, String kind, String status,
        String progress, String error, String sourceJobId, Long modelId, JsonNode payload,
        JsonNode result, JsonNode mapping, String fileUrl, String workerToken, LocalDateTime updatedAt) {
}
