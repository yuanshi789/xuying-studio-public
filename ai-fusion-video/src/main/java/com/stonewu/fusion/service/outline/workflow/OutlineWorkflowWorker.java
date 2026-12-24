package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Chunk;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient.SubtitleLine;
import com.stonewu.fusion.service.outline.OutlineSubtitleFrameProcessor;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import jakarta.annotation.PreDestroy;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.function.Consumer;

/** 单实例按整剧容量调度；数据库租约与检查点使导航、刷新和服务重启不会丢稿。 */
@Component
@RequiredArgsConstructor
@Slf4j
public class OutlineWorkflowWorker {
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkflowDocuments documents;
    private final OutlineWorkflowModelRunner models;
    private final OutlineEvidenceParallelism parallelism;
    private final OutlineWorkflowLengthRepair lengthRepair;
    private final OutlineVideoEvidenceProcessor evidenceProcessor;
    private final OutlineWorkbookProcessor workbooks;
    private final MediaStorageService storage;
    private final ProjectService projects;
    private final ObjectMapper mapper;
    private final OutlineWorkflowCancellation cancellation;
    private final OutlineEpisodePipeline episodePipeline;
    private final OutlineWorkflowQuality quality;
    private final OutlineSubtitleClient subtitles;
    private final OutlineSubtitleFrameProcessor subtitleFrames;
    private final OutlineActionGapReview actionGaps;
    private final OutlineEpisodeConcurrency episodeConcurrency;
    @Autowired
    private OutlineWholeEpisodeWorkflow wholeEpisodes;
    @Autowired
    private OutlineCodexEngine codex;
    @Autowired
    private OutlineWorkbookDelivery workbookDelivery;
    @Autowired
    private OutlineReplacementWorkflow replacementWorkflow;
    @Autowired
    private OutlineProjectVideoExtraction projectVideoExtraction;
    @Autowired
    private OutlineWorkflowCapacity capacity;
    private final ExecutorService executor = Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("outline-workflow-", 0).factory());
    private final Map<String, OutlineJob> active = new ConcurrentHashMap<>();
    private volatile boolean closing;

    @Scheduled(fixedDelay = 5000, initialDelay = 10000)
    public synchronized void dispatch() {
        if (closing) return;
        store.recoverExpired();
        // Quality-gate results are retried by the server. Users should receive
        // a final workbook or an explicit automatic failure, never a mapping
        // form that requires manual confirmation to continue.
        store.requeueAutomaticReviews();
        // A terminal transport/runner failure is also resumable when the
        // immutable request and quiescent checkpoint are still present. The
        // store applies the allow-list, cooldown and three-attempt bound;
        // safety/input/authentication/user-stop failures remain terminal.
        store.requeueAutomaticFailures();
        for (String kind : List.of("original", "replacement")) {
            while (activeCount(kind) < capacity.forKind(kind)) {
                // Exclude local jobs even if a delayed heartbeat caused their lease to expire.
                // Their old cancellation scope must leave before a new lease can run here.
                OutlineJob job = store.claim(kind, Set.copyOf(active.keySet()));
                if (job == null) break;
                if (active.putIfAbsent(job.id(), job) != null) break;
                executor.execute(() -> run(job));
            }
        }
    }

    private int activeCount(String kind) {
        int count = 0;
        for (OutlineJob job : active.values()) if (job.kind().equals(kind)) count++;
        return count;
    }

    private void run(OutlineJob job) {
        try (var scope = cancellation.enter(job)) { execute(job); }
        catch (Exception exception) {
            // 服务退出只放弃本地轮询，保留远端任务与租约，由新实例自动接管。
            // Thread.sleep 被中断会清除中断位，不能仅靠 isInterrupted 判断。
            if (closing) return;
            String error = exception instanceof BusinessException ? exception.getMessage() : "后台处理失败，已完成阶段已保存，请重试";
            log.warn("Outline workflow failed [job={}, error={}]", job.id(), error);
            try {
                store.progress(job, "正在结束异常阶段的在途处理，已完成内容会保留");
                if (closing) return;
                cancellation.quiesceForFailure(job);
                if (closing) return;
                OutlineJob current = store.get(job.id());
                store.finish(job, "failed", error, current.result(), current.mapping(), current.fileUrl());
            }
            catch (RuntimeException leaseLost) { log.warn("Outline worker no longer owns job {}", job.id()); }
        } finally { active.remove(job.id(), job); }
    }

    @Scheduled(fixedDelay = 20000, initialDelay = 20000)
    public void heartbeat() {
        if (closing) return;
        for (OutlineJob job : active.values()) {
            try { store.heartbeat(job); }
            catch (RuntimeException failure) {
                log.warn("Outline heartbeat failed [job={}, failure={}]", job.id(), OutlineWorkflowModelRunner.safeFailureSummary(failure));
            }
        }
    }

    void execute(OutlineJob job) throws Exception {
        store.requireRunning(job);
        if (!projects.canAccessProject(job.projectId(), job.userId())) throw new BusinessException(403, "任务提交用户已无权访问项目");
        boolean codexTask = OutlineCodexClient.enabled(job)
                && OutlineCodexNativeVideoProfile.isRunnableNative(job.payload());
        boolean projectReplacement = OutlineProjectReplacement.enabled(job);
        boolean projectVideoTask = OutlineProjectVideoExtraction.enabled(job);
        if (projectVideoTask && projectVideoExtraction == null)
            throw new BusinessException(503, "当前环境未启用项目视频提取");
        if (codexTask && "original".equals(job.kind()) && projectVideoExtraction != null && projectVideoExtraction.enabledForEnvironment())
            throw new BusinessException(409, "当前提取模式不能接续其他引擎的原稿任务");
        if (!codexTask && !projectReplacement && !projectVideoTask)
            throw new BusinessException(409, "历史旧执行器已停用，任务仅可查看；请新建原生 Codex 工作流任务");
        if (codexTask && job.kind().equals("original") && workbookDelivery.resume(job)) return;
        JsonNode result = projectReplacement ? replacementWorkflow.replace(job)
                : projectVideoTask ? projectVideoExtraction.extract(job)
                : codex.execute(job);
        if (result == null) return; // 映射或整集质量门禁已进入 needs_review，尚不能交付。
        if (requiresLegacyReplacementGate(codexTask, job.kind(), result)) {
            replacementWorkflow.needsReview(job, result, store.get(job.id()).mapping());
            return;
        }
        String title = job.payload().path("title").asText();
        if (!codexTask && !title.isBlank()) ((ObjectNode) result).put("title", title);
        // 新引擎已按自己的完整交付凭证核验；不能用旧流程诊断字段改写审核后正文。
        List<String> warnings = codexTask ? new ArrayList<>() : lengthWarnings(result, job.payload().path("tolerancePercent").asInt(10));
        if (!codexTask) warnings.addAll(qualityWarnings(result));
        if ((projectReplacement || projectVideoTask) && !warnings.isEmpty()) {
            if (projectVideoTask) {
                // A real model can produce a structurally valid draft with a factual or
                // narrative warning. Keep it visible for retry/manual review instead of
                // discarding the result as a transport failure; no Excel is delivered.
                ((ObjectNode) result).put("rejectedReviewRevision", job.payload().path("lengthRevision").asInt(0));
                store.finish(job, "failed", String.join("；", warnings), result, null, null);
            } else {
                store.finish(job, "failed", String.join("；", warnings), result, store.get(job.id()).mapping(), null);
            }
            return;
        }
        warnings.forEach(((ObjectNode) result).withArray("notes")::add);
        if (job.kind().equals("original") && job.payload().path("executionMode").asText().equals("whole-episode-v1")
                && !warnings.isEmpty()) {
            ((ObjectNode) result).put("deliveryGateVersion", OutlineWholeEpisodeDeliveryGate.VERSION).put("deliveryStage", "core-review");
            finishWholeNeedsReview(job, result, warnings);
            return;
        }
        store.requireRunning(job);
        if (job.kind().equals("original") && codexTask) {
            workbookDelivery.freezeAndDeliver(job, result);
            return;
        }
        String template = job.payload().path("template").asText();
        if (projectVideoTask) files.reusableTemplate(job.id(), template);
        store.progress(job, "正在按模板保存Excel");
        byte[] bytes = workbooks.export(files.read(template), documents.toExport(result));
        store.requireRunning(job);
        String url = storage.storeBytes(bytes, "outline/" + job.userId() + "/" + job.projectId() + "/workflow/results", "xlsx");
        if ((projectVideoTask || projectReplacement) && (url == null || url.isBlank()))
            throw new BusinessException(500, (projectVideoTask ? "原文" : "替换") + "大纲未保存成功，请重试");
        JsonNode mapping = projectVideoTask ? null : store.get(job.id()).mapping();
        store.finish(job, warnings.isEmpty() ? "completed" : "needs_review", warnings.isEmpty() ? null : String.join("；", warnings), result, mapping, url);
    }

    /**
     * Codex replacement results carry their own immutable delivery receipt and
     * are validated by OutlineCodexDeliveryGate.  Applying the legacy receipt
     * check again would reject a valid Codex result because that contract does
     * not include replacementReviewReceipt.
     */
    static boolean requiresLegacyReplacementGate(boolean codexTask, String kind, JsonNode result) {
        return !codexTask && "replacement".equals(kind) && !OutlineReplacementQuality.passed(result, true);
    }

    private JsonNode extract(OutlineJob job) throws Exception {
        List<Integer> episodes = OutlineWorkflowApplication.integerList(job.payload().path("expectedEpisodes"));
        int revision = job.payload().path("revision").asInt(0);
        int tolerance = job.payload().path("tolerancePercent").asInt(10);
        String configuration = models.configurationFingerprint(job);
        models.bindConfiguration(job, configuration);
        try {
            String mode = job.payload().path("executionMode").asText();
            if (mode.equals("whole-episode-v1")) {
                if (!job.payload().path("materialStrategy").asText().equals("subtitle-first-native-v1"))
                    throw new BusinessException(409, "本任务的整集原图策略版本不受支持，原文件已保留");
                List<JsonNode> parts = wholeEpisodes.extract(job, episodes, tolerance, configuration);
                var delivery = OutlineWholeEpisodeDeliveryGate.inspect(parts, episodes, tolerance, configuration);
                if (!delivery.passed()) {
                    models.requireConfiguration(job, configuration);
                    finishWholeNeedsReview(job, OutlineWholeEpisodeDeliveryGate.pending(job, parts, delivery), delivery.warnings());
                    return null;
                }
                JsonNode result = parts.size() == 1 ? parts.getFirst()
                        : consolidate(job, parts, episodes, "original", revision);
                ((ObjectNode) result).put("executionMode", mode).put("materialStrategy", "subtitle-first-native-v1")
                        .put("rulesVersion", OutlineWholeEpisodePrompts.VERSION)
                        .put("qualityRules", OutlineWholeEpisodeContract.VERSION);
                ObjectNode receipts = ((ObjectNode) result).putObject("wholeEpisodeReceipts");
                for (JsonNode part : parts)
                    receipts.set(part.path("episodes").get(0).path("episode").asText(), part.path("wholeReviewReceipt"));
                ((ObjectNode) result).put("deliveryGateVersion", OutlineWholeEpisodeDeliveryGate.VERSION)
                        .set("wholeEpisodeDeliveryChecks", delivery.episodeChecks().deepCopy());
                // 汇总不能引入未核实名，也不能把逐集已纠正的旧错名重新写回核心表。
                Set<String> existingWarnings = new TreeSet<>(qualityWarnings(result));
                for (String warning : OutlineWholeEpisodeIdentities.consolidatedWarnings(result, parts))
                    if (existingWarnings.add(warning)) ((ObjectNode) result).withArray("qualityWarnings").add(warning);
                models.requireConfiguration(job, configuration);
                return result;
            }
            if (!mode.isEmpty()) throw new BusinessException(409, "本任务的提取流程版本不受支持，原文件已保留");
            return extractWithConfiguration(job, episodes, revision, tolerance, configuration);
        } finally {
            models.releaseConfiguration(job, configuration);
        }
    }

    private void finishWholeNeedsReview(OutlineJob job, JsonNode result, List<String> warnings) {
        OutlineJob current = store.get(job.id());
        // 原文件不删除；旧下载地址仅作为历史档案，不能继续作为本次未通过稿件的下载结果。
        Set<String> previousUrls = new TreeSet<>();
        if (current.result() != null) for (JsonNode url : current.result().path("previousFileUrls"))
            if (url.isTextual() && !url.asText().isBlank()) previousUrls.add(url.asText());
        if (current.fileUrl() != null && !current.fileUrl().isBlank()) previousUrls.add(current.fileUrl());
        if (!previousUrls.isEmpty()) previousUrls.forEach(((ObjectNode) result).putArray("previousFileUrls")::add);
        store.finish(job, "needs_review", String.join("；", warnings), result, current.mapping(), null);
    }

    private JsonNode extractWithConfiguration(OutlineJob job, List<Integer> episodes, int revision, int tolerance,
            String configuration) throws Exception {
        List<JsonNode> extracted = new ArrayList<>();
        List<JsonNode> verifiedHistory = new ArrayList<>();
        List<Integer> unverifiedHistory = new ArrayList<>();
        var identityReferences = new OutlineIdentityReferences();
        Map<Integer, List<Frame>> preparedFrames = new ConcurrentHashMap<>();
        try (var mediaPipeline = episodePipeline.open(job,
                (episode, gate, progress) -> prepareMedia(job, episode, episodes.size(), gate, progress));
             var pipeline = new OutlineEpisodePreparationQueue<>(job, episodes, episodeConcurrency.episodes(), cancellation,
                     mediaPipeline::stopSubmissions,
                     (episode, gate, progress) -> {
                 int index = episodes.indexOf(episode);
                 if (index == 0) synchronized (gate) {
                     gate.requireOpen();
                     mediaPipeline.prefetch(episode);
                 }
                 gate.requireOpen();
                 PreparedMedia media = mediaPipeline.await(episode, progress);
                 synchronized (gate) {
                     gate.requireOpen();
                     if (index + 1 < episodes.size()) mediaPipeline.prefetch(episodes.get(index + 1));
                 }
                 return prepareEpisode(job, episode, episodes.size(), media, gate, progress, preparedFrames, configuration);
             })) {
            try {
                Runnable stopSubmissions = () -> {
                    // 写作失败时生产者可能正等媒体；先同时关闭两层阶段入口，再由资源关闭排空真实工作。
                    pipeline.stopSubmissions();
                    models.abortSubmissions(job);
                };
                int windowSize = episodeConcurrency.episodes();
                for (int offset = 0; offset < episodes.size(); offset += windowSize) {
                    List<EpisodeDraft> drafts;
                    try (var batch = new OutlineEpisodeBatch<EpisodeDraft>(job, windowSize, cancellation,
                            stopSubmissions)) {
                        for (int index = offset; index < Math.min(episodes.size(), offset + windowSize); index++) {
                            int episode = episodes.get(index);
                            store.requireRunning(job);
                            store.progress(job, "准备第" + episode + "/" + episodes.size() + "集；已就绪剧集同时写作和审校");
                            ObjectNode raw = pipeline.await(episode, message -> store.progress(job, message));
                            List<Frame> frames = preparedFrames.remove(episode);
                            if (frames == null) throw new IllegalStateException("Prepared episode has no frame registry");
                            EpisodeInput input = new EpisodeInput(episode, raw, frames);
                            EpisodeDependencies dependencies = dependencies(episode, verifiedHistory, unverifiedHistory,
                                    identityReferences, batch.completedSuccessfully());
                            batch.submit(episode, () -> renderEpisode(job, input, dependencies, configuration,
                                    revision, tolerance, null));
                        }
                        drafts = batch.await(message -> store.progress(job, message));
                    }
                    // 每轮只读冻结的已核实状态；更新影响后续集时重走原画面对照和完整审校，不将未复核初稿导出。
                    for (int round = 0; round < drafts.size(); round++) {
                        List<EpisodeDraft> frozen = List.copyOf(drafts);
                        List<Integer> changed = new ArrayList<>();
                        List<EpisodeDraft> replacements;
                        try (var batch = new OutlineEpisodeBatch<EpisodeDraft>(job, windowSize, cancellation,
                                stopSubmissions)) {
                            for (int index = 0; index < frozen.size(); index++) {
                                EpisodeDraft previous = frozen.get(index);
                                EpisodeDependencies dependencies = dependencies(previous.input().episode(), verifiedHistory,
                                        unverifiedHistory, identityReferences, frozen.subList(0, index));
                                if (previous.dependencies().equals(dependencies.fingerprint())) continue;
                                changed.add(index);
                                batch.submit(previous.input().episode(), () -> renderEpisode(job, previous.input(), dependencies,
                                        configuration, revision, tolerance, previous));
                            }
                            replacements = batch.await(message -> store.progress(job, "核对跨集人物与剧情衔接：" + message));
                        }
                        if (changed.isEmpty()) break;
                        drafts = new ArrayList<>(frozen);
                        for (int index = 0; index < changed.size(); index++) drafts.set(changed.get(index), replacements.get(index));
                    }
                    // 依赖只指向更早集号，窗口内至多N轮应收敛；异常时保留模型检查点，绝不接受陈旧依赖。
                    for (int index = 0; index < drafts.size(); index++) {
                        EpisodeDraft draft = drafts.get(index);
                        EpisodeDependencies expected = dependencies(draft.input().episode(), verifiedHistory, unverifiedHistory,
                                identityReferences, drafts.subList(0, index));
                        if (!draft.dependencies().equals(expected.fingerprint()))
                            throw new BusinessException(502, "跨集剧情状态尚未稳定，已保留检查点，不能导出未复核稿件");
                    }
                    var results = new OutlineEpisodeResults(files, store, documents);
                    for (EpisodeDraft draft : drafts) {
                        models.requireConfiguration(job, configuration);
                        JsonNode completed = draft.reused() ? draft.result() : results.save(job,
                                OutlineEpisodeResults.identity(job, draft.input().episode(), draft.originalKey(), configuration),
                                draft.result(), draft.reviewReceipt());
                        extracted.add(withIdentityEvidence(completed, draft.material(), draft.input().episode()));
                        if (draft.state() == null) unverifiedHistory.add(draft.input().episode());
                        else {
                            verifiedHistory.add(draft.state().resultForContext());
                            identityReferences.addCompleted(draft.input().episode(), draft.state().resultForContext(),
                                    draft.state().materialForIdentity(), draft.input().frames());
                        }
                        store.progress(job, "已完成并核对" + extracted.size() + "/" + episodes.size() + "集大纲");
                    }
                }
            } catch (Exception failure) {
                reportFailureCleanup(job, failure);
                throw failure;
            }
        } catch (Exception | Error failure) {
            models.abortSubmissions(job);
            throw failure;
        }
        JsonNode result = consolidate(job, extracted, episodes, "original", revision);
        models.requireConfiguration(job, configuration);
        return result;
    }

    private void reportFailureCleanup(OutlineJob job, Exception failure) {
        if (Thread.currentThread().isInterrupted() || failure instanceof CancellationException) return;
        try {
            store.progress(job, "正在结束异常阶段的在途处理，已完成内容会保留");
        } catch (RuntimeException progressFailure) {
            if (progressFailure != failure) failure.addSuppressed(progressFailure);
        }
    }

    private EpisodeDependencies dependencies(int episode, List<JsonNode> history, List<Integer> unverified,
            OutlineIdentityReferences references, List<EpisodeDraft> preceding) {
        List<JsonNode> contextSources = new ArrayList<>(history);
        List<Integer> unresolved = new ArrayList<>(unverified);
        OutlineIdentityReferences branch = references.copy();
        for (EpisodeDraft prior : preceding) {
            if (prior.input().episode() >= episode) throw new IllegalArgumentException("不能使用当前或未来集作为前情");
            if (prior.state() == null) unresolved.add(prior.input().episode());
            else {
                contextSources.add(prior.state().resultForContext());
                branch.addCompleted(prior.input().episode(), prior.state().resultForContext(),
                        prior.state().materialForIdentity(), prior.input().frames());
            }
        }
        ObjectNode context = (ObjectNode) OutlineWorkflowContinuity.context(contextSources, episode);
        context.set("unverifiedPrecedingEpisodes", mapper.valueToTree(unresolved));
        ObjectNode identity = mapper.createObjectNode().put("rules", "ordered-verified-window-v1");
        identity.set("context", context);
        identity.set("references", mapper.valueToTree(branch.referencesBefore(episode)));
        identity.put("candidateNamesBefore", branch.candidateNamesBefore(episode));
        return new EpisodeDependencies(context, branch, OutlineWorkflowCheckpoints.fingerprint(identity.toString()));
    }

    private EpisodeDraft renderEpisode(OutlineJob job, EpisodeInput input, EpisodeDependencies dependencies,
            String configuration, int revision, int tolerance, EpisodeDraft previous) throws Exception {
        store.requireRunning(job);
        int episode = input.episode();
        ObjectNode material = input.raw().deepCopy();
        material.put("episode", episode);
        material.set("previousContext", dependencies.context().deepCopy());
        completeVisualContinuity(job, episode, material, dependencies.references(), configuration);
        material = actionGaps.supplement(job, episode, material, configuration, input.frames());
        ObjectNode settings = mapper.createObjectNode().put("tolerancePercent", tolerance)
                .put("title", job.payload().path("title").asText()).put("configuration", configuration)
                .put("writingStyleFingerprint", OutlineWritingStyle.fingerprint())
                .put("generationRules", OutlineWorkflowCheckpoints.GENERATION_RULES_VERSION)
                .put("dependencyRules", "ordered-verified-window-v1");
        String originalKey = OutlineWorkflowCheckpoints.key("original-" + episode + "-v" + revision, settings, material);
        var results = new OutlineEpisodeResults(files, store, documents);
        var reviews = new OutlineEpisodeReviewCheckpoints(files, store, documents);
        OutlineEpisodeResults.Saved saved = results.load(job, OutlineEpisodeResults.identity(job, episode, originalKey, configuration));
        JsonNode draft;
        OutlineWorkflowQuality.ReviewOutcome reviewed;
        JsonNode reviewMaterial = material;
        boolean reused = saved != null && saved.reusable();
        if (reused) {
            reviewed = saved.reviewReceipt() != null ? reviews.restored(saved.reviewReceipt(), saved.result(), material)
                    : reviews.review(job, originalKey + "-saved-facts", saved.result(), material,
                            () -> quality.verifySavedFacts(job, originalKey, saved.result(), reviewMaterial));
            reused = reviewed.draft().equals(saved.result());
        } else if (previous != null) {
            store.progress(job, "根据已核实前情复核第" + episode + "集人物、事实与表达");
            String reviewKey = originalKey + "-context-" + OutlineWorkflowCheckpoints.fingerprint(previous.result().toString());
            reviewed = reviews.review(job, reviewKey, previous.result(), material,
                    () -> quality.recheckContext(job, reviewKey, previous.result(), reviewMaterial));
        } else {
            store.progress(job, "整理第" + episode + "集原文大纲并独立审校");
            draft = saved == null || saved.resumeOriginalReview() ? models.run(job, originalKey,
                    OutlineWorkflowPrompts.extract(episode, tolerance, material), List.of(),
                    value -> documents.validateResult(value, List.of(episode), "original")) : saved.result();
            reviewed = reviews.review(job, originalKey, draft, material,
                    () -> quality.reviewDetailed(job, originalKey, draft, reviewMaterial));
        }
        ObjectNode completed = reviewed.draft().deepCopy();
        completed.put("originalCheckpoint", originalKey).put("dependencyFingerprint", dependencies.fingerprint());
        completed.put("generationCheckpoint", previous == null ? originalKey
                : previous.result().path("generationCheckpoint").asText(previous.originalKey()));
        OutlineVerifiedEpisodeState state = null;
        boolean factsPassed = true;
        for (JsonNode issue : reviewed.factualReview().path("issues")) {
            if (!Set.of("repeated_background", "audit_language", "fragmented_narrative").contains(issue.path("code").asText()))
                factsPassed = false;
        }
        if (factsPassed) {
            state = OutlineVerifiedEpisodeState.capture(episode, completed, material, reviewed.factualReview());
            completed.put("verifiedStateFingerprint", state.fingerprint());
        }
        if (!dependencies.context().path("unverifiedPrecedingEpisodes").isEmpty()) {
            String warning = "第" + episode + "集之前仍有剧情事实待核实，未将其作为已确认人物和前情："
                    + dependencies.context().path("unverifiedPrecedingEpisodes");
            if (!qualityWarnings(completed).contains(warning)) completed.withArray("qualityWarnings").add(warning);
        }
        models.requireConfiguration(job, configuration);
        return new EpisodeDraft(input, material, dependencies.fingerprint(), originalKey, completed, state,
                OutlineEpisodeReviewCheckpoints.receipt(new OutlineWorkflowQuality.ReviewOutcome(completed,
                        reviewed.factualReview()), material), reused);
    }

    private record EpisodeInput(int episode, ObjectNode raw, List<Frame> frames) {
        private EpisodeInput { raw = raw.deepCopy(); frames = List.copyOf(frames); }
    }
    private record EpisodeDependencies(ObjectNode context, OutlineIdentityReferences references, String fingerprint) { }
    private record EpisodeDraft(EpisodeInput input, ObjectNode material, String dependencies, String originalKey,
            JsonNode result, OutlineVerifiedEpisodeState state, JsonNode reviewReceipt, boolean reused) { }

    static JsonNode withIdentityEvidence(JsonNode completed, JsonNode material, int episode) {
        ObjectNode working = completed.deepCopy();
        JsonNode coverage = material.get("coverageWarnings");
        if (coverage != null) {
            if (!coverage.isArray()) throw new BusinessException(502, "镜头覆盖问题必须是列表");
            ArrayNode warnings = working.withArray("qualityWarnings");
            Set<String> existing = new TreeSet<>(qualityWarnings(working));
            for (JsonNode warning : coverage) {
                if (!warning.isTextual() || warning.asText().isBlank())
                    throw new BusinessException(502, "镜头覆盖问题必须是非空文字");
                String text = "第" + episode + "集画面覆盖：" + warning.asText();
                if (existing.add(text)) warnings.add(text);
            }
        }
        ArrayNode evidence = working.putArray("identityEvidence");
        for (JsonNode chunk : material.path("evidence")) {
            if (chunk.path("chunkIndex").asInt(-1) != 0) continue;
            validateEvidence(chunk, episode, 0, 0, material.path("durationSeconds").asDouble());
            if (chunk.path("identities").isEmpty()) continue;
            ArrayNode identities = evidence.addObject().put("sourceEpisode", episode).put("chunkIndex", 0)
                    .putArray("identities");
            for (JsonNode identity : chunk.path("identities"))
                identities.add(((ObjectNode) identity.deepCopy()).retain("label", "name", "relationship", "basis"));
        }
        return working;
    }

    private PreparedMedia prepareMedia(OutlineJob job, int episode, int total,
            OutlineEvidenceParallelism.SubmissionGate gate, Consumer<String> progress) throws Exception {
        gate.requireOpen();
        store.requireRunning(job);
        JsonNode video = job.payload().path("videos").path(Integer.toString(episode));
        long phaseStarted = System.nanoTime();
        String checkpoint = job.id() + "/evidence-" + episode + ".json";
        JsonNode storedEvidence = files.json(checkpoint);
        String subtitleCheckpoint = job.id() + "/subtitles-" + episode + "-" + OutlineSubtitleClient.CACHE_VERSION + ".json";
        JsonNode storedSubtitles = files.json(subtitleCheckpoint);
        progress.accept("第" + episode + "集：" + (storedEvidence == null
                ? storedSubtitles == null ? "提取画面与语音，同时识别字幕" : "提取画面与语音"
                : "读取已保存的画面与语音"));
        try (var concurrent = storedEvidence == null && storedSubtitles == null
                ? new OutlineConcurrentSubtitles(job, files.path(video.path("path").asText()), subtitles, cancellation) : null) {
            OutlineVideoEvidenceRespVO evidence;
            if (storedEvidence == null) {
                evidence = evidenceProcessor.prepare(files.path(video.path("path").asText()),
                        video.path("name").asText(), video.path("url").asText(null), job.userId(), job.projectId());
                OutlineVideoEvidenceRespVO prepared = evidence;
                store.saveMediaCheckpoint(job, () -> files.writeJson(checkpoint, prepared));
            } else evidence = mapper.treeToValue(storedEvidence, OutlineVideoEvidenceRespVO.class);
            logMediaPhase(job, episode, "audio-and-frames", phaseStarted, storedEvidence != null);
            gate.requireOpen();
            phaseStarted = System.nanoTime();
            progress.accept("第" + episode + "集："
                    + (storedSubtitles == null ? "识别画面字幕" : "读取并校验已保存的字幕"));
            OutlineSubtitleClient.Transcript rawSubtitleTranscript;
            if (storedSubtitles == null) {
                rawSubtitleTranscript = concurrent == null
                        ? subtitles.read(files.path(video.path("path").asText()), evidence.durationSeconds())
                        : concurrent.await(subtitles, evidence.durationSeconds());
                OutlineSubtitleClient.Transcript prepared = rawSubtitleTranscript;
                store.saveMediaCheckpoint(job, () -> files.writeJson(subtitleCheckpoint, prepared));
            } else rawSubtitleTranscript = subtitles.readCheckpoint(storedSubtitles, evidence.durationSeconds());
            // 当前采样规则使用独立路径；旧版本文件保留，不能当作当前识别缓存复用。
            final OutlineSubtitleClient.Transcript subtitleTranscript = subtitles.validate(rawSubtitleTranscript, evidence.durationSeconds());
            if (concurrent == null) logMediaPhase(job, episode, "subtitle-ocr", phaseStarted, storedSubtitles != null);
            else log.info("Outline media phase completed [job={}, episode={}, phase=subtitle-ocr, elapsedMs={}, cacheHit=false, overlapsAudio=true]",
                    job.id(), episode, concurrent.elapsedMs());
            gate.requireOpen();
            phaseStarted = System.nanoTime();
            String framesCheckpoint = job.id() + "/subtitle-frames-" + episode + "-" + OutlineSubtitleClient.CACHE_VERSION + "-"
                    + OutlineSubtitleFrameProcessor.RULES_VERSION + ".json";
            JsonNode storedFrames = files.json(framesCheckpoint);
            progress.accept("第" + episode + "集："
                    + (storedFrames == null ? "检查并补充字幕画面" : "读取已保存的补充画面"));
            List<Frame> supplemental;
            if (storedFrames == null) {
                supplemental = subtitleFrames.prepare(files.path(video.path("path").asText()), evidence,
                        subtitleTranscript.segments(), job.userId(), job.projectId());
                List<Frame> prepared = supplemental;
                store.saveMediaCheckpoint(job, () -> files.writeJson(framesCheckpoint, prepared));
            } else supplemental = mapper.convertValue(storedFrames,
                    mapper.getTypeFactory().constructCollectionType(List.class, Frame.class));
            logMediaPhase(job, episode, "subtitle-frames", phaseStarted, storedFrames != null);
            gate.requireOpen();
            return new PreparedMedia(evidence, subtitleTranscript, List.copyOf(supplemental));
        }
    }

    private ObjectNode prepareEpisode(OutlineJob job, int episode, int total, PreparedMedia media,
            OutlineEvidenceParallelism.SubmissionGate gate, Consumer<String> progress,
            Map<Integer, List<Frame>> preparedFrames, String configuration) {
        gate.requireOpen();
        store.requireRunning(job);
        OutlineVideoEvidenceRespVO evidence = media.evidence();
        OutlineSubtitleClient.Transcript subtitleTranscript = media.subtitles();
        List<Frame> supplemental = media.supplemental();
        List<Chunk> allChunks = new ArrayList<>(evidence.chunks());
        allChunks.addAll(subtitleChunks(evidence, supplemental));
        progress.accept("并行提取第" + episode + "/" + total + "集画面与字幕证据（已完成0/" + allChunks.size() + "）");
        List<JsonNode> orderedFacts = parallelism.map(allChunks, chunk -> {
            try (var scope = cancellation.enter(job)) {
                return extractChunk(job, episode, evidence, chunk, subtitleTranscript.segments(), configuration);
            }
        }, count -> progress.accept("并行提取第" + episode + "/" + total
                + "集画面与字幕证据（已完成" + count + "/" + allChunks.size() + "）"), gate);
        ArrayNode facts = mapper.createArrayNode().addAll(orderedFacts);
        ObjectNode material = mapper.createObjectNode().put("fileName", evidence.fileName()).put("durationSeconds", evidence.durationSeconds())
                .put("hasAudio", evidence.hasAudio()).put("sampleIntervalSeconds", evidence.sampleIntervalSeconds());
        material.set("segments", mapper.valueToTree(evidence.segments()));
        material.set("subtitles", mapper.valueToTree(subtitleTranscript.segments()));
        material.put("subtitleRecognitionVersion", subtitleTranscript.recognitionVersion());
        material.put("subtitleSampleIntervalSeconds", subtitleTranscript.sampleIntervalSeconds());
        material.set("warnings", mapper.valueToTree(evidence.warnings()));
        material.set("evidence", facts);
        List<Frame> availableFrames = new ArrayList<>(OutlineEpisodeVisualContinuity.orderedFrames(evidence));
        availableFrames.addAll(supplemental);
        preparedFrames.put(episode, List.copyOf(availableFrames));
        return material;
    }

    private record PreparedMedia(OutlineVideoEvidenceRespVO evidence, OutlineSubtitleClient.Transcript subtitles,
                                 List<Frame> supplemental) { }

    private void logMediaPhase(OutlineJob job, int episode, String phase, long started, boolean cached) {
        log.info("Outline media phase completed [job={}, episode={}, phase={}, elapsedMs={}, cacheHit={}]",
                job.id(), episode, phase, (System.nanoTime() - started) / 1_000_000, cached);
    }

    private void completeVisualContinuity(OutlineJob job, int episode, ObjectNode material,
            OutlineIdentityReferences references, String configuration) throws IOException {
        var evidence = mapper.treeToValue(files.json(job.id() + "/evidence-" + episode + ".json"),
                OutlineVideoEvidenceRespVO.class);
        var continuityFrames = OutlineEpisodeVisualContinuity.orderedFrames(evidence);
        if (!continuityFrames.isEmpty()) {
            store.requireRunning(job);
            store.progress(job, "对照第" + episode + "集跨段画面与人物关系");
            material.put("historicalNameCandidates", references.candidateNamesBefore(episode));
            var request = OutlineEpisodeVisualContinuity.request(episode, material, continuityFrames,
                    references.referencesBefore(episode));
            String key = OutlineWorkflowCheckpoints.key("visual-continuity-" + episode,
                    mapper.createObjectNode().put("requestKey", request.key()).put("configuration", configuration));
            JsonNode continuity = models.run(job, key,
                    OutlineWorkflowPrompts.visualContinuity(episode, request.context()), request.inputs(),
                    value -> OutlineVisualIdentityAnchors.validate(
                            validateEvidence(value, episode, 0, 0, evidence.durationSeconds()), continuityFrames));
            store.requireRunning(job);
            material.withArray("evidence").add(continuity);
        }
    }

    static List<Chunk> subtitleChunks(OutlineVideoEvidenceRespVO evidence, List<Frame> frames) {
        List<Chunk> chunks = new ArrayList<>();
        for (int index = 0; index < frames.size(); index += 8) {
            List<Frame> group = List.copyOf(frames.subList(index, Math.min(index + 8, frames.size())));
            double start = Math.max(0, group.getFirst().timestampSeconds() - 2);
            double end = Math.min(evidence.durationSeconds(), group.getLast().timestampSeconds() + 2);
            var speech = evidence.segments().stream().filter(s -> s.start() < end && s.end() >= start).toList();
            chunks.add(new Chunk(1000 + chunks.size(), start, end, group, speech));
        }
        return List.copyOf(chunks);
    }

    private JsonNode extractChunk(OutlineJob job, int episode, OutlineVideoEvidenceRespVO evidence, Chunk chunk,
            List<SubtitleLine> subtitleSegments, String configuration) {
        ObjectNode context = mapper.createObjectNode().put("chunkIndex", chunk.index()).put("chunkCount", evidence.chunks().size())
                .put("startSeconds", chunk.startSeconds()).put("endSeconds", chunk.endSeconds())
                .put("hasAudio", evidence.hasAudio()).put("sampleIntervalSeconds", evidence.sampleIntervalSeconds())
                .put("subtitleRecognitionVersion", OutlineSubtitleClient.RECOGNITION_VERSION);
        context.set("segments", mapper.valueToTree(chunk.segments())); context.set("warnings", mapper.valueToTree(evidence.warnings()));
        if (chunk.index() >= 1000) {
            context.remove("chunkCount");
            context.put("sampleMode", "subtitle-gap");
        }
        context.set("subtitles", mapper.valueToTree(subtitleSegments.stream()
                .filter(segment -> segment.start() < chunk.endSeconds() && segment.end() >= chunk.startSeconds()).toList()));
        ArrayNode frameContext = context.putArray("frames");
        List<AiMultimodalInputVO> inputs = new ArrayList<>();
        for (var frame : chunk.frames()) {
            frameContext.addObject().put("timestampSeconds", frame.timestampSeconds()).put("resourceUrl", frame.resourceUrl());
            AiMultimodalInputVO input = new AiMultimodalInputVO();
            input.setId("frame-" + inputs.size()); input.setName("第" + episode + "集 " + frame.timestampSeconds() + "秒");
            input.setInputType("image"); input.setMimeType(frame.mimeType()); input.setTransport("base64");
            input.setData(frame.data()); input.setResourceUrl(frame.resourceUrl()); input.setSize(frame.size()); inputs.add(input);
        }
        ArrayNode frameHashes = mapper.createArrayNode();
        chunk.frames().forEach(frame -> frameHashes.add(OutlineWorkflowCheckpoints.fingerprint(frame.data())));
        String prompt = OutlineWorkflowPrompts.evidence(episode, context);
        String key = OutlineWorkflowCheckpoints.key("evidence-" + episode + "-" + chunk.index(), context, frameHashes,
                mapper.createObjectNode().put("configuration", configuration)
                        .put("promptFingerprint", OutlineWorkflowCheckpoints.fingerprint(prompt)));
        return models.run(job, key, prompt, inputs,
                value -> validateEvidence(value, episode, chunk.index(), chunk.startSeconds(), chunk.endSeconds()));
    }

    private JsonNode repairLength(OutlineJob job, String key, JsonNode draft, JsonNode context) {
        return repairLength(job, key, draft, context, "");
    }

    private JsonNode repairLength(OutlineJob job, String key, JsonNode draft, JsonNode context, String suffix) {
        // 用户重试待核对稿时沿用上次已经修好的正文，只补剩余不达标字段。
        boolean sameOriginalRules = !job.kind().equals("original") || job.result() != null
                && OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION.equals(job.result().path("rulesVersion").asText())
                && key.equals(job.result().path("originalCheckpoints")
                        .path(draft.path("episodes").get(0).path("episode").asText()).asText());
        if (job.result() != null && sameOriginalRules) {
            int episode = draft.path("episodes").get(0).path("episode").asInt();
            for (JsonNode previous : job.result().path("episodes")) {
                if (previous.path("episode").asInt() == episode) {
                    draft = draft.deepCopy();
                    ((ArrayNode) draft.path("episodes")).set(0, previous.deepCopy());
                    break;
                }
            }
        }
        if (!lengthWarnings(draft, job.payload().path("tolerancePercent").asInt(10)).isEmpty())
            store.progress(job, "校验并修正第" + draft.path("episodes").get(0).path("episode").asInt() + "集字数，仅调整不达标字段" + suffix);
        return lengthRepair.repair(job, key, draft, context);
    }

    private JsonNode replace(OutlineJob job) {
        return replacementWorkflow.replace(job);
    }

    private JsonNode consolidate(OutlineJob job, List<JsonNode> parts, List<Integer> episodes, String kind, int revision) {
        ObjectNode aggregate = mapper.createObjectNode().put("kind", kind).put("title", job.payload().path("title").asText());
        for (String field : List.of("episodes", "events", "characters", "notes")) {
            ArrayNode array = aggregate.putArray(field); for (JsonNode part : parts) part.path(field).forEach(array::add);
        }
        if (kind.equals("original")) {
            aggregate.put("rulesVersion", OutlineWorkflowCheckpoints.ORIGINAL_RULES_VERSION);
            aggregate.put("qualityRules", OutlineWorkflowQuality.REVIEW_RULES_VERSION);
            ObjectNode checkpoints = aggregate.putObject("originalCheckpoints");
            ArrayNode qualityIssues = aggregate.putArray("qualityWarnings");
            ArrayNode issueSources = aggregate.putArray("qualityIssues");
            ArrayNode identityEvidence = aggregate.putArray("identityEvidence");
            for (JsonNode part : parts) {
                checkpoints.put(part.path("episodes").get(0).path("episode").asText(), part.path("originalCheckpoint").asText());
                qualityWarnings(part).forEach(qualityIssues::add);
                part.path("qualityIssues").forEach(value -> issueSources.add(value.deepCopy()));
                part.path("identityEvidence").forEach(value -> identityEvidence.add(value.deepCopy()));
                if (job.payload().path("executionMode").asText().equals("whole-episode-v1")
                        && OutlineWholeEpisodeIdentities.certified(part)) appendWholeIdentityEvidence(identityEvidence, part);
            }
        }
        boolean singleOriginal = kind.equals("original") && parts.size() == 1 && episodes.size() == 1;
        store.progress(job, singleOriginal ? "核对单集核心事件与人物，保留已审校内容" : "汇总核心事件与人物，逐集正文保持不变");
        String key = "consolidate-v" + revision + "-length-r" + job.payload().path("lengthRevision").asInt(0);
        if (kind.equals("original")) key = OutlineWorkflowCheckpoints.key(key, aggregate);
        // 单集没有跨集条目需要合并，直接保留已审校核心表，仍交给下方独立终审。
        JsonNode consolidated = singleOriginal
                ? copyOriginalMetadata(documents.validateResult(aggregate, episodes, kind), aggregate, kind)
                : models.run(job, key, OutlineWorkflowPrompts.consolidate(aggregate), List.of(), value -> {
            if (!value.path("kind").asText().equals("consolidation")) throw new BusinessException(502, "模型未按核心表结构返回结果");
            ObjectNode result = value.deepCopy(); result.put("kind", kind); result.set("episodes", aggregate.path("episodes"));
            JsonNode checked = documents.validateResult(result, episodes, kind);
            aggregate.path("notes").forEach(((ObjectNode) checked).withArray("notes")::add);
            return copyOriginalMetadata(checked, aggregate, kind);
        }, saved -> {
            JsonNode checked = documents.validateResult(saved, episodes, kind);
            if (!checked.path("episodes").equals(aggregate.path("episodes"))) {
                throw new BusinessException(502, "核心表检查点与当前逐集正文不一致");
            }
            return copyOriginalMetadata(checked, aggregate, kind);
        });
        ObjectNode published = (kind.equals("original") ? quality.reviewCore(job, key, consolidated, aggregate) : consolidated).deepCopy();
        published.remove("identityEvidence");
        return published;
    }

    /** 核准账本交给现有汇总和核心表独审；旧错名不是可沿用别称。 */
    private void appendWholeIdentityEvidence(ArrayNode evidence, JsonNode part) {
        ObjectNode source = evidence.addObject().put("sourceEpisode", part.path("episodes").get(0).path("episode").asInt())
                .put("chunkIndex", 0);
        ArrayNode identities = source.putArray("identities");
        for (JsonNode decision : part.path("wholeReviewReceipt").path("identities").path("decisions")) {
            String canonical = decision.path("canonicalName").asText();
            identities.addObject().put("label", canonical).put("name", canonical).put("relationship", "")
                    .put("basis", "逐集身份核对凭证：" + decision.path("evidenceId").asText()
                            + "；类型：" + decision.path("status").asText());
        }
    }

    private JsonNode copyOriginalMetadata(JsonNode result, JsonNode aggregate, String kind) {
        if (kind.equals("original")) {
            for (String field : List.of("rulesVersion", "qualityRules", "originalCheckpoints", "qualityWarnings", "qualityIssues")) {
                ((ObjectNode) result).set(field, aggregate.path(field).deepCopy());
            }
        }
        return result;
    }

    static List<String> qualityWarnings(JsonNode result) {
        if (result == null || !result.isObject()) throw new BusinessException(502, "大纲质量检查没有返回结果");
        JsonNode warnings = result.get("qualityWarnings");
        if (warnings == null) {
            if (result.path("kind").asText().equals("original")) throw new BusinessException(502, "原文大纲缺少质量检查结果");
            return List.of();
        }
        if (!warnings.isArray()) throw new BusinessException(502, "大纲质量问题必须是列表");
        List<String> issues = new ArrayList<>();
        for (JsonNode warning : warnings) {
            if (!warning.isTextual() || warning.asText().isBlank()) throw new BusinessException(502, "大纲质量问题必须是非空文字");
            issues.add(warning.asText());
        }
        return issues.stream().distinct().toList();
    }

    static JsonNode validateEvidence(JsonNode value, int episode, int chunk, double start, double end) {
        if (value == null || !value.path("kind").asText().equals("evidence") || !value.path("episode").isIntegralNumber()
                || !value.path("episode").canConvertToInt() || !value.path("chunkIndex").canConvertToInt()
                || !value.path("chunkIndex").isIntegralNumber() || value.path("episode").asInt() != episode
                || value.path("chunkIndex").asInt() != chunk || !value.path("facts").isArray()
                || !value.path("identities").isArray() || !value.path("notes").isArray())
            throw new BusinessException(502, "画面事实没有对应到当前集与时间块");
        for (JsonNode fact : value.path("facts")) {
            if (!fact.path("type").isTextual() || !Set.of("action", "dialogue", "recap", "preview").contains(fact.path("type").asText()))
                throw new BusinessException(502, "画面事实必须区分本集行动、对白、回顾和预告");
            double timestamp = fact.path("timestampSeconds").asDouble(Double.NaN);
            if (!fact.path("timestampSeconds").isNumber() || !fact.path("description").isTextual()
                    || !Double.isFinite(timestamp) || timestamp < start || timestamp > end || fact.path("description").asText().isBlank())
                throw new BusinessException(502, "画面事实缺少有效时间戳或内容");
        }
        for (JsonNode identity : value.path("identities")) {
            for (String field : List.of("label", "name", "relationship", "basis")) {
                if (!identity.path(field).isTextual()
                        || !field.equals("name") && !field.equals("relationship") && identity.path(field).asText().isBlank())
                    throw new BusinessException(502, "人物对应缺少称谓、关系或身份依据");
            }
        }
        for (JsonNode note : value.path("notes")) if (!note.isTextual())
            throw new BusinessException(502, "画面事实备注必须是文字");
        return value;
    }

    static List<String> lengthWarnings(JsonNode result, int tolerance) {
        List<String> warnings = new ArrayList<>();
        List<String> fields = List.of("summary", "synopsis", "content");
        int[] targets = {50, 200, 500};
        for (JsonNode episode : result.path("episodes")) for (int index = 0; index < fields.size(); index++) {
            long count = OutlineWorkflowLengthRepair.count(episode.path(fields.get(index)).asText());
            long minimum = OutlineWorkflowLengthRepair.minimum(targets[index], tolerance);
            long maximum = OutlineWorkflowLengthRepair.maximum(targets[index], tolerance);
            if (count < minimum || count > maximum) warnings.add("第" + episode.path("episode").asInt() + "集 " + fields.get(index)
                    + "为" + count + "字，要求" + minimum + "–" + maximum + "字；请审阅事实完整性后接受或重试");
        }
        return warnings;
    }

    @PreDestroy
    public synchronized void close() {
        closing = true;
        executor.shutdownNow();
    }

}
