CREATE TABLE afv_outline_agent_state_tombstone (
    user_id BIGINT NOT NULL COMMENT '所属用户编号',
    agent_state_session_id VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '智能体状态会话编号',
    conversation_id VARCHAR(64) NOT NULL COMMENT '来源会话编号',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '封存时间',
    PRIMARY KEY (user_id, agent_state_session_id),
    KEY idx_outline_state_tombstone_conversation (conversation_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='已封存智能体状态防回写墓碑';

INSERT IGNORE INTO afv_outline_agent_state_tombstone(user_id,agent_state_session_id,conversation_id)
SELECT DISTINCT run.user_id, run.agent_state_session_id, run.conversation_id
FROM afv_agent_run run
JOIN afv_outline_agent_history_cleanup cleanup
  ON cleanup.conversation_id=run.conversation_id
 AND cleanup.user_id=run.user_id
WHERE cleanup.cleaned_at IS NOT NULL
  AND run.agent_state_session_id IS NOT NULL AND run.agent_state_session_id <> '';
