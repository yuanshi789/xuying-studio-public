package com.stonewu.fusion.service.outline.workflow;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** 将已通过稿提炼的通用取舍标准显式提供给无工具调用的写审阶段。 */
final class OutlineNarrativeStandard {
    private static final String RESOURCE = "/agentscope/skills/video-outline-extract/references/narrative-standard.md";
    private static final String TEXT = load();

    private OutlineNarrativeStandard() { }
    static String instructions() { return TEXT; }
    static String fingerprint() {
        return OutlineWorkflowCheckpoints.fingerprint(TEXT + OutlineWritingStyle.fingerprint());
    }
    private static String load() {
        try (InputStream input = OutlineNarrativeStandard.class.getResourceAsStream(RESOURCE)) {
            if (input == null) throw new IllegalStateException("Missing bundled outline narrative standard");
            return new String(input.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException failure) {
            throw new IllegalStateException("Cannot load bundled outline narrative standard", failure);
        }
    }
}
