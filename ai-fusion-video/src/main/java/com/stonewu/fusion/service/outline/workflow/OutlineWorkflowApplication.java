package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.entity.ai.AiModel;
import com.stonewu.fusion.security.SecurityUtils;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.UUID;

@Component
@RequiredArgsConstructor
public class OutlineWorkflowApplication {
    @Value("${OUTLINE_CODEX_ENABLED:true}")
    private boolean codexEnabled;
    @Value("${OUTLINE_CODEX_MODEL:gpt-6.1-sol}")
    private String codexModel = "gpt-6.1-sol";
    @Value("${OUTLINE_CODEX_EFFORT:max}")
    private String codexEffort = "max";
    @Value("${OUTLINE_CODEX_NATIVE_PROFILE:original-gemini-flash-desktop-v1}")
    private String codexNativeProfile = OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE;
    @Value("${OUTLINE_CODEX_NATIVE_RUNTIME_FINGERPRINT:}")
    private String codexNativeRuntimeFingerprint = "";
    @Value("${OUTLINE_CODEX_REPLACEMENT_NATIVE_PROFILE:replacement-gemini-3.8-writer-v1}")
    private String replacementNativeProfile = OutlineCodexNativeVideoProfile.REPLACEMENT_GEMINI_FLASH_WRITER_PROFILE;
    @Value("${OUTLINE_CODEX_REPLACEMENT_MODEL:gemini-3.8-flash-high}")
    private String replacementModel = OutlineCodexNativeVideoProfile.GEMINI_FLASH_SOURCE_MODEL;
    @Value("${OUTLINE_CODEX_REPLACEMENT_EFFORT:provider_default}")
    private String replacementEffort = "provider_default";
    @Value("${OUTLINE_CODEX_REPLACEMENT_NATIVE_RUNTIME_FINGERPRINT:}")
    private String replacementNativeRuntimeFingerprint = "";
    @Value(OutlineProjectReplacement.ENGINE_SETTING)
    private String manualReplacementEngine = "native";
    @Autowired
    private OutlineProjectReplacement projectReplacement;
    @Autowired
    private OutlineProjectVideoExtraction projectVideoExtraction;
    @Value("${OUTLINE_CODEX_CONFIG_VERSION:codex-outline-v1}")
    private String codexConfigVersion = "codex-outline-v1";
    /** Default limits scale with the manifest; non-default operator limits stay fixed. */
    @Value("${OUTLINE_CODEX_BUDGET_SECONDS:3600}")
    private int codexBudgetSeconds = 3600;
    @Value("${OUTLINE_CODEX_MAX_MODEL_CALLS:120}")
    private int codexMaxModelCalls = 120;
    @Value("${OUTLINE_CODEX_BUDGET_POLICY:auto}")
    private String codexBudgetPolicy = "auto";
    private static final String STRATEGY_SELECTION_VERSION = "duration-aware-v2";
    private static final String SOURCE_PROBE_VERSION = "source-duration-v1";
    @Autowired
    private OutlineMediaExtractor mediaExtractor;
    @Autowired
    private OutlineCodexClient codexClient;
    @Autowired
    private OutlineCodexEngine codexEngine;
    @Value("${fusion.outline.whole-episode-concurrency:4}")
    private int wholeEpisodeConcurrency = 4;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final OutlineWorkbookProcessor workbooks;
    private final OutlineWorkflowDocuments documents;
    private final MediaStorageService storage;
    private final ProjectService projects;
    private final AiModelService models;
    private final ObjectMapper mapper;
    private final OutlineWorkflowCancellation cancellation;

    private boolean projectVideoEnvironmentEnabled() {
        return projectVideoExtraction != null && projectVideoExtraction.enabledForEnvironment();
    }

    public ObjectNode capabilities() {
        boolean projectVideo = projectVideoEnvironmentEnabled();
        ObjectNode result = mapper.createObjectNode().put("projectVideo", projectVideo)
                .put("maxVideoBytes", OutlineProjectVideoExtraction.MAX_VIDEO_BYTES);
        if (projectVideo) result.set("projectVideoModelIds", mapper.valueToTree(projectVideoExtraction.availableModelIds()));
        if (projectVideo) {
            result.set("projectFrameModelIds", mapper.valueToTree(projectVideoExtraction.availableFrameIds()));
            result.put("maxFrameVideoBytes", OutlineProjectVideoExtraction.MAX_FRAME_VIDEO_BYTES);
        }
        return result;
    }

    public JsonNode rows() {
        long userId = SecurityUtils.requireCurrentUserId();
        ArrayNode result = mapper.createArrayNode();
        projects.listAccessibleByUser(userId).forEach(project -> {
            Map<String, Object> current = store.current(project.getId());
            ObjectNode row = result.addObject().put("projectId", project.getId());
            String originalId = (String) current.get("original_job_id");
            String replacementId = (String) current.get("replacement_job_id");
            OutlineWorkflowStore.OutlineJobSummary original = originalId == null ? null : store.summary(originalId);
            OutlineWorkflowStore.OutlineJobSummary replacement = replacementId == null ? null : store.summary(replacementId);
            row.set("original", original == null ? null : view(original));
            row.set("replacement", replacement == null ? null : view(replacement));
            row.set("replacementFile", replacement == null ? null : replacement.replacementFile());
        });
        return result;
    }

    public JsonNode detail(String id) { return view(owned(id), true); }

    public JsonNode createExtraction(long projectId, CreateExtraction request) {
        long userId = authorize(projectId);
        boolean projectVideo = projectVideoEnvironmentEnabled();
        AiModel selectedModel = null;
        if (projectVideo) {
            selectedModel = projectVideoExtraction.model(request.modelId());
        } else {
            requireConfiguredKind("original");
            requireModel(request.modelId(), true);
        }
        List<Integer> episodes = validateEpisodes(request.episodes());
        String title = request.title() == null ? "" : request.title().trim();
        if (title.isEmpty() || title.length() > 180) throw invalid("请输入180字以内的剧名");
        if (wholeEpisodeConcurrency < 1 || wholeEpisodeConcurrency > 8)
            throw new BusinessException(500, "整集处理并发配置必须在1到8之间");
        String id = id();
        ObjectNode payload = mapper.createObjectNode().put("title", title)
                .put("tolerancePercent", tolerance(request.tolerancePercent()));
        if (projectVideo) {
            projectVideoExtraction.configure(payload, selectedModel);
            payload.put("createdAt", Instant.now().toString());
        } else {
            payload.put("strategySelectionVersion", STRATEGY_SELECTION_VERSION)
                    .put("wholeEpisodeParallelVersion", "frozen-prefix-v1")
                    .put("wholeEpisodeConcurrency", wholeEpisodeConcurrency);
            configureCodex(payload, "original", episodes.size());
            OutlineCodexNativeVideoProfile.freeze(payload, "original", codexNativeProfile, codexNativeRuntimeFingerprint);
        }
        payload.put("template", files.template(id));
        payload.set("expectedEpisodes", mapper.valueToTree(episodes));
        payload.set("videos", mapper.createObjectNode());
        return view(store.create(id, projectId, userId, "original", null, request.modelId(), payload, "draft", null, null), true);
    }

    public JsonNode uploadVideo(String id, int episode, MultipartFile file) {
        OutlineJob initial = owned(id);
        requireExtractionTask(initial);
        requireUploadable(initial, episode);
        boolean projectVideo = OutlineProjectVideoExtraction.enabled(initial);
        String sha256 = projectVideo ? OutlineProjectVideoExtraction.validateUpload(file, OutlineProjectVideoExtraction.frame(initial)) : null;
        if (!projectVideo) OutlineCodexNativeVideoProfile.validateVideo(initial.payload(), file);
        // 文件存储可能较慢，不在持有任务行锁期间执行；锁内再次确认状态和集号。
        String ref = files.upload(id, file, true);
        ObjectNode probe;
        try {
            if (projectVideo && !sha256.equals(files.fileSha256(ref)))
                throw new BusinessException(409, "已保存的视频与上传内容指纹不一致，请重新上传");
            boolean frameVideo = OutlineProjectVideoExtraction.frame(initial);
            probe = frameVideo || initial.payload().has("strategySelectionVersion") ? probeSource(id, ref) : null;
            if (frameVideo && (probe.path("durationSeconds").asDouble() > OutlineWholeEpisodeMedia.MAX_DURATION_SECONDS
                    || probe.path("videoEndSeconds").asDouble() > OutlineWholeEpisodeMedia.MAX_DURATION_SECONDS))
                throw new BusinessException(422, "第" + episode + "集超过4分钟，请上传不超过4分钟的MP4");
        } catch (RuntimeException failure) {
            // 尚未登记到任务或文件服务，删除这一次上传的私有临时副本。
            if (projectVideo) {
                try { Files.deleteIfExists(files.path(ref)); }
                catch (IOException cleanup) { failure.addSuppressed(cleanup); }
            }
            throw failure;
        }
        String extension = ref.substring(ref.lastIndexOf('.') + 1);
        String url = storage.storeFile(files.path(ref), "outline/" + initial.userId() + "/" + initial.projectId() + "/workflow/originals", extension);
        return view(store.draftUpdate(id, job -> {
            requireUploadable(job, episode);
            ObjectNode payload = job.payload().deepCopy();
            ObjectNode videos = (ObjectNode) payload.path("videos");
            ObjectNode video = videos.putObject(Integer.toString(episode)).put("name", file.getOriginalFilename())
                    .put("size", file.getSize()).put("path", ref).put("url", url);
            if (projectVideo) video.put("sha256", sha256);
            if (probe != null) video.set("sourceProbe", probe.deepCopy());
            // 最后一集上传在draftUpdate同一行锁内选定策略，随后Store才会自动入队。
            selectInitialStrategy(payload);
            OutlineCodexBudgetPolicy.upgradeLegacyDraft(job, payload, codexBudgetPolicy);
            store.savePayload(id, payload);
        }), true);
    }

    /** 元数据探测在事务外完成；discard或开始处理后，后面的draftUpdate仍会拒绝写入。 */
    private ObjectNode probeSource(String id, String ref) {
        try {
            Path directory = files.path(id + "/source-metadata");
            Files.createDirectories(directory);
            Path attempt = Files.createTempDirectory(directory, "probe-");
            OutlineMediaExtractor.Probe probe;
            try {
                probe = mediaExtractor.probe(files.path(ref), attempt);
            } finally {
                // 只清理此次探测生成的独立临时目录，保留其他并发上传与正式媒体检查点。
                try (var entries = Files.list(attempt)) {
                    for (Path file : entries.toList()) Files.deleteIfExists(file);
                }
                Files.deleteIfExists(attempt);
            }
            return mapper.createObjectNode().put("version", SOURCE_PROBE_VERSION).put("sourceRef", ref)
                    .put("durationSeconds", probe.duration()).put("videoEndSeconds", probe.videoEndSeconds())
                    .put("hasAudio", probe.hasAudio());
        } catch (IOException failure) {
            throw new BusinessException(500, "无法读取视频时长，请检查文件完整性并重新上传");
        }
    }

    /** 仅在新任务首次入队前根据完整原片清单选择；不是执行失败后的自动回退。 */
    static void selectInitialStrategy(ObjectNode payload) {
        if ("codex-v1".equals(payload.path("executionEngine").asText())
                || OutlineProjectVideoExtraction.ENGINE.equals(payload.path("executionEngine").asText())) return;
        if (!payload.has("strategySelectionVersion")) return;
        if (!STRATEGY_SELECTION_VERSION.equals(payload.path("strategySelectionVersion").asText()))
            throw new BusinessException(409, "任务的输入策略版本不受支持，原文件已保留");
        List<Integer> episodes = integerList(payload.path("expectedEpisodes"));
        if (episodes.isEmpty()) throw new BusinessException(400, "全集视频清单为空，不能确定处理方式");
        for (int episode : episodes) if (!payload.path("videos").has(Integer.toString(episode))) return;
        ArrayNode longEpisodes = payload.arrayNode();
        double maximumDuration = 0;
        for (int episode : episodes) {
            JsonNode video = payload.path("videos").path(Integer.toString(episode));
            JsonNode probe = video.path("sourceProbe");
            double duration = probe.path("durationSeconds").asDouble(Double.NaN);
            double videoEnd = probe.path("videoEndSeconds").asDouble(Double.NaN);
            if (!SOURCE_PROBE_VERSION.equals(probe.path("version").asText())
                    || video.path("path").asText().isBlank()
                    || !video.path("path").asText().equals(probe.path("sourceRef").asText())
                    || !probe.path("durationSeconds").isNumber() || !Double.isFinite(duration) || duration <= 0 || duration > 600
                    || !probe.path("videoEndSeconds").isNumber() || !Double.isFinite(videoEnd) || videoEnd <= 0
                    || videoEnd > 600 || videoEnd > duration + 0.1 || !probe.path("hasAudio").isBoolean())
                throw new BusinessException(400, "第" + episode + "集视频时间信息无效，原文件已保留");
            maximumDuration = Math.max(maximumDuration, Math.max(duration, videoEnd));
            if (duration > 240 || videoEnd > 240) longEpisodes.add(episode);
        }
        boolean wholeEpisode = longEpisodes.isEmpty();
        String selected = wholeEpisode ? "whole-episode-v1" : "legacy-full-evidence-v1";
        ObjectNode decision = payload.objectNode().put("version", STRATEGY_SELECTION_VERSION)
                .put("selected", selected).put("materialStrategy", wholeEpisode ? "subtitle-first-native-v1" : selected)
                .put("thresholdSeconds", 240).put("maximumDurationSeconds", maximumDuration);
        decision.set("longEpisodes", longEpisodes);
        if (payload.has("selectionDecision")) {
            if (!payload.path("selectionDecision").equals(decision)
                    || !payload.path("executionMode").asText().equals(wholeEpisode ? "whole-episode-v1" : "")
                    || !payload.path("materialStrategy").asText().equals(wholeEpisode ? "subtitle-first-native-v1" : selected))
                throw new BusinessException(409, "已确定的处理方式与原片清单不一致，不能切换任务协议");
            return;
        }
        if (wholeEpisode) payload.put("executionMode", "whole-episode-v1").put("materialStrategy", "subtitle-first-native-v1");
        else {
            payload.remove("executionMode");
            payload.put("materialStrategy", selected);
        }
        payload.set("selectionDecision", decision);
    }

    private void requireUploadable(OutlineJob job, int episode) {
        if (!job.status().equals("draft")) throw new BusinessException(409, "已开始的任务不能更换源视频");
        if (!integerList(job.payload().path("expectedEpisodes")).contains(episode)) throw invalid("该集不在已确认的全集清单中");
        if (job.payload().path("videos").has(Integer.toString(episode))) throw new BusinessException(409, "该集已保存，请刷新上传进度");
    }

    public JsonNode start(String id) {
        OutlineJob job = owned(id);
        requireExtractionTask(job);
        if (List.of("queued", "running", "completed").contains(job.status())) return view(job, true);
        List<Integer> missing = integerList(job.payload().path("expectedEpisodes")).stream()
                .filter(episode -> !job.payload().path("videos").has(episode.toString())).toList();
        if (!missing.isEmpty()) throw invalid("尚未上传集数：" + missing);
        if (job.status().equals("draft") && (job.payload().has("strategySelectionVersion") || OutlineCodexClient.enabled(job))) {
            return view(store.draftUpdate(id, current -> {
                ObjectNode payload = current.payload().deepCopy();
                selectInitialStrategy(payload);
                OutlineCodexBudgetPolicy.upgradeLegacyDraft(current, payload, codexBudgetPolicy);
                store.savePayload(id, payload);
            }), true);
        }
        return view(store.enqueue(id, List.of("draft"), null), true);
    }

    public JsonNode importOriginal(long projectId, MultipartFile file) {
        long userId = authorize(projectId);
        String id = id();
        String ref = files.upload(id, file, false);
        JsonNode result = documents.importOriginal(workbooks.parse(files.read(ref)));
        ObjectNode payload = mapper.createObjectNode().put("title", result.path("title").asText())
                .put("template", ref).put("tolerancePercent", 10);
        payload.set("expectedEpisodes", mapper.valueToTree(resultEpisodes(result)));
        String url = storage.storeFile(files.path(ref), "outline/" + userId + "/" + projectId + "/workflow/originals", "xlsx");
        payload.putObject("sourceFile").put("name", file.getOriginalFilename()).put("url", url);
        return view(store.create(id, projectId, userId, "original", null, null, payload, "completed", result, url), true);
    }

    /** Reuse only verified original files in a fresh job. Never copy an earlier run's generated material. */
    public JsonNode createSourceTest(String sourceId, SourceTest request) {
        OutlineJob source = owned(sourceId);
        long userId = SecurityUtils.requireCurrentUserId();
        int count = request == null || request.episodeCount() == null ? 1 : request.episodeCount();
        if (!"original".equals(source.kind()) || !List.of("completed", "failed", "stopped").contains(source.status())
                || source.workerToken() != null || source.modelId() == null)
            throw new BusinessException(409, "只能复用已结束且仍保留原片的提取任务");
        if (count < 1 || count > 6 || count > source.payload().path("expectedEpisodes").size())
            throw invalid("请从已保存原片中选择前1至6集");
        validateEpisodes(integerList(source.payload().path("expectedEpisodes")).subList(0, count));
        boolean projectVideo = OutlineProjectVideoExtraction.enabled(source);
        if (projectVideo) requireExtractionTask(source);
        else {
            if (projectVideoEnvironmentEnabled()) throw new BusinessException(409, "当前提取模式不能复用其他引擎的原片");
            requireConfiguredKind("original");
            requireModel(source.modelId(), true);
        }
        String id = id();
        ObjectNode payload = mapper.createObjectNode().put("title", source.payload().path("title").asText())
                .put("tolerancePercent", tolerance(source.payload().path("tolerancePercent").asInt(10)));
        if (projectVideo) {
            projectVideoExtraction.configure(payload, projectVideoExtraction.model(source.modelId()));
            payload.put("createdAt", Instant.now().toString());
        } else {
            configureCodex(payload, "original", count);
            OutlineCodexNativeVideoProfile.freeze(payload, "original", codexNativeProfile, codexNativeRuntimeFingerprint);
        }
        payload.putObject("sourceReuse").put("sourceJobId", sourceId).put("sourceFactsCopied", false).put("sourceResultCopied", false)
                .put("sourceRevision", source.payload().path("codexRevision").asInt(0));
        JsonNode frozen = source.payload().path("codexExecution").path("request");
        JsonNode input = frozen.path("input");
        if (!input.isMissingNode() && !OutlineCodexHashes.json(input).equals(frozen.path("inputFingerprint").asText()))
            throw new BusinessException(409, "原任务冻结输入指纹不一致");
        ArrayNode episodes = payload.putArray("expectedEpisodes");
        ObjectNode videos = mapper.createObjectNode();
        payload.putObject("videos");
        try {
            String template = files.cloneTemplate(sourceId, source.payload().path("template").asText(), id);
            if (!input.isMissingNode() && !files.fileSha256(template).equals(input.path("template").path("sha256").asText()))
                throw new BusinessException(409, "原模板与冻结输入指纹不一致");
            payload.put("template", template);
            for (int episode = 1; episode <= count; episode++) {
                String key = Integer.toString(episode);
                JsonNode video = source.payload().path("videos").path(key);
                String copy = files.cloneVideo(sourceId, video.path("path").asText(), video.path("size").asLong(), id, episode);
                if (!input.isMissingNode()) {
                    JsonNode reference = input.path("videos").path(episode - 1);
                    if (reference.path("episode").asInt() != episode || !files.fileSha256(copy).equals(reference.path("sha256").asText()))
                        throw new BusinessException(409, "第" + episode + "集原片与冻结输入指纹不一致");
                }
                if (projectVideo && !files.fileSha256(copy).equals(video.path("sha256").asText()))
                    throw new BusinessException(409, "第" + episode + "集原片与上传时的指纹不一致");
                episodes.add(episode);
                ObjectNode saved = videos.putObject(key).put("name", video.path("name").asText()).put("size", video.path("size").asLong()).put("path", copy);
                if (projectVideo) saved.put("sha256", video.path("sha256").asText());
            }
            store.create(id, source.projectId(), userId, "original", null, source.modelId(), payload, "draft", null, null);
        } catch (BusinessException failure) {
            try { files.deleteJobDirectory(id); } catch (IOException cleanup) { failure.addSuppressed(cleanup); }
            throw failure;
        }
        return view(store.draftUpdate(id, job -> {
            ObjectNode prepared = job.payload().deepCopy();
            prepared.set("videos", videos);
            store.savePayload(id, prepared);
        }), true);
    }

    public JsonNode replace(long projectId, MultipartFile file, long modelId, String originalJobId, Integer tolerancePercent) {
        long userId = authorize(projectId);
        boolean projectModel = switch (manualReplacementEngine) {
            case "project-model" -> true;
            case "native" -> false;
            default -> throw new BusinessException(503, "手工替换执行方式配置无效，请联系管理员");
        };
        if (!projectModel) {
            requireConfiguredKind("replacement");
            requireModel(modelId, false);
        }
        OutlineJob original = replacementSource(projectId, originalJobId);
        String id = id();
        ObjectNode payload = replacementPayload(original, tolerancePercent);
        if (projectModel) {
            configureProjectReplacement(payload, original, modelId, OutlineProjectReplacement.MANUAL_ENGINE);
        } else {
            configureCodex(payload, "replacement", resultEpisodes(original.result()).size());
            OutlineCodexNativeVideoProfile.freeze(payload, "replacement", replacementNativeProfile, replacementNativeRuntimeFingerprint);
        }
        String ref = files.upload(id, file, false);
        var workbook = workbooks.parseCanonical(files.read(ref));
        var sheets = workbook.sheets();
        if (sheets.stream().allMatch(sheet -> sheet.rows().isEmpty())) throw invalid("替换表没有有效内容");
        if (projectModel) {
            workbooks.requireExecutableCanonical(workbook);
            documents.replacementRows(sheets);
            payload.put("replacementSha256", workbook.sourceSha256());
        }
        String url = storage.storeFile(files.path(ref), "outline/" + userId + "/" + projectId + "/workflow/replacements", "xlsx");
        payload.put("template", files.template(id)).put("replacementPath", ref);
        payload.putObject("replacementFile").put("name", file.getOriginalFilename()).put("url", url);
        return view(store.create(id, projectId, userId, "replacement", originalJobId, modelId, payload, "queued", null, null), true);
    }

    public JsonNode autoReplace(long projectId, AutoReplacement request) {
        long userId = authorize(projectId);
        if (request == null) throw invalid("请选择原版大纲和替换模型");
        String direction = request.direction() == null ? "" : request.direction().strip();
        if (direction.length() > 500) throw invalid("替换方向不能超过500个字符");
        OutlineJob original = replacementSource(projectId, request.originalJobId());
        ObjectNode payload = replacementPayload(original, request.tolerancePercent());
        configureProjectReplacement(payload, original, request.modelId(), OutlineAutomaticReplacement.ENGINE);
        String id = id();
        payload.put("direction", direction).put("template", files.template(id));
        return view(store.create(id, projectId, userId, "replacement", original.id(), request.modelId(), payload,
                "queued", null, null), true);
    }

    private void configureProjectReplacement(ObjectNode payload, OutlineJob original, Long modelId, String engine) {
        AiModel model = projectReplacement.model(modelId);
        Map<String, Object> current = store.current(original.projectId());
        if (!original.id().equals(current.get("original_job_id")))
            throw new BusinessException(409, "原稿版本已变化，请刷新后重新选择");
        if (current.get("active_job_id") != null) throw new BusinessException(409, "项目已有任务正在处理");
        List<Integer> episodes = documents.episodeNumbers(original.result());
        documents.validateResult(original.result(), episodes, "original");
        payload.put("executionEngine", engine).put("executionModel", model.getCode())
                .put("executionApiId", model.getApiConfigId()).put("createdAt", Instant.now().toString())
                .put("sourceSha256", OutlineCodexHashes.json(original.result()));
        payload.set("expectedEpisodes", mapper.valueToTree(episodes));
    }

    private OutlineJob replacementSource(long projectId, String originalJobId) {
        if (originalJobId == null || originalJobId.isBlank()) throw invalid("请选择当前项目已完成的原版大纲");
        OutlineJob original = store.get(originalJobId);
        if (original.projectId() != projectId || !"original".equals(original.kind()) || !"completed".equals(original.status())
                || original.result() == null || original.result().path("episodes").isEmpty())
            throw invalid("请选择当前项目已完成的原版大纲");
        return original;
    }

    private ObjectNode replacementPayload(OutlineJob original, Integer tolerancePercent) {
        return mapper.createObjectNode().put("title", original.result().path("title").asText())
                .put("tolerancePercent", tolerance(tolerancePercent));
    }

    public JsonNode retry(String id) {
        OutlineJob job = owned(id);
        if (OutlineProjectVideoExtraction.enabled(job)) {
            if (List.of("queued", "running", "completed").contains(job.status())) return view(job, true);
            requireExtractionTask(job);
            return view(store.enqueue(id, List.of("failed", "stopped"), null), true);
        }
        if (!OutlineProjectReplacement.enabled(job)) requireCodexTask(job);
        if (List.of("queued", "running", "completed").contains(job.status())) return view(job, true);
        if (OutlineProjectReplacement.enabled(job)) projectReplacement.requireModel(job);
        if (!OutlineCodexClient.enabled(job) && job.status().equals("needs_review") && job.result() == null) throw invalid("请先核对替换对应关系");
        if ("original".equals(job.kind()) && !job.payload().has("codexExecution")
                && job.payload().has("codexResumeFromRunId")
                && !job.payload().path("codexNativeVideoProfile").path("runtimeFingerprint").asText()
                    .equals(codexNativeRuntimeFingerprint)) {
            ObjectNode nextRequest = codexEngine.request(job);
            OutlineJob prior = OutlineCodexRuntimeUpgrade.preparedPriorJob(job, nextRequest);
            OutlineCodexRuntimeUpgrade.configuredDeploymentRecovery(prior, codexEnabled, codexNativeProfile,
                    codexModel, codexEffort, codexConfigVersion, codexNativeRuntimeFingerprint);
            OutlineCodexClient selected = codexClient.forRequest(nextRequest);
            if (selected.findControl(nextRequest) != null)
                throw new BusinessException(409, "待续修订已有执行记录，不能作为未开始任务升级");
            JsonNode proof = selected.get(OutlineCodexRuntimeUpgrade.runId(prior));
            OutlineCodexRuntimeUpgrade.preparedPriorProof(prior, proof);
            return view(store.upgradePreparedRuntime(job, nextRequest, proof, codexNativeRuntimeFingerprint,
                    Instant.now(), SecurityUtils.requireCurrentUserId()), true);
        }
        if ("original".equals(job.kind()) && job.payload().path("codexExecution").path("request").isObject()
                && !job.payload().path("codexNativeVideoProfile").path("runtimeFingerprint").asText()
                    .equals(codexNativeRuntimeFingerprint)) {
            // The normal homepage continue action authorizes the currently
            // deployed code, while all original media/roles stay frozen.
            // Authenticate terminal proofs before the existing atomic upgrade.
            OutlineCodexRuntimeUpgrade.configuredDeploymentRecovery(job, codexEnabled, codexNativeProfile,
                    codexModel, codexEffort, codexConfigVersion, codexNativeRuntimeFingerprint);
            JsonNode request = OutlineCodexRuntimeUpgrade.request(job);
            OutlineCodexClient selected = codexClient.forRequest(request);
            ArrayNode proofs = mapper.createArrayNode();
            ObjectNode cursor = request.deepCopy();
            JsonNode source = null;
            for (int index = 0; index < 6; index++) {
                JsonNode observed = selected.get(OutlineCodexHashes.runId(cursor));
                if (cursor.path("expectedRuntimeFingerprint").equals(observed.path("runtimeFingerprint"))) {
                    source = observed; break;
                }
                OutlineCodexRuntimeUpgrade.zeroCallDeploymentProof(cursor, observed, codexNativeRuntimeFingerprint);
                proofs.add(observed);
                if (cursor.path("revision").asInt() == 0)
                    throw new BusinessException(409, "新版本预检没有认证的原运行来源，未自动续跑");
                cursor = OutlineCodexRuntimeUpgrade.deploymentPredecessor(cursor);
            }
            if (source == null) throw new BusinessException(409, "预检拒绝链超出有限恢复范围，未自动续跑");
            JsonNode proof = proofs.isEmpty()
                    ? OutlineCodexRuntimeUpgrade.sameJobRuntimeRecovery(job, source, codexNativeRuntimeFingerprint)
                    : OutlineCodexRuntimeUpgrade.deploymentRecovery(job, proofs, source, codexNativeRuntimeFingerprint);
            OutlineCodexRuntimeUpgrade.proof(job, proof);
            OutlineCodexRuntimeUpgrade.markDesktopSourceTransition(job, proof, codexNativeProfile);
            return view(store.upgradeRuntime(job, proof, codexNativeRuntimeFingerprint, Instant.now(),
                    SecurityUtils.requireCurrentUserId()), true);
        }
        return view(store.enqueue(id, List.of("failed", "needs_review", "stopped"), null), true);
    }

    /** Explicit code upgrade API; the normal continue action also authenticates code-only migration. */
    public JsonNode upgradeRuntime(String id, RuntimeUpgrade upgrade) {
        OutlineJob job = owned(id);
        if (upgrade == null || !upgrade.upgradeRuntime())
            throw new BusinessException(400, "代码升级续跑必须显式确认");
        OutlineCodexRuntimeUpgrade.configured(job, codexEnabled, codexNativeProfile,
                codexModel, codexEffort, codexConfigVersion, codexNativeRuntimeFingerprint);
        JsonNode request = OutlineCodexRuntimeUpgrade.request(job);
        if (!OutlineCodexRuntimeUpgrade.runId(job).equals(upgrade.expectedRunId())
                || !request.path("expectedRuntimeFingerprint").asText().equals(upgrade.expectedRuntimeFingerprint())
                || !codexNativeRuntimeFingerprint.equals(upgrade.targetRuntimeFingerprint()))
            throw new BusinessException(409, "运行或目标代码版本已变化，请刷新后再升级");
        // A read-only authenticated GET proves terminal/quiescent; it must never stop the old run implicitly.
        JsonNode proof = codexClient.forRequest(request).get(upgrade.expectedRunId());
        OutlineCodexRuntimeUpgrade.proof(job, proof);
        OutlineCodexRuntimeUpgrade.markDesktopSourceTransition(job, proof, codexNativeProfile);
        long actor = SecurityUtils.requireCurrentUserId();
        return view(store.upgradeRuntime(job, proof, codexNativeRuntimeFingerprint, Instant.now(), actor), true);
    }

    public JsonNode stop(String id) {
        OutlineJob job = owned(id);
        if (!OutlineProjectReplacement.enabled(job) && !OutlineProjectVideoExtraction.enabled(job)) requireCodexTask(job);
        return view(cancellation.stop(id), true);
    }

    public JsonNode discard(String id) { owned(id); return view(store.discard(id), true); }
    public JsonNode accept(String id) {
        OutlineJob job = owned(id);
        requireCodexTask(job);
        return view(store.accept(id), true);
    }

    public JsonNode review(String id, JsonNode mapping) {
        OutlineJob job = owned(id);
        boolean manual = OutlineProjectReplacement.manual(job);
        if (!manual) requireCodexTask(job);
        if (!job.status().equals("needs_review") || !job.kind().equals("replacement") || job.result() != null)
            throw new BusinessException(409, "此任务无需映射核对");
        OutlineJob source = store.get(job.sourceJobId());
        if (manual) {
            projectReplacement.requireModel(job);
            projectReplacement.source(job, source);
        }
        JsonNode normalized = documents.validateMapping(mapping, manual ? projectReplacement.rules(job)
                : workbooks.parse(files.read(job.payload().path("replacementPath").asText())), resultEpisodes(source.result()));
        if (requiresReview(normalized)) throw invalid("每条替换规则都需要明确对应集数，才能继续生成");
        if (manual) normalized = OutlineProjectReplacement.reviewedMapping(normalized);
        else ((ObjectNode) normalized).put("userReviewed", true);
        return view(store.enqueue(id, List.of("needs_review"), normalized), true);
    }

    public static boolean requiresReview(JsonNode mapping) {
        boolean rule = false;
        for (JsonNode row : mapping.path("rows")) {
            if (!row.path("type").asText().equals("rule")) continue;
            rule = true;
            if (!row.path("confidence").asText().equals("clear") || row.path("episodes").isEmpty()) return true;
        }
        return !rule;
    }

    public OutlineJob owned(String id) {
        OutlineJob job = store.get(id);
        authorize(job.projectId());
        return job;
    }

    /** 创建时冻结引擎和配置；改变环境开关不会切换旧任务的执行协议。 */
    private void requireConfiguredKind(String kind) {
        if (!codexEnabled)
            throw new BusinessException(503, "原视频与替换任务必须使用当前原生 Codex 工作流，旧执行器已停用");
        if ("original".equals(kind)
                && !OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(codexNativeProfile)
                && !OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                && !OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                && !OutlineCodexNativeVideoProfile.isGeminiWriterProfile(codexNativeProfile))
            throw new BusinessException(503, "新提取任务必须使用当前完整视频证据流，请先更新执行器配置");
        if ("replacement".equals(kind)
                && (!(OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE.equals(replacementNativeProfile)
                    || OutlineCodexNativeVideoProfile.isGeminiReplacementProfile(replacementNativeProfile))
                    || !replacementNativeRuntimeFingerprint.matches("[a-f0-9]{64}")))
            throw new BusinessException(503, "独立替换执行器尚未启用，本次未创建任务");
        if ("gemini-3.1-pro-low".equals(codexModel) && !"original".equals(kind))
            throw new BusinessException(503, "Gemini替换工作流尚未启用，本次未创建替换任务，请稍后再试");
    }

    private void configureCodex(ObjectNode payload, String kind, int episodeCount) {
        requireConfiguredKind(kind);
        boolean gpt = List.of("gpt-6-astra", "gpt-6.1-sol").contains(codexModel)
                && List.of("low", "medium", "high", "xhigh", "max", "ultra").contains(codexEffort);
        boolean gemini = "original".equals(kind) && "provider_default".equals(codexEffort)
                && (("gemini-3.1-pro-low".equals(codexModel) && OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE.equals(codexNativeProfile))
                    || (OutlineCodexNativeVideoProfile.isGeminiWriterProfile(codexNativeProfile)
                        && OutlineCodexNativeVideoProfile.geminiWriterModel(codexNativeProfile).equals(codexModel)));
        // Extraction and replacement own independent model selections.
        boolean replacement = "replacement".equals(kind);
        boolean replacementGemini = replacement && OutlineCodexNativeVideoProfile.isGeminiReplacementProfile(replacementNativeProfile)
                && OutlineCodexNativeVideoProfile.geminiWriterModel(replacementNativeProfile).equals(replacementModel)
                && "provider_default".equals(replacementEffort);
        if (!(replacement ? (replacementGemini || OutlineCodexNativeVideoProfile.REPLACEMENT_CANONICAL_PROFILE.equals(replacementNativeProfile))
                : (gpt || gemini)) || !"codex-outline-v1".equals(codexConfigVersion))
            throw new BusinessException(500, "Codex 执行器配置无效");
        OutlineCodexBudgetPolicy.configure(payload, episodeCount, codexBudgetSeconds, codexMaxModelCalls, codexBudgetPolicy);
        payload.put("executionEngine", "codex-v1").put("codexRevision", 0)
                .put("codexModel", replacement ? (replacementGemini ? replacementModel : "gpt-6.1-sol") : codexModel)
                .put("codexEffort", replacement ? (replacementGemini ? replacementEffort : "ultra") : codexEffort).put("codexConfigVersion", codexConfigVersion);
        payload.remove(List.of("strategySelectionVersion", "wholeEpisodeParallelVersion", "wholeEpisodeConcurrency"));
        if ("original".equals(kind) && (OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.isGeminiWriterProfile(codexNativeProfile)))
            payload.put("createdAt", Instant.now().toString());
    }

    /** Old Java jobs remain readable, but cannot accept new files or execute. */
    private void requireCodexTask(OutlineJob job) {
        if ("original".equals(job.kind()) && projectVideoEnvironmentEnabled())
            throw new BusinessException(409, "当前提取模式不能接续其他引擎的原稿任务");
        if (!OutlineCodexClient.enabled(job)
                || !OutlineCodexNativeVideoProfile.isRunnableNative(job.payload()))
            throw new BusinessException(409, "历史旧执行任务仅可查看，不能继续运行；请新建原生工作流任务");
    }

    private void requireExtractionTask(OutlineJob job) {
        if (OutlineProjectVideoExtraction.enabled(job)) {
            if (!projectVideoEnvironmentEnabled())
                throw new BusinessException(409, "项目视频提取模式仅在本机显式开启时可继续");
            projectVideoExtraction.requireModel(job);
            return;
        }
        requireCodexTask(job);
    }

    private long authorize(long projectId) {
        long userId = SecurityUtils.requireCurrentUserId();
        if (!projects.canAccessProject(projectId, userId)) throw new BusinessException(403, "无权访问此项目");
        return userId;
    }

    private AiModel requireChatModel(Long id) {
        if (id == null) throw invalid("请选择模型");
        AiModel model = models.getById(id);
        if (model == null || !Integer.valueOf(1).equals(model.getModelType()) || !Integer.valueOf(1).equals(model.getStatus()))
            throw invalid("请选择已启用的对话模型");
        return model;
    }

    private void requireModel(Long id, boolean images) {
        AiModel model = requireChatModel(id);
        if (!images && codexEnabled && OutlineCodexNativeVideoProfile.isGeminiReplacementProfile(replacementNativeProfile)) {
            if (!replacementModel.equals(model.getCode())) throw invalid("当前替换大纲请选择" + replacementModel);
            return;
        }
        if (images && codexEnabled && (OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.GPT_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.GEMINI_FLASH_DESKTOP_SOURCE_PROFILE.equals(codexNativeProfile)
                || OutlineCodexNativeVideoProfile.isGeminiWriterProfile(codexNativeProfile))) {
            if (!codexModel.equals(model.getCode())) throw invalid("当前正文生成请选择" + codexModel);
            return;
        }
        if (images && codexEnabled && OutlineCodexNativeVideoProfile.ALL_GEMINI_PROFILE.equals(codexNativeProfile)) {
            if (!codexModel.equals(model.getCode()) || model.getMultimodalInputTransports() == null
                    || !model.getMultimodalInputTransports().getOrDefault("video", List.of()).contains("base64"))
                throw invalid("当前原视频工作流请选择支持完整视频Base64输入的gemini-3.1-pro-low");
            return;
        }
        if (images && (model.getMultimodalInputTransports() == null || !model.getMultimodalInputTransports().getOrDefault("image", List.of()).contains("base64")))
            throw invalid("原文提取模型必须支持图片 Base64 输入");
    }

    private ObjectNode view(OutlineWorkflowStore.OutlineJobSummary job) {
        ObjectNode node = mapper.createObjectNode().put("id", job.id()).put("projectId", job.projectId())
                .put("kind", job.kind()).put("status", job.status()).put("progress", job.progress())
                .put("error", job.error()).put("fileUrl", job.fileUrl()).put("sourceJobId", job.sourceJobId())
                .put("updatedAt", job.updatedAt().toString());
        if ("replacement".equals(job.kind())) node.put("replacementMode",
                OutlineAutomaticReplacement.ENGINE.equals(job.executionEngine()) ? "auto" : "manual");
        if (OutlineAutomaticReplacement.ENGINE.equals(job.executionEngine())
                || OutlineProjectReplacement.MANUAL_ENGINE.equals(job.executionEngine())
                || OutlineProjectVideoExtraction.ENGINE.equals(job.executionEngine())) {
            node.put("executionEngine", job.executionEngine()).put("executionModel", job.executionModel());
            node.put("mappingReviewRequired", OutlineProjectReplacement.MANUAL_ENGINE.equals(job.executionEngine())
                    && "needs_review".equals(job.status()));
            node.set("createdAt", job.createdAt());
        }
        if ("codex-v1".equals(job.executionEngine())) {
            node.put("executionEngine", "codex-v1").put("executionModel", value(job.executionModel()))
                    .put("executionEffort", value(job.executionEffort())).put("workflowProfile", value(job.workflowProfile()));
            if (job.pipelineProgress() != null && job.pipelineProgress().isObject()) {
                ObjectNode progress = job.pipelineProgress().deepCopy();
                double before = job.elapsedBefore() == null ? 0 : job.elapsedBefore().doubleValue();
                if (before > 0) {
                    progress.put("currentRunElapsedSeconds", progress.path("elapsedSeconds").asDouble(0));
                    progress.put("elapsedSeconds", before + progress.path("elapsedSeconds").asDouble(0));
                    if (job.firstStartedAt() != null) progress.put("startedAt", job.firstStartedAt());
                }
                node.set("pipelineProgress", progress);
            }
            if (job.executionManifest() != null && job.executionManifest().isObject())
                node.set("executionManifest", job.executionManifest().deepCopy());
            if (job.createdAt() != null && !job.createdAt().isMissingNode() && !job.createdAt().isNull())
                node.set("createdAt", job.createdAt().deepCopy());
            if (job.executionSourceModel() != null && !job.executionSourceModel().isBlank())
                node.put("executionSourceModel", job.executionSourceModel());
            if (List.of(OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE,
                    OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE).contains(value(job.workflowProfile())))
                node.put("modelReviewPerformed", false);
        }
        return node;
    }

    private String value(String value) { return value == null ? "" : value; }

    private ObjectNode view(OutlineJob job, boolean detail) {
        ObjectNode node = mapper.createObjectNode().put("id", job.id()).put("projectId", job.projectId())
                .put("kind", job.kind()).put("status", job.status()).put("progress", job.progress())
                .put("error", job.error()).put("fileUrl", job.fileUrl()).put("sourceJobId", job.sourceJobId())
                .put("updatedAt", job.updatedAt().toString());
        if (OutlineProjectVideoExtraction.enabled(job)) {
            node.put("executionEngine", OutlineProjectVideoExtraction.ENGINE)
                    .put("executionModel", job.payload().path("executionModel").asText())
                    .put("createdAt", job.payload().path("createdAt").asText());
        }
        if (OutlineCodexClient.enabled(job)) {
            node.put("executionEngine", "codex-v1").put("executionModel", job.payload().path("codexModel").asText())
                    .put("executionEffort", job.payload().path("codexEffort").asText())
                    .put("workflowProfile", job.payload().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD).path("id").asText());
            JsonNode saved = job.payload().path("codexExecution").path("lastState");
            JsonNode progress = saved.path("pipelineProgress");
            if (progress.isObject()) {
                ObjectNode visibleProgress = progress.deepCopy();
                double elapsedBefore = job.payload().path("codexRuntimeElapsedBeforeSeconds").asDouble(0);
                if (elapsedBefore > 0) {
                    visibleProgress.put("currentRunElapsedSeconds", progress.path("elapsedSeconds").asDouble(0));
                    visibleProgress.put("elapsedSeconds", elapsedBefore + progress.path("elapsedSeconds").asDouble(0));
                    visibleProgress.put("startedAt", job.payload().path("codexFirstStartedAt").asText());
                }
                node.set("pipelineProgress", visibleProgress);
            }
            if (job.payload().path(OutlineCodexRuntimeUpgrade.HISTORY).isArray()) {
                node.put("firstStartedAt", job.payload().path("codexFirstStartedAt").asText())
                        .put("elapsedBeforeCurrentRunSeconds", job.payload().path("codexRuntimeElapsedBeforeSeconds").asDouble());
                ArrayNode upgrades = node.putArray("runtimeUpgradeHistory");
                for (JsonNode entry : job.payload().path(OutlineCodexRuntimeUpgrade.HISTORY)) {
                    ObjectNode summary = upgrades.addObject();
                    for (String field : List.of("version", "upgradedAt", "fromRuntimeFingerprint", "toRuntimeFingerprint",
                            "priorRunId", "priorRevision", "nextRevision", "priorInputFingerprint", "priorStatus",
                            "priorElapsedSeconds", "elapsedBeforeNextRunSeconds", "oldApprovalsReused"))
                        summary.set(field, entry.path(field).deepCopy());
                }
            }
            JsonNode manifest = saved.path("executionManifest");
            if (manifest.isObject()) node.set("executionManifest", manifest.deepCopy());
            String createdAt = job.payload().path("createdAt").asText(saved.path("createdAt").asText());
            if (!createdAt.isBlank()) node.put("createdAt", createdAt);
            String sourceModel = job.payload().path(OutlineCodexNativeVideoProfile.PAYLOAD_FIELD)
                    .path("options").path("nativeSourceModel").asText();
            if (!sourceModel.isBlank()) node.put("executionSourceModel", sourceModel);
            if (OutlineCodexNativeVideoProfile.ONE_PASS_PROFILE.equals(node.path("workflowProfile").asText())
                    || OutlineCodexNativeVideoProfile.EVIDENCE_FLOW_PROFILE.equals(node.path("workflowProfile").asText()))
                node.put("modelReviewPerformed", false);
        }
        if (detail) {
            node.set("result", job.result()); node.set("mapping", job.mapping());
            if (OutlineProjectVideoExtraction.enabled(job)) {
                node.set("previewIdentity", OutlineProjectVideoExtraction.previewIdentity(job));
                if (job.result() != null && job.result().has("reviewConfiguration")) {
                    ObjectNode visible = job.result().deepCopy();
                    visible.remove("reviewConfiguration");
                    node.set("result", visible);
                }
            }
            if ("replacement".equals(job.kind())) {
                node.put("replacementMode", OutlineAutomaticReplacement.enabled(job) ? "auto" : "manual");
                node.put("direction", job.payload().path("direction").asText());
                node.set("replacementFile", job.payload().get("replacementFile"));
                if (OutlineProjectReplacement.enabled(job)) {
                    node.put("executionEngine", job.payload().path("executionEngine").asText())
                            .put("mappingReviewRequired", OutlineProjectReplacement.manual(job)
                                    && "needs_review".equals(job.status()) && job.result() == null)
                            .put("executionModel", job.payload().path("executionModel").asText())
                            .put("createdAt", job.payload().path("createdAt").asText());
                    node.set("replacementPlan", job.payload().get("replacementPlan"));
                }
            }
            if (OutlineCodexClient.enabled(job)) {
                JsonNode execution = job.payload().path("codexExecution");
                JsonNode request = execution.path("request");
                ObjectNode identity = node.putObject("previewIdentity").put("engine", "codex-v1")
                        .put("revision", job.payload().path("codexRevision").asInt(0));
                identity.put("runId", execution.path("runId").asText());
                identity.put("inputFingerprint", request.path("inputFingerprint").asText());
            }
            node.set("expectedEpisodes", mapper.valueToTree(integerList(job.payload().path("expectedEpisodes"))));
            List<Integer> uploaded = new ArrayList<>();
            job.payload().path("videos").fieldNames().forEachRemaining(value -> uploaded.add(Integer.parseInt(value)));
            node.set("uploadedEpisodes", mapper.valueToTree(uploaded.stream().sorted().toList()));
            ArrayNode videos = node.putArray("uploadedVideos");
            uploaded.stream().sorted().forEach(episode -> {
                JsonNode source = job.payload().path("videos").path(episode.toString());
                videos.addObject().put("episode", episode).put("name", source.path("name").asText()).put("size", source.path("size").asLong());
            });
        }
        return node;
    }

    public static List<Integer> resultEpisodes(JsonNode result) {
        List<Integer> episodes = new ArrayList<>(); result.path("episodes").forEach(row -> episodes.add(row.path("episode").asInt()));
        return episodes;
    }

    public static List<Integer> integerList(JsonNode array) {
        List<Integer> values = new ArrayList<>(); array.forEach(value -> values.add(value.asInt())); return values;
    }

    static List<Integer> validateEpisodes(List<Integer> values) {
        if (values == null || values.isEmpty() || values.size() > 200 || values.stream().anyMatch(value -> value == null || value <= 0 || value > 1000))
            throw new BusinessException(400, "请上传1至200集，并检查集号");
        TreeSet<Integer> sorted = new TreeSet<>(values);
        if (sorted.size() != values.size()) throw new BusinessException(400, "集号重复，请先核对文件名");
        int previous = 0;
        for (Integer episode : sorted) {
            if (episode != previous + 1) throw new BusinessException(400, "全集清单缺少第" + (previous + 1) + "集，请先核对");
            previous = episode;
        }
        return List.copyOf(sorted);
    }

    private int tolerance(Integer value) {
        int result = value == null ? 10 : value;
        if (result < 0 || result > 99) throw invalid("字数浮动比例须在0至99之间");
        return result;
    }
    private BusinessException invalid(String message) { return new BusinessException(400, message); }
    private String id() { return UUID.randomUUID().toString().replace("-", ""); }
    public record CreateExtraction(String title, Long modelId, Integer tolerancePercent, List<Integer> episodes) { }
    public record SourceTest(Integer episodeCount) { }
    public record AutoReplacement(String originalJobId, Long modelId, Integer tolerancePercent, String direction) { }
    public record RuntimeUpgrade(boolean upgradeRuntime, String expectedRunId,
            String expectedRuntimeFingerprint, String targetRuntimeFingerprint) { }
}
