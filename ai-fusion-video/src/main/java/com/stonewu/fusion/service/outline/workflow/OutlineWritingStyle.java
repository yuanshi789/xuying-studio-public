package com.stonewu.fusion.service.outline.workflow;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** 用户通过稿只提供篇幅与叙事组织示例，不能作为当前视频的剧情来源。 */
final class OutlineWritingStyle {
    private static final String RESOURCE = "/agentscope/skills/video-outline-extract/references/approved-style-example.json";
    private static final String EXAMPLE = load();
    private static final String FINGERPRINT = OutlineWorkflowCheckpoints.fingerprint(EXAMPLE);

    private OutlineWritingStyle() { }

    static String fingerprint() { return FINGERPRINT; }

    static String example() {
        return """
                以下是另一部剧中用户已通过的一集样稿，仅供学习三档的信息层次、自然叙述与篇幅。
                样例不是当前视频证据。不能借用其中的人名、关系、道具、金额、心理、情节或措辞填当前稿；当前稿每项事实仍以本次实际视频材料为准。
                简介抓主冲突，梗概补足推动变化的关键交涉，正文展开完整的要求、回应和结果；不要求每个字段塞入同样多的节点。
                样例按不计标点空白口径为48/194/465字，适用于50/200/500字±10%；本次仍须执行下方实际允许范围，不照搬样例字数。
                approvedStyleExample：
                """ + EXAMPLE + "\n样例到此结束。只为本次实际视频材料生成大纲。\n";
    }

    private static String load() {
        try (InputStream input = OutlineWritingStyle.class.getResourceAsStream(RESOURCE)) {
            if (input == null) throw new IllegalStateException("Missing bundled outline writing example");
            return new String(input.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException failure) {
            throw new IllegalStateException("Cannot load bundled outline writing example", failure);
        }
    }
}
