package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;

import javax.imageio.ImageIO;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** 在既有请求中提供前集实名原图对照；不按称谓决定人物，更不替换稿件姓名。 */
final class OutlineWholeEpisodePriorIdentityEvidence {
    static final String VERSION = "whole-prior-identity-evidence-v2";
    private static final JsonNodeFactory JSON = JsonNodeFactory.instance;
    private static final long MAX_BYTES = 20L * 1024 * 1024;
    private final OutlineWorkflowFiles files;

    OutlineWholeEpisodePriorIdentityEvidence(OutlineWorkflowFiles files) { this.files = files; }

    static String instructions() {
        return """
                前情实名比较先判断适用性：priorIdentityComparison.applicability=not-applicable表示本轮没有可比较的已核前情实名候选，常见于首集；此时不要求不存在的前集原图，不能仅因attached为空、没有前情或原片未揭示姓名就报identity、填uncertain或请求补证。本集人物、实名原字、称呼目标和动作归属仍须独立核对；本集已有可核实名而使用代称仍是问题。不要把not-applicable写进剧情正文。
                applicability=required表示确有已核前情实名候选；attached为空不等于没有候选，须查看candidateCount和unavailable中的具体候选及缺图原因。对相关人物缺少同人证据时仍保留具体疑点，不能借not-applicable跳过已有候选或伪称看过缺失原图。并非每个本集人物都必须对应某个前集实名，不同人物或没有相关候选时保留有本集依据的称谓即可；比较已有候选不能要求为所有无名人物虚构前集证据。
                """;
    }

    Prepared prepare(OutlineJob job, int episode, Prepared material, JsonNode continuity,
            List<AiMultimodalInputVO> currentInputs) throws IOException {
        ObjectNode context = material.context().deepCopy();
        ObjectNode comparison = context.putObject("priorIdentityComparison").put("version", VERSION)
                .put("currentEpisode", episode).put("continuitySha256", hash(continuity));
        comparison.put("purpose", "前集原图仅用于核对已核姓名指向及本集是否同一人物，不证明本集剧情。仅attached中的inputId是实际附件；未附原图不得声称看过。");
        ArrayNode attached = comparison.putArray("attached"), unavailable = comparison.putArray("unavailable");
        List<AiMultimodalInputVO> inputs = new ArrayList<>(currentInputs);
        Set<String> ids = new HashSet<>(); long bytes = 0;
        for (AiMultimodalInputVO input : inputs) {
            if (input.getId() == null || !ids.add(input.getId()) || input.getSize() == null || input.getSize() < 0)
                throw invalid("本集原图缺少有效编号或附件大小，不能准备前情对照");
            bytes += input.getSize();
        }
        if (inputs.size() > 32 || bytes > MAX_BYTES) throw invalid("本集原图已超过前情对照总预算");
        Map<String, ObjectNode> loaded = new LinkedHashMap<>();
        JsonNode projected = OutlineWholeEpisodePriorReferences.modelContinuity(continuity);
        for (JsonNode character : projected.path("knownCharacters")) {
            JsonNode evidence = character.path("identityEvidence");
            String reference = evidence.path("referenceId").asText();
            if (reference.isBlank()) continue;
            ObjectNode subject = JSON.objectNode().put("referenceId", reference).put("name", character.path("name").asText())
                    .put("identity", character.path("identity").asText()).put("lastSeenEpisode", character.path("lastSeenEpisode").asInt());
            JsonNode anchor = evidence.path("nativeAnchor");
            if (anchor.isMissingNode()) {
                unavailable.add(subject.put("reason", "前情有已核姓名凭证，但未保存可回看的原图；不能声称已比对外观"));
                continue;
            }
            validateAnchor(anchor, episode);
            subject.put("sourceEpisode", anchor.path("episode").asInt()).put("videoSha256", anchor.path("videoSha256").asText())
                    .put("sourceType", anchor.path("sourceType").asText());
            List<JsonNode> frames = new ArrayList<>(); frames.add(anchor.path("frame"));
            for (JsonNode neighbor : anchor.path("frame").path("contextFrames")) {
                if (frames.size() >= 9) throw invalid("前情核名上下文原图超过已注册预算");
                double distance = Math.abs(neighbor.path("timestampSeconds").asDouble(Double.NaN)
                        - anchor.path("frame").path("timestampSeconds").asDouble());
                if (!Double.isFinite(distance) || distance <= 0 || distance > 2) throw invalid("前情原图上下文时点无效");
                frames.add(neighbor);
            }
            List<AiMultimodalInputVO> additions = new ArrayList<>();
            Map<String, ObjectNode> pending = new LinkedHashMap<>(); ArrayNode mappings = JSON.arrayNode();
            long addedBytes = 0;
            for (JsonNode frame : frames) {
                String binding = frame.path("sourceRef").asText() + ":" + frame.path("sourceSha256").asText();
                ObjectNode mapping = loaded.get(binding);
                if (mapping == null) mapping = pending.get(binding);
                if (mapping == null) {
                    String id = "prior-identity-" + reference + "-" + pending.size();
                    AiMultimodalInputVO input = input(job, frame, id);
                    if (ids.contains(id)) throw invalid("前情对照附件编号与本集冲突");
                    additions.add(input); addedBytes += input.getSize();
                    mapping = JSON.objectNode().put("inputId", id).put("timestampSeconds", frame.path("timestampSeconds").asDouble())
                            .put("sourceRef", frame.path("sourceRef").asText()).put("sourceSha256", frame.path("sourceSha256").asText())
                            .put("width", frame.path("width").asInt()).put("height", frame.path("height").asInt()).put("nativeResolution", true);
                    pending.put(binding, mapping);
                }
                mappings.add(mapping.deepCopy());
            }
            if (inputs.size() + additions.size() > 32 || bytes + addedBytes > MAX_BYTES) {
                unavailable.add(subject.put("reason", "本轮本集原图和核名原图优先；该前情原图组超过32图或20MB总预算，未附入本次请求"));
                continue;
            }
            inputs.addAll(additions); bytes += addedBytes;
            for (AiMultimodalInputVO input : additions) ids.add(input.getId());
            loaded.putAll(pending); subject.set("images", mappings); attached.add(subject);
        }
        int candidates = attached.size() + unavailable.size();
        comparison.put("candidateCount", candidates).put("applicability", candidates == 0 ? "not-applicable" : "required")
                .put("applicabilityReason", candidates == 0 ? "本轮没有可比较的已核前情实名候选；仅执行本集独立身份检查"
                        : "本轮存在已核前情实名候选；逐人物判断是否相关，未附原图原因见unavailable");
        comparison.put("attachedImageCount", inputs.size() - currentInputs.size()).put("totalInputCount", inputs.size()).put("totalInputBytes", bytes);
        return new Prepared(material.key(), context, List.copyOf(inputs), material.sourceSha256(), material.cacheHit());
    }

    private static void validateAnchor(JsonNode anchor, int episode) {
        if (!anchor.isObject() || !anchor.path("episode").isIntegralNumber() || anchor.path("episode").asInt() < 1
                || anchor.path("episode").asInt() >= episode || !anchor.path("videoSha256").asText().matches("[a-f0-9]{64}")
                || !Set.of("subtitle", "nameplate").contains(anchor.path("sourceType").asText()) || !anchor.path("frame").isObject())
            throw invalid("前情实名原图凭证无效或不属于此前剧集");
    }

    private AiMultimodalInputVO input(OutlineJob job, JsonNode frame, String id) throws IOException {
        Path root = files.path(job.id() + "/whole-episode-media"), path = files.path(frame.path("sourceRef").asText());
        if (!path.startsWith(root) || path.equals(root) || !Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)
                || Files.size(path) <= 0 || Files.size(path) > 10L * 1024 * 1024)
            throw invalid("前情核名原图不属于本任务或超过单图预算");
        for (Path cursor = path; !cursor.equals(root); cursor = cursor.getParent())
            if (Files.isSymbolicLink(cursor)) throw invalid("前情核名原图路径不能经过符号链接");
        if (Files.isSymbolicLink(root)) throw invalid("前情核名原图根目录不能是符号链接");
        byte[] data = Files.readAllBytes(path);
        if (!digest(data).equals(frame.path("sourceSha256").asText())) throw invalid("前情核名原图哈希已变化");
        var image = ImageIO.read(new ByteArrayInputStream(data));
        double time = frame.path("timestampSeconds").asDouble(Double.NaN);
        if (image == null || image.getWidth() != frame.path("width").asInt() || image.getHeight() != frame.path("height").asInt()
                || !frame.path("nativeResolution").asBoolean() || !Double.isFinite(time) || time < 0)
            throw invalid("前情核名原图的时点或原尺寸与凭证不符");
        AiMultimodalInputVO input = new AiMultimodalInputVO(); input.setId(id); input.setName(id + ".jpg");
        input.setInputType("image"); input.setMimeType("image/jpeg"); input.setTransport("base64");
        input.setSize((long) data.length); input.setData(Base64.getEncoder().encodeToString(data)); return input;
    }

    private static String digest(byte[] data) {
        try { return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data)); }
        catch (NoSuchAlgorithmException impossible) { throw new IllegalStateException(impossible); }
    }
    private static String hash(JsonNode value) { return OutlineWorkflowCheckpoints.fingerprint(value.toString()); }
    private static BusinessException invalid(String message) { return new BusinessException(502, message); }
}
