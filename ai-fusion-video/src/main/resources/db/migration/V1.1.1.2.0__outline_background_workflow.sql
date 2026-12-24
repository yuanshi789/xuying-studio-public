CREATE TABLE afv_outline_workflow (
    project_id BIGINT NOT NULL COMMENT '所属项目',
    original_job_id VARCHAR(32) DEFAULT NULL COMMENT '当前原稿任务',
    replacement_job_id VARCHAR(32) DEFAULT NULL COMMENT '当前替换任务',
    active_job_id VARCHAR(32) DEFAULT NULL COMMENT '正在编辑或处理的任务',
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间',
    PRIMARY KEY (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='项目大纲工作流当前版本';

CREATE TABLE afv_outline_job (
    id VARCHAR(32) NOT NULL COMMENT '任务编号',
    project_id BIGINT NOT NULL COMMENT '所属项目',
    user_id BIGINT NOT NULL COMMENT '提交用户',
    kind VARCHAR(16) NOT NULL COMMENT '原稿或替换稿',
    status VARCHAR(24) NOT NULL COMMENT '草稿排队运行待核对失败或完成',
    progress VARCHAR(500) NOT NULL DEFAULT '' COMMENT '当前处理进度',
    error TEXT DEFAULT NULL COMMENT '失败或待核对说明',
    source_job_id VARCHAR(32) DEFAULT NULL COMMENT '固定引用的原稿版本',
    model_id BIGINT DEFAULT NULL COMMENT '本次使用模型',
    payload_json MEDIUMTEXT NOT NULL COMMENT '持久化输入文件及处理设置',
    result_json MEDIUMTEXT DEFAULT NULL COMMENT '校验后的完整大纲',
    mapping_json MEDIUMTEXT DEFAULT NULL COMMENT '替换表逐行对应关系',
    file_url TEXT DEFAULT NULL COMMENT '导出工作簿地址',
    worker_token VARCHAR(32) DEFAULT NULL COMMENT '执行租约令牌',
    lease_until DATETIME(3) DEFAULT NULL COMMENT '租约截止时间',
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间',
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间',
    PRIMARY KEY (id),
    KEY idx_outline_job_queue (status, created_at),
    KEY idx_outline_job_project (project_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='大纲后台任务及不可覆盖的输入版本';

CREATE TABLE afv_outline_step (
    job_id VARCHAR(32) NOT NULL COMMENT '所属任务',
    step_key VARCHAR(100) NOT NULL COMMENT '稳定阶段标识',
    conversation_id VARCHAR(64) NOT NULL COMMENT '本阶段模型会话',
    status VARCHAR(16) NOT NULL COMMENT '运行完成或失败',
    result_json MEDIUMTEXT DEFAULT NULL COMMENT '已校验阶段结果',
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间',
    PRIMARY KEY (job_id, step_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='后台任务阶段检查点及模型会话恢复';
