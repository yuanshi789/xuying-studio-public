package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.ai.vo.AiMultimodalInputVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;
import com.stonewu.fusion.service.outline.workflow.OutlineIdentityReferences.Reference;

import javax.imageio.ImageIO;
import javax.imageio.IIOImage;
import javax.imageio.ImageWriteParam;
import javax.imageio.ImageWriter;
import javax.imageio.stream.MemoryCacheImageOutputStream;
import java.awt.image.BufferedImage;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.TreeMap;

/** 从已有帧中绑定整集对照附件；不重新抽帧，也不从文字推定角色对应。 */
final class OutlineEpisodeVisualContinuity {
    private static final int MAX_FRAMES = 120;
    private static final int MAX_INPUTS = 8;
    private static final int MAX_REFERENCE_FRAMES = 12;
    private static final int REFERENCE_FRAMES_PER_INPUT = 6;
    private static final int MAX_FRAME_SIDE = 640;
    private static final int MAX_INPUT_BYTES = 10 * 1024 * 1024;
    private static final int MAX_TOTAL_BYTES = 20 * 1024 * 1024;
    private static final int GAP = 6;

    private OutlineEpisodeVisualContinuity() { }

    static List<Frame> orderedFrames(OutlineVideoEvidenceRespVO evidence) {
        TreeMap<Double, Frame> timeline = new TreeMap<>();
        for (var chunk : evidence.chunks()) for (Frame frame : chunk.frames()) {
            if (!Double.isFinite(frame.timestampSeconds()) || frame.timestampSeconds() < 0
                    || frame.timestampSeconds() > evidence.durationSeconds())
                throw new BusinessException(502, "整集画面对照缺少有效帧时间戳");
            timeline.putIfAbsent(frame.timestampSeconds(), frame);
        }
        if (timeline.size() > MAX_FRAMES) throw new BusinessException(502, "整集已有视频帧超过120幅，不能静默丢弃画面");
        return List.copyOf(timeline.values());
    }

    static Request request(int episode, ObjectNode material, List<Frame> frames) {
        return request(episode, material, frames, List.of());
    }

    static Request request(int episode, ObjectNode material, List<Frame> frames, List<Reference> references) {
        if (frames.isEmpty() || frames.size() > MAX_FRAMES)
            throw new IllegalArgumentException("整集画面对照必须包含1至120幅已有视频帧");
        validateReferences(episode, references);
        ObjectNode context = material.deepCopy();
        context.put("episode", episode).put("chunkIndex", 0).put("startSeconds", 0)
                .put("endSeconds", material.path("durationSeconds").asDouble()).put("attachmentLayout", "full-grid-v4")
                .put("continuityRules", "historical-candidates-v6");
        ArrayNode attachments = context.putArray("frames");
        ArrayNode referenceAttachments = context.putArray("referenceFrames");
        ArrayNode hashes = attachments.arrayNode();
        List<AiMultimodalInputVO> inputs = new ArrayList<>();
        int referenceInputCount = (references.size() + REFERENCE_FRAMES_PER_INPUT - 1) / REFERENCE_FRAMES_PER_INPUT;
        int currentInputLimit = MAX_INPUTS - referenceInputCount;
        int groupSize = (frames.size() + currentInputLimit - 1) / currentInputLimit;
        for (int index = 0; index < frames.size(); index += groupSize) {
            String id = "episode-frame-" + inputs.size();
            List<Frame> group = frames.subList(index, Math.min(index + groupSize, frames.size()));
            int columns = columns(group.size());
            for (int position = 0; position < group.size(); position++)
                addCell(attachments, hashes, id, inputs.size(), position / columns, position % columns, group.get(position))
                        .put("sourceEpisode", episode).put("scope", "current-episode");
            addGrid(inputs, id, "第" + episode + "集 对照图" + (inputs.size() + 1) + "（"
                    + group.getFirst().timestampSeconds() + "–" + group.getLast().timestampSeconds() + "秒）", group);
        }
        for (int index = 0; index < references.size(); index += REFERENCE_FRAMES_PER_INPUT) {
            String id = "character-reference-" + index / REFERENCE_FRAMES_PER_INPUT;
            List<Reference> group = references.subList(index, Math.min(index + REFERENCE_FRAMES_PER_INPUT, references.size()));
            int columns = columns(group.size());
            for (int position = 0; position < group.size(); position++) {
                Reference reference = group.get(position);
                ObjectNode binding = addCell(referenceAttachments, hashes, id, inputs.size(),
                        position / columns, position % columns, reference.frame());
                binding.put("sourceEpisode", reference.sourceEpisode()).put("scope", "past-episode-reference")
                        .put("candidateOnly", true).put("relationshipScope", "source-episode-only")
                        .put("referenceKind", reference.visualIdentities().isEmpty()
                                ? "subtitle-name-candidate" : "model-matched-frame");
                ArrayNode mentions = binding.putArray("mentions");
                for (var mention : reference.mentions()) mentions.addObject().put("candidateName", mention.candidateName())
                        .put("subtitleStartSeconds", mention.subtitleStartSeconds())
                        .put("subtitleEndSeconds", mention.subtitleEndSeconds()).put("subtitleText", mention.subtitleText());
                ArrayNode visualIdentities = binding.putArray("visualIdentities");
                for (var identity : reference.visualIdentities()) visualIdentities.addObject().put("name", identity.name())
                        .put("label", identity.label()).put("basis", identity.basis());
            }
            addGrid(inputs, id, "过去集人物候选参考（字幕提及或模型视觉对应仍须核对，关系仅属原时点）",
                    group.stream().map(Reference::frame).toList());
        }
        String key = OutlineWorkflowCheckpoints.key("visual-continuity-" + episode, context, hashes);
        return new Request(key, context, List.copyOf(inputs));
    }

    private static void validateReferences(int episode, List<Reference> references) {
        if (references == null || references.size() > MAX_REFERENCE_FRAMES)
            throw new IllegalArgumentException("过去集人物参考画面不能超过12幅");
        for (Reference reference : references) {
            if (reference == null || reference.sourceEpisode() <= 0 || reference.sourceEpisode() >= episode
                    || reference.frame() == null || !Double.isFinite(reference.frame().timestampSeconds())
                    || reference.frame().timestampSeconds() < 0 || reference.mentions() == null
                    || reference.visualIdentities() == null
                    || reference.mentions().isEmpty() && reference.visualIdentities().isEmpty())
                throw new BusinessException(502, "人物参考必须来自此前剧集，并保留有效画面及字幕候选依据或视觉对应依据");
            for (var mention : reference.mentions()) if (mention == null || mention.candidateName() == null
                    || mention.candidateName().isBlank() || mention.subtitleText() == null || mention.subtitleText().isBlank()
                    || !Double.isFinite(mention.subtitleStartSeconds()) || !Double.isFinite(mention.subtitleEndSeconds())
                    || mention.subtitleStartSeconds() < 0 || mention.subtitleEndSeconds() <= mention.subtitleStartSeconds())
                throw new BusinessException(502, "人物参考缺少有效候选姓名、原字幕及时间窗");
            for (var identity : reference.visualIdentities()) if (identity == null || identity.name() == null
                    || identity.name().isBlank() || identity.label() == null || identity.label().isBlank()
                    || identity.basis() == null || identity.basis().isBlank())
                throw new BusinessException(502, "人物参考缺少模型视觉对应的姓名、称谓或依据");
        }
    }

    static ObjectNode addCell(ArrayNode attachments, ArrayNode hashes, String id, int attachmentIndex,
            int row, int column, Frame frame) {
        ObjectNode binding = attachments.addObject().put("inputId", id).put("attachmentIndex", attachmentIndex)
                .put("row", row).put("column", column).put("timestampSeconds", frame.timestampSeconds())
                .put("resourceUrl", frame.resourceUrl());
        hashes.add(OutlineWorkflowCheckpoints.fingerprint(frame.data()));
        return binding;
    }

    static int columns(int size) { return Math.min(4, (int) Math.ceil(Math.sqrt(size))); }

    static void addGrid(List<AiMultimodalInputVO> inputs, String id, String name, List<Frame> group) {
        byte[] picture = compose(group, columns(group.size()));
        long totalBytes = picture.length + inputs.stream().mapToLong(AiMultimodalInputVO::getSize).sum();
        if (inputs.size() >= MAX_INPUTS || picture.length > MAX_INPUT_BYTES || totalBytes > MAX_TOTAL_BYTES)
            throw new BusinessException(502, "整集对照图超过模型附件大小限制（最多8图、单图10MB、合计20MB），原始素材已保留");
        AiMultimodalInputVO input = new AiMultimodalInputVO();
        input.setId(id); input.setName(name);
        input.setInputType("image"); input.setMimeType("image/jpeg"); input.setTransport("base64");
        input.setData(Base64.getEncoder().encodeToString(picture)); input.setSize((long) picture.length);
        inputs.add(input);
    }

    private static byte[] compose(List<Frame> frames, int columns) {
        try {
            List<BufferedImage> originals = new ArrayList<>();
            int cellWidth = 0, cellHeight = 0;
            for (Frame frame : frames) {
                BufferedImage image = decode(frame);
                originals.add(image);
                cellWidth = Math.max(cellWidth, image.getWidth());
                cellHeight = Math.max(cellHeight, image.getHeight());
            }
            int rows = (frames.size() + columns - 1) / columns;
            BufferedImage picture = new BufferedImage(columns * cellWidth + (columns - 1) * GAP,
                    rows * cellHeight + (rows - 1) * GAP, BufferedImage.TYPE_INT_RGB);
            int[] background = new int[picture.getWidth()];
            Arrays.fill(background, 0xffffff);
            for (int y = 0; y < picture.getHeight(); y++)
                picture.setRGB(0, y, picture.getWidth(), 1, background, 0, picture.getWidth());
            for (int index = 0; index < originals.size(); index++)
                copyPixels(originals.get(index), picture, index % columns * (cellWidth + GAP),
                        index / columns * (cellHeight + GAP));
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            ImageWriter writer = ImageIO.getImageWritersByFormatName("jpeg").next();
            try (var output = new MemoryCacheImageOutputStream(bytes)) {
                writer.setOutput(output);
                ImageWriteParam parameters = writer.getDefaultWriteParam();
                parameters.setCompressionMode(ImageWriteParam.MODE_EXPLICIT);
                parameters.setCompressionQuality(0.95f);
                writer.write(null, new IIOImage(picture, null, null), parameters);
                output.flush();
            } finally { writer.dispose(); }
            return bytes.toByteArray();
        } catch (IOException | IllegalArgumentException exception) {
            throw new BusinessException(502, "已有视频帧无法生成整集对照图，原始素材已保留");
        }
    }

    private static void copyPixels(BufferedImage source, BufferedImage target, int offsetX, int offsetY) {
        int[] pixels = source.getRGB(0, 0, source.getWidth(), source.getHeight(), null, 0, source.getWidth());
        target.setRGB(offsetX, offsetY, source.getWidth(), source.getHeight(), pixels, 0, source.getWidth());
    }

    private static BufferedImage decode(Frame frame) throws IOException {
        BufferedImage image = ImageIO.read(new ByteArrayInputStream(Base64.getDecoder().decode(frame.data())));
        if (image == null) throw new IOException("Frame has no supported image");
        if (image.getWidth() > MAX_FRAME_SIDE || image.getHeight() > MAX_FRAME_SIDE)
            throw new IOException("Source frame exceeds the existing extraction size limit");
        return image;
    }

    record Request(String key, JsonNode context, List<AiMultimodalInputVO> inputs) { }
}
