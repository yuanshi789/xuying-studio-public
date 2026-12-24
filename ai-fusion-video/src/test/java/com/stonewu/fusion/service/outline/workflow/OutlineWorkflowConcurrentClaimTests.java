package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Real store transaction/claim code; deterministic JDBC rows replace only the database. */
class OutlineWorkflowConcurrentClaimTests {
    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager transactions = mock(PlatformTransactionManager.class);
    private final ObjectMapper mapper = new ObjectMapper();
    private final OutlineWorkflowStore store = new OutlineWorkflowStore(jdbc,
            new TransactionTemplate(transactions), mapper, mock(ProjectService.class), mock(OutlineWorkflowFiles.class));
    private final Map<String, OutlineJob> jobs = new LinkedHashMap<>();

    OutlineWorkflowConcurrentClaimTests() {
        ReflectionTestUtils.setField(store, "capacity", new OutlineWorkflowCapacity(2, 1));
        when(transactions.getTransaction(any())).thenAnswer(call -> new SimpleTransactionStatus());
        when(jdbc.queryForObject(startsWith("SELECT COUNT(*) FROM afv_outline_job WHERE kind=?"),
                eq(Integer.class), any(Object[].class))).thenAnswer(call -> {
                    Object[] args = Arrays.copyOfRange(call.getArguments(), 2, call.getArguments().length);
                    String sql = call.getArgument(0);
                    assertThat(sql).contains("status IN ('running','stopping')");
                    if (args.length > 1) assertThat(sql).contains(" OR id IN (");
                    return (int) jobs.values().stream().filter(j -> j.kind().equals(args[0])
                            && (Set.of("running", "stopping").contains(j.status())
                            || Arrays.asList(args).subList(1, args.length).contains(j.id()))).count();
                });
        when(jdbc.query(startsWith("SELECT * FROM afv_outline_job WHERE kind=?"), anyMapper(), any(Object[].class)))
                .thenAnswer(call -> {
                    String sql = call.getArgument(0);
                    Object[] args = Arrays.copyOfRange(call.getArguments(), 2, call.getArguments().length);
                    assertThat(sql).contains("status='queued'", "FOR UPDATE SKIP LOCKED", "ORDER BY created_at,id LIMIT 1");
                    if (args.length > 1) assertThat(sql).contains("AND id NOT IN (");
                    return jobs.values().stream().filter(j -> j.kind().equals(args[0]) && j.status().equals("queued")
                            && !Arrays.asList(args).subList(1, args.length).contains(j.id())).limit(1).toList();
                });
        when(jdbc.query(eq("SELECT * FROM afv_outline_job WHERE id=?"), anyMapper(), anyString()))
                .thenAnswer(call -> List.of(jobs.get(call.getArgument(2))));
        when(jdbc.update(startsWith("UPDATE afv_outline_job SET status='running'"), anyString(), anyString()))
                .thenAnswer(call -> {
                    assertThat(call.getArgument(0, String.class)).contains("AND status='queued'");
                    String id = call.getArgument(2);
                    OutlineJob job = jobs.get(id);
                    if (!job.status().equals("queued")) return 0;
                    jobs.put(id, copy(job, "running", call.getArgument(1)));
                    return 1;
                });
    }

    @Test
    void twoDifferentProjectsRunAndThirdStaysQueuedUntilSlotIsReleased() {
        add("one", 11, "original", "queued");
        add("two", 12, "original", "queued");
        add("three", 13, "original", "queued");
        OutlineJob first = store.claim("original"), second = store.claim("original");
        assertThat(first.id()).isEqualTo("one");
        assertThat(second.id()).isEqualTo("two");
        assertThat(first.workerToken()).isNotEqualTo(second.workerToken());
        assertThat(store.claim("original")).isNull();
        assertThat(jobs.get("three").status()).isEqualTo("queued");
        jobs.put("one", copy(first, "completed", null));
        assertThat(store.claim("original").id()).isEqualTo("three");
    }

    @Test
    void stoppingLeaseOccupiesSlotAndReplacementStillHasOnlyOneSlot() {
        add("stopping", 11, "original", "stopping");
        add("running", 12, "original", "running");
        add("waiting", 13, "original", "queued");
        add("replace", 14, "replacement", "queued");
        add("replace-waiting", 15, "replacement", "queued");
        assertThat(store.claim("original")).isNull();
        assertThat(store.claim("replacement").id()).isEqualTo("replace");
        assertThat(store.claim("replacement")).isNull();
        jobs.put("stopping", copy(jobs.get("stopping"), "stopped", null));
        assertThat(store.claim("original").id()).isEqualTo("waiting");
    }

    @Test
    void locallyActiveJobCannotReceiveANewLeaseEvenAfterDatabaseRequeuesIt() {
        add("old-local-worker", 11, "original", "queued");
        add("other-project", 12, "original", "queued");
        assertThat(store.claim("original", Set.of("old-local-worker")).id()).isEqualTo("other-project");
        assertThat(jobs.get("old-local-worker").status()).isEqualTo("queued");
        assertThat(jobs.get("old-local-worker").workerToken()).isEqualTo("old-local-worker-token");
    }

    @Test
    void requeuedLocalWorkerAndForeignLeaseTogetherKeepTheCapacityFull() {
        add("local-draining", 11, "original", "queued");
        add("foreign-running", 12, "original", "running");
        add("waiting", 13, "original", "queued");
        assertThat(store.claim("original", Set.of("local-draining"))).isNull();
        assertThat(jobs.get("waiting").status()).isEqualTo("queued");
    }

    @Test
    void liveLocalLeaseIsCountedOnlyOnceAndOtherKindDoesNotConsumeOriginalSlots() {
        add("local-running", 11, "original", "running");
        add("local-replacement", 12, "replacement", "running");
        add("waiting", 13, "original", "queued");
        assertThat(store.claim("original", Set.of("local-running", "local-replacement")).id()).isEqualTo("waiting");
    }

    @Test
    void concurrentClaimersCannotOverbookOrRunTheSameJobTwice() throws Exception {
        for (int n = 1; n <= 6; n++) add("job-" + n, n, "original", "queued");
        CountDownLatch start = new CountDownLatch(1);
        try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            var futures = IntStream.range(0, 6).mapToObj(n -> executor.submit(() -> {
                start.await(); return store.claim("original");
            })).toList();
            start.countDown();
            var claimed = new ArrayList<String>();
            for (var future : futures) { OutlineJob job = future.get(5, TimeUnit.SECONDS); if (job != null) claimed.add(job.id()); }
            assertThat(claimed).hasSize(2).doesNotHaveDuplicates();
            assertThat(jobs.values().stream().filter(j -> j.status().equals("queued"))).hasSize(4);
        }
    }

    @Test
    void eightSlotsRejectNinthWhileStoppingAndAdmitItAfterStopCompletes() {
        ReflectionTestUtils.setField(store, "capacity", new OutlineWorkflowCapacity(8, 1));
        for (int index = 1; index <= 9; index++) add("eight-job-" + index, index, "original", "queued");
        for (int index = 1; index <= 8; index++)
            assertThat(store.claim("original").id()).isEqualTo("eight-job-" + index);
        assertThat(store.claim("original")).isNull();
        OutlineJob first = jobs.get("eight-job-1");
        jobs.put(first.id(), copy(first, "stopping", first.workerToken()));
        assertThat(store.claim("original")).isNull();
        assertThat(jobs.get("eight-job-9").status()).isEqualTo("queued");
        jobs.put(first.id(), copy(first, "stopped", null));
        assertThat(store.claim("original").id()).isEqualTo("eight-job-9");
        assertThat(jobs.values().stream().filter(job -> job.status().equals("running"))).hasSize(8);
    }

    @Test
    void sixteenConcurrentClaimersFillExactlyEightSlotsWithoutDuplicateLeases() throws Exception {
        ReflectionTestUtils.setField(store, "capacity", new OutlineWorkflowCapacity(8, 1));
        for (int index = 1; index <= 16; index++) add("race-job-" + index, index, "original", "queued");
        CountDownLatch start = new CountDownLatch(1);
        try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            var futures = IntStream.range(0, 16).mapToObj(index -> executor.submit(() -> {
                start.await();
                return store.claim("original");
            })).toList();
            start.countDown();
            var claimed = new ArrayList<OutlineJob>();
            for (var future : futures) {
                OutlineJob job = future.get(5, TimeUnit.SECONDS);
                if (job != null) claimed.add(job);
            }
            assertThat(claimed).hasSize(8);
            assertThat(claimed).extracting(OutlineJob::id).doesNotHaveDuplicates();
            assertThat(claimed).extracting(OutlineJob::workerToken).doesNotHaveDuplicates();
            assertThat(jobs.values().stream().filter(job -> job.status().equals("queued"))).hasSize(8);
        }
    }

    @Test
    void projectLockStillRejectsSecondTaskInTheSameProject() {
        when(jdbc.queryForList(anyString(), eq(Long.class), eq(11L))).thenReturn(List.of(11L));
        when(jdbc.queryForMap("SELECT * FROM afv_outline_workflow WHERE project_id=? FOR UPDATE", 11L))
                .thenReturn(Map.of("active_job_id", "existing-job"));
        assertThatThrownBy(() -> store.create("new-job", 11, 7, "original", null, 3L,
                mapper.createObjectNode(), "queued", null, null))
                .isInstanceOf(BusinessException.class).hasMessageContaining("项目已有");
        verify(jdbc, never()).update(startsWith("INSERT INTO afv_outline_job("), any(Object[].class));
    }

    @Test
    void invalidConfigurationCannotSilentlyOpenUnboundedConcurrency() {
        assertThatThrownBy(() -> new OutlineWorkflowCapacity(0, 1)).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new OutlineWorkflowCapacity(9, 1)).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new OutlineWorkflowCapacity(2, 0)).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> store.claim("unknown")).isInstanceOf(IllegalArgumentException.class);
    }

    private void add(String id, long projectId, String kind, String status) {
        jobs.put(id, new OutlineJob(id, projectId, 7, kind, status, "", null, null, 3L,
                mapper.createObjectNode(), null, null, null, id + "-token", LocalDateTime.now()));
    }

    private OutlineJob copy(OutlineJob job, String status, String token) {
        return new OutlineJob(job.id(), job.projectId(), job.userId(), job.kind(), status, job.progress(), job.error(),
                job.sourceJobId(), job.modelId(), job.payload(), job.result(), job.mapping(), job.fileUrl(), token, job.updatedAt());
    }

    @SuppressWarnings("unchecked")
    private static RowMapper<OutlineJob> anyMapper() { return any(RowMapper.class); }
}
