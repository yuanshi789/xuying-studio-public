package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;
import com.stonewu.fusion.service.outline.OutlineSceneFrameExtractor.SceneGap;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class OutlineActionSequenceFramesTests {
    @TempDir Path directory;

    @Test
    void expandsAutomaticShotIncludesOriginalTargetAndKeepsQuarterSecondSampling() throws Exception {
        Fixture fixture = fixture();
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(100, false, 100),
                List.of(new SceneGap(57.08, 57.88, 57.48, 57.48)));

        assertThat(fixture.targets.get()).hasSize(15).contains(56.08, 56.33, 57.48, 59.33);
        assertThat(result.requestedFrames()).isEqualTo(15);
        assertThat(result.extractedFrames()).isEqualTo(15);
        assertThat(result.sequences()).hasSize(1);
        assertThat(result.notes()).isEmpty();
        assertThat(result.sequences().getFirst().frames()).extracting(TimedFrame::timestampSeconds)
                .containsExactlyElementsOf(fixture.targets.get());
    }

    @Test
    void mergesOverlapsButNeverBridgesDistantActionWindows() throws Exception {
        Fixture fixture = fixture();
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(30, false, 30), List.of(
                new SceneGap(3, 3.4, 3.2, 3.2), new SceneGap(4, 4.4, 4.2, 4.2),
                new SceneGap(20, 20.4, 20.2, 20.2)));
        assertThat(result.sequences()).hasSize(2);
        assertThat(result.sequences().getFirst().endSeconds()).isLessThan(6);
        assertThat(result.sequences().getLast().startSeconds()).isEqualTo(19);
        assertThat(fixture.targets.get()).doesNotHaveDuplicates().noneMatch(t -> t > 6 && t < 19);
    }

    @Test
    void splitsLongSequencesAt24FramesWithOverlapAndGlobalDeduplication() throws Exception {
        Fixture fixture = fixture();
        List<SceneGap> gaps = new ArrayList<>();
        for (int index = 3; index < 12; index++) gaps.add(new SceneGap(index, index + 0.4, index + 0.2, index + 0.2));
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(30, false, 30), gaps);
        assertThat(result.sequences()).hasSizeGreaterThan(2);
        for (var sequence : result.sequences()) {
            assertThat(sequence.frames().size()).isBetween(2, 24);
            assertThat(sequence.endSeconds() - sequence.startSeconds()).isLessThanOrEqualTo(6);
        }
        assertThat(result.sequences()).extracting(OutlineActionSequenceFrames.Sequence::startSeconds).isSorted();
        var first = result.sequences().getFirst();
        var continued = result.sequences().stream().filter(sequence -> sequence.startSeconds()
                == first.frames().get(22).timestampSeconds()).findFirst().orElseThrow();
        assertThat(first.frames().subList(22, 24)).isEqualTo(continued.frames().subList(0, 2));
        long unique = result.sequences().stream().flatMap(sequence -> sequence.frames().stream())
                .map(TimedFrame::timestampSeconds).distinct().count();
        assertThat(result.extractedFrames()).isEqualTo((int) unique);
        assertThat(fixture.targets.get()).doesNotHaveDuplicates();
    }

    @Test
    void limitsBudgetByCompleteWindowsAndReportsOmittedCoverage() throws Exception {
        Fixture fixture = fixture();
        List<SceneGap> gaps = new ArrayList<>();
        for (int index = 0; index < 80; index++) gaps.add(new SceneGap(index * 4 + 1, index * 4 + 1.4, index * 4 + 1.2, index * 4 + 1.2));
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(330, false, 330), gaps);
        assertThat(fixture.targets.get()).hasSizeLessThanOrEqualTo(240);
        assertThat(result.requestedFrames()).isGreaterThan(240);
        assertThat(result.extractedFrames()).isBetween(220, 240);
        assertThat(result.notes()).singleElement().asString().contains("240帧", "完整窗口", "窗口未连续核实");
    }

    @Test
    void emptyGapsSkipDecoderAndInvalidSourceTimesAreRejected() throws Exception {
        Fixture fixture = fixture();
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(3, false, 3), List.of());
        assertThat(result.sequences()).isEmpty();
        assertThat(result.requestedFrames()).isZero();
        assertThatThrownBy(() -> fixture.helper.prepare(fixture.video, directory, new Probe(3, false, 3),
                List.of(new SceneGap(2, 4, 3, 3)))).isInstanceOf(BusinessException.class);
        verify(fixture.extractor, never()).extractFramesAt(any(), any(), any(), any());
    }

    @Test
    void cancellationAfterDecodePreventsPublicationAndPreservesInterruptFlag() throws Exception {
        Fixture fixture = fixture();
        doAnswer(invocation -> {
            Thread.currentThread().interrupt(); return List.of();
        }).when(fixture.extractor).extractFramesAt(any(), any(), any(), any());
        try {
            assertThatThrownBy(() -> fixture.helper.prepare(fixture.video, directory, new Probe(3, false, 3),
                    List.of(new SceneGap(1, 1.4, 1.2, 1.2)))).isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally { Thread.interrupted(); }
    }

    @Test
    void rejectsUnorderedDecodedTimestamps() throws Exception {
        Fixture fixture = fixture();
        doReturn(List.of(new TimedFrame(1.0, fixture.video), new TimedFrame(0.5, fixture.video)))
                .when(fixture.extractor).extractFramesAt(any(), any(), any(), any());
        assertThatThrownBy(() -> fixture.helper.prepare(fixture.video, directory, new Probe(3, false, 3),
                List.of(new SceneGap(1, 1.4, 1.2, 1.2)))).isInstanceOf(BusinessException.class).hasMessageContaining("原生时间");
    }

    @Test
    void actualDecoderKeepsContainerOriginVideoDelayAndDecodedTimestamps() throws Exception {
        Path video = directory.resolve("delayed.mkv");
        Process process = new ProcessBuilder("ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=sample_rate=16000:duration=4", "-itsoffset", "1", "-f", "lavfi", "-i",
                "color=white:size=160x90:rate=25:duration=3", "-map", "1:v:0", "-map", "0:a:0", "-c:v", "mpeg4",
                "-c:a", "pcm_s16le", "-output_ts_offset", "5", video.toString()).redirectError(ProcessBuilder.Redirect.DISCARD).start();
        try { assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue(); assertThat(process.exitValue()).isZero(); }
        finally { process.destroyForcibly(); }
        var extractor = new OutlineMediaExtractor(new ObjectMapper(), "ffmpeg", "ffprobe");
        Probe probe = extractor.probe(video, directory);
        var result = new OutlineActionSequenceFrames(extractor).prepare(video, directory, probe,
                List.of(new SceneGap(1.52, 1.8, 1.68, 1.68)));
        assertThat(result.sequences()).isNotEmpty();
        List<Double> times = result.sequences().stream().flatMap(sequence -> sequence.frames().stream())
                .map(TimedFrame::timestampSeconds).distinct().toList();
        assertThat(times).allMatch(t -> t >= 1 && t < 4).contains(1.0, 1.68, 2.04);
        assertThat(Files.size(video)).isGreaterThan(0);
    }

    @Test
    void clampsEndWindowToLastNativeFrameWithoutInventingLaterPicture() throws Exception {
        Fixture fixture = fixture();
        when(fixture.extractor.lastVideoFrameTimestamp(any(), any(), any())).thenReturn(2.0);
        var result = fixture.helper.prepare(fixture.video, directory, new Probe(5, true, 2.5),
                List.of(new SceneGap(1.1, 2.5, 1.5, 1.5)));

        assertThat(fixture.targets.get()).allMatch(time -> time <= 2.0).contains(2.0).doesNotHaveDuplicates();
        assertThat(result.sequences().getLast().endSeconds()).isEqualTo(2.0);
        assertThat(result.notes()).isEmpty();
        verify(fixture.extractor).lastVideoFrameTimestamp(any(), any(), any());
    }

    @Test
    void interiorWindowsDoNotDecodeVideoAgainForTailMetadata() throws Exception {
        Fixture fixture = fixture();
        fixture.helper.prepare(fixture.video, directory, new Probe(30, false, 30),
                List.of(new SceneGap(3, 3.4, 3.2, 3.2)));
        verify(fixture.extractor, never()).lastVideoFrameTimestamp(any(), any(), any());
    }

    @Test
    void actualEndWindowHandlesLowRateVideoDelayNonzeroOriginAndLongerAudio() throws Exception {
        Path video = directory.resolve("low-rate-tail.mkv");
        Process process = new ProcessBuilder("ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=sample_rate=16000:duration=5", "-itsoffset", "1", "-f", "lavfi", "-i",
                "color=white:size=32x32:rate=2:duration=1.5", "-map", "1:v:0", "-map", "0:a:0", "-c:v", "mpeg4",
                "-c:a", "pcm_s16le", "-output_ts_offset", "5", video.toString()).redirectError(ProcessBuilder.Redirect.DISCARD).start();
        try { assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue(); assertThat(process.exitValue()).isZero(); }
        finally { process.destroyForcibly(); }
        var extractor = new OutlineMediaExtractor(new ObjectMapper(), "ffmpeg", "ffprobe");
        var probe = extractor.probe(video, directory);
        var result = new OutlineActionSequenceFrames(extractor).prepare(video, directory, probe,
                List.of(new SceneGap(1.1, 2.5, 1.5, 1.5)));

        assertThat(result.sequences().getFirst().frames()).extracting(TimedFrame::timestampSeconds)
                .containsExactly(1.0, 1.5, 2.0);
        assertThat(result.extractedFrames()).isEqualTo(3);
        assertThat(result.notes()).isEmpty();
    }

    private Fixture fixture() throws Exception {
        Path video = Files.write(directory.resolve("source.mp4"), new byte[] {1});
        var extractor = mock(OutlineMediaExtractor.class);
        AtomicReference<List<Double>> captured = new AtomicReference<>();
        when(extractor.extractFramesAt(any(), any(), any(), any())).thenAnswer(invocation -> {
            List<Double> times = invocation.getArgument(3);
            captured.set(List.copyOf(times));
            return times.stream().map(time -> new TimedFrame(time, video)).toList();
        });
        return new Fixture(video, extractor, new OutlineActionSequenceFrames(extractor), captured);
    }
    private record Fixture(Path video, OutlineMediaExtractor extractor, OutlineActionSequenceFrames helper,
            AtomicReference<List<Double>> targets) { }
}
