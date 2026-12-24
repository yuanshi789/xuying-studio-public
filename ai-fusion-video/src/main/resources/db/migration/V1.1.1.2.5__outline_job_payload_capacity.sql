ALTER TABLE afv_outline_job
    MODIFY COLUMN payload_json LONGTEXT
        CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci
        NOT NULL COMMENT '持久化输入文件及处理设置';
