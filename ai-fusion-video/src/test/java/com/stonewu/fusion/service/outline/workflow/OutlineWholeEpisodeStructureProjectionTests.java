package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class OutlineWholeEpisodeStructureProjectionTests {
    private static final JsonNodeFactory J = JsonNodeFactory.instance;

    @Test void remapsModelIdsAndAllReferencesFromArrayOrder() {
        ObjectNode value = J.objectNode();
        value.putArray("characters").addObject().put("id", 41).put("name", "甲");
        value.withArray("characters").addObject().put("id", 77).put("name", "乙");
        value.putArray("identityCandidates").addObject().put("characterId", 77);
        value.putArray("units").addObject().put("id", 9).put("speaker", 77).putNull("originOwner")
                .putArray("subjects").add(41);
        value.withArray("units").addObject().put("id", 12).putNull("speaker").putNull("originOwner")
                .putArray("subjects").add(77);
        value.putArray("causalLinks").addObject().put("fromUnit", 12).put("toUnit", 9);
        value.putArray("issues").addObject().put("unitId", 12);
        value.putArray("evidenceRequests").addObject().put("unitId", 9);

        ObjectNode projected = (ObjectNode) OutlineWholeEpisodeStructureProjection.understanding(value);
        assertEquals(1, projected.path("characters").get(0).path("id").asInt());
        assertEquals(2, projected.path("characters").get(1).path("id").asInt());
        assertEquals(2, projected.path("identityCandidates").get(0).path("characterId").asInt());
        assertEquals(1, projected.path("units").get(0).path("id").asInt());
        assertEquals(2, projected.path("units").get(1).path("id").asInt());
        assertEquals(2, projected.path("units").get(0).path("speaker").asInt());
        assertEquals(1, projected.path("units").get(0).path("subjects").get(0).asInt());
        assertEquals(2, projected.path("causalLinks").get(0).path("fromUnit").asInt());
        assertEquals(1, projected.path("causalLinks").get(0).path("toUnit").asInt());
        assertEquals(2, projected.path("issues").get(0).path("unitId").asInt());
        assertEquals(1, projected.path("evidenceRequests").get(0).path("unitId").asInt());
    }

    @Test void leavesAmbiguousDuplicateIdsForStrictContractRejection() {
        ObjectNode value = J.objectNode();
        value.putArray("characters").addObject().put("id", 1);
        value.withArray("characters").addObject().put("id", 1);
        value.putArray("units");
        assertSame(value, OutlineWholeEpisodeStructureProjection.understanding(value));
    }

    @Test void doesNotInventDanglingReferences() {
        ObjectNode value = J.objectNode();
        value.putArray("characters").addObject().put("id", 4);
        value.putArray("units").addObject().put("id", 8).putNull("speaker").putNull("originOwner")
                .putArray("subjects").add(99);
        assertSame(value, OutlineWholeEpisodeStructureProjection.understanding(value));
    }
}
