package com.stonewu.fusion.service.ai.agentscope.state;

/** Coordinates one SDK state save with the lifecycle of its execution history. */
@FunctionalInterface
public interface AgentStateWriteGuard {

    void write(StateStoreSlot slot, Runnable save);
}
