package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.workflow.OutlineWholeEpisodeMedia.Prepared;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.io.IOException;

/** 原片核验在发送给模型之前完成。对外只发送有序画面、时间和转写，不发送内部文件引用。 */
@Component
@RequiredArgsConstructor
class OutlineProjectFrameInputs {
    private final OutlineWholeEpisodeMedia media;
    private final OutlineWholeEpisodeAudio audio;
    private final OutlineWorkflowStore store;
    private final OutlineWorkflowFiles files;
    private final ObjectMapper mapper;

    Prepared prepare(OutlineJob job, int episode, String expected) {
        String source = job.payload().path("videos").path(String.valueOf(episode)).path("path").asText();
        if (!expected.equals(files.fileSha256(source))) throw changed(episode);
        store.progress(job, "正在读取第" + episode + "集画面与字幕");
        Prepared images = media.prepare(job, episode);
        if (!expected.equals(images.sourceSha256()) || images.inputs().isEmpty()) throw changed(episode);
        store.progress(job, "正在核对第" + episode + "集音轨并转写对白");
        try {
            Prepared evidence = audio.supplement(job, episode, images);
            if (!expected.equals(files.fileSha256(source))) throw changed(episode);
            ObjectNode context = mapper.createObjectNode();
            for (String key : new String[]{"episode", "durationSeconds", "hasAudio", "segments", "coverageNotes"})
                context.set(key, evidence.context().path(key).deepCopy());
            var attachments = context.putArray("images");
            for (JsonNode image : images.context().path("images")) {
                ObjectNode entry = attachments.addObject().put("kind", image.path("kind").asText())
                        .put("columns", image.path("columns").asInt());
                var times = entry.putArray("seconds");
                for (JsonNode frame : image.path("frames")) times.add(frame.path("timestampSeconds").asDouble());
            }
            return new Prepared(evidence.key(), context, images.inputs(), expected, evidence.cacheHit());
        } catch (IOException failure) {
            throw new BusinessException(502, "第" + episode + "集语音证据保存失败，已保留原片和画面检查点");
        }
    }

    private BusinessException changed(int episode) {
        return new BusinessException(409, "第" + episode + "集原片或画面与上传时不一致，请重新上传");
    }
}
