package com.stonewu.fusion.controller.outline;

import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineWorkbookRespVO;
import com.stonewu.fusion.controller.outline.vo.OutlineExportReqVO;
import com.stonewu.fusion.security.SecurityUserDetails;
import com.stonewu.fusion.service.outline.OutlineWorkbookProcessor;
import com.stonewu.fusion.service.project.ProjectService;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineWorkbookControllerTests {

    private final OutlineWorkbookProcessor processor = mock(OutlineWorkbookProcessor.class);
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final ProjectService projects = mock(ProjectService.class);
    private final OutlineWorkbookController controller = new OutlineWorkbookController(processor, storage, projects);

    @BeforeEach
    void authenticate() {
        var principal = new SecurityUserDetails(7L, "outline-test", "", 1, null, List.of());
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(principal, "", List.of()));
    }

    @AfterEach
    void clearAuthentication() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void preservesOriginalBytesUnderAuthorizedProjectForStandaloneSourceImport() {
        byte[] bytes = {1, 2, 3};
        var file = new MockMultipartFile("file", "原文.xlsx", "application/octet-stream", bytes);
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        when(processor.parseCanonical(bytes)).thenReturn(new OutlineWorkbookRespVO.Canonical("canonical-xlsx-v1", "a".repeat(64), List.of()));
        when(storage.storeBytes(bytes, "outline/7/11/source", "xlsx")).thenReturn("/media/original.xlsx");

        var result = controller.importWorkbook(file, 11L, "source");

        assertThat(result.getData().fileName()).isEqualTo("原文.xlsx");
        assertThat(result.getData().sourceUrl()).isEqualTo("/media/original.xlsx");
        assertThat(result.getData().workbookCanonical().version()).isEqualTo("canonical-xlsx-v1");
        verify(storage).storeBytes(bytes, "outline/7/11/source", "xlsx");
    }

    @Test
    void rejectsUnauthorizedImportAndExportBeforeReadingOrStoringFiles() {
        var file = new MockMultipartFile("file", "原文.xlsx", "application/octet-stream", new byte[]{1});
        var request = new OutlineExportReqVO(List.of());

        assertThatThrownBy(() -> controller.importWorkbook(file, 99L, "source"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权访问");
        assertThatThrownBy(() -> controller.exportWorkbook(file, 99L, request))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权访问");
        verifyNoInteractions(processor, storage);
    }

    @Test
    void rejectsNonXlsxRatherThanSilentlyImportingOtherFormats() {
        when(projects.canAccessProject(11L, 7L)).thenReturn(true);
        var file = new MockMultipartFile("file", "原文.csv", "text/csv", new byte[]{1});
        assertThatThrownBy(() -> controller.importWorkbook(file, 11L, "source"))
                .isInstanceOf(BusinessException.class).hasMessageContaining("XLSX");
        verifyNoInteractions(processor, storage);
    }
}
