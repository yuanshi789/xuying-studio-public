package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Frame;

import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** 校验模型选择的姓名视觉参考只引用本次真实原帧；位置有效不等于人物对应已成为真值。 */
final class OutlineVisualIdentityAnchors {
    static final int MAX_ANCHORS = 12;

    private OutlineVisualIdentityAnchors() { }

    /** 通用证据结构验证后调用；返回原对象，不补锚点、不就近吸附时间戳，也不改写身份。 */
    static JsonNode validate(JsonNode value, List<Frame> currentFrames) {
        if (value == null || !value.isObject() || !value.path("identities").isArray()
                || !value.path("identityAnchors").isArray() || value.path("identityAnchors").size() > MAX_ANCHORS)
            throw new BusinessException(502, "人物视觉锚点必须是最多12条的列表");
        if (currentFrames == null) throw invalidFrames();
        Set<Double> timestamps = new HashSet<>();
        for (Frame frame : currentFrames) {
            if (frame == null || !Double.isFinite(frame.timestampSeconds()) || frame.timestampSeconds() < 0)
                throw invalidFrames();
            timestamps.add(frame.timestampSeconds());
        }
        Set<String> selectedNames = new HashSet<>();
        JsonNode identities = value.path("identities");
        for (JsonNode anchor : value.path("identityAnchors")) {
            JsonNode index = anchor.path("identityIndex");
            if (!anchor.isObject() || !index.isIntegralNumber() || !index.canConvertToInt()
                    || index.asInt() < 0 || index.asInt() >= identities.size())
                throw invalidIdentity();
            JsonNode name = identities.get(index.asInt()).path("name");
            if (!name.isTextual() || name.asText().isBlank()) throw invalidIdentity();
            if (!selectedNames.add(name.asText().strip()))
                throw new BusinessException(502, "同一已命名人物只能选择一幅当前视觉锚点");
            JsonNode timestamp = anchor.path("timestampSeconds");
            if (!timestamp.isNumber() || !Double.isFinite(timestamp.asDouble())
                    || !timestamps.contains(timestamp.asDouble()))
                throw new BusinessException(502, "人物视觉锚点必须精确对应本集已提供的真实帧时间戳");
        }
        return value;
    }

    private static BusinessException invalidIdentity() {
        return new BusinessException(502, "人物视觉锚点未对应到本次已命名人物");
    }

    private static BusinessException invalidFrames() {
        return new BusinessException(502, "人物视觉锚点缺少有效的本集画面时间戳");
    }
}
