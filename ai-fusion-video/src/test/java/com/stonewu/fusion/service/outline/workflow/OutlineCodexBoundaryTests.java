package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class OutlineCodexBoundaryTests {
    private final ObjectMapper json = new ObjectMapper();
    @TempDir Path root;

    @Test void canonicalDigestMatchesPythonForChinesePunctuationAndUnicodeNumbers() throws Exception {
        JsonNode data = json.readTree("{\"z\":[2,\"汐汐①Ⅲ𠀀\"],\"a\":{\"乙\":true,\"b\":null}}");
        assertThat(OutlineCodexHashes.json(data)).isEqualTo("4228c4747262d80de1cfe0de62810840040cfde5a32fa8630330483e75a2678f");
        assertThat(OutlineWorkflowLengthRepair.count("汐汐①Ⅲ𠀀，。 A2")).isEqualTo(7);
    }

    @Test void clientAuthenticatesEveryRequestAndUsesIdentityLookupAndStopTombstone() throws Exception {
        Path token = root.resolve("token"); Files.writeString(token, "local-test-token\n");
        List<String> paths = new ArrayList<>(); List<JsonNode> bodies = new ArrayList<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            assertThat(exchange.getRequestHeaders().getFirst("Authorization")).isEqualTo("Bearer local-test-token");
            paths.add(exchange.getRequestURI().toString());
            byte[] body = exchange.getRequestBody().readAllBytes();
            if (body.length > 0) bodies.add(json.readTree(body));
            byte[] response = "{\"status\":\"stopped\",\"quiescent\":true}".getBytes(StandardCharsets.UTF_8);
            boolean lookup = exchange.getRequestURI().getPath().equals("/v1/runs/by-input");
            exchange.sendResponseHeaders(lookup ? 404 : 202, response.length);
            exchange.getResponseBody().write(response); exchange.close();
        });
        server.start();
        try {
            OutlineCodexClient client = new OutlineCodexClient(json, "http://127.0.0.1:"+server.getAddress().getPort(), token.toString());
            ReflectionTestUtils.setField(client, "nativeRunnerUrl", "http://127.0.0.1:"+server.getAddress().getPort());
            ObjectNode request = nativeRequest();
            assertThat(client.find(request)).isNull();
            ObjectNode payload = nativePayload();
            payload.putObject("codexExecution").put("workerToken", "new").put("previousWorkerToken", "old").set("request", request);
            assertThat(client.quiesce(job("stopping", "new", payload, null))).isTrue();
            assertThat(paths.getFirst()).contains("/v1/runs/by-input?jobId=job&revision=0&inputFingerprint=");
            assertThat(paths.get(1)).contains("/v1/runs/by-input?jobId=job&revision=0&inputFingerprint=");
            assertThat(paths.get(2)).isEqualTo("/v1/runs/stop-by-input");
            assertThat(bodies.getFirst().path("workerToken").asText()).isEqualTo("new");
            assertThat(bodies.getFirst().path("previousWorkerToken").asText()).isEqualTo("old");
        } finally { server.stop(0); }
    }

    @Test void quiesceSkipsStopWhenLookupAlreadyShowsTerminalRun() throws Exception {
        Path token = root.resolve("terminal-token"); Files.writeString(token, "local-test-token\n");
        List<String> methods = new ArrayList<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            methods.add(exchange.getRequestMethod() + " " + exchange.getRequestURI().getPath());
            byte[] response = "{\"status\":\"needs_review\",\"quiescent\":true}".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response); exchange.close();
        });
        server.start();
        try {
            OutlineCodexClient client = new OutlineCodexClient(json, "http://127.0.0.1:"+server.getAddress().getPort(), token.toString());
            ReflectionTestUtils.setField(client, "nativeRunnerUrl", "http://127.0.0.1:"+server.getAddress().getPort());
            ObjectNode request = nativeRequest();
            ObjectNode payload = nativePayload();
            payload.putObject("codexExecution").put("workerToken", "new").set("request", request);
            assertThat(client.quiesce(job("stopping", "new", payload, null))).isTrue();
            assertThat(methods).containsExactly("GET /v1/runs/by-input");
        } finally { server.stop(0); }
    }

    @Test void terminalAndQuiescentRejectsRunningOrNonQuiescentStates() throws Exception {
        assertThat(OutlineCodexClient.terminalAndQuiescent(json.readTree("{\"status\":\"completed\",\"quiescent\":true}"))).isTrue();
        assertThat(OutlineCodexClient.terminalAndQuiescent(json.readTree("{\"status\":\"running\",\"quiescent\":true}"))).isFalse();
        assertThat(OutlineCodexClient.terminalAndQuiescent(json.readTree("{\"status\":\"failed\",\"quiescent\":false}"))).isFalse();
        assertThat(OutlineCodexClient.terminalAndQuiescent(null)).isFalse();
    }

    @Test void heartbeatTimestampDoesNotTriggerLargeStatePersistence() {
        ObjectNode a = completed(request()).put("updatedAt", "2026-10-03T01:00:00Z");
        ObjectNode b = a.deepCopy().put("updatedAt", "2026-10-03T01:00:02Z");
        assertThat(OutlineCodexEngine.meaningfulState(a)).isEqualTo(OutlineCodexEngine.meaningfulState(b));
        b.put("progress", "第1集已核对通过");
        assertThat(OutlineCodexEngine.meaningfulState(a)).isNotEqualTo(OutlineCodexEngine.meaningfulState(b));
    }

    @Test void missingRunnerCredentialDoesNotFallBackToUnauthenticatedCalls() {
        OutlineCodexClient client = new OutlineCodexClient(json, "http://127.0.0.1:1", root.resolve("missing").toString());
        ReflectionTestUtils.setField(client, "nativeRunnerUrl", "http://127.0.0.1:1");
        assertThatThrownBy(() -> client.create(nativeRequest())).isInstanceOf(BusinessException.class).hasMessageContaining("授权");
    }

    @Test void validReceiptRequiresIndependentReviewAndCoreAfterEveryBodyPassed() {
        ObjectNode request = request(); ObjectNode state = completed(request);
        OutlineCodexDeliveryGate gate = new OutlineCodexDeliveryGate(new OutlineWorkflowDocuments());
        assertThat(gate.validate(job("running", "lease", payload(), null), request, state, List.of(1))).isEqualTo(state.get("result"));
        ((ObjectNode) state.path("receipt").path("coreTables")).put("startSequence", 1);
        assertThatThrownBy(() -> gate.validate(job("running", "lease", payload(), null), request, state, List.of(1)))
                .hasMessageContaining("全部正文通过后");
    }

    @Test void tamperedSameLengthBodyFailsEvenIfFinalResultHashIsRecomputed() {
        ObjectNode request = request(); ObjectNode state = completed(request);
        ((ObjectNode)state.path("result").path("episodes").get(0)).put("summary", "乙".repeat(50));
        ((ObjectNode)state.path("receipt")).put("resultSha256", OutlineCodexHashes.json(state.path("result")));
        assertThatThrownBy(() -> new OutlineCodexDeliveryGate(new OutlineWorkflowDocuments())
                .validate(job("running", "lease", payload(), null), request, state, List.of(1)))
                .hasMessageContaining("正文在审核后发生变化");
    }

    @Test void shortBodyCannotPassByForgingCountsAndRehashingDraft() {
        ObjectNode request = request(); ObjectNode state = completed(request);
        ObjectNode body = (ObjectNode)state.path("result").path("episodes").get(0); body.put("content", "甲".repeat(449));
        ((ObjectNode)state.path("receipt")).put("resultSha256", OutlineCodexHashes.json(state.path("result")));
        ((ObjectNode)state.path("receipt").path("bodyPasses").get(0)).put("bodySha256", OutlineCodexHashes.json(body));
        assertThatThrownBy(() -> new OutlineCodexDeliveryGate(new OutlineWorkflowDocuments())
                .validate(job("running", "lease", payload(), null), request, state, List.of(1)))
                .hasMessageContaining("净字数不达标");
    }

    @Test void authorCannotReviewOwnDraftAndCoreCannotChangeAfterReview() {
        ObjectNode request = request(); ObjectNode state = completed(request);
        ((ObjectNode)state.path("receipt").path("bodyPasses").get(0)).put("reviewSession", "body-1");
        OutlineCodexDeliveryGate gate = new OutlineCodexDeliveryGate(new OutlineWorkflowDocuments());
        assertThatThrownBy(() -> gate.validate(job("running", "lease", payload(), null), request, state, List.of(1))).hasMessageContaining("未隔离");
        ObjectNode changed = completed(request);
        ((ObjectNode)changed.path("result").path("events").get(0)).put("description", "篡改后核心事件");
        ((ObjectNode)changed.path("receipt")).put("resultSha256", OutlineCodexHashes.json(changed.path("result")));
        assertThatThrownBy(() -> gate.validate(job("running", "lease", payload(), null), request, changed, List.of(1))).hasMessageContaining("核心表与最终成稿");
    }

    @Test void reusedRunnerIdentityAttachesWithoutCreatingSecondExecutionAndKeepsPreview() throws Exception {
        Fixture fixture = new Fixture(); ObjectNode request = fixture.persistedRequest();
        ObjectNode state = nativeCompleted(request); state.put("workerToken", "old");
        fixture.current.set(job("running", "new", fixture.withExecution(request, "old"), null));
        when(fixture.client.findControl(any())).thenReturn(state);
        ObjectNode attached=state.deepCopy().put("workerToken", "new");
        when(fixture.client.attachControl(state.path("runId").asText(), "new", "old", false)).thenReturn(attached);
        assertThat(fixture.engine.execute(fixture.current.get())).isNull();
        verify(fixture.store).finish(any(), eq("failed"), anyString(), any(), any(), isNull());
        verify(fixture.client, never()).create(any());
        verify(fixture.client).attachControl(state.path("runId").asText(), "new", "old", false);
        verify(fixture.store, atLeastOnce()).saveCodexState(any(), any(), any(), any());
    }

    @Test void changedSourceFileRejectsResumeBeforeAnyRunnerCall() throws Exception {
        Fixture fixture = new Fixture(); ObjectNode request = fixture.persistedRequest();
        fixture.current.set(job("running", "new", fixture.withExecution(request, "old"), null));
        Files.writeString(root.resolve("job/video.mp4"), "modified original");
        assertThatThrownBy(() -> fixture.engine.execute(fixture.current.get())).hasMessageContaining("原文件指纹已变化");
        verifyNoInteractions(fixture.client);
    }

    @Test void requestIsPersistedBeforeRemoteAdmissionAndStoppedWorkerCannotPublish() throws Exception {
        Fixture fixture = new Fixture(); OutlineJob current=fixture.current.get();
        when(fixture.client.create(any())).thenAnswer(invocation -> {
            ObjectNode request=invocation.getArgument(0);
            assertThat(fixture.current.get().payload().path("codexExecution").path("request")).isEqualTo(request);
            fixture.current.set(job("stopping", "new", fixture.current.get().payload(), null));
            return nativeCompleted(request).put("workerToken", "new");
        });
        assertThatThrownBy(() -> fixture.engine.execute(current)).hasMessageContaining("已停止");
        verifyNoInteractions(fixture.gate);
        verify(fixture.store, never()).finish(any(), anyString(), any(), any(), any(), any());
    }

    @Test void requestCarriesConfiguredRunnerBudgetsForLargeCollections() throws Exception {
        Fixture fixture = new Fixture();
        ObjectNode configured = ((ObjectNode) fixture.current.get().payload()).deepCopy();
        configured.put("codexBudgetSeconds", 86400).put("codexMaxModelCalls", 500);
        fixture.current.set(job("running", "new", configured, null));
        AtomicReference<ObjectNode> captured = new AtomicReference<>();
        when(fixture.client.create(any())).thenAnswer(invocation -> {
            ObjectNode request = invocation.getArgument(0);
            captured.set(request.deepCopy());
            return nativeCompleted(request).put("workerToken", "new");
        });
        when(fixture.gate.validate(any(), any(), any(), anyList())).thenAnswer(invocation -> invocation.getArgument(2, JsonNode.class).path("result"));

        fixture.engine.execute(fixture.current.get());

        assertThat(captured.get().path("budgetSeconds").asInt()).isEqualTo(86400);
        assertThat(captured.get().path("maxModelCalls").asInt()).isEqualTo(500);
    }

    @Test void currentNativePayloadWithoutOptionalBudgetFieldsKeepsRunnerDefaults() throws Exception {
        Fixture fixture = new Fixture();
        AtomicReference<ObjectNode> captured = new AtomicReference<>();
        when(fixture.client.create(any())).thenAnswer(invocation -> {
            ObjectNode request = invocation.getArgument(0);
            captured.set(request.deepCopy());
            return nativeCompleted(request).put("workerToken", "new");
        });
        when(fixture.gate.validate(any(), any(), any(), anyList())).thenAnswer(invocation -> invocation.getArgument(2, JsonNode.class).path("result"));

        fixture.engine.execute(fixture.current.get());

        assertThat(captured.get().has("budgetSeconds")).isFalse();
        assertThat(captured.get().has("maxModelCalls")).isFalse();
    }

    @Test void malformedNativeCompletedResultFailsWithoutDownload() throws Exception {
        Fixture fixture = new Fixture();
        when(fixture.client.create(any())).thenAnswer(i -> nativeCompleted(i.getArgument(0)).put("workerToken", "new"));
        when(fixture.gate.validate(any(), any(), any(), anyList())).thenThrow(new BusinessException(422, "审核凭证不完整"));
        assertThat(fixture.engine.execute(fixture.current.get())).isNull();
        verify(fixture.store).finish(any(), eq("failed"), anyString(), any(), any(), isNull());
    }

    @Test void stopCoordinatorWaitsForActualRemoteQuiescence() {
        OutlineWorkflowStore store=mock(OutlineWorkflowStore.class); OutlineCodexClient client=mock(OutlineCodexClient.class);
        OutlineWorkflowCancellation cancellations=new OutlineWorkflowCancellation(store,mock(CancellationCoordinator.class));
        ReflectionTestUtils.setField(cancellations,"codex",client);
        OutlineJob stopping=job("stopping","new",nativePayload(),null);
        when(store.stopping()).thenReturn(List.of(stopping)); when(store.activeRunIds(stopping)).thenReturn(List.of());
        when(client.quiesce(stopping)).thenReturn(false,true);
        cancellations.reconcile(); verify(store,never()).finishStop(any(),anyBoolean());
        cancellations.reconcile(); verify(store).finishStop(stopping,false);
    }

    @Test void failedRunnerStopRequestDoesNotPublishStopped() {
        OutlineWorkflowStore store=mock(OutlineWorkflowStore.class); OutlineCodexClient client=mock(OutlineCodexClient.class);
        OutlineWorkflowCancellation cancellation=new OutlineWorkflowCancellation(store,mock(CancellationCoordinator.class));
        ReflectionTestUtils.setField(cancellation,"codex",client);
        OutlineJob stopping=job("stopping","new",nativePayload(),null);
        when(store.stopping()).thenReturn(List.of(stopping)); when(store.activeRunIds(stopping)).thenReturn(List.of());
        when(client.quiesce(stopping)).thenThrow(new BusinessException(502,"unreachable"));
        cancellation.reconcile(); verify(store,never()).finishStop(any(),anyBoolean());
    }

    @Test void databaseStateWriteIsFencedAgainstOldWorkerAndStoppedJob() {
        JdbcTemplate jdbc=mock(JdbcTemplate.class); PlatformTransactionManager tx=mock(PlatformTransactionManager.class);
        when(tx.getTransaction(any())).thenReturn(new SimpleTransactionStatus());
        OutlineWorkflowStore store=new OutlineWorkflowStore(jdbc,new TransactionTemplate(tx),json,mock(ProjectService.class),mock(OutlineWorkflowFiles.class));
        OutlineJob old=job("running","old",payload(),null), current=job("running","new",payload(),null);
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE"), anyRowMapper(), eq("job")))
                .thenReturn(List.of(current));
        assertThatThrownBy(() -> store.saveCodexState(old,json.createObjectNode(),null,null)).hasMessageContaining("执行权已变更");
        verify(jdbc,never()).update(anyString(),any(Object[].class));
    }

    private static RowMapper<OutlineJob> anyRowMapper() { return any(); }

    private class Fixture {
        final OutlineWorkflowStore store=mock(OutlineWorkflowStore.class);
        final OutlineWorkflowFiles files=new OutlineWorkflowFiles(json,root.toString());
        final OutlineWorkflowDocuments documents=mock(OutlineWorkflowDocuments.class);
        final OutlineWorkbookProcessor workbooks=mock(OutlineWorkbookProcessor.class);
        final OutlineCodexClient client=mock(OutlineCodexClient.class);
        final OutlineCodexDeliveryGate gate=mock(OutlineCodexDeliveryGate.class);
        final AtomicReference<OutlineJob> current=new AtomicReference<>();
        final OutlineCodexEngine engine=new OutlineCodexEngine(store,files,documents,workbooks,client,gate,json);
        Fixture() throws Exception {
            when(client.forRequest(any())).thenReturn(client);
            when(client.attach(anyString(), anyString(), anyString(), eq(false))).thenAnswer(invocation -> nativeCompleted((ObjectNode) current.get().payload().path("codexExecution").path("request")).put("workerToken", "new"));
            when(client.attachControl(anyString(), anyString(), anyString(), eq(false))).thenAnswer(invocation -> nativeCompleted((ObjectNode) current.get().payload().path("codexExecution").path("request")).put("workerToken", "new"));
            Files.createDirectories(root.resolve("job")); Files.writeString(root.resolve("job/template.xlsx"),"template"); Files.writeString(root.resolve("job/video.mp4"),"video");
            when(workbooks.parseCanonical(any())).thenReturn(new OutlineWorkbookRespVO.Canonical("canonical-xlsx-v1", OutlineCodexHashes.file(root.resolve("job/template.xlsx")), List.of()));
            current.set(job("running","new",nativePayload(),null));
            when(store.get("job")).thenAnswer(i->current.get());
            doAnswer(i->{OutlineJob requested=i.getArgument(0); if(!current.get().status().equals("running") || !current.get().workerToken().equals(requested.workerToken()))throw new BusinessException(409,"已停止或执行权变更"); return null;}).when(store).requireRunning(any());
            doAnswer(i->{ObjectNode p=current.get().payload().deepCopy();p.set("codexExecution",i.getArgument(1)); current.set(job(current.get().status(),current.get().workerToken(),p,i.getArgument(2)));return null;}).when(store).saveCodexState(any(),any(),any(),any());
        }
        ObjectNode persistedRequest() {
            ObjectNode req=nativeRequest(); ObjectNode input=(ObjectNode)req.path("input");
            ((ObjectNode)input.path("template")).put("sha256",OutlineCodexHashes.file(root.resolve("job/template.xlsx")));
            ((ObjectNode)input.path("videos").get(0)).put("sha256",OutlineCodexHashes.file(root.resolve("job/video.mp4")));
            req.put("inputFingerprint",OutlineCodexHashes.json(input));return req;
        }
        ObjectNode withExecution(ObjectNode request,String token) { ObjectNode p=nativePayload(); p.putObject("codexExecution").put("workerToken",token).set("request",request);return p; }
    }
    private ObjectNode payload() {
        ObjectNode p=json.createObjectNode().put("executionEngine","codex-v1").put("title","测试剧").put("tolerancePercent",10).put("template","job/template.xlsx")
                .put("codexModel","gpt-6-astra").put("codexEffort","ultra").put("codexConfigVersion","codex-outline-v1");
        p.putArray("expectedEpisodes").add(1);p.putObject("videos").putObject("1").put("path","job/video.mp4").put("name","第1集.mp4");return p;
    }
    private ObjectNode nativePayload() {
        ObjectNode p = payload().put("codexModel", "gpt-6.1-sol").put("codexEffort", "max");
        OutlineCodexNativeVideoProfile.freeze(p, "original", OutlineCodexNativeVideoProfile.GPT_DELIVERY_FLOW_PROFILE, "f".repeat(64));
        return p;
    }
    private ObjectNode nativeRequest() {
        ObjectNode req = request().put("model", "gpt-6.1-sol").put("effort", "max");
        OutlineCodexNativeVideoProfile.copyToRequest(nativePayload(), "original", req);
        return req;
    }
    /** Synthetic lifecycle state deliberately lacks delivery details, so production must reject it. */
    private ObjectNode nativeCompleted(ObjectNode request) {
        ObjectNode state = completed(request).put("runtimeFingerprint", "f".repeat(64)).put("runtimeVersion", "codex-outline-v1");
        ObjectNode receipt = (ObjectNode) state.path("receipt");
        receipt.put("originalNativeOnePass", true).put("programValidationPassed", true).put("modelReviewPerformed", false)
                .put("passed", false).put("runtimeFingerprint", "f".repeat(64)).put("localFramesExtracted", 4);
        for (String key : List.of("model", "effort", "nativeSourceModel", "nativeSourceEffort", "nativeWorkflowProfile", "workflowPlanVersion", "sourceSupplementLimit", "modelGlobalConcurrency"))
            receipt.set(key, request.path(key));
        receipt.putObject("sourceSupplementCounts"); receipt.putArray("phaseMetrics");
        return state;
    }
    private OutlineJob job(String status,String token,JsonNode payload,JsonNode result) {
        return new OutlineJob("job",11L,7L,"original",status,"processing",null,null,1L,payload,result,null,null,token,LocalDateTime.now());
    }
    private ObjectNode request() {
        ObjectNode req=json.createObjectNode().put("jobId","job").put("revision",0).put("workerToken","old").put("kind","original").put("title","测试剧")
                .put("model","gpt-6-astra").put("effort","ultra").put("configVersion","codex-outline-v1").put("tolerancePercent",10);
        ObjectNode input=req.putObject("input");input.putObject("template").put("path","job/template.xlsx").put("sha256","a".repeat(64));
        input.putArray("expectedEpisodes").add(1);input.putArray("videos").addObject().put("episode",1).put("path","job/video.mp4").put("sha256","b".repeat(64)).put("name","第1集.mp4");
        req.put("inputFingerprint",OutlineCodexHashes.json(input));return req;
    }
    private ObjectNode completed(ObjectNode request) {
        ObjectNode result=json.createObjectNode().put("kind","original").put("title","测试剧");
        ObjectNode body=result.putArray("episodes").addObject().put("episode",1).put("summary","甲".repeat(50)).put("synopsis","甲".repeat(200)).put("content","甲".repeat(500));
        result.putArray("events").addObject().put("id",1).put("event","事件").put("episodes","第1集").put("characters","汐汐").put("description","发生事情").put("result","解决事情");
        result.putArray("characters").addObject().put("id",1).put("name","汐汐").put("identity","女主角").put("traits","").put("arc","行动变化").put("outcome","本集结局");result.putArray("notes");
        ObjectNode state=json.createObjectNode().put("runId",OutlineCodexHashes.runId(request)).put("jobId","job").put("revision",0).put("inputFingerprint",request.path("inputFingerprint").asText())
                .put("workerToken","new").put("status","completed").put("quiescent",true);
        state.set("result",result);state.set("preview",result);ObjectNode receipt=state.putObject("receipt");
        for(String key:List.of("jobId","revision","inputFingerprint","model","effort","configVersion"))receipt.set(key,request.path(key));
        receipt.put("engine","codex-v1").put("passed",true).put("templateSha256",request.path("input").path("template").path("sha256").asText());
        receipt.putArray("expectedEpisodes").add(1);receipt.put("resultSha256",OutlineCodexHashes.json(result));
        ObjectNode pass=receipt.putArray("bodyPasses").addObject().put("episode",1).put("passed",true).put("bodySha256",OutlineCodexHashes.json(body))
                .put("writerSession","body-1").put("reviewSession","review-1").put("reviewSha256","c".repeat(64)).put("sequence",1);
        pass.putArray("repairSessions");pass.putObject("counts").put("summary",50).put("synopsis",200).put("content",500);
        String bodyHash=OutlineCodexHashes.json(result.path("episodes"));receipt.put("bodySetSha256",bodyHash);
        ObjectNode core=result.deepCopy();core.remove(List.of("kind","title","episodes"));
        receipt.putObject("coreTables").put("bodySetSha256",bodyHash).put("startedAfterBodiesPassed",true).put("bodyPassSequence",1).put("startSequence",2)
                .put("reviewPassed",true).put("reviewSha256","d".repeat(64)).put("resultSha256",OutlineCodexHashes.json(core)).put("authorSession","core-author").put("reviewSession","core-review-0");return state;
    }
}
