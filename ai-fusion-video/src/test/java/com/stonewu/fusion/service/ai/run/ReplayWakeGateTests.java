package com.stonewu.fusion.service.ai.run;

import org.junit.jupiter.api.Test;
import reactor.core.Disposable;
import reactor.test.StepVerifier;

import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;

class ReplayWakeGateTests {

    private static final Duration POLL_INTERVAL = Duration.ofMillis(300);
    private static final Duration TEST_TIMEOUT = Duration.ofSeconds(5);

    @Test
    void repeatedEmptyPollsReleaseWaiterBeforeSynchronousResubscription() {
        ReplayWakeGate gate = new ReplayWakeGate();

        StepVerifier.withVirtualTime(() -> gate.awaitDirtyOrPoll(POLL_INTERVAL).repeat(999))
                .expectSubscription()
                .thenAwait(POLL_INTERVAL.multipliedBy(1_000))
                .expectNextCount(1_000)
                .expectComplete()
                .verify(TEST_TIMEOUT);
    }

    @Test
    void pollReleasesWaiterBeforeDownstreamOnNextAndOldCleanupKeepsNewWaiter() {
        ReplayWakeGate gate = new ReplayWakeGate();

        StepVerifier.withVirtualTime(() -> gate.awaitDirtyOrPoll(POLL_INTERVAL)
                        .flatMap(ignored -> gate.awaitDirtyOrPoll(POLL_INTERVAL)))
                .expectSubscription()
                .thenAwait(POLL_INTERVAL)
                .then(() -> gate.markDirty(7))
                .expectNext(7L)
                .expectComplete()
                .verify(TEST_TIMEOUT);
    }

    @Test
    void genuinelyConcurrentWaitersAreStillRejectedWithoutReleasingFirst() {
        ReplayWakeGate gate = new ReplayWakeGate();

        StepVerifier.create(gate.awaitDirtyOrPoll(Duration.ofDays(1)))
                .then(() -> StepVerifier.create(gate.awaitDirtyOrPoll(POLL_INTERVAL))
                        .expectErrorMatches(failure -> failure instanceof IllegalStateException
                                && failure.getMessage().equals("Only one replay waiter may be active"))
                        .verify(TEST_TIMEOUT))
                .then(() -> gate.markDirty(9))
                .expectNext(9L)
                .expectComplete()
                .verify(TEST_TIMEOUT);
    }

    @Test
    void cancellationReleasesWaiterForNextSubscription() {
        ReplayWakeGate gate = new ReplayWakeGate();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Disposable first = gate.awaitDirtyOrPoll(Duration.ofDays(1))
                .subscribe(ignored -> { }, failure::set);

        first.dispose();

        StepVerifier.create(gate.awaitDirtyOrPoll(Duration.ofDays(1)))
                .then(() -> gate.requestPoll())
                .expectNext(0L)
                .expectComplete()
                .verify(TEST_TIMEOUT);
        assertThat(failure).hasNullValue();
    }

    @Test
    void dirtyHintsStayCoalescedAndCanBeFollowedByPolling() {
        ReplayWakeGate gate = new ReplayWakeGate();
        gate.markDirty(5);
        gate.markDirty(3);

        StepVerifier.withVirtualTime(() -> gate.awaitDirtyOrPoll(POLL_INTERVAL).repeat(2))
                .expectSubscription()
                .expectNext(5L)
                .thenAwait(POLL_INTERVAL.multipliedBy(2))
                .expectNext(0L, 0L)
                .expectComplete()
                .verify(TEST_TIMEOUT);
    }
}
