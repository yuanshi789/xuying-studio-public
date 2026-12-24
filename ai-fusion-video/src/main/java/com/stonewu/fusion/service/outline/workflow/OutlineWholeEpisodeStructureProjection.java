package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Canonicalizes harmless model numbering drift before the strict understanding
 * contract runs.  Array order remains the source of truth; references are
 * remapped together, so the model only has to describe facts and need not
 * maintain a global id ledger.  Ambiguous or dangling references are returned
 * untouched and are still rejected by the normal contract.
 */
final class OutlineWholeEpisodeStructureProjection {
    private OutlineWholeEpisodeStructureProjection() { }

    static JsonNode understanding(JsonNode input) {
        if (input == null || !input.isObject()) return input;
        ObjectNode value = input.deepCopy();
        Map<Integer, Integer> characterIds = canonicalIds(value.path("characters"));
        Map<Integer, Integer> unitIds = canonicalIds(value.path("units"));
        if (characterIds == null || unitIds == null) return input;
        if (!remapCharacters(value, characterIds) || !remapUnits(value, unitIds)) return input;
        return value;
    }

    private static Map<Integer, Integer> canonicalIds(JsonNode rows) {
        if (!rows.isArray()) return null;
        Map<Integer, Integer> ids = new HashMap<>();
        for (int index = 0; index < rows.size(); index++) {
            JsonNode id = rows.get(index).path("id");
            if (!id.isIntegralNumber() || !id.canConvertToInt() || id.asInt() <= 0
                    || ids.put(id.asInt(), index + 1) != null) return null;
        }
        return ids;
    }

    private static boolean remapCharacters(ObjectNode value, Map<Integer, Integer> ids) {
        ArrayNode characters = (ArrayNode) value.path("characters");
        for (int index = 0; index < characters.size(); index++) ((ObjectNode) characters.get(index)).put("id", index + 1);
        for (JsonNode candidate : value.path("identityCandidates"))
            if (!remap(candidate, "characterId", ids)) return false;
        for (JsonNode unit : value.path("units")) {
            if (!remapNullable(unit, "speaker", ids) || !remapNullable(unit, "originOwner", ids)) return false;
            JsonNode subjects = unit.path("subjects");
            if (!subjects.isArray()) return false;
            Set<Integer> seen = new HashSet<>();
            for (int subjectIndex = 0; subjectIndex < subjects.size(); subjectIndex++) {
                JsonNode subject = subjects.get(subjectIndex);
                if (!subject.isIntegralNumber() || !subject.canConvertToInt()) return false;
                Integer mapped = ids.get(subject.asInt());
                if (mapped == null || !seen.add(mapped)) return false;
                ((ArrayNode) subjects).set(subjectIndex, JsonNodeFactory.instance.numberNode(mapped));
            }
        }
        return true;
    }

    private static boolean remapUnits(ObjectNode value, Map<Integer, Integer> ids) {
        ArrayNode units = (ArrayNode) value.path("units");
        for (int index = 0; index < units.size(); index++) ((ObjectNode) units.get(index)).put("id", index + 1);
        for (JsonNode link : value.path("causalLinks")) {
            if (!remap(link, "fromUnit", ids) || !remap(link, "toUnit", ids)) return false;
        }
        for (JsonNode issue : value.path("issues")) if (!issue.path("unitId").isNull()
                && !remap(issue, "unitId", ids)) return false;
        for (JsonNode request : value.path("evidenceRequests")) if (!request.path("unitId").isNull()
                && !remap(request, "unitId", ids)) return false;
        return true;
    }

    private static boolean remap(JsonNode row, String field, Map<Integer, Integer> ids) {
        JsonNode old = row.path(field);
        if (!old.isIntegralNumber() || !old.canConvertToInt() || ids.get(old.asInt()) == null) return false;
        ((ObjectNode) row).put(field, ids.get(old.asInt()));
        return true;
    }

    private static boolean remapNullable(JsonNode row, String field, Map<Integer, Integer> ids) {
        JsonNode old = row.path(field);
        if (old.isNull()) return true;
        return remap(row, field, ids);
    }
}
