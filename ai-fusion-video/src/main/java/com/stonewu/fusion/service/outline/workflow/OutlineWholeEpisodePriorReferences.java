package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;

import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;

/** 模型只选择本轮短引用；内部原图实名凭证仍由既有核名器严格校验。 */
final class OutlineWholeEpisodePriorReferences {
    private static final Set<String> CONFIRMED = Set.of("nameplate-confirmed", "subtitle-confirmed", "prior-confirmed");
    private static final Set<String> CANDIDATE_FIELDS = Set.of("characterId", "name", "sourceType",
            "timestampSeconds", "roleName", "priorEvidenceRef");

    private OutlineWholeEpisodePriorReferences() { }

    static String instructions() {
        return """
                identityCandidates每项恰含characterId/name/sourceType/timestampSeconds/roleName/priorEvidenceRef，逐项对应人物表。sourceType仅nameplate/subtitle/verified-prior/role。
                所有sourceType的roleName都必须从给定词表选择一个非空稳定称谓，包括已有实名的verified-prior；不能填空，也不能把实名填作roleName。称谓仍须符合本集实际身份。
                verified-prior仅使用本轮前情knownCharacters.identityEvidence.referenceId给出的P1、P2等短引用；priorEvidenceRef照填该短引用，name必须与对应前情姓名原字完全一致，timestampSeconds=null。仍须核实本集是同一人物，不把前情身份直接套到当前时点。
                已核姓名是应主动核对的人物候选，不是可忽略的背景。先逐一比较当前人物与前情实名；priorIdentityComparison.attached列出本轮真正收到的前集核名原图及邻近画面，结合前集称呼所指、本集外观、连续交互和关系判断同人。证据充分时必须用verified-prior及对应姓名，不因本集没有重新出现全名就退回男子、父亲等代称；相同称谓、衣服或一张反应镜头均不能单独证明同人。证据不足时用稳定称谓并具体说明未能匹配哪一候选及缺少的依据，不猜实名。unavailable明确未附原因，不能声称看过其原图。
                nameplate/subtitle的姓名候选可以来自当前原图，或机器字幕中具有真实采样时点的明确称呼、自称。仅由机器字幕发现时，仍可按该实际时点提交subtitle候选，不因本轮全画面附件没有该秒就改用代称。提交候选不代表原字已核准：程序随后读取完整原帧注册表中对应时点的原尺寸帧独立核字；不得编造采样时间，也不能省略称呼目标和人物对应判断。priorEvidenceRef=""；role的name等于roleName、timestampSeconds=null、priorEvidenceRef=""。不复制或猜写长哈希，不输出内部priorEvidenceId。没有可用前情短引用的姓名不得标为verified-prior。
                """ + OutlineWholeEpisodePriorIdentityEvidence.instructions();
    }

    /** 只投影模型可选择的引用，不改变持久前情及原始凭证。 */
    static ObjectNode modelContinuity(JsonNode continuity) {
        Map<String, JsonNode> references = registry(continuity);
        ObjectNode view = continuity.deepCopy();
        for (JsonNode row : view.path("knownCharacters")) {
            JsonNode evidence = row.path("identityEvidence");
            if (evidence.isObject()) {
                ObjectNode projected = (ObjectNode) evidence;
                projected.remove("evidenceId"); projected.remove("rootEvidenceId"); projected.remove("referenceId");
                if (CONFIRMED.contains(evidence.path("status").asText()))
                    for (Map.Entry<String, JsonNode> entry : references.entrySet())
                        if (entry.getValue().path("name").equals(row.path("name"))) projected.put("referenceId", entry.getKey());
            }
        }
        return view;
    }

    /** 仅用于新模型响应；保存后的检查点继续使用原合同，绝不接受短引用作为真实凭证。 */
    static ObjectNode expandResponse(JsonNode value, JsonNode continuity) {
        if (!value.isObject() || !value.path("identityCandidates").isArray()
                || value.path("identityCandidates").size() > 32) throw invalid("模型身份响应缺少有效候选数组");
        Map<String, JsonNode> references = registry(continuity);
        ObjectNode normalized = value.deepCopy();
        for (JsonNode candidate : normalized.path("identityCandidates")) {
            Set<String> fields = new HashSet<>();
            if (candidate.isObject()) candidate.fieldNames().forEachRemaining(fields::add);
            if (!candidate.isObject() || !fields.equals(CANDIDATE_FIELDS))
                throw invalid("模型身份候选字段必须使用priorEvidenceRef短引用，不能混入内部凭证字段");
            JsonNode reference = candidate.path("priorEvidenceRef");
            if (!reference.isTextual()) throw invalid("前情实名短引用必须为文字，无需引用时填空字符串");
            String evidenceId = "";
            if (candidate.path("sourceType").asText().equals("verified-prior")) {
                JsonNode prior = references.get(reference.asText());
                if (prior == null || !prior.path("name").equals(candidate.path("name")))
                    throw invalid("前情实名短引用不存在或姓名原字不一致，不能猜测、截断或补全凭证");
                evidenceId = prior.path("identityEvidence").path("evidenceId").asText();
            } else if (!reference.asText().isEmpty()) throw invalid("非前情继承的身份候选不得夹带前情短引用");
            ObjectNode row = (ObjectNode) candidate;
            row.remove("priorEvidenceRef"); row.put("priorEvidenceId", evidenceId);
        }
        return normalized;
    }

    private static Map<String, JsonNode> registry(JsonNode continuity) {
        if (!continuity.isObject()) throw invalid("实名短引用缺少本轮冻结前情");
        JsonNode characters = continuity.path("knownCharacters");
        if (!characters.isMissingNode() && !characters.isArray()) throw invalid("前情人物必须为数组");
        Map<String, JsonNode> references = new LinkedHashMap<>();
        Set<String> names = new HashSet<>(), evidenceIds = new HashSet<>();
        for (JsonNode row : characters) {
            if (!row.isObject()) throw invalid("前情人物信息格式无效");
            JsonNode evidence = row.path("identityEvidence");
            if (!CONFIRMED.contains(evidence.path("status").asText())
                    || OutlineWholeEpisodeIdentities.role(row.path("name").asText())) continue;
            String name = row.path("name").asText(), evidenceId = evidence.path("evidenceId").asText();
            if (!row.path("name").isTextual() || name.isBlank() || !evidence.path("evidenceId").isTextual()
                    || !evidenceId.matches("[a-f0-9]{64}")
                    || !names.add(name) || !evidenceIds.add(evidenceId))
                throw invalid("前情实名凭证无效或存在重复，不能生成可继承短引用");
            references.put("P" + (references.size() + 1), row);
        }
        return references;
    }

    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
