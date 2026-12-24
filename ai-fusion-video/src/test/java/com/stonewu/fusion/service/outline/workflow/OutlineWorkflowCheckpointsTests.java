package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineWorkflowCheckpointsTests {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    @Test
    void fingerprintsAreIndependentOfObjectInsertionOrderButRespectFactOrder() {
        ObjectNode first = JSON.objectNode().put("episode", 2).put("dialogue", "拒绝付款");
        ObjectNode second = JSON.objectNode().put("dialogue", "拒绝付款").put("episode", 2);
        assertThat(OutlineWorkflowCheckpoints.key("original-2-v0", first))
                .isEqualTo(OutlineWorkflowCheckpoints.key("original-2-v0", second));
        assertThat(OutlineWorkflowCheckpoints.key("evidence-2-1", JSON.arrayNode().add("先拒付").add("后离开")))
                .isNotEqualTo(OutlineWorkflowCheckpoints.key("evidence-2-1", JSON.arrayNode().add("后离开").add("先拒付")));
    }

    @Test
    void changedPreviousEpisodeOrFactsCannotReuseAnEarlierDraftCheckpoint() {
        ObjectNode material = JSON.objectNode().put("fact", "接到催款电话");
        material.putObject("previousContext").put("synopsis", "上一集仍在争执");
        String initial = OutlineWorkflowCheckpoints.key("original-2-v0", material);
        ((ObjectNode) material.get("previousContext")).put("synopsis", "上一集已明确拒付并离开");
        assertThat(OutlineWorkflowCheckpoints.key("original-2-v0", material)).isNotEqualTo(initial);
        assertThat(initial).startsWith("original-2-v0-narrative-v1-").isNotEqualTo("original-2-v0");
        assertThat(OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION).isEqualTo("20260924-narrative-v1");
    }

    @Test
    void leavesRoomForLengthRepairSuffixWithinTheDatabaseKeyLimit() {
        String key = OutlineWorkflowCheckpoints.key("original-1000-v0", JSON.objectNode());
        assertThat((key + "-length-100-r2147483647-2").length()).isLessThanOrEqualTo(100);
        assertThat(OutlineWorkflowCheckpoints.fingerprint("frame-a"))
                .hasSize(64).isNotEqualTo(OutlineWorkflowCheckpoints.fingerprint("frame-b"));
    }
}
