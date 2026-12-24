package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.ai.run.CancellationCoordinator;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient.SubtitleLine;
import com.stonewu.fusion.service.outline.OutlineSubtitleClient.Transcript;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyDouble;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@Timeout(10)
class OutlineConcurrentSubtitlesTests {
    private final OutlineWorkflowStore store = mock(OutlineWorkflowStore.class);
    private final OutlineWorkflowCancellation cancellation = new OutlineWorkflowCancellation(store, mock(CancellationCoordinator.class));
    private final OutlineSubtitleClient subtitles = mock(OutlineSubtitleClient.class);
    private final Path video = Path.of("/tmp/source.mp4");
    private final OutlineJob job = new OutlineJob("job", 1, 1, "original", "running", "", null, null, 1L,
            new ObjectMapper().createObjectNode(), null, null, null, "lease", LocalDateTime.now());

    @Test
    void recognitionStartsBeforeAudioCompletesButOnlyActualDurationValidatedResultCanReturn() throws Exception {
        CountDownLatch ocrStarted = new CountDownLatch(1), audioCompleted = new CountDownLatch(1);
        Transcript transcript = transcript(5);
        when(subtitles.recognize(video)).thenAnswer(call -> {
            ocrStarted.countDown();
            assertThat(audioCompleted.await(3, TimeUnit.SECONDS)).isTrue();
            return transcript;
        });
        doCallRealMethod().when(subtitles).validate(any(), anyDouble());
        try (var concurrent = new OutlineConcurrentSubtitles(job, video, subtitles, cancellation)) {
            assertThat(ocrStarted.await(3, TimeUnit.SECONDS)).isTrue();
            audioCompleted.countDown();
            assertThat(concurrent.await(subtitles, 10)).isEqualTo(transcript);
            verify(subtitles).validate(transcript, 10);
        } finally { audioCompleted.countDown(); }
    }

    @Test
    void rawTimestampOutsideActualVideoCannotBeAcceptedAfterOverlap() {
        when(subtitles.recognize(video)).thenReturn(transcript(50));
        doCallRealMethod().when(subtitles).validate(any(), anyDouble());
        try (var concurrent = new OutlineConcurrentSubtitles(job, video, subtitles, cancellation)) {
            assertThatThrownBy(() -> concurrent.await(subtitles, 10)).isInstanceOf(BusinessException.class)
                    .hasMessageContaining("时间戳");
        }
    }

    @Test
    void failureFromOcrIsPreservedAndCloseWaitsForItsActualCompletion() throws Exception {
        CountDownLatch started = new CountDownLatch(1), release = new CountDownLatch(1), closing = new CountDownLatch(1);
        BusinessException failure = new BusinessException(502, "真实OCR失败");
        when(subtitles.recognize(video)).thenAnswer(call -> {
            started.countDown();
            assertThat(release.await(3, TimeUnit.SECONDS)).isTrue();
            throw failure;
        });
        var concurrent = new OutlineConcurrentSubtitles(job, video, subtitles, cancellation);
        try (var closer = Executors.newSingleThreadExecutor()) {
            assertThat(started.await(3, TimeUnit.SECONDS)).isTrue();
            var closed = closer.submit(() -> { closing.countDown(); concurrent.close(); });
            assertThat(closing.await(3, TimeUnit.SECONDS)).isTrue();
            assertThat(closed.isDone()).isFalse();
            release.countDown();
            closed.get(3, TimeUnit.SECONDS);
            assertThatThrownBy(() -> concurrent.await(subtitles, 10)).isSameAs(failure);
        } finally { release.countDown(); concurrent.close(); }
    }

    private Transcript transcript(double start) {
        return new Transcript("spatial-consensus-v3", 0.5,
                List.of(new SubtitleLine(start, start + 0.5, "真实字幕", 0.99, 1, start,
                        List.of(0.1, 0.6, 0.9, 0.8))));
    }
}
