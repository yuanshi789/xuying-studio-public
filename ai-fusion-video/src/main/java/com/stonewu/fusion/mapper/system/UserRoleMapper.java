package com.stonewu.fusion.mapper.system;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.stonewu.fusion.entity.system.UserRole;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
public interface UserRoleMapper extends BaseMapper<UserRole> {
    // 逻辑删除后仍受 uk_user_role 约束，再次授权需恢复原关联。
    @Insert("""
            INSERT INTO sys_user_role (user_id, role_id, deleted, create_time, update_time)
            VALUES (#{userId}, #{roleId}, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON DUPLICATE KEY UPDATE deleted = 0, update_time = CURRENT_TIMESTAMP
            """)
    void grantRole(@Param("userId") Long userId, @Param("roleId") Long roleId);
}
