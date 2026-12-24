CREATE TABLE afv_outline_agent_history_cleanup (
    conversation_id VARCHAR(64) NOT NULL COMMENT '内部阶段会话编号',
    job_id VARCHAR(32) NOT NULL COMMENT '所属大纲任务',
    step_key VARCHAR(100) NOT NULL COMMENT '阶段检查点标识',
    user_id BIGINT NOT NULL COMMENT '所属用户',
    requested_at DATETIME(3) DEFAULT NULL COMMENT '结果已保存或会话已被替代的时间',
    cleanup_started_at DATETIME(3) DEFAULT NULL COMMENT '禁止后续状态写入的封存时间',
    cleaned_at DATETIME(3) DEFAULT NULL COMMENT '过程记录清理完成时间',
    next_attempt_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '下次可重试清理时间',
    PRIMARY KEY (conversation_id),
    KEY idx_outline_history_cleanup (cleaned_at, next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='内部智能体临时历史清理队列与轻量防回写标记';

CREATE INDEX idx_agent_run_state_session ON afv_agent_run (user_id, agent_state_session_id);
