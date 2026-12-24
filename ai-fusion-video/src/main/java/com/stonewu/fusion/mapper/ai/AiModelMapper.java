package com.stonewu.fusion.mapper.ai;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.stonewu.fusion.entity.ai.AiModel;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Update;

@Mapper
public interface AiModelMapper extends BaseMapper<AiModel> {

    /** 调用方已锁定模型和服务；仅写入确认的图片能力，保留原有协议、预设和自定义参数。 */
    @Update("""
            UPDATE afv_ai_model
               SET support_vision = 1, multimodal_input_types = JSON_ARRAY('image'),
                   multimodal_input_transports = JSON_OBJECT('image', JSON_ARRAY('base64')), update_time = NOW()
             WHERE id = #{id} AND deleted = 0 AND status = 1
               AND JSON_LENGTH(multimodal_input_types) = 0 AND JSON_LENGTH(multimodal_input_transports) = 0
            """)
    int enableFrameInput(@Param("id") Long id);

		@Update("""
						UPDATE afv_ai_model
						SET deleted = 1,
								deleted_id = id,
								update_time = NOW()
						WHERE id = #{id}
							AND deleted = 0
						""")
		int softDeleteById(@Param("id") Long id);
}
