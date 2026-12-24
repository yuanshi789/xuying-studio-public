package com.stonewu.fusion.service.ai.run;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class AgentEventEnvelopeSanitizerTests {
    private final ObjectMapper mapper = new ObjectMapper();
    private final AgentEventEnvelopeSanitizer sanitizer = new AgentEventEnvelopeSanitizer(mapper);

    @Test
    void fullReviewInOneContentEventKeepsFieldAndEvidencePointers() throws Exception {
        var review = mapper.readTree("""
                {"kind":"replacement_quality_review","checks":[
                  {"field":"/characters","references":[{"document":"approvedEpisodes","path":"/0/content","quote":"许晴"}]},
                  {"field":"/mapping","references":[{"document":"replacementRows","path":"/1/cells/1","quote":"林夏"}]},
                  {"field":"/episodes/0/summary","references":[{"document":"source","path":"/episodes/0/content","quote":"灯塔"}]}
                ]}
                """);
        var event = mapper.createObjectNode().put("content", review.toString());
        assertThat(mapper.readTree(sanitizer.sanitize(event).path("content").asText())).isEqualTo(review);
    }

    @Test
    void pointerFieldsStillRedactFilesSecretsAndRawBinary() {
        var event = mapper.createObjectNode().put("path", "/Users/editor/private.mov")
                .put("field", "SGVsbG8gd29ybGQ=").put("apiKey", "/0/content").put("other", "/0/content");
        var safe = sanitizer.sanitize(event);
        assertThat(safe.path("path").asText()).isEqualTo(AgentEventEnvelopeSanitizer.FILE_PATH_REDACTED);
        assertThat(safe.path("field").asText()).isEqualTo(AgentEventEnvelopeSanitizer.BINARY_REDACTED);
        assertThat(safe.path("other").asText()).isEqualTo(AgentEventEnvelopeSanitizer.BINARY_REDACTED);
        assertThat(safe.path("apiKey").asText()).isEqualTo(AgentEventEnvelopeSanitizer.SECRET_REDACTED);
    }
}
