package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.time.Instant;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineAutomaticFailureRecoveryTests {
    private final ObjectMapper mapper = new ObjectMapper();

    @Test
    void onlyExplicitTransientFailuresAreEligible() {
        assertThat(OutlineAutomaticFailureRecovery.retryable("Codex 执行器请求未完成（HTTP 503），任务检查点已保留")).isTrue();
        assertThat(OutlineAutomaticFailureRecovery.retryable("模型请求超时，已保存进度")).isTrue();
        assertThat(OutlineAutomaticFailureRecovery.retryable("PROVIDER_CONTENT_BLOCKED / PROHIBITED_CONTENT")).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.retryable("Codex 交付核验未通过：结果输入指纹不一致")).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.retryable("用户已停止任务")).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.retryable("未知业务错误")).isFalse();
    }

    @Test
    void recoveryStateUsesDurableAttemptsAndBackoff() {
        ObjectNode payload = mapper.createObjectNode();
        payload.putObject("codexExecution").put("runId", "run-1");
        OutlineJob job = new OutlineJob("job", 1, 1, "original", "failed", "", "HTTP 503", null,
                1L, payload, null, null, null, null, Instant.now().atZone(java.time.ZoneOffset.UTC).toLocalDateTime());
        Instant now = Instant.parse("2026-10-15T00:00:00Z");
        OutlineAutomaticFailureRecovery.record(payload, job, 1, now);
        assertThat(payload.path("automaticFailureRecovery").path("attempts").asInt()).isEqualTo(1);
        assertThat(payload.path("automaticFailureRecovery").path("previousRunId").asText()).isEqualTo("run-1");
        assertThat(OutlineAutomaticFailureRecovery.nextAttemptAt(payload)).isEqualTo(now.plusSeconds(30));
        assertThat(OutlineAutomaticFailureRecovery.ready(payload, now)).isFalse();
        assertThat(OutlineAutomaticFailureRecovery.ready(payload, now.plusSeconds(30))).isTrue();
    }

    @Test
    void retryBudgetIsBounded() {
        assertThat(OutlineAutomaticFailureRecovery.backoffSeconds(1)).isEqualTo(30);
        assertThat(OutlineAutomaticFailureRecovery.backoffSeconds(2)).isEqualTo(60);
        assertThat(OutlineAutomaticFailureRecovery.backoffSeconds(3)).isEqualTo(120);
        assertThat(OutlineAutomaticFailureRecovery.MAX_RETRIES).isEqualTo(3);
    }
}
