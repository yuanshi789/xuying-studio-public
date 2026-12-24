package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.ai.AiModelService;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Instant;
import java.time.LocalDateTime;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Runs against the exact production JAR plus the single changed validation class. */
public final class OutlineCompletedCorrectionControls {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String OLD = "a".repeat(64), NEXT = "b".repeat(64), ID = "1".repeat(32);
    private static final String MODEL = "gemini-3.8-flash-high";
    private static final String PROFILE = OutlineCodexNativeVideoProfile.GEMINI_FLASH_WRITER_PROFILE;
    private static final Instant NOW = Instant.parse("2026-10-15T12:00:00Z");
    private static int checks;

    public static void main(String[] args) throws Exception {
        Fixture f = fixture(); JsonNode before = f.job.payload().deepCopy();
        OutlineCodexRuntimeUpgrade.configured(f.job, true, PROFILE, MODEL, "provider_default", "codex-outline-v1", NEXT);
        OutlineCodexRuntimeUpgrade.proof(f.job, f.proof);
        ObjectNode payload = OutlineCodexRuntimeUpgrade.payload(f.job, f.proof, NEXT, NOW);
        JsonNode h = payload.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0);
        yes(h.path("priorResult").equals(f.job.result()), "original result archived exactly");
        yes(h.path("priorFileUrl").asText().equals(f.job.fileUrl()), "old Excel retained");
        yes(h.path("priorStatus").asText().equals("completed"), "history not forged failed");
        yes(h.path("purpose").asText().equals("completed-original-correction-v1"), "repair purpose explicit");
        yes(!h.path("oldApprovalsReused").asBoolean(true), "old approval not copied");
        yes(!h.path("sourceFactsManuallyChanged").asBoolean(true), "no injected plot facts");
        yes(payload.path("codexResumeFromRunId").asText().equals(OutlineCodexRuntimeUpgrade.runId(f.job)), "same job predecessor");
        yes(payload.path("codexPreviousInputFingerprint").equals(f.request.path("inputFingerprint")), "input chain preserved");
        yes(payload.path("codexRevision").asInt() == 1 && !payload.has("codexExecution"), "one fresh revision");
        yes(payload.path("codexRuntimeElapsedBeforeSeconds").asDouble() == 12, "elapsed preserved");
        yes(payload.path("videos").equals(f.job.payload().path("videos")), "media untouched");
        yes(payload.path("codexNativeVideoProfile").path("options").equals(f.job.payload().path("codexNativeVideoProfile").path("options")), "models and options frozen");
        yes(f.job.payload().equals(before), "original payload unchanged");

        for (String key : List.of("queued", "running", "needs_review", "replacement", "import", "lease", "no-file", "no-result", "wrong-title", "missing-episode", "duplicate-episode", "cleaned", "mapping", "non-desktop")) {
            Fixture bad = fixture(); OutlineJob old = bad.job; ObjectNode p = old.payload().deepCopy(); JsonNode result = old.result().deepCopy();
            String status = List.of("queued", "running", "needs_review").contains(key) ? key : old.status();
            if (key.equals("wrong-title")) ((ObjectNode) result).put("title", "other");
            if (key.equals("missing-episode")) ((ObjectNode) result).putArray("episodes");
            if (key.equals("duplicate-episode")) ((ObjectNode) result).withArray("episodes").add(result.path("episodes").get(0).deepCopy());
            if (key.equals("cleaned")) p.putObject("cleanup").put("completedAt", NOW.toString());
            if (key.equals("non-desktop")) p.withObject("codexExecution").withObject("request").remove("desktopAgentWorkflow");
            OutlineJob invalid = new OutlineJob(old.id(), old.projectId(), old.userId(), key.equals("replacement") ? "replacement" : "original", status,
                    old.progress(), old.error(), key.equals("import") ? "foreign" : null, old.modelId(), p,
                    key.equals("no-result") ? null : result, key.equals("mapping") ? JSON.createObjectNode() : null,
                    key.equals("no-file") ? null : old.fileUrl(), key.equals("lease") ? "owner" : null, old.updatedAt());
            refuse(() -> OutlineCodexRuntimeUpgrade.request(invalid), key);
        }
        for (String key : List.of("jobId", "revision", "inputFingerprint", "runtimeFingerprint", "not-quiet", "owned", "wrong-status", "result", "result-hash", "receipt-model")) {
            Fixture bad = fixture(); ObjectNode s = bad.proof.deepCopy();
            switch (key) {
                case "jobId", "inputFingerprint", "runtimeFingerprint" -> s.put(key, "wrong");
                case "revision" -> s.put(key, 10);
                case "not-quiet" -> s.put("quiescent", false);
                case "owned" -> s.put("ownedProcessCount", 1);
                case "wrong-status" -> s.put("status", "failed");
                case "result" -> s.withObject("result").put("title", "other");
                case "result-hash" -> s.withObject("receipt").put("resultSha256", OLD);
                case "receipt-model" -> s.withObject("receipt").put("model", "gpt-6.1-sol");
            }
            refuse(() -> OutlineCodexRuntimeUpgrade.proof(bad.job, s), key);
        }
        refuse(() -> OutlineCodexRuntimeUpgrade.configured(f.job, true, PROFILE, MODEL, "provider_default", "codex-outline-v1", OLD), "same code rejected");
        refuse(() -> OutlineCodexRuntimeUpgrade.configured(f.job, true, PROFILE, "gemini-4", "provider_default", "codex-outline-v1", NEXT), "model switch rejected");
        Fixture loop = fixture(); ((ObjectNode) loop.job.payload()).putArray(OutlineCodexRuntimeUpgrade.HISTORY).addObject().put("toRuntimeFingerprint", NEXT);
        refuse(() -> OutlineCodexRuntimeUpgrade.configured(loop.job, true, PROFILE, MODEL, "provider_default", "codex-outline-v1", NEXT), "loop rejected");
        applicationControls(); storeControls(); archiveControls();
        if (args.length == 2) actualSnapshot(Path.of(args[0]), Path.of(args[1]));
        System.out.println("{\"passed\":true,\"controlsPassed\":" + checks + ",\"modelCalls\":0,\"productionWrites\":0}");
    }

    private static void actualSnapshot(Path jobFile, Path stateFile) throws Exception {
        JsonNode row = JSON.readTree(jobFile.toFile()), state = JSON.readTree(stateFile.toFile());
        yes(!row.path("workerLeasePresent").asBoolean(true), "actual completed lease released");
        OutlineJob job = new OutlineJob(row.path("id").asText(),row.path("projectId").asLong(),row.path("userId").asLong(),
                row.path("kind").asText(),row.path("status").asText(),row.path("progress").asText(),null,null,row.path("modelId").asLong(),
                row.path("payload"),row.path("result"),null,row.path("fileUrl").asText(),null,LocalDateTime.parse(row.path("updatedAt").asText()));
        JsonNode request = OutlineCodexRuntimeUpgrade.request(job);
        OutlineCodexRuntimeUpgrade.proof(job,state);
        OutlineCodexRuntimeUpgrade.configured(job,true,request.path("nativeWorkflowProfile").asText(),request.path("model").asText(),
                request.path("effort").asText(),request.path("configVersion").asText(),NEXT);
        ObjectNode payload = OutlineCodexRuntimeUpgrade.payload(job,state,NEXT,Instant.now());
        JsonNode history = payload.path(OutlineCodexRuntimeUpgrade.HISTORY);
        JsonNode last = history.get(history.size()-1);
        yes(last.path("priorResult").equals(row.path("result")), "actual 82 episode old output exactly preserved");
        yes(last.path("priorFileUrl").equals(row.path("fileUrl")), "actual Excel URL preserved");
        yes(last.path("priorRunId").equals(state.path("runId")), "actual completed run bound");
        yes(payload.path("codexRevision").asInt()==request.path("revision").asInt()+1,"actual revision increments once");
        yes(payload.path("codexResumeFromRunId").equals(state.path("runId")),"actual same job resumes completed source");
        yes(payload.path("videos").equals(row.path("payload").path("videos")),"actual original media untouched");
    }

    private static void archiveControls() throws Exception {
        Fixture f = fixture(); Path root = Files.createTempDirectory("completed-correction-controls-");
        OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        when(files.jobDirectory(anyString())).thenAnswer(i -> root.resolve((String)i.getArgument(0)));
        when(files.path(anyString())).thenAnswer(i -> root.resolve((String)i.getArgument(0)));
        when(files.read(anyString())).thenAnswer(i -> Files.readAllBytes(root.resolve((String)i.getArgument(0))));
        OutlineCodexProofArchive archive = new OutlineCodexProofArchive(files, JSON);
        ObjectNode payload = OutlineCodexRuntimeUpgrade.payload(f.job, f.proof, NEXT, NOW);
        JsonNode original = payload.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).deepCopy();
        archive.compactPayload(ID, payload);
        JsonNode compact = payload.path(OutlineCodexRuntimeUpgrade.HISTORY).get(0);
        yes(!compact.has("priorResult") && compact.path("proofArchive").isObject(), "old result stored in immutable archive");
        yes(archive.resolveEntry(ID, compact).equals(original), "archived result roundtrip exact");
        String reference = compact.path("proofArchive").path("path").asText();
        byte[] before = Files.readAllBytes(root.resolve(reference));
        archive.compactPayload(ID, payload);
        yes(Arrays.equals(before, Files.readAllBytes(root.resolve(reference))), "repeated archive leaves original bytes unchanged");
        yes(archive.resolveEntry(ID, compact).path("priorFileUrl").asText().equals(f.job.fileUrl()), "Excel history survives compaction");
        try (var paths = Files.walk(root)) {
            for (Path path : paths.sorted(Comparator.reverseOrder()).toList()) Files.delete(path);
        }
    }

    private static void applicationControls() {
        Fixture f = fixture(); OutlineWorkflowStore store = mock(OutlineWorkflowStore.class); ProjectService projects = mock(ProjectService.class);
        OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class); OutlineCodexClient client = mock(OutlineCodexClient.class);
        OutlineWorkflowCancellation cancellation = mock(OutlineWorkflowCancellation.class);
        OutlineWorkflowApplication app = new OutlineWorkflowApplication(store, files, mock(OutlineWorkbookProcessor.class),
                new OutlineWorkflowDocuments(), mock(MediaStorageService.class), projects, mock(AiModelService.class), JSON, cancellation);
        ReflectionTestUtils.setField(app, "codexEnabled", true); ReflectionTestUtils.setField(app, "codexClient", client);
        ReflectionTestUtils.setField(app, "codexNativeProfile", PROFILE); ReflectionTestUtils.setField(app, "codexModel", MODEL);
        ReflectionTestUtils.setField(app, "codexEffort", "provider_default"); ReflectionTestUtils.setField(app, "codexConfigVersion", "codex-outline-v1");
        ReflectionTestUtils.setField(app, "codexNativeRuntimeFingerprint", NEXT);
        var user = new SecurityUserDetails(7L, "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", List.of()));
        when(store.get(ID)).thenReturn(f.job); when(client.forRequest(any())).thenReturn(client); when(client.get(any())).thenReturn(f.proof);
        var request = new OutlineWorkflowApplication.RuntimeUpgrade(true, OutlineCodexRuntimeUpgrade.runId(f.job), OLD, NEXT);
        try {
            refuse(() -> app.upgradeRuntime(ID, request), "unauthorized owner"); verifyNoInteractions(client);
            when(projects.canAccessProject(11L, 7L)).thenReturn(true);
            yes(app.retry(ID).path("status").asText().equals("completed"), "normal retry remains no-op"); verifyNoInteractions(client);
            refuse(() -> app.upgradeRuntime(ID, new OutlineWorkflowApplication.RuntimeUpgrade(false, request.expectedRunId(), OLD, NEXT)), "explicit action required");
            refuse(() -> app.upgradeRuntime(ID, new OutlineWorkflowApplication.RuntimeUpgrade(true, "0".repeat(32), OLD, NEXT)), "stale run rejected");
            refuse(() -> app.upgradeRuntime(ID, new OutlineWorkflowApplication.RuntimeUpgrade(true, request.expectedRunId(), NEXT, NEXT)), "stale old code rejected");
            refuse(() -> app.upgradeRuntime(ID, new OutlineWorkflowApplication.RuntimeUpgrade(true, request.expectedRunId(), OLD, "c".repeat(64))), "stale target code rejected");
            ObjectNode next = OutlineCodexRuntimeUpgrade.payload(f.job, f.proof, NEXT, NOW);
            OutlineJob queued = copy(f.job, "queued", next, null, null);
            when(store.upgradeRuntime(eq(f.job), eq(f.proof), eq(NEXT), any(), eq(7L))).thenReturn(queued);
            yes(app.upgradeRuntime(ID, request).path("id").asText().equals(ID), "normal API same job");
            verify(client, times(1)).get(request.expectedRunId()); verify(store, times(1)).upgradeRuntime(eq(f.job), eq(f.proof), eq(NEXT), any(), eq(7L));
            when(store.get(ID)).thenReturn(queued);
            refuse(() -> app.upgradeRuntime(ID, request), "duplicate upgrade rejected");
            yes(app.retry(ID).path("status").asText().equals("queued"), "retry queued remains no-op");
            verify(client, times(1)).get(request.expectedRunId()); verify(client, never()).create(any()); verify(client, never()).quiesce(any());
            verifyNoInteractions(files, cancellation); checks += 4;
        } finally { SecurityContextHolder.clearContext(); }
    }

    @SuppressWarnings("unchecked")
    private static void storeControls() {
        Fixture f = fixture(); JdbcTemplate jdbc = mock(JdbcTemplate.class); PlatformTransactionManager manager = mock(PlatformTransactionManager.class);
        ProjectService projects = mock(ProjectService.class); OutlineWorkflowFiles files = mock(OutlineWorkflowFiles.class);
        OutlineCodexProofArchive archive = mock(OutlineCodexProofArchive.class);
        OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc, new TransactionTemplate(manager), JSON, projects, files);
        ReflectionTestUtils.setField(store, "proofArchive", archive);
        AtomicReference<OutlineJob> current = new AtomicReference<>(f.job); Map<String,Object> workflow = new HashMap<>(); workflow.put("original_job_id", ID);
        when(manager.getTransaction(any())).thenAnswer(i -> new SimpleTransactionStatus());
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=? FOR UPDATE"), any(RowMapper.class), eq(ID))).thenAnswer(i -> List.of(current.get()));
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=?"), any(RowMapper.class), eq(ID))).thenAnswer(i -> List.of(current.get()));
        when(jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE",11L)).thenReturn(workflow);
        when(projects.canAccessProject(11L,7L)).thenReturn(true);
        AtomicReference<JsonNode> archived = new AtomicReference<>();
        when(archive.compactPayload(eq(ID),any())).thenAnswer(i -> { ObjectNode p=i.getArgument(1); archived.set(p.deepCopy()); return p; });
        String sql="UPDATE afv_outline_job SET status='queued',progress='代码升级续跑，旧记录已保留',error=NULL,result_json=NULL,mapping_json=NULL,file_url=NULL,payload_json=?,worker_token=NULL,lease_until=NULL,updated_at=NOW(3) WHERE id=? AND status=?";
        when(jdbc.update(eq(sql),anyString(),eq(ID),eq("completed"))).thenAnswer(i -> { current.set(copy(f.job,"queued",JSON.readTree((String)i.getArgument(1)),null,null)); return 1; });
        OutlineJob queued = store.upgradeRuntime(f.job,f.proof,NEXT,NOW,7L);
        yes(queued.id().equals(ID) && queued.status().equals("queued"),"transaction queues same completed job");
        yes(archived.get().path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorResult").equals(f.job.result()),"archive retains output before enqueue");
        yes(archived.get().path(OutlineCodexRuntimeUpgrade.HISTORY).get(0).path("priorFileUrl").asText().equals(f.job.fileUrl()),"archive retains Excel link");
        var order=inOrder(archive,jdbc); order.verify(archive).compactPayload(eq(ID),any()); order.verify(jdbc).update(eq(sql),anyString(),eq(ID),eq("completed"));
        refuse(() -> store.upgradeRuntime(f.job,f.proof,NEXT,NOW,7L),"double enqueue rejected under row lock");
        verify(jdbc,times(1)).update(eq(sql),anyString(),eq(ID),eq("completed")); verifyNoInteractions(files); checks += 2;
        current.set(f.job); workflow.put("active_job_id","other");
        refuse(() -> store.upgradeRuntime(f.job,f.proof,NEXT,NOW,7L),"other active job protected");
        workflow.remove("active_job_id");workflow.put("original_job_id","new-original");
        refuse(() -> store.upgradeRuntime(f.job,f.proof,NEXT,NOW,7L),"new original version protected");
    }

    private static Fixture fixture() {
        ObjectNode p=JSON.createObjectNode().put("executionEngine","codex-v1").put("codexRevision",0)
                .put("codexModel",MODEL).put("codexEffort","provider_default").put("codexConfigVersion","codex-outline-v1")
                .put("title","synthetic").put("tolerancePercent",10).put("template",ID+"/template.xlsx");
        p.putArray("expectedEpisodes").add(1);p.putObject("videos").putObject("1").put("path",ID+"/1.mp4").put("name","1.mp4");
        OutlineCodexNativeVideoProfile.freeze(p,"original",PROFILE,OLD);
        ObjectNode input=JSON.createObjectNode();input.set("expectedEpisodes",p.path("expectedEpisodes"));
        input.putObject("template").put("path",ID+"/template.xlsx").put("sha256","c".repeat(64));
        input.putArray("videos").addObject().put("episode",1).put("path",ID+"/1.mp4").put("sha256","d".repeat(64));
        ObjectNode q=JSON.createObjectNode().put("kind","original").put("jobId",ID).put("revision",0).put("desktopAgentWorkflow","desktop-agent-v1")
                .put("model",MODEL).put("effort","provider_default").put("title","synthetic").put("tolerancePercent",10).put("configVersion","codex-outline-v1");
        OutlineCodexNativeVideoProfile.copyToRequest(p,"original",q);q.set("input",input);q.put("inputFingerprint",OutlineCodexHashes.json(input));
        p.putObject("codexExecution").put("runId",OutlineCodexHashes.runId(q)).set("request",q);
        ObjectNode result=JSON.createObjectNode().put("kind","original").put("title","synthetic");result.putArray("episodes").addObject().put("episode",1).put("content","unchanged original text");
        ObjectNode s=JSON.createObjectNode().put("runId",OutlineCodexHashes.runId(q)).put("jobId",ID).put("revision",0)
                .put("inputFingerprint",q.path("inputFingerprint").asText()).put("kind","original").put("status","completed")
                .put("quiescent",true).put("ownedProcessCount",0).put("runtimeFingerprint",OLD).put("runtimeVersion","codex-outline-v1")
                .put("desktopAgentWorkflow","desktop-agent-v1").put("actualEngine","gemini-native");
        s.putObject("pipelineProgress").put("startedAt","2026-10-15T11:00:00Z").put("elapsedSeconds",12);s.set("result",result.deepCopy());
        ObjectNode receipt=s.putObject("receipt").put("resultSha256",OutlineCodexHashes.json(result))
                .put("profile","desktop-agent-v1").put("actualEngine","gemini-native").put("runtimeFingerprint",OLD);
        for(String key:List.of("jobId","revision","inputFingerprint","model","effort","kind"))receipt.set(key,q.path(key));
        OutlineJob job=new OutlineJob(ID,11,7,"original","completed","已完成",null,null,1L,p,result,null,"/media/old.xlsx",null,LocalDateTime.of(2026,10,15,19,0));
        return new Fixture(job,q,s);
    }

    private static OutlineJob copy(OutlineJob old,String status,JsonNode payload,JsonNode result,String file) {
        return new OutlineJob(old.id(),old.projectId(),old.userId(),old.kind(),status,old.progress(),old.error(),old.sourceJobId(),old.modelId(),payload,result,null,file,null,old.updatedAt());
    }
    private static void yes(boolean value,String label){if(!value)throw new AssertionError(label);checks++;}
    private static void refuse(Runnable action,String label){try{action.run();}catch(BusinessException expected){checks++;return;}throw new AssertionError("accepted "+label);}
    private record Fixture(OutlineJob job,ObjectNode request,ObjectNode proof){}
}
