package com.stonewu.fusion.service.ai.run;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.stonewu.fusion.config.AgentScopeRuntimeProperties;
import com.stonewu.fusion.repository.ai.AgentEventRepository;
import com.stonewu.fusion.repository.ai.AgentEventRepository.ReplaySnapshot;
import com.stonewu.fusion.service.ai.agentscope.runtime.AgentRuntimeSchedulers;
import com.stonewu.fusion.service.ai.run.model.AgentEventEnvelope;
import com.stonewu.fusion.service.ai.run.model.CommittedAgentEvent;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;
import reactor.core.publisher.Sinks;
import reactor.core.scheduler.Schedulers;
import reactor.test.StepVerifier;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.LongStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class AgentRunReplayServiceTests {

    private static final String RUN_ID = "long-lived-replay";
    private static final Duration TEST_TIMEOUT = Duration.ofSeconds(30);

    @ParameterizedTest(name = "10,000 live rounds, asynchronous journal={0}")
    @ValueSource(booleans = {false, true})
    void longLiveStreamCompletesWithBoundedRequestDepth(boolean asynchronous) {
        try (Fixture fixture = new Fixture(asynchronous)) {
            long terminalSequence = 10_000;
            fixture.arriveOneEventPerRound(terminalSequence);

            List<CommittedAgentEvent> events = fixture.service
                    .replayThenLive(RUN_ID, 0)
                    .limitRate(1)
                    .collectList()
                    .block(TEST_TIMEOUT);

            assertThat(events)
                    .extracting(CommittedAgentEvent::sequence)
                    .containsExactlyElementsOf(visibleSequences(terminalSequence, terminalSequence));
            assertThat(events.getLast().outputType()).isEqualTo("DONE");
            assertThat(fixture.snapshotReads.get()).isEqualTo(terminalSequence + 1);
            assertThat(fixture.pageReads.get()).isEqualTo(terminalSequence);
            fixture.assertReleased();
        }
    }

    @ParameterizedTest(name = "cancel after 5,000 deliveries, asynchronous journal={0}")
    @ValueSource(booleans = {false, true})
    void longLiveStreamCancelsWithoutRetainingPriorRounds(boolean asynchronous) {
        try (Fixture fixture = new Fixture(asynchronous)) {
            fixture.arriveOneEventPerRound(null);

            List<CommittedAgentEvent> events = fixture.service
                    .replayThenLive(RUN_ID, 0)
                    .limitRate(1)
                    .take(5_000)
                    .collectList()
                    .block(TEST_TIMEOUT);

            long lastSequence = events.getLast().sequence();
            assertThat(events).hasSize(5_000);
            assertThat(events)
                    .extracting(CommittedAgentEvent::sequence)
                    .containsExactlyElementsOf(visibleSequences(lastSequence, null));
            assertThat(fixture.snapshotReads.get()).isEqualTo(lastSequence);
            assertThat(fixture.pageReads.get()).isEqualTo(lastSequence);
            fixture.assertReleased();

            long readsAfterCancel = fixture.snapshotReads.get();
            // Drain the owned journal queue so queued work cannot hide behind the assertion.
            Mono.fromRunnable(() -> { })
                    .subscribeOn(fixture.schedulers.journal())
                    .block(TEST_TIMEOUT);
            assertThat(fixture.snapshotReads.get()).isEqualTo(readsAfterCancel);
        }
    }

    @Test
    void pagedHistoryHonorsResumeCursorAndFiltersInternalEvents() {
        try (Fixture fixture = new Fixture(false)) {
            long terminalSequence = 600;
            fixture.fixedHistory(terminalSequence);

            List<CommittedAgentEvent> events = fixture.service
                    .replayThenLive(RUN_ID, 250)
                    .limitRate(1)
                    .collectList()
                    .block(TEST_TIMEOUT);

            assertThat(events)
                    .extracting(CommittedAgentEvent::sequence)
                    .containsExactlyElementsOf(visibleSequences(terminalSequence, terminalSequence)
                            .stream().filter(sequence -> sequence > 250).toList());
            assertThat(fixture.pageReads.get()).isEqualTo(2);
            assertThat(fixture.snapshotReads.get()).isEqualTo(2);
            fixture.assertReleased();
        }
    }

    @Test
    void cursorAtTerminalCompletesWithoutLoadingPages() {
        try (Fixture fixture = new Fixture(false)) {
            fixture.fixedHistory(99);

            StepVerifier.create(fixture.service.replayThenLive(RUN_ID, 99))
                    .verifyComplete();

            assertThat(fixture.snapshotReads.get()).isEqualTo(2);
            verify(fixture.repository, never())
                    .loadReplayPage(eq(RUN_ID), anyLong(), anyLong(), anyInt());
            fixture.assertReleased();
        }
    }

    @Test
    void invalidCursorFailsAndReleasesWakeupSubscription() {
        try (Fixture fixture = new Fixture(false)) {
            fixture.fixedHistory(3);

            StepVerifier.create(fixture.service.replayThenLive(RUN_ID, 4))
                    .expectErrorMatches(failure -> failure instanceof IllegalArgumentException
                            && failure.getMessage().contains("cursor exceeds committed history"))
                    .verify(TEST_TIMEOUT);

            fixture.assertReleased();
        }
    }

    @Test
    void sequenceGapFailsAndReleasesWakeupSubscription() {
        try (Fixture fixture = new Fixture(false)) {
            fixture.fixedHistory(3);
            when(fixture.repository.loadReplayPage(RUN_ID, 0, 3, 256))
                    .thenReturn(List.of(event(1, 3L), event(3, 3L)));

            StepVerifier.create(fixture.service.replayThenLive(RUN_ID, 0))
                    .expectNextMatches(event -> event.sequence() == 1)
                    .expectErrorMatches(failure -> failure instanceof IllegalStateException
                            && failure.getMessage().contains("sequence is not contiguous"))
                    .verify(TEST_TIMEOUT);

            fixture.assertReleased();
        }
    }

    @Test
    void cancellationWhileWaitingForHintDisposesListener() {
        try (Fixture fixture = new Fixture(false)) {
            when(fixture.repository.loadReplaySnapshot(RUN_ID))
                    .thenReturn(new ReplaySnapshot(0, null));

            StepVerifier.create(fixture.service.replayThenLive(RUN_ID, 0))
                    .then(() -> assertThat(fixture.subscriptions.get()).isEqualTo(1))
                    .thenCancel()
                    .verify(TEST_TIMEOUT);

            fixture.assertReleased();
            verify(fixture.repository).loadReplaySnapshot(RUN_ID);
        }
    }

    @ParameterizedTest(name = "MySQL poll without Redis, initial connection fails={0}")
    @ValueSource(booleans = {false, true})
    void pollRecoversTerminalWhenRedisHintsAreUnavailable(boolean initialConnectionFails) {
        try (Fixture fixture = new Fixture(false)) {
            fixture.fixedHistory(1);
            when(fixture.repository.loadReplaySnapshot(RUN_ID))
                    .thenReturn(new ReplaySnapshot(0, null), new ReplaySnapshot(1, 1L));
            if (initialConnectionFails) {
                when(fixture.signals.wakeupsWhenSubscribed(RUN_ID))
                        .thenReturn(Mono.error(new IllegalStateException("Redis unavailable")));
            }

            StepVerifier.withVirtualTime(() -> fixture.service.replayThenLive(RUN_ID, 0))
                    .expectSubscription()
                    .expectNoEvent(AgentRunReplayService.POLL_INTERVAL.minusMillis(1))
                    .thenAwait(Duration.ofMillis(1))
                    .expectNextMatches(event -> event.sequence() == 1
                            && "DONE".equals(event.outputType()))
                    .expectComplete()
                    .verify(TEST_TIMEOUT);

            verify(fixture.repository).loadReplayPage(RUN_ID, 0, 1, 256);
            if (!initialConnectionFails) {
                fixture.assertReleased();
            }
        }
    }

    private static List<Long> visibleSequences(long latest, Long terminalSequence) {
        return LongStream.rangeClosed(1, latest)
                .filter(sequence -> isPublished(sequence, terminalSequence))
                .boxed().toList();
    }

    private static boolean isPublished(long sequence, Long terminalSequence) {
        return terminalSequence != null && sequence == terminalSequence || sequence % 11 != 0;
    }

    private static CommittedAgentEvent event(long sequence, Long terminalSequence) {
        String outputType = terminalSequence != null && sequence == terminalSequence
                ? "DONE" : isPublished(sequence, terminalSequence) ? "CONTENT" : null;
        AgentEventEnvelope envelope = new AgentEventEnvelope(
                "raw-" + sequence, "replay-test", "test", null, null, null, null,
                null, outputType, JsonNodeFactory.instance.objectNode(), Instant.EPOCH);
        return new CommittedAgentEvent(sequence, RUN_ID, sequence, envelope, Instant.EPOCH);
    }

    private static final class Fixture implements AutoCloseable {

        private final AgentEventRepository repository = mock(AgentEventRepository.class);
        private final AgentRunRedisSignalService signals = mock(AgentRunRedisSignalService.class);
        private final Sinks.Many<Long> hints = Sinks.many().multicast().directBestEffort();
        private final AtomicInteger subscriptions = new AtomicInteger();
        private final AtomicInteger disposals = new AtomicInteger();
        private final AtomicLong snapshotReads = new AtomicLong();
        private final AtomicLong pageReads = new AtomicLong();
        private final AgentRuntimeSchedulers schedulers;
        private final AgentRuntimeSchedulers ownedSchedulers;
        private final AgentRunReplayService service;

        private Fixture(boolean asynchronous) {
            if (asynchronous) {
                AgentScopeRuntimeProperties properties = new AgentScopeRuntimeProperties();
                properties.setStateThreads(1);
                properties.setJournalThreads(1);
                properties.setModelThreads(1);
                properties.setToolThreads(1);
                ownedSchedulers = new AgentRuntimeSchedulers(properties);
                schedulers = ownedSchedulers;
            } else {
                ownedSchedulers = null;
                schedulers = mock(AgentRuntimeSchedulers.class);
                when(schedulers.journal()).thenReturn(Schedulers.immediate());
            }
            Flux<Long> wakeups = hints.asFlux()
                    .doOnSubscribe(ignored -> subscriptions.incrementAndGet())
                    .doOnCancel(disposals::incrementAndGet);
            when(signals.wakeupsWhenSubscribed(RUN_ID)).thenReturn(Mono.just(wakeups));
            service = new AgentRunReplayService(repository, signals, schedulers);
        }

        private void arriveOneEventPerRound(Long terminalSequence) {
            AtomicLong latest = new AtomicLong();
            when(repository.loadReplaySnapshot(RUN_ID)).thenAnswer(invocation -> {
                snapshotReads.incrementAndGet();
                long sequence = latest.updateAndGet(current -> terminalSequence == null
                        || current < terminalSequence ? current + 1 : current);
                // Hints deliberately lead and repeat history; they must never become the cursor.
                hints.tryEmitNext(sequence + 100_000);
                hints.tryEmitNext(sequence);
                hints.tryEmitNext(Math.max(1, sequence - 1));
                return new ReplaySnapshot(sequence,
                        terminalSequence != null && sequence == terminalSequence
                                ? terminalSequence : null);
            });
            stubPages(terminalSequence);
        }

        private void fixedHistory(long terminalSequence) {
            when(repository.loadReplaySnapshot(RUN_ID)).thenAnswer(invocation -> {
                snapshotReads.incrementAndGet();
                return new ReplaySnapshot(terminalSequence, terminalSequence);
            });
            stubPages(terminalSequence);
        }

        private void stubPages(Long terminalSequence) {
            when(repository.loadReplayPage(eq(RUN_ID), anyLong(), anyLong(), anyInt()))
                    .thenAnswer(invocation -> {
                        pageReads.incrementAndGet();
                        long after = invocation.getArgument(1);
                        long through = invocation.getArgument(2);
                        int limit = invocation.getArgument(3);
                        return LongStream.rangeClosed(after + 1, Math.min(through, after + limit))
                                .mapToObj(sequence -> event(sequence, terminalSequence)).toList();
                    });
        }

        private void assertReleased() {
            assertThat(subscriptions.get()).isEqualTo(1);
            assertThat(disposals.get()).isEqualTo(1);
            assertThat(hints.currentSubscriberCount()).isZero();
            verify(signals).wakeupsWhenSubscribed(RUN_ID);
        }

        @Override
        public void close() {
            if (ownedSchedulers != null) {
                ownedSchedulers.close();
            }
        }
    }
}
