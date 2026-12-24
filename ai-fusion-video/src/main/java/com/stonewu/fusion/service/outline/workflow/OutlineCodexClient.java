package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Set;

/** 私有 runner HTTP 边界；没有模型调用回退，网络异常不能证明执行器已经退出。 */
@Component
public class OutlineCodexClient {
    private final ObjectMapper mapper;
    private final URI base;
    private final HttpClient http;
    private final Path tokenFile;
    @Value("${OUTLINE_CODEX_NATIVE_RUNNER_URL:}")
    private String nativeRunnerUrl = "";
    @Value("${OUTLINE_CODEX_REPLACEMENT_NATIVE_RUNNER_URL:}")
    private String replacementNativeRunnerUrl = "";
    private String boundRoute = OutlineCodexNativeVideoProfile.LEGACY_ROUTE;

    @Autowired
    public OutlineCodexClient(ObjectMapper mapper,
            @Value("${OUTLINE_CODEX_RUNNER_URL:http://outline-codex:8093}") String url,
            @Value("${OUTLINE_CODEX_AUTH_TOKEN_FILE:/run/secrets/codex-runner-token}") String tokenFile) {
        this.mapper = mapper;
        this.tokenFile = Path.of(tokenFile);
        this.base = URI.create(url.endsWith("/") ? url : url + "/");
        this.http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    }

    private OutlineCodexClient(OutlineCodexClient original, URI base, String route) {
        this.mapper = original.mapper;
        this.tokenFile = original.tokenFile;
        this.http = original.http;
        this.base = base;
        this.nativeRunnerUrl = original.nativeRunnerUrl;
        this.replacementNativeRunnerUrl = original.replacementNativeRunnerUrl;
        this.boundRoute = route;
    }

    /** 选择仅由服务端配置的路由；快照不接受任意URL。 */
    public OutlineCodexClient forRequest(JsonNode request) {
        return forRoute(OutlineCodexNativeVideoProfile.requestRoute(request));
    }

    private OutlineCodexClient forRoute(String route) {
        OutlineCodexNativeVideoProfile.validateRoute(route);
        if (route.equals(boundRoute)) return this;
        if (!OutlineCodexNativeVideoProfile.NATIVE_ROUTE.equals(route)
                && !OutlineCodexNativeVideoProfile.NATIVE_REPLACEMENT_ROUTE.equals(route))
            throw new BusinessException(422, "不能将Codex执行器切回旧任务路由");
        URI target;
        try {
            String configuredUrl = OutlineCodexNativeVideoProfile.NATIVE_REPLACEMENT_ROUTE.equals(route)
                    ? replacementNativeRunnerUrl : nativeRunnerUrl;
            target = URI.create(configuredUrl.endsWith("/") ? configuredUrl : configuredUrl + "/");
        } catch (IllegalArgumentException invalid) {
            throw new BusinessException(503, "原视频执行器地址配置无效");
        }
        if (!"http".equals(target.getScheme()) || target.getHost() == null || target.getUserInfo() != null
                || target.getQuery() != null || target.getFragment() != null || !"/".equals(target.getPath()))
            throw new BusinessException(503, "原视频执行器尚未配置私有地址");
        return new OutlineCodexClient(this, target, route);
    }

    public JsonNode find(JsonNode request) { return find(request, ""); }
    public JsonNode findControl(JsonNode request) { return find(request, "control"); }
    public JsonNode findProgress(JsonNode request) { return find(request, "progress"); }

    private JsonNode find(JsonNode request, String view) {
        String jobId = id(request.path("jobId").asText());
        int revision = request.path("revision").asInt(-1);
        if (revision < 0) throw new BusinessException(502, "Codex 执行请求缺少有效修订号");
        String fingerprint = request.path("inputFingerprint").asText();
        if (!fingerprint.matches("[a-f0-9]{64}")) throw new BusinessException(502, "Codex 执行请求指纹无效");
        return forRequest(request).call("GET", "v1/runs/by-input?jobId=" + query(jobId)
                + "&revision=" + revision + "&inputFingerprint=" + query(fingerprint)
                + (view.isEmpty() ? "" : "&view=" + view), null, true);
    }
    public JsonNode create(JsonNode request) { return forRequest(request).call("POST", "v1/runs", request); }
    public JsonNode get(String runId) { return call("GET", "v1/runs/" + id(runId), null); }
    public JsonNode getControl(String runId) { return call("GET", "v1/runs/" + id(runId) + "?view=control", null); }
    public JsonNode getProgress(String runId) { return call("GET", "v1/runs/" + id(runId) + "?view=progress", null); }
    /** Authenticated source/ancestry inspection only; this endpoint must not create or change a run. */
    public JsonNode preflightRecovery(JsonNode request) {
        ObjectNode body = mapper.createObjectNode();
        body.set("request", request.deepCopy());
        return forRequest(request).call("POST", "v1/runs/" + id(OutlineCodexHashes.runId(request))
                + "/preflight-recovery", body);
    }
    /** Job cleanup is idempotent when a prior retry already removed the runner state. */
    public JsonNode deleteJob(String jobId) { return call("DELETE", "v1/jobs/" + id(jobId), null, true); }
    public JsonNode deleteJob(String jobId, String route) { return forRoute(route).call("DELETE", "v1/jobs/" + id(jobId), null, true); }
    public JsonNode delete(String runId) { return call("DELETE", "v1/runs/" + id(runId) + "/delete", null, true); }
    public JsonNode delete(String runId, String route) { return forRoute(route).call("DELETE", "v1/runs/" + id(runId) + "/delete", null, true); }
    public JsonNode attach(String runId, String token, String previous, boolean resume) {
        return attach(runId, token, previous, resume, "");
    }
    public JsonNode attachControl(String runId, String token, String previous, boolean resume) {
        return attach(runId, token, previous, resume, "control");
    }
    public JsonNode attachProgress(String runId, String token, String previous, boolean resume) {
        return attach(runId, token, previous, resume, "progress");
    }
    private JsonNode attach(String runId, String token, String previous, boolean resume, String response) {
        ObjectNode request = mapper.createObjectNode().put("workerToken", token).put("resume", resume);
        if (previous != null && !previous.isBlank()) request.put("previousWorkerToken", previous);
        if (!response.isEmpty()) request.put("response", response);
        return call("POST", "v1/runs/" + id(runId) + "/attach", request);
    }

    /** stop-by-input 的持久墓碑也封住尚未到达 runner 的创建请求。 */
    public boolean quiesce(OutlineJob job) {
        if (!enabled(job)) return true;
        JsonNode execution = job.payload().path("codexExecution");
        JsonNode request = execution.path("request");
        OutlineCodexNativeVideoProfile.route(job.payload());
        if (!request.isObject()) return true; // POST 之前必须已在持有 worker token 的事务内登记 request。
        OutlineCodexNativeVideoProfile.verifyPersistedRequest(job.payload(), job.kind(), request);
        // A stop request can race with the native reaper.  Once the same
        // immutable run is already terminal and quiescent, a second
        // stop-by-input is unnecessary and may block on the runner's
        // serialized control path.  The authenticated lookup is read-only
        // and keeps the product state aligned with the native state.
        JsonNode current = findControl(request);
        if (terminalAndQuiescent(current)) return true;
        ObjectNode stop = mapper.createObjectNode().put("jobId", job.id())
                .put("revision", request.path("revision").asInt())
                .put("inputFingerprint", request.path("inputFingerprint").asText())
                .put("workerToken", job.workerToken() == null ? execution.path("workerToken").asText(request.path("workerToken").asText()) : job.workerToken());
        String previous = execution.path("previousWorkerToken").asText(request.path("workerToken").asText());
        if (!previous.isBlank()) stop.put("previousWorkerToken", previous);
        stop.put("response", "control");
        JsonNode state = forRequest(request).call("POST", "v1/runs/stop-by-input", stop);
        return state.path("quiescent").asBoolean(false)
                && Set.of("stopped", "completed", "failed", "needs_review").contains(state.path("status").asText());
    }

    static boolean terminalAndQuiescent(JsonNode state) {
        return state != null && state.isObject() && state.path("quiescent").asBoolean(false)
                && Set.of("stopped", "completed", "failed", "needs_review").contains(state.path("status").asText());
    }

    public static boolean enabled(OutlineJob job) {
        return job != null && "codex-v1".equals(job.payload().path("executionEngine").asText());
    }

    private String id(String value) {
        if (value == null || !value.matches("[A-Za-z0-9_-]{1,160}"))
            throw new BusinessException(502, "Codex 执行器返回无效任务标识");
        return value;
    }

    private String query(String value) {
        return URLEncoder.encode(value, StandardCharsets.UTF_8);
    }

    private JsonNode call(String method, String path, JsonNode data) { return call(method, path, data, false); }

    private JsonNode call(String method, String path, JsonNode data, boolean allowNotFound) {
        String token;
        try { token = Files.readString(tokenFile).strip(); }
        catch (IOException missing) { throw new BusinessException(503, "Codex 执行器授权尚未配置"); }
        if (token.isBlank() || token.indexOf('\n') >= 0 || token.indexOf('\r') >= 0)
            throw new BusinessException(503, "Codex 执行器授权配置无效");
        HttpRequest.Builder builder = HttpRequest.newBuilder(base.resolve(path)).timeout(Duration.ofSeconds(20))
                .header("Accept", "application/json").header("Authorization", "Bearer " + token);
        if (data == null) {
            if ("GET".equals(method)) builder.GET();
            else builder.method(method, HttpRequest.BodyPublishers.noBody());
        }
        else builder.header("Content-Type", "application/json").method(method,
                HttpRequest.BodyPublishers.ofString(data.toString()));
        try {
            HttpResponse<String> response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString());
            if (allowNotFound && response.statusCode() == 404) return null;
            if (response.statusCode() < 200 || response.statusCode() >= 300)
                throw new BusinessException(response.statusCode() == 409 ? 409 : 502,
                        "Codex 执行器请求未完成（HTTP " + response.statusCode() + "），任务检查点已保留");
            JsonNode result = mapper.readTree(response.body());
            if (result == null || !result.isObject()) throw new BusinessException(502, "Codex 执行器响应结构无效");
            return result;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new BusinessException(409, "Codex 执行已中断，等待确认工具退出");
        } catch (IOException unavailable) {
            throw new BusinessException(502, "Codex 执行器暂时不可达，任务检查点已保留");
        }
    }
}
