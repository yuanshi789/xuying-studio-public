package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.ai.ApiConfigService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.util.List;

/** 模型选择与输入版本校验。只有这两个明确标记的新任务才能使用项目对话模型。 */
@Component
@RequiredArgsConstructor
class OutlineProjectReplacement {
    static final String MANUAL_ENGINE = "outline-manual-replacement-v1";
    static final String ENGINE_SETTING = "${OUTLINE_MANUAL_REPLACEMENT_ENGINE:native}";
    @Value(ENGINE_SETTING)
    private String manualEngine = "native";
    private final AiModelService catalog;
    private final ApiConfigService configs;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkbookProcessor workbooks;
    private final OutlineWorkflowDocuments documents;

    static boolean manual(OutlineJob job) {
        return "replacement".equals(job.kind()) && MANUAL_ENGINE.equals(job.payload().path("executionEngine").asText());
    }

    static boolean enabled(OutlineJob job) {
        return OutlineAutomaticReplacement.enabled(job) || manual(job);
    }

    AiModel model(Long modelId) {
        if (modelId == null) throw new BusinessException(400, "请选择模型");
        AiModel model = catalog.getById(modelId);
        if (model == null || !Integer.valueOf(1).equals(model.getStatus()) || !Integer.valueOf(1).equals(model.getModelType())
                || model.getCode() == null || model.getCode().isBlank())
            throw new BusinessException(400, "请选择已启用的对话模型");
        var api = model.getApiConfigId() == null ? null : configs.getById(model.getApiConfigId());
        if (api == null || !Integer.valueOf(1).equals(api.getStatus()))
            throw new BusinessException(400, "替换模型绑定的 API 未配置或已停用，请联系管理员检查模型设置");
        return model;
    }

    void requireModel(OutlineJob job) {
        if (manual(job) && !"project-model".equals(manualEngine))
            throw new BusinessException(409, "此环境未启用手工表项目模型模式，请联系管理员");
        AiModel model = model(job.modelId());
        if (!job.payload().path("executionModel").asText().equals(model.getCode())
                || !job.payload().path("executionApiId").isIntegralNumber()
                || job.payload().path("executionApiId").asLong() != model.getApiConfigId())
            throw new BusinessException(409, "替换模型或绑定的 API 已变化，请重新发起替换");
    }

    ObjectNode source(OutlineJob job, OutlineJob original) {
        if (!"completed".equals(original.status()) || !"original".equals(original.kind()) || original.result() == null
                || original.projectId() != job.projectId() || !original.id().equals(job.sourceJobId())
                || !original.id().equals(store.current(job.projectId()).get("original_job_id"))
                || !OutlineCodexHashes.json(original.result()).equals(job.payload().path("sourceSha256").asText()))
            throw new BusinessException(409, "原稿版本已变化，请基于当前原稿重新发起替换");
        List<Integer> episodes = documents.episodeNumbers(original.result());
        ObjectNode normalized = (ObjectNode) documents.validateResult(original.result(), episodes, "original");
        if (original.result().has("importedEventReferenceLabels"))
            normalized.set("importedEventReferenceLabels", original.result().get("importedEventReferenceLabels"));
        return normalized;
    }

    List<OutlineWorkbookRespVO.Sheet> rules(OutlineJob job) {
        String ref = job.payload().path("replacementPath").asText();
        files.reusableTemplate(job.id(), ref);
        var workbook = workbooks.parseCanonical(files.read(ref));
        if (!workbook.sourceSha256().equals(job.payload().path("replacementSha256").asText()))
            throw new BusinessException(409, "替换表文件已变化，请重新上传");
        workbooks.requireExecutableCanonical(workbook);
        return workbook.sheets();
    }

    /** 仅在人工确认并校验行与集号之后调用。原推断保留在映射检查点，不再作为本次范围的依据。 */
    static ObjectNode reviewedMapping(JsonNode validated) {
        ObjectNode mapping = validated.deepCopy();
        mapping.put("userReviewed", true);
        mapping.putArray("notes");
        for (JsonNode row : mapping.path("rows")) {
            String type = row.path("type").asText();
            String decision = "rule".equals(type) ? "替换规则，适用集号为" + row.path("episodes")
                    : "非替换行（" + type + "），不分配集号";
            ((ObjectNode) row).put("reason", "用户已逐行核对并确认：" + decision + "。列含义和具体改动以原表为准。");
        }
        return mapping;
    }

    /** A rejected review is terminal. On retry, invalidate only the rejected episode / final core, not the approved episodes. */
    static void prepareRetry(OutlineJob job, ObjectNode payload) {
        if (job.result() == null || !List.of("failed", "needs_review", "stopped").contains(job.status())) return;
        JsonNode receipt = job.result().path("replacementReviewReceipt");
        if (!receipt.isObject()) return;
        // Stopping or losing transport during a retry can leave the previous failed result visible.
        // Consume its receipt once so the next continue reuses this attempt's completed work.
        String identity = OutlineReplacementQuality.hash(receipt);
        if (identity.equals(payload.path("lastRetriedReview").asText())) return;
        String stage = "final-core".equals(receipt.path("scope").asText()) ? "core"
                : job.result().path("episodes").path(0).path("episode").asText();
        if (stage.isBlank()) throw new BusinessException(409, "无法定位未通过审核的剧集，请重新提交替换");
        ObjectNode revisions = payload.withObject("/replacementReviewRevisions");
        revisions.put(stage, revisions.path(stage).asInt(0) + 1);
        payload.put("lastRetriedReview", identity);
    }
}
