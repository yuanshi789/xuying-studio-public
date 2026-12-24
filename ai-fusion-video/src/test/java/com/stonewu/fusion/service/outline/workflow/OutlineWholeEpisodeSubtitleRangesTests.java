package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class OutlineWholeEpisodeSubtitleRangesTests {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    @Test void expandsInclusiveEmptyAndUncertainRangesWithoutChangingText() {
        ObjectNode raw = transcript();
        raw.withArray("emptyFrames").addArray().add(2).add(3);
        raw.withArray("uncertainFrames").addArray().add(4).add(5);
        ObjectNode before = raw.deepCopy();
        JsonNode result = OutlineWholeEpisodeSubtitles.validateResponse(raw, 6);
        assertEquals(JSON.arrayNode().add(2).add(3), result.path("emptyFrames"));
        assertEquals(JSON.arrayNode().add(4).add(5), result.path("uncertainFrames"));
        assertEquals(before.path("segments"), result.path("segments"));
        assertEquals(before, raw);
        assertEquals(result, OutlineWholeEpisodeSubtitles.validate(result, 6));
    }

    @Test void acceptsMixedSinglesAndRangesIncludingSingletonBoundary() {
        ObjectNode raw = transcript();
        raw.withArray("emptyFrames").add(2).addArray().add(3).add(3);
        raw.withArray("uncertainFrames").add(4).addArray().add(5).add(5);
        assertEquals(2, OutlineWholeEpisodeSubtitles.validateResponse(raw, 6).path("emptyFrames").size());
    }

    @Test void persistentCheckpointStillRequiresCanonicalIntegers() {
        ObjectNode raw = complete();
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validate(raw, 6));
        JsonNode canonical = OutlineWholeEpisodeSubtitles.validateResponse(raw, 6);
        assertEquals(canonical, OutlineWholeEpisodeSubtitles.validate(canonical, 6));
        assertEquals(canonical, OutlineWholeEpisodeSubtitles.validateResponse(canonical, 6));
    }

    @Test void missingFrameCannotBeInferredEmpty() {
        ObjectNode raw = complete(); raw.putArray("emptyFrames").addArray().add(2).add(4);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
    }

    @Test void rejectsOverlapWithTextAndAcrossClassifications() {
        ObjectNode raw = complete(); raw.putArray("emptyFrames").addArray().add(1).add(5);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
        raw.putArray("emptyFrames").addArray().add(2).add(5);
        raw.withArray("uncertainFrames").add(3);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
    }

    @Test void rejectsRepeatedRangesRatherThanDeduplicating() {
        ObjectNode raw = complete(); raw.withArray("emptyFrames").addArray().add(2).add(5);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
    }

    @Test void rejectsInvalidRangeShapeAndNumericTypes() {
        for (var range : new JsonNode[]{JSON.arrayNode(), JSON.arrayNode().add(2),
                JSON.arrayNode().add(2).add(5).add(6), JSON.arrayNode().add("2").add(5),
                JSON.arrayNode().add(2.5).add(5), JSON.arrayNode().add(true).add(5),
                JSON.arrayNode().addNull().add(5), JSON.arrayNode().addArray().add(5)}) {
            ObjectNode raw = transcript(); raw.withArray("emptyFrames").add(range);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
        }
    }

    @Test void rejectsReversedNegativeOutOfRangeAndHugeBounds() {
        for (int[] bounds : new int[][]{{5,2},{-1,5},{2,6},{2,Integer.MAX_VALUE}}) {
            ObjectNode raw = transcript(); raw.withArray("emptyFrames").addArray().add(bounds[0]).add(bounds[1]);
            assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
        }
    }

    @Test void rejectsInventedRootFieldsAndMissingClassification() {
        ObjectNode raw = complete(); raw.put("verified", true);
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
        raw.remove("verified"); raw.remove("uncertainFrames");
        assertThrows(BusinessException.class, () -> OutlineWholeEpisodeSubtitles.validateResponse(raw, 6));
    }

    private static ObjectNode complete() {
        ObjectNode raw = transcript(); raw.withArray("emptyFrames").addArray().add(2).add(5); return raw;
    }

    private static ObjectNode transcript() {
        ObjectNode result = JSON.objectNode().put("kind", "subtitle_transcription");
        result.putArray("segments").addObject().put("firstFrame", 0).put("lastFrame", 1)
                .put("text", "原字幕\n下一行").put("kind", "dialogue");
        result.putArray("emptyFrames"); result.putArray("uncertainFrames"); return result;
    }
}
