package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.controller.outline.vo.OutlineVideoEvidenceRespVO.Segment;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.NullAndEmptySource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.mock.web.MockMultipartFile;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class OutlineVideoEvidenceProcessorTests {

    private final OutlineMediaExtractor extractor = mock(OutlineMediaExtractor.class);
    private final OutlineAsrClient asr = mock(OutlineAsrClient.class);
    private final MediaStorageService storage = mock(MediaStorageService.class);
    private final OutlineVideoEvidenceProcessor processor = new OutlineVideoEvidenceProcessor(
            extractor, asr, storage, new ObjectMapper());

    @Test
    void chunksFramesToEightWithFullDialogueCoverageAndRetainsOriginalUnderProject() throws Exception {
        AtomicReference<Path> temporary = fixture(true);
        when(asr.transcribe(any(), eq(20.0))).thenReturn(new OutlineAsrClient.Transcript("首段，跨界对白，末段",
                List.of(new Segment(0.1, 1, "首段"), new Segment(15, 17, "跨界对白"), new Segment(18, 19.9, "末段")), "zh"));

        var result = processor.prepare(file("../../原片.mp4"), 7, 11);

        assertThat(result.sourceUrl()).startsWith("/media/outline/7/11/evidence/").contains("/original");
        assertThat(result.audioUrl()).contains("/audio");
        assertThat(result.transcriptUrl()).contains("/transcript");
        assertThat(result.chunks()).hasSize(2);
        assertThat(result.chunks().getFirst().index()).isEqualTo(1);
        assertThat(result.chunks().getFirst().frames()).hasSize(8);
        assertThat(result.chunks().getLast().frames()).hasSize(2);
        assertThat(result.chunks().getFirst().endSeconds()).isEqualTo(16);
        assertThat(result.chunks().getLast().endSeconds()).isEqualTo(20);
        assertThat(result.chunks().getFirst().segments()).extracting(Segment::text).containsExactly("首段", "跨界对白");
        assertThat(result.chunks().getLast().segments()).extracting(Segment::text).containsExactly("跨界对白", "末段");
        assertThat(Base64.getDecoder().decode(result.chunks().getFirst().frames().getFirst().data()))
                .isEqualTo(new byte[]{1, 2, 3});
        assertThat(temporary.get()).doesNotExist();
    }

    @Test
    void persistedSourceIsReadInPlaceAndSurvivesEvidencePreparation(@TempDir Path directory) throws Exception {
        byte[] sourceBytes = {9, 8, 7};
        Path source = Files.write(directory.resolve("第1集.mp4"), sourceBytes);
        AtomicReference<Path> temporary = persistedFixture(source, false);

        var result = processor.prepare(source, "第1集.mp4", "/media/workflow/original.mp4", 7, 11);

        verify(extractor).probe(eq(source), any());
        verify(extractor).extractFrames(eq(source), any(), any());
        verify(storage, never()).storeFile(eq(source), contains("/original"), eq("mp4"));
        assertThat(result.sourceUrl()).isEqualTo("/media/workflow/original.mp4");
        assertThat(Files.readAllBytes(source)).isEqualTo(sourceBytes);
        assertThat(temporary.get()).doesNotExist();
    }

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {" "})
    void persistedSourceWithoutStoredUrlIsSavedWithoutChangingItsBytes(String existingSourceUrl,
            @TempDir Path directory) throws Exception {
        byte[] sourceBytes = {9, 8, 7};
        Path source = Files.write(directory.resolve("第1集.mp4"), sourceBytes);
        AtomicReference<Path> temporary = persistedFixture(source, false);

        var result = processor.prepare(source, "第1集.mp4", existingSourceUrl, 7, 11);

        verify(storage).storeFile(eq(source), contains("/original"), eq("mp4"));
        assertThat(result.sourceUrl()).startsWith("/media/outline/7/11/evidence/").contains("/original");
        assertThat(Files.readAllBytes(source)).isEqualTo(sourceBytes);
        assertThat(temporary.get()).doesNotExist();
    }

    @Test
    void persistedSourceSurvivesAsrFailureAndTemporaryOutputsAreCleaned(@TempDir Path directory) throws Exception {
        byte[] sourceBytes = {9, 8, 7};
        Path source = Files.write(directory.resolve("第1集.mp4"), sourceBytes);
        AtomicReference<Path> temporary = persistedFixture(source, true);
        when(asr.transcribe(any(), anyDouble())).thenThrow(new BusinessException(502, "ASR不可用"));

        assertThatThrownBy(() -> processor.prepare(source, "第1集.mp4", "/media/workflow/original.mp4", 7, 11))
                .isInstanceOf(BusinessException.class).hasMessageContaining("ASR不可用");

        verify(storage, never()).storeFile(eq(source), contains("/original"), eq("mp4"));
        verify(storage, never()).storeBytes(any(), anyString(), anyString());
        assertThat(Files.readAllBytes(source)).isEqualTo(sourceBytes);
        assertThat(temporary.get()).doesNotExist();
    }

    @Test
    void persistedSourceSurvivesStopAfterAsrAndTemporaryOutputsAreCleaned(@TempDir Path directory) throws Exception {
        byte[] sourceBytes = {9, 8, 7};
        Path source = Files.write(directory.resolve("第1集.mp4"), sourceBytes);
        AtomicReference<Path> temporary = persistedFixture(source, true);
        when(asr.transcribe(any(), anyDouble())).thenAnswer(call -> {
            Thread.currentThread().interrupt();
            return new OutlineAsrClient.Transcript("完成同时收到停止", List.of(), "zh");
        });

        try {
            assertThatThrownBy(() -> processor.prepare(source, "第1集.mp4", "/media/workflow/original.mp4", 7, 11))
                    .isInstanceOf(CancellationException.class).hasMessageContaining("已停止");
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
            verify(storage, never()).storeFile(eq(source), contains("/original"), eq("mp4"));
            verify(storage, never()).storeBytes(any(), anyString(), anyString());
        } finally {
            Thread.interrupted();
        }
        assertThat(Files.readAllBytes(source)).isEqualTo(sourceBytes);
        assertThat(temporary.get()).doesNotExist();
    }

    @Test
    void audioBeyondVideoEndIsTranscribedAndIncludedInLastChunk() throws Exception {
        fixture(true);
        var probe = new OutlineMediaExtractor.Probe(23.2, true, 20);
        doReturn(probe).when(extractor).probe(any(), any());
        when(asr.transcribe(any(), eq(23.2))).thenReturn(new OutlineAsrClient.Transcript("尾部对白",
                List.of(new Segment(21, 23.1, "尾部对白")), "zh"));

        var result = processor.prepare(file("audio-tail.mp4"), 7, 11);

        verify(extractor).extractFrames(any(), any(), eq(probe));
        verify(extractor).extractAudio(any(), any(), eq(23.2));
        verify(asr).transcribe(any(), eq(23.2));
        assertThat(result.durationSeconds()).isEqualTo(23.2);
        assertThat(result.chunks().getLast().endSeconds()).isEqualTo(23.2);
        assertThat(result.chunks().getLast().segments()).extracting(Segment::text).containsExactly("尾部对白");
        assertThat(result.warnings()).anyMatch(warning -> warning.contains("画面时间线结束于 20.000 秒")
                && warning.contains("尾部音轨仍完整处理"));
    }

    @Test
    void silentVideoSkipsAsrAndExplicitlyReportsMissingAudio() throws Exception {
        fixture(false);
        var result = processor.prepare(file("silent.mp4"), 7, 11);

        assertThat(result.hasAudio()).isFalse();
        assertThat(result.transcript()).isEmpty();
        assertThat(result.audioUrl()).isNull();
        assertThat(result.warnings()).anyMatch(warning -> warning.contains("没有音轨"));
        assertThat(result.chunks()).isNotEmpty();
        verifyNoInteractions(asr);
    }

    @Test
    void asrFailurePreservesStoredSourceButFailsRunAndCleansTemporaryFiles() throws Exception {
        AtomicReference<Path> temporary = fixture(true);
        when(asr.transcribe(any(), anyDouble())).thenThrow(new BusinessException(502, "ASR不可用"));

        assertThatThrownBy(() -> processor.prepare(file("episode.mp4"), 7, 11))
                .isInstanceOf(BusinessException.class).hasMessageContaining("ASR不可用");
        verify(storage).storeFile(any(), contains("/original"), eq("mp4"));
        assertThat(temporary.get()).doesNotExist();
    }

    @ParameterizedTest
    @ValueSource(strings = {"playlist.m3u8", "第1集.jpg", "封面.png", "02.docx", "说明.xlsx", "剧本.pdf", "字幕.srt"})
    void unsupportedExtensionFailsBeforeMediaParsingOrStorage(String name) {
        assertThatThrownBy(() -> processor.prepare(file(name), 7, 11))
                .isInstanceOf(BusinessException.class).hasMessageContaining("请上传");
        verifyNoInteractions(extractor, storage, asr);
    }

    @Test
    void interruptionDuringFrameStorageStopsBeforeAudioAndCleansTemporaryFiles() throws Exception {
        AtomicReference<Path> temporary = fixture(true);
        when(storage.storeFile(any(), contains("/frames"), eq("jpg"))).thenAnswer(call -> {
            Thread.currentThread().interrupt();
            return "/media/first-frame.jpg";
        });

        try {
            assertThatThrownBy(() -> processor.prepare(file("episode.mp4"), 7, 11))
                    .isInstanceOf(CancellationException.class).hasMessageContaining("已停止");
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
            verify(storage).storeFile(any(), contains("/frames"), eq("jpg"));
            verify(extractor, never()).extractAudio(any(), any(), anyDouble());
            verifyNoInteractions(asr);
            assertThat(temporary.get()).doesNotExist();
        } finally {
            Thread.interrupted();
        }
    }

    @Test
    void interruptionAfterAsrDoesNotPublishTranscriptOrReturnSuccessfulEvidence() throws Exception {
        AtomicReference<Path> temporary = fixture(true);
        when(asr.transcribe(any(), anyDouble())).thenAnswer(call -> {
            Thread.currentThread().interrupt();
            return new OutlineAsrClient.Transcript("完成同时收到停止", List.of(), "zh");
        });

        try {
            assertThatThrownBy(() -> processor.prepare(file("episode.mp4"), 7, 11))
                    .isInstanceOf(CancellationException.class).hasMessageContaining("已停止");
            verify(storage, never()).storeBytes(any(), anyString(), anyString());
            assertThat(temporary.get()).doesNotExist();
        } finally {
            Thread.interrupted();
        }
    }

    private AtomicReference<Path> fixture(boolean hasAudio) throws Exception {
        AtomicReference<Path> temporary = new AtomicReference<>();
        when(extractor.probe(any(), any())).thenAnswer(call -> {
            temporary.set(call.getArgument(1));
            Path input = call.getArgument(0);
            assertThat(input.getFileName().toString()).isEqualTo("source.mp4");
            assertThat(Files.readAllBytes(input)).isEqualTo(new byte[]{4, 5, 6});
            return new OutlineMediaExtractor.Probe(20, hasAudio, 20);
        });
        when(extractor.extractFrames(any(), any(), any())).thenAnswer(call -> {
            Path directory = call.getArgument(1);
            List<Path> paths = new ArrayList<>();
            for (int index = 0; index < 10; index++) {
                paths.add(Files.write(directory.resolve("frame" + index + ".jpg"), new byte[]{1, 2, 3}));
            }
            return new OutlineMediaExtractor.Samples(2, paths);
        });
        when(extractor.extractAudio(any(), any(), anyDouble())).thenAnswer(call -> {
            Path directory = call.getArgument(1);
            return Files.write(directory.resolve("audio.wav"), new byte[]{1});
        });
        when(storage.storeFile(any(), anyString(), anyString())).thenAnswer(call -> "/media/" + call.getArgument(1) + "/saved." + call.getArgument(2));
        when(storage.storeBytes(any(), anyString(), anyString())).thenAnswer(call -> "/media/" + call.getArgument(1) + "/saved." + call.getArgument(2));
        return temporary;
    }

    private AtomicReference<Path> persistedFixture(Path source, boolean hasAudio) throws Exception {
        AtomicReference<Path> temporary = fixture(hasAudio);
        doAnswer(call -> {
            temporary.set(call.getArgument(1));
            return new OutlineMediaExtractor.Probe(20, hasAudio, 20);
        }).when(extractor).probe(eq(source), any());
        return temporary;
    }

    private MockMultipartFile file(String name) {
        return new MockMultipartFile("file", name, "video/mp4", new byte[]{4, 5, 6});
    }
}
