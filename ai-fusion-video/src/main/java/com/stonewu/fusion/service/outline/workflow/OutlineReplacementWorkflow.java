package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.List;
import java.util.TreeSet;

/** 替换专用闭环：原文和规则定位、定向替换、独审修订、锁定正文后终审核心表。 */
@Component
@RequiredArgsConstructor
public class OutlineReplacementWorkflow {
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkflowModelRunner models;
    private final OutlineWorkbookProcessor workbooks;
    private final OutlineReplacementQuality quality;
    @Autowired
    private OutlineAutomaticReplacement automatic;
    @Autowired
    private OutlineProjectReplacement projectReplacement;

    public JsonNode replace(OutlineJob job) {
        if (OutlineProjectReplacement.enabled(job)) projectReplacement.requireModel(job);
        String configuration = models.configurationFingerprint(job);
        models.bindConfiguration(job, configuration);
        try {
            JsonNode result = replace(job, configuration);
            models.requireConfiguration(job, configuration);
            return result;
        } finally { models.releaseConfiguration(job, configuration); }
    }

    private JsonNode replace(OutlineJob job, String configuration) {
        OutlineJob sourceJob = store.get(job.sourceJobId());
        if (!sourceJob.status().equals("completed") || !sourceJob.kind().equals("original")
                || sourceJob.projectId() != job.projectId() || sourceJob.result() == null)
            throw new BusinessException(409, "原稿不可用于替换");
        boolean projectModel = OutlineProjectReplacement.enabled(job);
        JsonNode source = projectModel ? projectReplacement.source(job, sourceJob) : sourceJob.result();
        List<Integer> available = OutlineWorkflowApplication.resultEpisodes(source);
        ObjectNode settings = JSON.objectNode().put("configuration", configuration)
                .put("title", job.payload().path("title").asText())
                .put("revision", job.payload().path("revision").asInt(0))
                .put("lengthRevision", job.payload().path("lengthRevision").asInt(0))
                .put("tolerancePercent", job.payload().path("tolerancePercent").asInt(10));
        JsonNode rows;
        JsonNode mapping;
        boolean auto = OutlineAutomaticReplacement.enabled(job);
        if (projectModel) settings.put("executionEngine", job.payload().path("executionEngine").asText());
        if (auto) {
            var plan = automatic.prepare(job, source, configuration);
            rows = plan.rows();
            mapping = plan.mapping();
        } else {
            var sheets = projectModel ? projectReplacement.rules(job)
                    : workbooks.parse(files.read(job.payload().path("replacementPath").asText()));
            rows = documents.replacementRows(sheets);
            if (job.mapping() == null) {
                store.progress(job, "正在逐行分析替换表与原稿的对应关系");
                mapping = models.run(job, OutlineReplacementQuality.key("mapping", source, rows, settings),
                        OutlineWorkflowPrompts.mapping(source, rows), List.of(), value -> documents.validateMapping(value, sheets, available));
            } else {
                mapping = documents.validateMapping(job.mapping(), sheets, available);
            }
        }
        if (OutlineWorkflowApplication.requiresReview(mapping)) {
            store.finish(job, "needs_review", "替换表存在无法明确对应的规则，请核对集数后继续", null, mapping, null);
            return null;
        }
        // 旧任务重试也要排除确认前的推测。只信任服务端保存在任务上的人工核对标记。
        if (OutlineProjectReplacement.manual(job) && job.mapping() != null && job.mapping().path("userReviewed").asBoolean()) {
            mapping = OutlineProjectReplacement.reviewedMapping(mapping);
        }
        if (!auto) store.saveMapping(job, mapping);
        TreeSet<Integer> selected = new TreeSet<>();
        for (JsonNode rule : mapping.path("rows")) if (rule.path("type").asText().equals("rule"))
            rule.path("episodes").forEach(episode -> selected.add(episode.asInt()));
        if (selected.isEmpty()) throw new BusinessException(422, "替换表没有明确适用的剧集");
        if (auto && !selected.equals(new TreeSet<>(available))) throw new BusinessException(422, "自动替换方案未覆盖原稿全部剧集");
        ObjectNode context = settings.deepCopy();
        context.put("sourceSha256", OutlineReplacementQuality.hash(source));
        context.set("replacementRows", rows);
        context.set("mapping", mapping);
        List<JsonNode> approved = new ArrayList<>();
        JsonNode revisions = job.payload().path("replacementReviewRevisions");
        for (int episode : selected) {
            store.requireRunning(job);
            store.progress(job, (auto ? "自动替换第" : "按表替换第") + episode + "集（共" + selected.size() + "集）");
            ObjectNode local = context.deepCopy();
            if (revisions.has(Integer.toString(episode)))
                local.put("reviewRevision", revisions.path(Integer.toString(episode)).asInt());
            local.set("source", scopedSource(source, List.of(episode)));
            String key = OutlineReplacementQuality.key("generate", local);
            JsonNode draft = models.run(job, key,
                    OutlineWorkflowPrompts.replace(episode, settings.path("tolerancePercent").asInt(), local.path("source"), rows, mapping),
                    List.of(), value -> {
                        JsonNode checked = titled(documents.validateResult(value, List.of(episode), "replacement"), job);
                        if (auto) OutlineAutomaticReplacement.requireRewrite(checked, local.path("source"));
                        return checked;
                    });
            JsonNode reviewed = quality.review(job, draft, local, List.of(episode), false);
            if (!OutlineReplacementQuality.passed(reviewed, false)) {
                needsReview(job, reviewed, mapping); return null;
            }
            if (auto) OutlineAutomaticReplacement.requireRewrite(reviewed, local.path("source"));
            approved.add(reviewed);
        }
        List<Integer> episodes = List.copyOf(selected);
        if (revisions.has("core")) context.put("reviewRevision", revisions.path("core").asInt());
        context.set("source", scopedSource(source, episodes));
        ObjectNode aggregate = JSON.objectNode().put("kind", "replacement").put("title", settings.path("title").asText());
        for (String field : List.of("episodes", "events", "characters", "notes")) {
            ArrayNode values = aggregate.putArray(field);
            approved.forEach(part -> part.path(field).forEach(values::add));
        }
        store.progress(job, "汇总替换后的核心事件与人物，保留已审逐集正文");
        JsonNode consolidated = models.run(job, OutlineReplacementQuality.key("consolidate", context, aggregate),
                OutlineWorkflowPrompts.consolidate(aggregate), List.of(), value -> {
                    if (!value.isObject() || !value.path("kind").asText().equals("consolidation"))
                        throw new BusinessException(502, "模型未按核心表结构返回结果");
                    ObjectNode result = value.deepCopy();
                    result.put("kind", "replacement"); result.set("episodes", aggregate.path("episodes"));
                    aggregate.path("notes").forEach(result.withArray("notes")::add);
                    return titled(documents.validateResult(result, episodes, "replacement"), job);
                }, saved -> {
                    JsonNode checked = documents.validateResult(saved, episodes, "replacement");
                    if (!checked.path("episodes").equals(aggregate.path("episodes")))
                        throw new BusinessException(502, "核心表检查点与已审替换正文不一致");
                    return titled(checked, job);
                });
        ArrayNode parts = context.putArray("approvedParts");
        approved.forEach(parts::add);
        JsonNode finalResult = quality.review(job, consolidated, context, episodes, true);
        if (!OutlineReplacementQuality.passed(finalResult, true)) {
            needsReview(job, finalResult, mapping); return null;
        }
        return finalResult;
    }

    /** 正文只发送当前集；所有表格行和人物资料仍保留，避免丢失跨行规则/别名依赖。 */
    JsonNode scopedSource(JsonNode source, List<Integer> episodes) {
        ObjectNode scoped = JSON.objectNode();
        for (String field : List.of("kind", "title", "characters", "notes")) scoped.set(field, source.path(field).deepCopy());
        if (source.has("importedEventReferenceLabels"))
            scoped.set("importedEventReferenceLabels", source.path("importedEventReferenceLabels").deepCopy());
        ArrayNode body = scoped.putArray("episodes");
        for (JsonNode row : source.path("episodes")) if (episodes.contains(row.path("episode").asInt())) body.add(row.deepCopy());
        ArrayNode events = scoped.putArray("events");
        List<Integer> available = OutlineWorkflowApplication.resultEpisodes(source);
        for (JsonNode event : source.path("events")) {
            List<Integer> covered = documents.resolveEpisodeReferences(event.path("episodes").asText(), available);
            if (covered.stream().anyMatch(episodes::contains)) events.add(event.deepCopy());
        }
        scoped.put("contextScope", "只有episodes是当前可改写正文；核心事件/人物可跨集，仅用于身份及因果对照，不授权引入后续剧情；importedEventReferenceLabels保留导入原表的回忆/呼应/背景标注，不能当作本集新发生");
        return scoped;
    }

    private JsonNode titled(JsonNode result, OutlineJob job) {
        ((ObjectNode) result).put("title", job.payload().path("title").asText());
        return result;
    }

    void needsReview(OutlineJob job, JsonNode result, JsonNode mapping) {
        List<String> warnings = OutlineWorkflowWorker.qualityWarnings(result);
        String message = warnings.isEmpty() ? "替换大纲缺少完整有效的独立审校凭证，未导出" : String.join("；", warnings);
        store.finish(job, OutlineProjectReplacement.enabled(job) ? "failed" : "needs_review", message, result, mapping, null);
    }
}
