package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Window;
import org.springframework.stereotype.Component;
import java.io.IOException;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Set;

/** 每集一次直写、一次独立原图审查；仅有问题时有限补看/补听、修订、复审。 */
@Component
public class OutlineWholeEpisodeWorkflow {
    private static final int MAX_REPAIRS = 2;
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private final OutlineWholeEpisodeMedia media;
    private final OutlineWholeEpisodeAudio audio;
    private final OutlineWholeEpisodeSubtitles subtitles;
    private final OutlineWorkflowModelRunner models;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineEpisodePipeline pipeline;
    private final OutlineWholeEpisodeIdentities identities;
    private final OutlineWholeEpisodePriorIdentityEvidence priorIdentityEvidence;

    public OutlineWholeEpisodeWorkflow(OutlineWholeEpisodeMedia media, OutlineWholeEpisodeAudio audio,
            OutlineWholeEpisodeSubtitles subtitles,
            OutlineWorkflowModelRunner models, OutlineWorkflowDocuments documents, OutlineWorkflowStore store,
            OutlineWorkflowFiles files, OutlineWorkflowCancellation cancellation, OutlineEpisodePipeline pipeline) {
        this.media = media; this.audio = audio; this.subtitles = subtitles; this.models = models; this.documents = documents;
        this.store = store; this.files = files; this.cancellation = cancellation; this.pipeline = pipeline;
        this.identities = new OutlineWholeEpisodeIdentities(files, store, models);
        this.priorIdentityEvidence = new OutlineWholeEpisodePriorIdentityEvidence(files);
    }

    public List<JsonNode> extract(OutlineJob job, List<Integer> episodes, int tolerance, String configuration) throws Exception {
        if (!job.kind().equals("original") || !job.payload().path("executionMode").asText().equals("whole-episode-v1"))
            throw new BusinessException(409, "整集直读只用于明确选择的新原文任务");
        if (configuration == null || configuration.isBlank() || episodes.isEmpty()
                || episodes.stream().anyMatch(value -> value == null || value < 1)
                || new HashSet<>(episodes).size() != episodes.size()) throw new BusinessException(400, "整集任务配置或集号无效");
        List<Integer> ordered = episodes.stream().sorted().toList();
        int concurrency = OutlineWholeEpisodeParallel.concurrency(job.payload());
        if (job.payload().has("wholeEpisodeParallelVersion"))
            return extractParallel(job, ordered, tolerance, configuration, concurrency);
        List<JsonNode> parts = new ArrayList<>();
        try (var scope = cancellation.enter(job);
             var preparation = pipeline.open(job, (episode, gate, progress) -> {
                 gate.requireOpen();
                 try (var captured = OutlineWholeEpisodeProgress.capture(job, progress, gate)) {
                     Prepared raw = media.prepare(job, episode);
                     gate.requireOpen();
                     return subtitles.transcribe(job, episode, raw, configuration);
                 }
             })) {
            try {
                preparation.prefetch(ordered.getFirst());
                for (int index = 0; index < ordered.size(); index++) {
                    int episode = ordered.get(index);
                    require(job, configuration);
                    store.progress(job, "准备第" + episode + "集原片画面");
                    Prepared material = preparation.await(episode, message -> store.progress(job, message));
                    if (index + 1 < ordered.size()) preparation.prefetch(ordered.get(index + 1));
                    ObjectNode continuity = continuity(parts, episode);
                    parts.add(extractEpisode(job, episode, tolerance, configuration, material, continuity));
                }
            } catch (Exception | Error failure) {
                // close可能等待在途解码；先发布真实收尾状态，不能仍停留在写稿中的旧进度。
                if (!Thread.currentThread().isInterrupted()) try {
                    store.requireRunning(job);
                    store.progress(job, "本轮处理异常，正在结束在途预处理并保留进度");
                } catch (RuntimeException noLongerOwner) { failure.addSuppressed(noLongerOwner); }
                throw failure;
            }
        }
        require(job, configuration);
        return List.copyOf(parts);
    }

    private List<JsonNode> extractParallel(OutlineJob job, List<Integer> episodes, int tolerance,
            String configuration, int concurrency) throws Exception {
        List<JsonNode> parts = new ArrayList<>();
        try (var scope = cancellation.enter(job);
             var parallel = new OutlineWholeEpisodeParallel<Prepared>(job, episodes, concurrency, cancellation,
                     episode -> { require(job, configuration); return media.prepare(job, episode); },
                     (episode, raw) -> { require(job, configuration); return subtitles.transcribe(job, episode, raw, configuration); });
             var reporting = parallel.capture(message -> store.progress(job, message))) {
            try {
                int first = episodes.getFirst();
                Prepared initial = parallel.awaitPrepared(first, message -> store.progress(job, message));
                parts.add(extractEpisode(job, first, tolerance, configuration, initial, continuity(parts, first), parallel));
                for (int offset = 1; offset < episodes.size(); offset += concurrency) {
                    // 在提交任何兄弟任务前冻结；较早返回的稿也不能进入同窗口前情。
                    List<JsonNode> prefix = parts.stream().<JsonNode>map(JsonNode::deepCopy).toList();
                    List<Integer> selected = episodes.subList(offset, Math.min(episodes.size(), offset + concurrency));
                    List<JsonNode> completed = parallel.window(selected,
                            (episode, material) -> extractEpisode(job, episode, tolerance, configuration,
                                    material, continuity(prefix, episode), parallel),
                            message -> store.progress(job, message));
                    require(job, configuration);
                    parts.addAll(completed); // helper只按提交集号返回；没有依赖指纹递归重跑。
                }
            } catch (InterruptedException interrupted) {
                parallel.stopSubmissions();
                Thread.currentThread().interrupt();
                throw interrupted;
            } catch (Exception | Error failure) {
                parallel.stopSubmissions();
                if (!Thread.currentThread().isInterrupted()) try {
                    store.requireRunning(job);
                    store.progress(job, "本轮处理异常，正在结束在途写审和预处理并保留进度");
                } catch (RuntimeException noLongerOwner) { failure.addSuppressed(noLongerOwner); }
                throw failure;
            }
        }
        require(job, configuration);
        return List.copyOf(parts);
    }

    private JsonNode extractEpisode(OutlineJob job, int episode, int tolerance, String configuration,
            Prepared originalMaterial, ObjectNode continuity) throws Exception {
        return extractEpisode(job, episode, tolerance, configuration, originalMaterial, continuity, null);
    }

    private JsonNode extractEpisode(OutlineJob job, int episode, int tolerance, String configuration,
            Prepared originalMaterial, ObjectNode continuity, OutlineWholeEpisodeParallel<Prepared> parallel) throws Exception {
        String title = job.payload().path("title").asText();
        Prepared material = originalMaterial;
        ObjectNode identity = identity(job, episode, tolerance, configuration, originalMaterial, continuity);
        Prepared comparedUnderstanding = comparePriorIdentity(job, episode, material, continuity, null);
        String understandingMessage = OutlineWholeEpisodeUnderstanding.prompt(title, episode, comparedUnderstanding.context(), continuity);
        String understandingKey = OutlineWholeEpisodeUnderstanding.stageKey(episode, material.sourceSha256(),
                configuration + ":" + material.key() + ":" + hash(material.context()) + ":" + hash(continuity), understandingMessage);
        progress(job, "第" + episode + "集：先厘清人物、旁白和回忆归属");
        Prepared understandingMaterial = material;
        JsonNode understandingResult = models.run(job, understandingKey, understandingMessage, comparedUnderstanding.inputs(),
                value -> OutlineWholeEpisodeUnderstanding.response(value, title, episode, understandingMaterial, continuity),
                value -> OutlineWholeEpisodeUnderstanding.validate(value, title, episode, understandingMaterial, continuity));
        boolean attributionAudioRequested = false, attributionFramesRequested = false;
        if (OutlineWholeEpisodeAttributionEvidence.hasRequests(understandingResult)) {
            JsonNode initialUnderstanding = understandingResult.deepCopy();
            require(job, configuration);
            progress(job, "第" + episode + "集：自动补查发话人与回应对象，再核对归属");
            List<Window> attributionWindows = OutlineWholeEpisodeAttributionEvidence.windows(understandingResult);
            if (!attributionWindows.isEmpty()) {
                Prepared beforeAttributionFrames = material;
                material = parallel == null ? media.supplement(job, episode, material, attributionWindows)
                        : parallel.media(() -> media.supplement(job, episode, beforeAttributionFrames, attributionWindows));
                attributionFramesRequested = true;
            }
            if (OutlineWholeEpisodeAttributionEvidence.needsAudio(understandingResult)) {
                require(job, configuration);
                Prepared beforeAttributionAudio = material;
                material = parallel == null ? audio.supplement(job, episode, material)
                        : parallel.media(() -> audio.supplement(job, episode, beforeAttributionAudio));
                attributionAudioRequested = true;
            }
            require(job, configuration);
            if (!material.sourceSha256().equals(originalMaterial.sourceSha256()))
                throw new BusinessException(409, "归属补证与本集原文件不一致，已保留原材料");
            material = subtitles.writingMaterial(material);
            Prepared supplementedUnderstandingMaterial = material;
            Prepared comparedSupplement = comparePriorIdentity(job, episode, material, continuity, null);
            String supplementedMessage = OutlineWholeEpisodeAttributionSupplement.prompt(title, episode,
                    comparedSupplement.context(), continuity, initialUnderstanding);
            String supplementedKey = OutlineWholeEpisodeUnderstanding.stageKey(episode, material.sourceSha256(),
                    configuration + ":" + material.key() + ":" + hash(material.context()) + ":" + hash(continuity), supplementedMessage);
            understandingResult = models.run(job, supplementedKey, supplementedMessage, comparedSupplement.inputs(),
                    value -> OutlineWholeEpisodeAttributionSupplement.response(value, title, episode,
                            supplementedUnderstandingMaterial, continuity, initialUnderstanding),
                    value -> OutlineWholeEpisodeAttributionSupplement.validateCheckpoint(value, title, episode,
                            supplementedUnderstandingMaterial, continuity, initialUnderstanding));
        }
        require(job, configuration);
        OutlineWholeEpisodeAttributionEvidence.requireResolved(understandingResult);
        JsonNode understanding = understandingResult;
        require(job, configuration);
        ObjectNode identityReceipt = identities.verify(job, episode, material,
                OutlineWholeEpisodeUnderstanding.identityDraft(understanding), understanding.path("identityCandidates"),
                continuity, configuration).receipt();
        if (identityReceipt.path("correctionBlocked").asBoolean())
            throw new BusinessException(422, "第" + episode + "集人物对应仍有冲突，归属记录已保存，未开始写稿");
        ObjectNode verifiedContext = material.context().deepCopy();
        verifiedContext.set("identityVerification", OutlineWholeEpisodeIdentities.modelVerification(identityReceipt));
        verifiedContext.set("episodeUnderstanding", OutlineWholeEpisodeUnderstanding.writingContext(understanding, identityReceipt));
        material = new Prepared(material.key(), verifiedContext, material.inputs(), material.sourceSha256(), material.cacheHit());
        Prepared comparedOriginal = comparePriorIdentity(job, episode, material, continuity, identityReceipt);
        String message = OutlineWholeEpisodePrompts.original(title, episode, tolerance, comparedOriginal.context(), continuity);
        String originalKey = key("original", episode, identity, comparedOriginal, null, message);
        progress(job, "第" + episode + "集：按已核人物与时点整理因果并写作");
        ObjectNode initialIdentities = identityReceipt;
        JsonNode draft = models.run(job, originalKey, message,
                comparedOriginal.inputs(),
                value -> validateUnderstoodDraft(OutlineWholeEpisodeResponseFormat.draft(value), episode, title, understanding, initialIdentities),
                value -> validateUnderstoodDraft(value, episode, title, understanding, initialIdentities));
        int repairsUsed = 0;
        String draftKey = originalKey;
        ObjectNode lengthPreflight = JSON.objectNode().put("version", OutlineWholeEpisodeLengthPolish.VERSION)
                .put("applied", false).put("stage", "after-fact-and-attribution-review");
        boolean lengthPolishUsed = false;
        JsonNode previousReview = null;
        ArrayNode obligations = JSON.arrayNode();
        boolean audioRequested = attributionAudioRequested, windowsRequested = attributionFramesRequested;
        ArrayNode history = JSON.arrayNode();
        for (int round = 0; round <= MAX_REPAIRS + 2; round++) {
            require(job, configuration);
            JsonNode reviewedUnderstanding = material.context().path("episodeUnderstanding");
            Prepared comparedReview = comparePriorIdentity(job, episode, material, continuity, identityReceipt);
            String reviewMessage = OutlineWholeEpisodePrompts.review(episode, tolerance, comparedReview.context(), continuity, draft, obligations)
                    + OutlineWholeEpisodeUnderstanding.reviewInstructions(reviewedUnderstanding);
            String reviewKey = key("review", episode, identity, comparedReview, draft, reviewMessage);
            JsonNode reviewedDraft = draft;
            ObjectNode reviewedIdentities = identityReceipt;
            ArrayNode reviewedObligations = obligations;
            double duration = duration(material, episode);
            double videoEnd = material.context().path("videoEndSeconds").asDouble(duration);
            progress(job, "第" + episode + "集：" + (round == 0 ? "独立核对原片与字数" : "复核第" + round + "轮修订"));
            JsonNode review = models.run(job, reviewKey, reviewMessage, comparedReview.inputs(),
                    value -> OutlineWholeEpisodeUnderstanding.review(value, episode, reviewedDraft, tolerance, duration, videoEnd, reviewedObligations, reviewedIdentities, reviewedUnderstanding, false),
                    value -> OutlineWholeEpisodeUnderstanding.review(value, episode, reviewedDraft, tolerance, duration, videoEnd, reviewedObligations, reviewedIdentities, reviewedUnderstanding, true));
            List<String> warnings = new ArrayList<>(OutlineWholeEpisodeContract.warnings(review, draft, episode, tolerance));
            warnings.addAll(OutlineWholeEpisodeIdentities.warnings(draft, identityReceipt));
            warnings.addAll(OutlineWholeEpisodeIdentities.reviewWarnings(review));
            ObjectNode entry = history.addObject().put("round", round).put("draftKey", draftKey).put("reviewKey", reviewKey)
                    .put("mediaKey", material.key()).put("draftSha256", hash(draft)).put("reviewSha256", hash(review))
                    .put("repairsUsed", repairsUsed)
                    .put("understandingSha256", hash(reviewedUnderstanding))
                    .put("understandingChecksSha256", hash(review.path("understandingChecks")));
            entry.set("lengthChecks", OutlineWholeEpisodeContract.lengths(draft, tolerance));
            entry.set("priorIdentityComparison", comparedReview.context().path("priorIdentityComparison").deepCopy());
            entry.put("passed", warnings.isEmpty());
            previousReview = review;
            // 先核实主体与事实；长度单独修一次，不消耗事实修订预算，也不能以字数掩盖归属错误。
            if (!lengthPolishUsed && OutlineWholeEpisodeLengthPolish.eligible(draft, review, identityReceipt, tolerance)) {
                require(job, configuration);
                JsonNode beforeLength = draft;
                ObjectNode beforeLengths = OutlineWholeEpisodeContract.lengths(draft, tolerance);
                ObjectNode currentIdentities = identityReceipt;
                String lengthMessage = OutlineWholeEpisodePrompts.lengthPreflight(title, episode, tolerance,
                        comparedReview.context(), continuity, draft);
                String lengthKey = key("repair", episode, identity, comparedReview, draft, lengthMessage);
                progress(job, "第" + episode + "集：按已核事实补足模板字数并复审");
                draft = models.run(job, lengthKey, lengthMessage,
                        comparedReview.inputs(),
                        value -> validateLengthPreflight(OutlineWholeEpisodeLengthRepair.apply(value, episode,
                                beforeLength, beforeLengths), episode, title, beforeLength, beforeLengths, currentIdentities, tolerance),
                        value -> validateLengthPreflight(value, episode, title, beforeLength, beforeLengths, currentIdentities, tolerance));
                require(job, configuration);
                lengthPolishUsed = true;
                lengthPreflight.put("applied", true).put("sourceDraftKey", draftKey).put("repairKey", lengthKey)
                        .put("sourceDraftSha256", hash(beforeLength)).put("repairedDraftSha256", hash(draft));
                lengthPreflight.set("before", beforeLengths);
                lengthPreflight.set("after", OutlineWholeEpisodeContract.lengths(draft, tolerance));
                obligations = OutlineWholeEpisodeContract.obligations(review, obligations, beforeLength);
                draftKey = lengthKey;
                continue;
            }
            boolean stylePolish = repairsUsed == MAX_REPAIRS
                    && OutlineWholeEpisodeLocalRepair.styleOnly(draft, review, tolerance);
            if (warnings.isEmpty() || (repairsUsed >= MAX_REPAIRS && !stylePolish)
                    || identityReceipt.path("correctionBlocked").asBoolean())
                return finish(job, episode, tolerance, configuration, identity, originalKey, draft, review,
                        material, history, lengthPreflight, identityReceipt, repairsUsed, warnings);

            // 每类补充仅有一次预算；重放同一模型检查点也不能反复补看/补听。
            if (!windowsRequested && !review.path("lookbacks").isEmpty()) {
                List<Window> windows = new ArrayList<>();
                for (JsonNode window : review.path("lookbacks")) windows.add(new Window(window.path("startSeconds").asDouble(),
                        window.path("endSeconds").asDouble(), window.path("question").asText()));
                require(job, configuration);
                Prepared beforeSupplement = material;
                material = parallel == null ? media.supplement(job, episode, material, windows)
                        : parallel.media(() -> media.supplement(job, episode, beforeSupplement, windows));
                windowsRequested = true;
            }
            if (!audioRequested && review.path("needsAudio").asBoolean()) {
                require(job, configuration);
                Prepared beforeAudio = material;
                material = parallel == null ? audio.supplement(job, episode, material)
                        : parallel.media(() -> audio.supplement(job, episode, beforeAudio));
                audioRequested = true;
            }
            if (!material.sourceSha256().equals(originalMaterial.sourceSha256()))
                throw new BusinessException(409, "补充材料与本集原文件不一致，已保留原稿");
            material = subtitles.writingMaterial(material);
            obligations = OutlineWholeEpisodeContract.obligations(previousReview, obligations, draft);
            boolean local = OutlineWholeEpisodeLocalRepair.eligible(draft, previousReview, tolerance);
            Prepared comparedRepair = comparePriorIdentity(job, episode, material, continuity, identityReceipt);
            JsonNode beforeRepair = draft;
            JsonNode scopedReview = local ? OutlineWholeEpisodeLocalRepair.review(previousReview) : previousReview;
            String repairMessage = local
                    ? OutlineWholeEpisodePrompts.localRepair(title, episode, tolerance, comparedRepair.context(), continuity,
                            draft, scopedReview, obligations)
                    : OutlineWholeEpisodePrompts.identityRepair(title, episode, tolerance, comparedRepair.context(), continuity,
                            draft, previousReview, obligations);
            String repairKey = key("repair", episode, identity, comparedRepair, draft, repairMessage);
            require(job, configuration);
            progress(job, stylePolish ? "第" + episode + "集：完成一轮表达修订并复审"
                    : "第" + episode + "集：修订已发现问题（" + (repairsUsed + 1) + "/" + MAX_REPAIRS + "）");
            if (local) {
                JsonNode saved = models.run(job, repairKey, repairMessage,
                        comparedRepair.inputs(),
                        value -> OutlineWholeEpisodeLocalRepair.checkpoint(value, episode, beforeRepair, scopedReview, tolerance),
                        value -> OutlineWholeEpisodeLocalRepair.replay(value, episode, beforeRepair, scopedReview, tolerance));
                draft = validateDraft(saved.path("draft"), episode, title);
            } else {
                Prepared repairMaterial = material;
                ObjectNode beforeRepairIdentities = identityReceipt;
                JsonNode repairedEnvelope = models.run(job, repairKey, repairMessage,
                        comparedRepair.inputs(),
                        value -> validateRepairIdentity(OutlineWholeEpisodeIdentities.envelopeResponse(OutlineWholeEpisodePriorReferences.expandResponse(value, continuity),
                        continuity, repairMaterial, episode, title, documents), beforeRepairIdentities, beforeRepair, tolerance),
                        value -> validateRepairIdentity(OutlineWholeEpisodeIdentities.envelope(value, continuity, repairMaterial, episode, title, documents), beforeRepairIdentities, beforeRepair, tolerance));
                draft = repairedEnvelope.path("draft");
                identityReceipt = identities.verify(job, episode, material, draft,
                        repairedEnvelope.path("identityCandidates"), continuity, configuration).receipt();
                draft = OutlineWholeEpisodeIdentities.applyVerifiedNames(draft, identityReceipt);
                ObjectNode repairedContext = material.context().deepCopy();
                repairedContext.set("identityVerification", OutlineWholeEpisodeIdentities.modelVerification(identityReceipt));
                ObjectNode updatedUnderstanding = repairedContext.path("episodeUnderstanding").deepCopy();
                updatedUnderstanding.set("characters", draft.path("characters").deepCopy());
                ArrayNode currentNames = updatedUnderstanding.putArray("verifiedNames");
                for (JsonNode decision : identityReceipt.path("decisions")) currentNames.addObject()
                        .put("characterId", decision.path("characterId").asInt())
                        .put("canonicalName", decision.path("canonicalName").asText())
                        .put("status", decision.path("status").asText());
                repairedContext.set("episodeUnderstanding", updatedUnderstanding);
                material = new Prepared(material.key(), repairedContext, material.inputs(), material.sourceSha256(), material.cacheHit());
            }
            repairsUsed++;
            draftKey = repairKey;
        }
        throw new IllegalStateException("整集审校没有终态");
    }

    private JsonNode validateDraft(JsonNode value, int episode, String title) {
        JsonNode checked = OutlineWholeEpisodeContract.draft(value, episode, documents);
        if (!checked.path("title").asText().equals(title)) throw new BusinessException(502, "整集原文剧名与任务不一致");
        return checked;
    }

    private JsonNode validateRepairIdentity(JsonNode envelope, JsonNode beforeIdentities, JsonNode beforeDraft, int tolerance) {
        JsonNode characters = envelope.path("draft").path("characters");
        if (characters.size() != beforeIdentities.path("decisions").size())
            throw new BusinessException(502, "归属修订不能增删人物或迁移人物编号，须保持前置人物对应");
        for (JsonNode decision : beforeIdentities.path("decisions")) {
            int id = decision.path("characterId").asInt();
            JsonNode character = characters.path(id - 1);
            JsonNode candidate = JSON.missingNode();
            for (JsonNode row : envelope.path("identityCandidates"))
                if (row.path("characterId").asInt() == id) candidate = row;
            if (!candidate.path("roleName").asText().equals(decision.path("roleName").asText()))
                throw new BusinessException(502, "归属修订不能交换人物关系称谓，实名升级也须保留原人物编号和角色对应");
            if (character.path("id").asInt() != id)
                throw new BusinessException(502, "归属修订不能重排人物编号");
            if (Set.of("nameplate-confirmed", "subtitle-confirmed", "prior-confirmed").contains(decision.path("status").asText())
                    && !character.path("name").asText().equals(decision.path("canonicalName").asText()))
                throw new BusinessException(502, "归属修订须沿用对应人物已核实名，不能把另一人迁入原编号");
        }
        if (!hasLengthFailure(OutlineWholeEpisodeContract.lengths(beforeDraft, tolerance))
                && hasLengthFailure(OutlineWholeEpisodeContract.lengths(envelope.path("draft"), tolerance)))
            throw new BusinessException(502, "归属修订后正文出现字数越界，必须保留三档在允许范围内；请修订事实时同时保持篇幅");
        return envelope;
    }

    private JsonNode validateUnderstoodDraft(JsonNode value, int episode, String title, JsonNode understanding,
            JsonNode identityReceipt) {
        JsonNode checked = validateDraft(value, episode, title);
        if (checked.path("characters").size() != understanding.path("characters").size())
            throw new BusinessException(502, "写稿必须保留前置核对的人物编号，不能新增或丢失人物");
        List<String> identityWarnings = OutlineWholeEpisodeIdentities.warnings(checked, identityReceipt);
        if (!identityWarnings.isEmpty())
            throw new BusinessException(502, "写稿姓名与前置原字核对不符：" + String.join("；", identityWarnings));
        ObjectNode result = checked.deepCopy();
        ArrayNode notes = result.withArray("notes");
        Set<String> existing = new HashSet<>(); notes.forEach(note -> existing.add(note.asText()));
        for (String question : OutlineWholeEpisodeUnderstanding.unresolvedQuestions(understanding))
            if (existing.add(question)) notes.add(question);
        return result;
    }

    private static boolean hasLengthFailure(JsonNode lengths) {
        for (JsonNode field : lengths) if (!field.path("passed").asBoolean()) return true;
        return false;
    }

    /** 前置步骤只改越界正文，不能靠删除待核备注或改动核心表来掩盖问题。 */
    private JsonNode validateLengthPreflight(JsonNode value, int episode, String title,
            JsonNode original, JsonNode initialLengths, JsonNode identityReceipt, int tolerance) {
        JsonNode checked = validateDraft(value, episode, title);
        if (!checked.path("notes").equals(original.path("notes")))
            throw new BusinessException(502, "姓名与字数校正不能删除或改写未解决备注");
        for (String field : List.of("events", "characters"))
            if (!checked.path(field).equals(original.path(field)))
                throw new BusinessException(502, "前置校正只能按原图凭证改正核心表姓名，不能改动事实");
        for (String field : List.of("summary", "synopsis", "content"))
            if (initialLengths.path(field).path("passed").asBoolean()
                    && !checked.path("episodes").get(0).path(field).equals(original.path("episodes").get(0).path(field)))
                throw new BusinessException(502, "字数校正只能修改程序确认越界的正文栏位");
        if (hasLengthFailure(OutlineWholeEpisodeContract.lengths(checked, tolerance)))
            throw new BusinessException(502, "字数收尾后仍超出模板范围，请按实际净字数修改越界栏位");
        return checked; // 字数合格仍须完整独审，不能据此授予事实通过。
    }

    private JsonNode finish(OutlineJob job, int episode, int tolerance, String configuration, ObjectNode identity,
            String originalKey, JsonNode draft, JsonNode review, Prepared material, ArrayNode history,
            ObjectNode lengthPreflight, ObjectNode identityReceipt, int repairsUsed, List<String> warnings) {
        require(job, configuration);
        ObjectNode result = draft.deepCopy();
        result.put("originalCheckpoint", originalKey).put("executionMode", "whole-episode-v1")
                .put("materialStrategy", "subtitle-first-native-v1");
        ArrayNode qualityWarnings = result.putArray("qualityWarnings"); warnings.forEach(qualityWarnings::add);
        ObjectNode receipt = result.putObject("wholeReviewReceipt").put("version", OutlineWholeEpisodeContract.VERSION)
                .put("episode", episode).put("sourceSha256", material.sourceSha256()).put("mediaKey", material.key())
                .put("configuration", configuration).put("draftSha256", hash(draft)).put("reviewSha256", hash(review))
                .put("passed", warnings.isEmpty()).put("repairRounds", repairsUsed + (lengthPreflight.path("applied").asBoolean() ? 1 : 0))
                .put("contentRepairRounds", repairsUsed).put("lengthRepairRounds", lengthPreflight.path("applied").asBoolean() ? 1 : 0)
                .put("stylePolishUsed", repairsUsed > MAX_REPAIRS)
                .put("effectiveRepairRevision", identity.path("qualityRepairRevision").asInt(0))
                .put("independentRawMaterialReview", true);
        receipt.set("lengthRepair", lengthPreflight.deepCopy());
        receipt.put("understandingSha256", hash(material.context().path("episodeUnderstanding")))
                .put("understandingChecksSha256", hash(review.path("understandingChecks")));
        receipt.set("understanding", material.context().path("episodeUnderstanding").deepCopy());
        receipt.set("understandingChecks", review.path("understandingChecks").deepCopy());
        receipt.set("identities", OutlineWholeEpisodeIdentities.certifiedReceipt(draft, identityReceipt));
        receipt.set("transcription", material.context().path("transcriptionReceipt").deepCopy());
        receipt.set("lengthChecks", OutlineWholeEpisodeContract.lengths(draft, tolerance));
        receipt.put("narrativeProtocol", OutlineWholeEpisodeNarrativeReview.VERSION);
        receipt.set("narrativeChecks", review.path("narrativeChecks").deepCopy());
        receipt.set("stages", history.deepCopy());
        ObjectNode finalIdentity = identity.deepCopy().put("reviewProtocol", OutlineWholeEpisodePrompts.REVIEW_VERSION)
                .put("repairProtocol", OutlineWholeEpisodeLocalRepair.VERSION);
        ObjectNode checkpoint = JSON.objectNode().put("version", OutlineWholeEpisodeContract.VERSION);
        checkpoint.set("identity", finalIdentity); checkpoint.set("result", result.deepCopy());
        checkpoint.set("review", review.deepCopy());
        String reference = job.id() + "/whole-episode-final-" + episode + "-" + hash(finalIdentity) + ".json";
        // 相同输入只允许相同结果，旧稿或不同规则的产物不会被覆盖。
        store.saveMediaCheckpoint(job, () -> {
            JsonNode existing = files.json(reference);
            // Jackson回读可将小LongNode恢复为IntNode；按持久JSON内容比较，不误判节点实现差异。
            if (existing != null && !hash(existing).equals(hash(checkpoint))) throw new BusinessException(409, "整集完成稿检查点发生冲突，已保留先前结果");
            if (existing == null) files.writeJson(reference, checkpoint);
        });
        require(job, configuration);
        return result;
    }

    static ObjectNode continuity(List<JsonNode> parts, int currentEpisode) {
        ObjectNode result = JSON.objectNode();
        ArrayNode verified = result.putArray("previousVerified"), unverified = result.putArray("unverifiedEpisodes");
        ArrayNode characters = result.putArray("knownCharacters");
        List<JsonNode> accepted = new ArrayList<>();
        LinkedHashMap<String, ObjectNode> identities = new LinkedHashMap<>();
        Set<Integer> present = new HashSet<>();
        for (JsonNode part : parts) {
            int episode = part.path("episodes").path(0).path("episode").asInt();
            if (episode < 1 || episode >= currentEpisode || !present.add(episode))
                throw new BusinessException(500, "整集前情包含无效、重复或未来集");
            JsonNode receipt = part.path("wholeReviewReceipt");
            if (receipt.path("version").asText().equals(OutlineWholeEpisodeContract.VERSION)
                    && receipt.path("passed").isBoolean() && receipt.path("passed").asBoolean()
                    && receipt.path("episode").asInt() == episode && receipt.path("independentRawMaterialReview").asBoolean()
                    && receipt.path("draftSha256").asText().equals(hash(contentOnly(part)))
                    && part.path("qualityWarnings").isArray() && part.path("qualityWarnings").isEmpty()
                    && OutlineWholeEpisodeIdentities.certified(part)) {
                accepted.add(part);
                for (JsonNode character : part.path("characters")) {
                    ObjectNode identity = JSON.objectNode().put("lastSeenEpisode", episode)
                            .put("name", character.path("name").asText()).put("identity", character.path("identity").asText())
                            .put("outcome", character.path("outcome").asText()).put("scope", "source-episode-only");
                    boolean confirmedName = false;
                    for (JsonNode decision : receipt.path("identities").path("decisions")) {
                        if (decision.path("characterId").asInt() != character.path("id").asInt()) continue;
                        String status = decision.path("status").asText();
                        confirmedName = Set.of("nameplate-confirmed", "subtitle-confirmed", "prior-confirmed").contains(status)
                                && !OutlineWholeEpisodeIdentities.role(character.path("name").asText());
                        identity.set("identityEvidence", OutlineWholeEpisodeIdentities.continuityEvidence(receipt.path("identities"), decision));
                    }
                    // 实名仅按完全相同原字继承；关系称谓留在原集，不能把不同家庭同称谓当成一人。
                    String identityKey = confirmedName ? "name:" + character.path("name").asText()
                            : "role:" + episode + ":" + character.path("id").asInt();
                    identities.remove(identityKey); identities.put(identityKey, identity);
                }
            } else unverified.add(episode);
        }
        for (JsonNode part : accepted.subList(Math.max(0, accepted.size() - 3), accepted.size())) {
            JsonNode row = part.path("episodes").get(0);
            ObjectNode recent = verified.addObject().put("sourceEpisode", row.path("episode").asInt()).put("summary", row.path("summary").asText())
                    .put("synopsis", row.path("synopsis").asText()).put("receiptDraftSha256", part.path("wholeReviewReceipt").path("draftSha256").asText());
            recent.set("characters", part.path("characters").deepCopy());
            recent.set("events", part.path("events").deepCopy());
        }
        identities.values().stream().skip(Math.max(0, identities.size() - 64)).forEach(characters::add);
        result.put("recentVerifiedWindow", 3).put("characterCandidatesOmitted", Math.max(0, identities.size() - 64));
        for (int episode = 1; episode < currentEpisode; episode++) if (!present.contains(episode)) unverified.add(episode);
        return result;
    }

    private static ObjectNode contentOnly(JsonNode result) {
        ObjectNode content = JSON.objectNode();
        // 顺序与生产 documents.validateResult 的规范序列一致，避免元数据影响正文指纹。
        for (String key : List.of("kind", "title", "episodes", "events", "characters", "notes")) content.set(key, result.path(key));
        return content;
    }

    private ObjectNode identity(OutlineJob job, int episode, int tolerance, String configuration, Prepared material, JsonNode continuity) {
        duration(material, episode);
        if (material.sourceSha256() == null || !material.sourceSha256().matches("[0-9a-f]{64}")
                || material.key() == null || material.key().isBlank()) throw new BusinessException(502, "整集原片身份缺失");
        ObjectNode value = JSON.objectNode().put("rules", OutlineWholeEpisodeContract.VERSION)
                .put("prompts", OutlineWholeEpisodePrompts.VERSION).put("identityRules", OutlineWholeEpisodeIdentities.VERSION)
                .put("repairPolicy", OutlineWholeEpisodeLocalRepair.STYLE_POLISH_VERSION)
                .put("lengthPolicy", OutlineWholeEpisodeLengthPolish.VERSION)
                .put("understandingPolicy", OutlineWholeEpisodeUnderstanding.VERSION)
                .put("narrativeStandard", OutlineNarrativeStandard.fingerprint())
                .put("configuration", configuration)
                .put("episode", episode).put("tolerance", tolerance).put("title", job.payload().path("title").asText())
                .put("sourceSha256", material.sourceSha256()).put("baseMediaKey", material.key());
        if (job.modelId() == null) value.putNull("modelId"); else value.put("modelId", job.modelId().toString());
        if (job.payload().has("wholeEpisodeParallelVersion")) {
            value.put("wholeEpisodeParallelVersion", OutlineWholeEpisodeParallel.VERSION)
                    .put("wholeEpisodeConcurrency", OutlineWholeEpisodeParallel.concurrency(job.payload()));
        }
        int revision = job.payload().path("lengthRevision").asInt(0);
        JsonNode previousReceipt = job.result() == null ? JSON.missingNode()
                : job.result().path("wholeEpisodeReceipts").path(Integer.toString(episode));
        JsonNode previousGate = job.result() == null ? JSON.missingNode()
                : job.result().path("wholeEpisodeDeliveryChecks").path(Integer.toString(episode));
        int effectiveRevision = previousReceipt.path("effectiveRepairRevision").asInt(0);
        if (revision > 0 && (previousReceipt.path("passed").isBoolean() && !previousReceipt.path("passed").asBoolean()
                || previousGate.path("passed").isBoolean() && !previousGate.path("passed").asBoolean()))
            effectiveRevision = Math.max(effectiveRevision, revision);
        if (effectiveRevision > 0) value.put("qualityRepairRevision", effectiveRevision);
        value.set("continuity", continuity.deepCopy());
        return value;
    }

    private Prepared comparePriorIdentity(OutlineJob job, int episode, Prepared material, JsonNode continuity,
            JsonNode identityReceipt) throws IOException {
        var inputs = subtitles.writingInputs(material);
        if (identityReceipt != null) inputs = identities.writingInputs(job, inputs, identityReceipt);
        return priorIdentityEvidence.prepare(job, episode, material, continuity, inputs);
    }

    private static double duration(Prepared material, int episode) {
        JsonNode context = material.context();
        double duration = context.path("durationSeconds").asDouble(Double.NaN);
        if (!context.path("episode").isIntegralNumber() || context.path("episode").asInt() != episode
                || !context.path("durationSeconds").isNumber() || !Double.isFinite(duration) || duration <= 0 || duration > 240)
            throw new BusinessException(502, "整集原片时长或集号不符合合同");
        return duration;
    }

    private String key(String stage, int episode, ObjectNode identity, Prepared material, JsonNode draft, String prompt) {
        ObjectNode value = JSON.objectNode().put("mediaKey", material.key()).put("promptSha256", OutlineWorkflowCheckpoints.fingerprint(prompt));
        ObjectNode stageIdentity = identity.deepCopy();
        if (!stage.equals("repair")) stageIdentity.remove("qualityRepairRevision");
        value.set("identity", stageIdentity); value.set("rawMaterial", material.context());
        if (draft != null) value.set("draft", draft);
        return "whole-" + stage + "-" + episode + "-" + hash(value).substring(0, 40);
    }

    private void progress(OutlineJob job, String message) {
        if (!OutlineWholeEpisodeProgress.publish(job, message)) store.progress(job, message);
    }

    private void require(OutlineJob job, String configuration) {
        OutlineWholeEpisodeProgress.requireOpen(job);
        store.requireRunning(job); models.requireConfiguration(job, configuration);
    }

    private static String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(value.toString()); }
}
