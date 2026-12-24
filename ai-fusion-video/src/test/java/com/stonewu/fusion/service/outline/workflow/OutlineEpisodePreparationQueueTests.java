package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;

@Timeout(10)
class OutlineEpisodePreparationQueueTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final OutlineJob job = new OutlineJob("job", 1, 1, "original", "running", "", null, null, 1L,
            new ObjectMapper().createObjectNode(), null, null, null, "lease", LocalDateTime.now());

    @Test
    void preparesSeveralFollowingEpisodesWhileWriterWorksButStopsAtCapacity() throws Exception {
        AtomicInteger prepared = new AtomicInteger();
        CountDownLatch three = new CountDownLatch(3), fourth = new CountDownLatch(1);
        try (var queue = new OutlineEpisodePreparationQueue<>(job, List.of(1, 2, 3, 4, 5), 3, cancellation, () -> {},
                (episode, gate, progress) -> {
                    prepared.incrementAndGet();
                    three.countDown();
                    if (episode == 4) fourth.countDown();
                    return "证据" + episode;
                })) {
            assertThat(three.await(3, TimeUnit.SECONDS)).isTrue();
            assertThat(fourth.await(100, TimeUnit.MILLISECONDS)).isFalse();
            assertThat(prepared).hasValue(3);
            assertThat(queue.await(1, message -> {})).isEqualTo("证据1");
            assertThat(fourth.await(3, TimeUnit.SECONDS)).isTrue();
            for (int episode = 2; episode <= 5; episode++)
                assertThat(queue.await(episode, message -> {})).isEqualTo("证据" + episode);
            assertThat(prepared).hasValue(5);
        }
    }

    @Test
    void laterMediaFailureStillAllowsEarlierPreparedEpisodeToFinishBeforeRaisingOriginalFailure() throws Exception {
        var error = new IllegalStateException("第3集真实识别失败");
        CountDownLatch failed = new CountDownLatch(1);
        try (var queue = new OutlineEpisodePreparationQueue<>(job, List.of(1, 2, 3, 4), 4, cancellation, () -> {},
                (episode, gate, progress) -> {
                    if (episode == 3) { failed.countDown(); throw error; }
                    return episode;
                })) {
            assertThat(failed.await(3, TimeUnit.SECONDS)).isTrue();
            assertThat(queue.await(1, message -> {})).isEqualTo(1);
            assertThat(queue.await(2, message -> {})).isEqualTo(2);
            assertThatThrownBy(() -> queue.await(3, message -> {})).isSameAs(error);
        }
    }

    @Test
    void closeStopsFurtherStagesAndWaitsForActualInFlightCleanup() throws Exception {
        CountDownLatch started = new CountDownLatch(1), release = new CountDownLatch(1), observedStop = new CountDownLatch(1);
        AtomicInteger startedEpisodes = new AtomicInteger();
        var queue = new OutlineEpisodePreparationQueue<>(job, List.of(1, 2, 3), 2, cancellation, () -> {},
                (episode, gate, progress) -> {
                    startedEpisodes.incrementAndGet();
                    started.countDown();
                    try {
                        while (!release.await(10, TimeUnit.MILLISECONDS)) {
                            try { gate.requireOpen(); }
                            catch (RuntimeException stopped) { observedStop.countDown(); }
                        }
                        gate.requireOpen();
                        return episode;
                    } finally { /* return represents actual native cleanup, not Future cancellation */ }
                });
        try (var closer = Executors.newSingleThreadExecutor()) {
            assertThat(started.await(3, TimeUnit.SECONDS)).isTrue();
            var closed = closer.submit(queue::close);
            assertThat(observedStop.await(3, TimeUnit.SECONDS)).isTrue();
            assertThat(closed.isDone()).isFalse();
            release.countDown();
            closed.get(3, TimeUnit.SECONDS);
            assertThat(startedEpisodes).hasValue(1);
        } finally { release.countDown(); queue.close(); }
    }

    @Test
    void cannotConsumeAnotherEpisodeOrOutrunSourceAndClosingBlockedProducerDoesNotHang() throws Exception {
        try (var queue = new OutlineEpisodePreparationQueue<>(job, List.of(2, 5), 1, cancellation, () -> {},
                (episode, gate, progress) -> episode)) {
            assertThatThrownBy(() -> queue.await(5, message -> {})).isInstanceOf(IllegalStateException.class);
            assertThat(queue.await(2, message -> {})).isEqualTo(2);
        }
        assertThatThrownBy(() -> new OutlineEpisodePreparationQueue<>(job, List.of(1, 1), 1, cancellation, () -> {},
                (episode, gate, progress) -> episode)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void closingQueueStopsItsDependentMediaGateBeforeWaitingForTheProducerToDrain() throws Exception {
        CountDownLatch started = new CountDownLatch(1), release = new CountDownLatch(1), stopped = new CountDownLatch(1);
        AtomicBoolean nextMediaStage = new AtomicBoolean();
        var pipeline = new OutlineEpisodePipeline(cancellation);
        try (var media = pipeline.open(job, (episode, gate, progress) -> {
            started.countDown();
            assertThat(release.await(3, TimeUnit.SECONDS)).isTrue();
            gate.requireOpen();
            nextMediaStage.set(true);
            return episode;
        }); var queue = new OutlineEpisodePreparationQueue<>(job, List.of(1), 1, cancellation,
                () -> { media.stopSubmissions(); stopped.countDown(); },
                (episode, gate, progress) -> media.await(episode, progress));
             var closer = Executors.newSingleThreadExecutor()) {
            assertThat(started.await(3, TimeUnit.SECONDS)).isTrue();
            var closed = closer.submit(queue::close);
            assertThat(stopped.await(3, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> closed.get(100, TimeUnit.MILLISECONDS)).isInstanceOf(TimeoutException.class);
            release.countDown();
            closed.get(3, TimeUnit.SECONDS);
            assertThat(nextMediaStage).isFalse();
        } finally { release.countDown(); }
    }
}
