package com.stonewu.fusion.service.ai.proxy;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.agentscope.core.model.transport.HttpRequest;
import io.agentscope.core.model.transport.HttpTransportConfig;
import io.agentscope.core.model.transport.HttpTransportException;
import io.agentscope.core.model.transport.OkHttpTransport;
import okhttp3.Call;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okhttp3.ResponseBody;
import reactor.core.publisher.Flux;
import reactor.core.publisher.FluxSink;
import reactor.core.scheduler.Schedulers;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;

/**
 * 固定大纲步骤的 SDK transport：取消订阅时主动打断本次 HTTP 读取。
 * 保留 SDK client 配置和请求格式；不关闭共享 client，也不在取消回调等待读取线程。
 */
public final class CancellableOutlineHttpTransport extends OkHttpTransport {

    private static final MediaType JSON = MediaType.get("application/json; charset=utf-8");
    private static final ObjectMapper STREAM_JSON = new ObjectMapper();
    // 专用 transport 的所有实例共用；计数覆盖真实 HTTP 读取而非 SDK 终态。
    private static final Semaphore REQUEST_SLOTS = new Semaphore(8, true);
    private static final long CANCELLATION_POLL_MS = 100;

    public CancellableOutlineHttpTransport(HttpTransportConfig config) {
        super(config);
    }

    public CancellableOutlineHttpTransport(OkHttpClient client, HttpTransportConfig config) {
        super(client, config);
    }

    @Override
    public Flux<String> stream(HttpRequest request) {
        return Flux.<String>create(sink -> read(request, sink))
                .subscribeOn(Schedulers.boundedElastic());
    }

    private void read(HttpRequest request, FluxSink<String> sink) {
        Call call = getClient().newCall(buildRequest(request));
        sink.onCancel(call::cancel);
        if (!acquireRequestSlot(call, sink)) {
            return;
        }

        // 本次获槽后的单读线程统计：开始、最后完整行、行数、字符数；不保存内容。
        long[] activity = {System.nanoTime(), 0L, 0L, 0L};
        Throwable failure = null;
        // 先释放网络及 reader，再交付终止信号；onCancel 只能 cancel Call，不能 close reader。
        try (Response response = call.execute()) {
            ResponseBody body = response.body();
            if (!response.isSuccessful()) {
                String errorBody = readErrorBody(body);
                throw new HttpTransportException("HTTP error: " + response.code(), response.code(), errorBody);
            }
            if (body != null) {
                try (BufferedReader reader = new BufferedReader(
                        new InputStreamReader(body.byteStream(), StandardCharsets.UTF_8))) {
                    boolean ndjson = "ndjson".equals(request.getHeaders().get("X-AgentScope-Stream-Format"));
                    readLines(reader, ndjson, !ndjson && isChatCompletion(request), sink, activity);
                }
            } else if (isChatCompletion(request)) {
                throw incomplete("missing_body");
            }
        } catch (IOException error) {
            failure = new HttpTransportException(streamFailureMetadata(error, activity), error);
        } catch (RuntimeException error) {
            failure = error;
        } finally {
            // 即使 SDK 已收到 cancel，也须等 Response/reader 真正退出后才能复用。
            REQUEST_SLOTS.release();
        }
        if (!sink.isCancelled()) {
            if (failure == null) {
                sink.complete();
            } else {
                sink.error(failure);
            }
        }
    }

    private static boolean acquireRequestSlot(Call call, FluxSink<String> sink) {
        try {
            while (!sink.isCancelled() && !call.isCanceled()) {
                if (!REQUEST_SLOTS.tryAcquire(CANCELLATION_POLL_MS, TimeUnit.MILLISECONDS)) continue;
                // 等待期间取消的订阅不能在获槽后发送 HTTP。
                if (sink.isCancelled() || call.isCanceled()) {
                    REQUEST_SLOTS.release();
                    return false;
                }
                return true;
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            call.cancel();
            if (!sink.isCancelled())
                sink.error(new HttpTransportException("Interrupted while waiting for outline request capacity", interrupted));
        }
        return false;
    }

    private static String readErrorBody(ResponseBody body) {
        try {
            return body == null ? null : body.string();
        } catch (IOException error) {
            // 与 SDK 原行为一致：错误正文读取失败仍保留已知 HTTP 状态及其重试语义。
            return null;
        }
    }

    private static boolean isChatCompletion(HttpRequest request) throws IOException {
        if (request.getBody() == null || request.getBody().isBlank()) return false;
        JsonNode body = STREAM_JSON.readTree(request.getBody());
        return body != null && body.isObject() && body.path("stream").isBoolean()
                && body.path("stream").booleanValue() && body.path("model").isTextual()
                && body.path("messages").isArray();
    }

    private static void readLines(BufferedReader reader, boolean ndjson, boolean requireChatTermination,
            FluxSink<String> sink, long[] activity) throws IOException {
        boolean stopSeen = false;
        List<String> terminalEvents = new ArrayList<>();
        int terminalCharacters = 0;
        // 沿用 SDK 的逐行 SSE/NDJSON 解释，不重新格式化模型请求或响应内容。
        while (!sink.isCancelled()) {
            String line = reader.readLine();
            if (line == null || sink.isCancelled()) {
                if (line == null && requireChatTermination && !sink.isCancelled())
                    throw incomplete(stopSeen ? "missing_done" : "missing_stop_and_done");
                return;
            }
            activity[1] = System.nanoTime();
            activity[2]++;
            activity[3] += line.length();
            if (line.isEmpty()) {
                continue;
            }
            if (ndjson) {
                sink.next(line);
            } else if (line.startsWith("data:")) {
                String data = line.substring(5).trim();
                if ("[DONE]".equals(data)) {
                    if (requireChatTermination && !stopSeen) throw incomplete("missing_stop");
                    for (String terminal : terminalEvents) {
                        if (sink.isCancelled()) return;
                        sink.next(terminal);
                    }
                    return;
                }
                if (!data.isEmpty()) {
                    if (requireChatTermination) {
                        JsonNode packet;
                        try {
                            packet = STREAM_JSON.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).readTree(data);
                        } catch (IOException malformed) {
                            throw incomplete("invalid_sse_json");
                        }
                        JsonNode choices = packet.path("choices");
                        if (choices.isArray() && !choices.isEmpty()) {
                            if (stopSeen) throw incomplete("choice_after_stop");
                            if (choices.size() != 1 || !choices.path(0).path("index").isIntegralNumber()
                                    || choices.path(0).path("index").intValue() != 0)
                                throw incomplete("unexpected_choice");
                            JsonNode reason = choices.path(0).get("finish_reason");
                            if (reason != null && !reason.isNull()) {
                                if (!reason.isTextual() || !"stop".equals(reason.textValue()))
                                    throw incomplete("non_stop_finish_reason");
                                stopSeen = true;
                            }
                        }
                    }
                    // 不提前交付 stop；SDK/Agent 只能在 [DONE] 到达后观察正常终态。
                    if (stopSeen) {
                        terminalCharacters += data.length();
                        if (terminalEvents.size() >= 64 || terminalCharacters > 262_144)
                            throw incomplete("excessive_terminal_events");
                        terminalEvents.add(data);
                    } else sink.next(data);
                }
            }
        }
    }

    private static IncompleteOutlineStreamException incomplete(String reason) {
        return new IncompleteOutlineStreamException("Incomplete outline chat stream [reason=" + reason + "]");
    }

    /** 不触发 SDK 内层重试；交给持久 ModelRunner 原有的最多两次阶段重试，避免预算相乘。 */
    private static final class IncompleteOutlineStreamException extends RuntimeException {
        private IncompleteOutlineStreamException(String message) { super(message); }
    }

    private static String streamFailureMetadata(IOException error, long[] activity) {
        long now = System.nanoTime();
        StringBuilder classes = new StringBuilder();
        Throwable cause = error;
        for (int depth = 0; cause != null && depth < 6; depth++) {
            if (depth > 0) classes.append(" -> ");
            classes.append(cause.getClass().getName());
            if (cause.getCause() == cause) break;
            cause = cause.getCause();
        }
        // 异常原文可能携带 URL/请求数据；只输出类型与数值，原 cause 仍保留给内部重试分类。
        return "Streaming request failed [causeTypes=" + classes
                + ", elapsedMs=" + TimeUnit.NANOSECONDS.toMillis(now - activity[0])
                + ", receivedLines=" + activity[2]
                + ", receivedChars=" + activity[3]
                + ", lastLineAgeMs=" + (activity[1] == 0L ? -1L
                        : TimeUnit.NANOSECONDS.toMillis(now - activity[1])) + "]";
    }

    private static Request buildRequest(HttpRequest request) {
        Request.Builder builder = new Request.Builder().url(request.getUrl());
        request.getHeaders().forEach(builder::addHeader);
        String body = request.getBody();
        String method = request.getMethod().toUpperCase(Locale.ROOT);
        switch (method) {
            case "GET" -> builder.get();
            case "POST" -> builder.post(RequestBody.create(body == null ? "" : body, JSON));
            case "PUT" -> builder.put(RequestBody.create(body == null ? "" : body, JSON));
            case "DELETE" -> {
                if (body == null) {
                    builder.delete();
                } else {
                    builder.delete(RequestBody.create(body, JSON));
                }
            }
            default -> builder.method(method, body == null ? null : RequestBody.create(body, JSON));
        }
        return builder.build();
    }
}
