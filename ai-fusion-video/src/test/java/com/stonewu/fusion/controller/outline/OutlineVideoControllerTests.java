package com.stonewu.fusion.controller.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.outline.OutlineVideoEvidenceProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineVideoControllerTests {

    @AfterEach
    void clearAuthentication() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void rejectsAnotherProjectBeforeStartingAnyProcessing() {
        var projects = mock(ProjectService.class);
        var evidence = mock(OutlineVideoEvidenceProcessor.class);
        var controller = new OutlineVideoController(projects, evidence);
        var user = new SecurityUserDetails(7L, "fixture", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(user, "", List.of()));
        var file = new MockMultipartFile("file", "episode.mp4", "video/mp4", new byte[]{1});

        assertThatThrownBy(() -> controller.prepare(file, 99L)).isInstanceOf(BusinessException.class)
                .hasMessageContaining("无权访问");
        verifyNoInteractions(evidence);

        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        assertThatThrownBy(() -> controller.prepare(file, 11L)).isInstanceOf(BusinessException.class)
                .hasMessageContaining("旧视频证据接口已停用");
        verifyNoInteractions(evidence);
    }
}
