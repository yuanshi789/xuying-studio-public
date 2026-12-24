package com.stonewu.fusion.service.outline.workflow;

import com.stonewu.fusion.entity.ai.AgentRun;
import com.stonewu.fusion.enums.ai.AgentRunStatus;
import com.stonewu.fusion.enums.ai.AgentRuntimeErrorCode;

import java.net.ConnectException;
import java.net.http.HttpConnectTimeoutException;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 只把已确认的传输类型及受控阶段名称带到前台，不复制 provider 原始消息。 */
final class OutlineWorkflowFailureDetail {
    private static final Pattern CONNECTION_DIAGNOSTIC = Pattern.compile(
            "^HTTP transport error during streaming: Streaming request failed \\[causeTypes="
                    + "(?:[A-Za-z0-9_.$]+ -> )*(?:java\\.net\\.ConnectException|java\\.net\\.http\\.HttpConnectTimeoutException)"
                    + "(?: -> [A-Za-z0-9_.$]+)*, elapsedMs=[0-9]+,");
    private static final Pattern EPISODE_STAGE = Pattern.compile(
            "^(whole-(?:transcribe|original|review|repair)|quality-repair|narrative-quality|visual-continuity|"
                    + "project-video-extract|original|replacement|evidence|quality)-([1-9][0-9]{0,5})(?:-(.*))?$");

    private static final Pattern REPLACEMENT_STAGE = Pattern.compile(
            "^replacement-(plan|mapping|generate|review|repair|consolidate|final-review|final-repair)-[a-f0-9]{32}$");

    private OutlineWorkflowFailureDetail() { }

    static boolean modelTimeout(AgentRun run) {
        if (run == null || !AgentRunStatus.FAILED.name().equals(run.getStatus())) return false;
        if (AgentRuntimeErrorCode.MODEL_TIMEOUT.name().equals(run.getErrorCode())) return true;
        return AgentRuntimeErrorCode.AGENTSCOPE_INTERNAL_ERROR.name().equals(run.getErrorCode())
                && run.getErrorMessage() != null
                && run.getErrorMessage().matches("Model request timeout after PT[0-9HMS.]+");
    }

    static boolean connectionFailure(Throwable failure, AgentRun run) {
        if (run != null) {
            if (!AgentRunStatus.FAILED.name().equals(run.getStatus())) return false;
            if (!AgentRuntimeErrorCode.AGENTSCOPE_INTERNAL_ERROR.name().equals(run.getErrorCode())
                    && !AgentRuntimeErrorCode.MODEL_TIMEOUT.name().equals(run.getErrorCode())) return false;
            if (run.getErrorMessage() != null && CONNECTION_DIAGNOSTIC.matcher(run.getErrorMessage()).find()) return true;
        }
        Throwable current = failure;
        for (int depth = 0; current != null && depth < 8; depth++, current = current.getCause()) {
            if (current instanceof ConnectException || current instanceof HttpConnectTimeoutException) return true;
        }
        return false;
    }

    static String stage(String key) {
        if (key == null) return "大纲处理";
        Matcher replacement = REPLACEMENT_STAGE.matcher(key);
        if (replacement.matches()) return switch (replacement.group(1)) {
            case "plan" -> "自动替换方案生成";
            case "mapping" -> "替换表匹配";
            case "generate" -> "替换大纲生成";
            case "review" -> "替换大纲审校";
            case "repair" -> "替换大纲修订";
            case "consolidate" -> "替换核心事件和人物归并";
            case "final-review" -> "替换核心事件和人物审校";
            case "final-repair" -> "替换核心事件和人物修订";
            default -> throw new IllegalStateException("Unexpected replacement stage");
        };
        Matcher match = EPISODE_STAGE.matcher(key);
        if (match.matches()) {
            String name = switch (match.group(1)) {
                case "whole-transcribe" -> "视频文字识别";
                case "whole-original", "original", "project-video-extract" -> "原文大纲生成";
                case "whole-review" -> match.group(3) != null && match.group(3).startsWith("identity-")
                        ? "姓名核字" : "大纲审校";
                case "whole-repair", "quality-repair" -> "大纲修订";
                case "replacement" -> "替换大纲生成";
                case "evidence", "visual-continuity" -> "视频内容核对";
                default -> "大纲审校";
            };
            return "第" + match.group(2) + "集" + name;
        }
        if (key.startsWith("project-video-consolidate-") || key.startsWith("consolidate-") || key.startsWith("core-quality-") || key.startsWith("core-repair-"))
            return "全剧事件和人物归并";
        if ("mapping".equals(key)) return "替换表匹配";
        return "大纲处理";
    }

    static long connectionRetryDelayMillis(int retry, long spreadMillis) {
        if (retry < 1 || retry > 2 || spreadMillis < 0 || spreadMillis >= 5_000)
            throw new IllegalArgumentException("Invalid connection retry delay");
        return (retry == 1 ? 5_000L : 15_000L) + spreadMillis;
    }
}
