package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineCoreWarningResolutionTests {
    private static final String REMARK = "未呈现进一步处置结果";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;

    @Test
    void resolvesOnlyTheRewrittenCoreRemarkAndRetainsItsOriginalProvenance() {
        ObjectNode source = source("characters", "audit_language");
        source.withArray("qualityWarnings").add("第2集画面覆盖：部分窗口未核实");
        ObjectNode draft = clean(source), before = source.deepCopy();

        ObjectNode result = OutlineCoreWarningResolution.resolve(draft, source, passed());

        assertThat(result.path("qualityWarnings")).hasSize(1);
        assertThat(result.path("qualityWarnings").get(0).asText()).contains("画面覆盖");
        assertThat(result.path("qualityResolutions")).hasSize(1);
        assertThat(result.path("qualityResolutions").get(0).path("sourceIssue"))
                .isEqualTo(source.path("qualityIssues").get(0));
        assertThat(result.path("qualityIssues")).isEqualTo(source.path("qualityIssues"));
        assertThat(result.path("episodes")).isEqualTo(source.path("episodes"));
        assertThat(result.path("notes")).isEqualTo(source.path("notes"));
        assertThat(source).isEqualTo(before);
        assertThat(draft.path("qualityWarnings")).hasSize(2);
        assertThat(OutlineCoreWarningResolution.resolve(result, source, passed())).isEqualTo(result);
    }

    @Test
    void doesNotInterpretHistoricalWarningStringsAsStructuredAuthorization() {
        ObjectNode source = source("characters", "audit_language");
        source.remove("qualityIssues");
        ObjectNode draft = clean(source);
        assertThat(OutlineCoreWarningResolution.resolve(draft, source, passed())).isEqualTo(draft);
    }

    @ParameterizedTest
    @ValueSource(strings = {"identity", "unsupported_fact", "missing_development", "contradiction", "repeated_background"})
    void preservesUnresolvedFactsAndOtherCodesEvenAfterCoreReviewPasses(String code) {
        ObjectNode source = source("characters", code);
        ObjectNode result = OutlineCoreWarningResolution.resolve(clean(source), source, passed());
        assertThat(result.path("qualityWarnings")).isEqualTo(source.path("qualityWarnings"));
        assertThat(result.path("qualityResolutions")).isEmpty();
    }

    @ParameterizedTest
    @ValueSource(strings = {"summary", "synopsis", "content"})
    void neverClearsEpisodeTextIssuesByReviewingTheCoreTables(String field) {
        ObjectNode source = source(field, "audit_language");
        ObjectNode result = OutlineCoreWarningResolution.resolve(clean(source), source, passed());
        assertThat(result.path("qualityWarnings")).isEqualTo(source.path("qualityWarnings"));
    }

    @Test
    void retainsWarningIfTheSameRemarkRemainsInAnyRowOfTheCorrespondingTable() {
        ObjectNode source = source("characters", "audit_language");
        ObjectNode draft = clean(source);
        draft.withArray("characters").addObject().put("outcome", "另一人物也" + REMARK + "。");
        assertThat(OutlineCoreWarningResolution.resolve(draft, source, passed()).path("qualityWarnings"))
                .isEqualTo(source.path("qualityWarnings"));
    }

    @Test
    void doesNotTreatAnEmptyModelReviewAsEnoughWhenTheCoreGuardStillFindsRemarks() {
        ObjectNode source = source("characters", "audit_language");
        ObjectNode draft = clean(source);
        draft.withArray("events").addObject().put("result", "本集停在她睁眼的变化上。");
        assertThat(OutlineCoreWarningResolution.resolve(draft, source, passed()).path("qualityWarnings"))
                .isEqualTo(source.path("qualityWarnings"));
    }

    @Test
    void retainsSourceWarningsWhenFinalIndependentReviewStillReportsAProblem() {
        ObjectNode source = source("characters", "audit_language");
        ObjectNode review = passed();
        review.withArray("issues").addObject().put("field", "events").put("code", "unsupported_fact");
        assertThat(OutlineCoreWarningResolution.resolve(clean(source), source, review).path("qualityWarnings"))
                .isEqualTo(source.path("qualityWarnings"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"episode", "draftQuote", "warningText", "detail", "sourceQuote", "sourceWarning"})
    void rejectsMissingOrMismatchedProvenanceWithoutRemovingTheWarning(String mismatch) {
        ObjectNode source = source("characters", "audit_language");
        ObjectNode draft = clean(source);
        ObjectNode issue = (ObjectNode) source.path("qualityIssues").get(0);
        switch (mismatch) {
            case "episode" -> issue.put("episode", 99);
            case "draftQuote" -> issue.put("draftQuote", "");
            case "warningText" -> issue.put("warningText", "另一个告警");
            case "detail" -> issue.remove("detail");
            case "sourceQuote" -> source.putArray("characters").addObject().put("outcome", "源稿中没有该引文");
            case "sourceWarning" -> source.putArray("qualityWarnings");
            default -> throw new IllegalArgumentException(mismatch);
        }
        assertThat(OutlineCoreWarningResolution.resolve(draft, source, passed()).path("qualityWarnings"))
                .isEqualTo(draft.path("qualityWarnings"));
    }

    private static ObjectNode source(String field, String code) {
        ObjectNode result = JSON.objectNode();
        result.putArray("episodes").addObject().put("episode", 2).put("content", "她突然睁眼。");
        result.putArray("characters").addObject().put("outcome", "俯身撑地，" + REMARK + "。");
        result.putArray("events").addObject().put("result", "俯身撑地，" + REMARK + "。");
        result.putArray("notes").add("素材尚未展示后续，保留待核实项。");
        String detail = "核心字段含素材展示备注", evidence = "当前原句“" + REMARK + "”";
        String warning = "第2集 " + field + "：" + detail + "（依据：" + evidence + "）";
        result.putArray("qualityWarnings").add(warning);
        result.putArray("qualityIssues").addObject().put("episode", 2).put("field", field).put("code", code)
                .put("draftQuote", REMARK).put("detail", detail).put("evidence", evidence).put("warningText", warning);
        return result;
    }

    private static ObjectNode clean(ObjectNode source) {
        ObjectNode result = source.deepCopy();
        result.putArray("characters").addObject().put("outcome", "俯身撑地。");
        result.putArray("events").addObject().put("result", "众人将他按倒。");
        return result;
    }

    private static ObjectNode passed() {
        ObjectNode review = JSON.objectNode().put("kind", "core_quality_review");
        review.putArray("issues");
        return review;
    }
}
