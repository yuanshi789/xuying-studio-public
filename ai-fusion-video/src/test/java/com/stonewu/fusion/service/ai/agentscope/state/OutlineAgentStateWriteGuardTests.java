package com.stonewu.fusion.service.ai.agentscope.state;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.SimpleTransactionStatus;

import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.startsWith;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineAgentStateWriteGuardTests {

    private final JdbcTemplate jdbc = mock(JdbcTemplate.class);
    private final PlatformTransactionManager transactions = mock(PlatformTransactionManager.class);
    private final OutlineAgentStateWriteGuard guard = new OutlineAgentStateWriteGuard(jdbc, transactions);
    private final StateStoreSlot slot = new StateStoreSlot("42", "afv:v2:conversation:video_outline");
    private final AtomicBoolean transactionOpen = new AtomicBoolean();

    @BeforeEach
    void transactionsRemainOpenThroughTheDelegateCall() {
        when(transactions.getTransaction(any())).thenAnswer(call -> {
            TransactionDefinition definition = call.getArgument(0);
            assertThat(definition.getPropagationBehavior())
                    .isEqualTo(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
            assertThat(definition.getIsolationLevel())
                    .isEqualTo(TransactionDefinition.ISOLATION_READ_COMMITTED);
            assertThat(transactionOpen.compareAndSet(false, true)).isTrue();
            return new SimpleTransactionStatus();
        });
        doAnswer(call -> { transactionOpen.set(false); return null; })
                .when(transactions).commit(any());
        doAnswer(call -> { transactionOpen.set(false); return null; })
                .when(transactions).rollback(any());
        when(jdbc.queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of("conversation"));
        when(jdbc.queryForList(startsWith("SELECT tombstone.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of());
    }

    @Test
    void preservesOrdinaryChatSavesWithoutAnOutlineQueueRow() {
        when(jdbc.queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of());
        AtomicBoolean saved = new AtomicBoolean();
        guard.write(slot, () -> saved.set(true));
        assertThat(saved).isTrue();
        assertThat(transactionOpen).isFalse();
        verify(transactions, never()).getTransaction(any());
    }

    @Test
    void savesUnsealedOutlineStateBeforeReleasingTheQueueTransaction() {
        queue(List.of(false));
        AtomicBoolean saved = new AtomicBoolean();
        guard.write(slot, () -> {
            assertThat(transactionOpen).isTrue();
            saved.set(true);
        });
        assertThat(saved).isTrue();
        assertThat(transactionOpen).isFalse();
        verify(transactions).commit(any());
    }

    @Test
    void sealedOutlineStateNeverInvokesTheDelegate() {
        queue(List.of(true));
        guard.write(slot, () -> { throw new AssertionError("retired state must not be rewritten"); });
        verify(transactions).commit(any());
    }

    @Test
    void durableTombstoneRejectsLateStateWithoutQueueLock() {
        when(jdbc.queryForList(startsWith("SELECT tombstone.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of("conversation"));
        AtomicBoolean saved = new AtomicBoolean();
        guard.write(slot, () -> saved.set(true));
        assertThat(saved).isFalse();
        verify(transactions, never()).getTransaction(any());
        verify(jdbc, never()).queryForList(startsWith("SELECT cleanup_started_at"), eq(Boolean.class),
                eq("conversation"), eq("42"));
    }

    @Test
    void tombstoneStillRejectsAfterCleanupQueueRowWasRemoved() {
        when(jdbc.queryForList(startsWith("SELECT tombstone.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId())))
                .thenReturn(List.of(), List.of("conversation"));
        when(jdbc.queryForList(startsWith("SELECT cleanup_started_at"), eq(Boolean.class),
                eq("conversation"), eq("42"))).thenReturn(List.of());
        AtomicBoolean saved = new AtomicBoolean();
        guard.write(slot, () -> saved.set(true));
        assertThat(saved).isFalse();
        verify(transactions).commit(any());
    }

    @Test
    void deletionBetweenInitialTombstoneCheckAndRunLookupDoesNotRecreateState() {
        when(jdbc.queryForList(startsWith("SELECT tombstone.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId())))
                .thenReturn(List.of(), List.of("conversation"));
        when(jdbc.queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of());
        AtomicBoolean saved = new AtomicBoolean();

        guard.write(slot, () -> saved.set(true));

        assertThat(saved).isFalse();
        verify(transactions, never()).getTransaction(any());
    }

    @Test
    void doesNotAddTheSdkPhysicalUserPrefixWhenFindingRunIdentity() {
        queue(List.of(false));
        guard.write(slot, () -> { });
        verify(jdbc).queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq("42"), eq("afv:v2:conversation:video_outline"));
    }

    @Test
    void unassociatedSdkStateRetainsTheOriginalWriteContract() {
        when(jdbc.queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of());
        AtomicBoolean saved = new AtomicBoolean();
        guard.write(slot, () -> saved.set(true));
        assertThat(saved).isTrue();
        verify(transactions, never()).getTransaction(any());
    }

    @Test
    void delegateFailuresReleaseTheQueueLockAndPropagate() {
        queue(List.of(false));
        IllegalStateException failure = new IllegalStateException("write failed");
        assertThatThrownBy(() -> guard.write(slot, () -> { throw failure; })).isSameAs(failure);
        verify(transactions).rollback(any());
        assertThat(transactionOpen).isFalse();
        AtomicBoolean savedAgain = new AtomicBoolean();
        guard.write(slot, () -> savedAgain.set(true));
        assertThat(savedAgain).isTrue();
    }

    @Test
    void refusesAmbiguousSessionOwnership() {
        when(jdbc.queryForList(startsWith("SELECT DISTINCT run.conversation_id"), eq(String.class),
                eq(slot.userId()), eq(slot.sessionId()))).thenReturn(List.of("first", "second"));
        assertThatThrownBy(() -> guard.write(slot, () -> {
            throw new AssertionError("ambiguous state must not be written");
        })).hasMessageContaining("multiple conversations");
    }

    private void queue(List<Boolean> sealed) {
        when(jdbc.queryForList(startsWith("SELECT cleanup_started_at"), eq(Boolean.class),
                eq("conversation"), eq("42"))).thenReturn(sealed);
    }
}
