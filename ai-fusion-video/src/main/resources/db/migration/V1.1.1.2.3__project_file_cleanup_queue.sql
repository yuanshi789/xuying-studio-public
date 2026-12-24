CREATE TABLE afv_project_file_cleanup (
    project_id BIGINT NOT NULL COMMENT '已删除项目编号',
    plan_json MEDIUMTEXT NOT NULL COMMENT '待删除文件与执行记录清单，不含凭据',
    attempts INT NOT NULL DEFAULT 0 COMMENT '清理失败次数',
    last_error VARCHAR(128) DEFAULT NULL COMMENT '最近失败类型',
    next_attempt_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '下次重试时间',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '登记时间',
    PRIMARY KEY (project_id),
    KEY idx_project_file_cleanup_due (next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='项目删除后文件清理重试队列，成功后移除';
