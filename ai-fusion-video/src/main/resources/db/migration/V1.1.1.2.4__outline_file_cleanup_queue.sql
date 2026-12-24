CREATE TABLE afv_outline_file_cleanup (
    job_id VARCHAR(32) NOT NULL COMMENT '已完成的大纲任务编号',
    plan_json MEDIUMTEXT NOT NULL COMMENT '待删除文件与执行器清单，不含凭据',
    attempts INT NOT NULL DEFAULT 0 COMMENT '清理失败次数',
    last_error VARCHAR(128) DEFAULT NULL COMMENT '最近失败类型',
    next_attempt_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '下次重试时间',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '登记时间',
    PRIMARY KEY (job_id),
    KEY idx_outline_file_cleanup_due (next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='大纲任务完成后文件清理重试队列，成功后移除';
