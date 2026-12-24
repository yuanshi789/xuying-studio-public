package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineReplacementStageLabelTests {
    @ParameterizedTest
    @CsvSource({"mapping,替换表匹配", "generate,替换大纲生成", "review,替换大纲审校", "repair,替换大纲修订",
            "consolidate,替换核心事件和人物归并", "final-review,替换核心事件和人物审校", "final-repair,替换核心事件和人物修订"})
    void newBoundKeysHaveUsefulChineseLabelsWithoutExposingInternalHash(String stage, String expected) {
        String key = OutlineReplacementQuality.key(stage, JsonNodeFactory.instance.textNode("source"));
        assertThat(OutlineWorkflowFailureDetail.stage(key)).isEqualTo(expected);
    }

    @Test
    void oldLabelsAndUnknownOrUntrustedKeysRemainSafe() {
        assertThat(OutlineWorkflowFailureDetail.stage("replacement-7-v0")).isEqualTo("第7集替换大纲生成");
        assertThat(OutlineWorkflowFailureDetail.stage("mapping")).isEqualTo("替换表匹配");
        assertThat(OutlineWorkflowFailureDetail.stage("replacement-review-private-secret")).isEqualTo("大纲处理");
        assertThat(OutlineWorkflowFailureDetail.stage("https://private.invalid/key")).isEqualTo("大纲处理");
        assertThat(OutlineWorkflowFailureDetail.stage(null)).isEqualTo("大纲处理");
    }
}
