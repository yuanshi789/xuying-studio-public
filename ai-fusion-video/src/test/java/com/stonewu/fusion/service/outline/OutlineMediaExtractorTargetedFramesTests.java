package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.TimedFrame;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.image.BufferedImage;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.within;

class OutlineMediaExtractorTargetedFramesTests {

    @TempDir
    Path directory;
    private final OutlineMediaExtractor extractor = new OutlineMediaExtractor(new ObjectMapper(), "ffmpeg", "ffprobe");

    @Test
    void capturesTransientPicturesMissedByTwoSecondSamplingAtTheirActualTimes() throws Exception {
        Path source = generateFlashes("flashes.mkv", false, "0");
        byte[] original = Files.readAllBytes(source);
        var probe = extractor.probe(source, directory);

        var frames = extractor.extractFramesAt(source, directory, probe, List.of(0.52, 1.52));

        assertThat(frames).extracting(TimedFrame::timestampSeconds).containsExactly(0.52, 1.52);
        assertFlash(frames.getFirst(), Color.RED);
        assertFlash(frames.getLast(), Color.BLUE);
        assertThat(Files.readAllBytes(source)).isEqualTo(original);
    }

    @Test
    void reportsDecodedTimestampAndOnePictureWhenNearbyRequestsReachTheSameFrame() throws Exception {
        Path source = generateFlashes("between-frames.mkv", false, "0");
        var probe = extractor.probe(source, directory);

        var frames = extractor.extractFramesAt(source, directory, probe, List.of(0.53, 0.54));

        assertThat(frames).hasSize(1);
        assertThat(frames.getFirst().timestampSeconds()).isCloseTo(0.56, within(0.000001));
        // The red flash is at 0.52 s; a later request must not be relabelled as that earlier picture.
        assertFlash(frames.getFirst(), Color.BLACK);
    }

    @ParameterizedTest
    @ValueSource(ints = {240, 1200})
    void decodesEveryDenseTargetWithoutExceedingFfmpegExpressionDepth(int targetCount) throws Exception {
        Path source = directory.resolve("dense-" + targetCount + ".mp4");
        generate(List.of("-f", "lavfi", "-i", "color=white:size=32x32:rate=25:duration=" + targetCount / 25.0,
                "-c:v", "mpeg4", source.toString()));
        var probe = extractor.probe(source, directory);
        List<Double> targets = IntStream.range(0, targetCount).mapToObj(index -> index * 40 / 1000.0).toList();

        var frames = extractor.extractFramesAt(source, directory, probe, targets);

        assertThat(frames).hasSize(targetCount);
        assertThat(frames).extracting(TimedFrame::timestampSeconds).containsExactlyElementsOf(targets);
        assertFlash(frames.getFirst(), Color.WHITE);
        assertFlash(frames.getLast(), Color.WHITE);
        assertThat(Files.size(source)).isGreaterThan(0);
    }

    @Test
    void normalizesNonzeroContainerOriginWithoutShiftingRequestedPicture() throws Exception {
        Path source = generateFlashes("nonzero-origin.mkv", false, "5");
        JsonNode metadata = readMetadata(source);
        assertThat(metadata.path("format").path("start_time").asDouble()).isEqualTo(5.0);
        var probe = extractor.probe(source, directory);

        var frames = extractor.extractFramesAt(source, directory, probe, List.of(0.52, 1.52));

        assertThat(frames).extracting(TimedFrame::timestampSeconds).containsExactly(0.52, 1.52);
        assertFlash(frames.getFirst(), Color.RED);
        assertFlash(frames.getLast(), Color.BLUE);
    }

    @ParameterizedTest
    @ValueSource(strings = {"0", "5"})
    void preservesVideoDelayRelativeToAudioAndContainerOrigin(String origin) throws Exception {
        Path source = generateFlashes("delayed-" + origin + ".mkv", true, origin);
        JsonNode metadata = readMetadata(source);
        double containerStart = metadata.path("format").path("start_time").asDouble();
        double videoStart = metadata.path("streams").get(0).path("start_time").asDouble();
        assertThat(containerStart).isEqualTo(Double.parseDouble(origin));
        assertThat(videoStart - containerStart).isEqualTo(1.0);
        var probe = extractor.probe(source, directory);
        assertThat(probe.hasAudio()).isTrue();
        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);

        var frames = extractor.extractFramesAt(source, directory, probe, List.of(1.52, 2.52));

        assertThat(frames).extracting(TimedFrame::timestampSeconds).containsExactly(1.52, 2.52);
        assertFlash(frames.getFirst(), Color.RED);
        assertFlash(frames.getLast(), Color.BLUE);
    }

    @ParameterizedTest
    @ValueSource(strings = {"0", "5"})
    void readsActualLastNativePtsWithAudioTailAndDelayedLowRateVideo(String origin) throws Exception {
        Path source = directory.resolve("last-low-rate-" + origin + ".mkv");
        generate(List.of("-f", "lavfi", "-i", "sine=sample_rate=16000:duration=5", "-itsoffset", "1",
                "-f", "lavfi", "-i", "color=white:size=32x32:rate=2:duration=1.5", "-map", "1:v:0", "-map", "0:a:0",
                "-c:v", "mpeg4", "-c:a", "pcm_s16le", "-output_ts_offset", origin, source.toString()));
        var probe = extractor.probe(source, directory);

        double last = extractor.lastVideoFrameTimestamp(source, directory, probe);

        assertThat(probe.duration()).isGreaterThan(probe.videoEndSeconds());
        assertThat(probe.videoEndSeconds()).isEqualTo(2.5);
        assertThat(last).isEqualTo(2);
        var frames = extractor.extractFramesAt(source, directory, probe, List.of(last));
        assertThat(frames.getFirst().timestampSeconds()).isEqualTo(2);
    }

    @Test
    void readsLastDecodedTimestampFromVariableFrameRateVideo() throws Exception {
        Path source = directory.resolve("variable-frame-rate.mkv");
        generate(List.of("-f", "lavfi", "-i", "color=white:size=32x32:rate=5:duration=2",
                "-vf", "select='eq(n,0)+eq(n,1)+eq(n,3)+eq(n,5)+eq(n,9)'", "-fps_mode", "passthrough",
                "-c:v", "mpeg4", source.toString()));
        var probe = extractor.probe(source, directory);

        assertThat(extractor.lastVideoFrameTimestamp(source, directory, probe)).isEqualTo(1.8);
        assertThat(probe.videoEndSeconds()).isEqualTo(2.0);
    }

    @ParameterizedTest
    @ValueSource(doubles = {1.0, 1.5})
    void rejectsTargetsAtOrBeyondVideoEndEvenWhenAudioContinues(double timestamp) throws Exception {
        Path source = directory.resolve("audio-tail.mkv");
        generate(List.of("-f", "lavfi", "-i", "color=black:size=80x60:rate=25:duration=1",
                "-f", "lavfi", "-i", "sine=sample_rate=16000:duration=4", "-c:v", "mpeg4",
                "-c:a", "pcm_s16le", source.toString()));
        var probe = extractor.probe(source, directory);
        assertThat(probe.duration()).isEqualTo(4.0);
        assertThat(probe.videoEndSeconds()).isEqualTo(1.0);
        Path command = recordingCommand();
        var guarded = new OutlineMediaExtractor(new ObjectMapper(), command.toString(), "ffprobe");

        assertThatThrownBy(() -> guarded.extractFramesAt(source, directory, probe, List.of(timestamp)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("真实视频画面范围");
        assertThat(Files.exists(marker(command))).isFalse();
    }

    @ParameterizedTest
    @ValueSource(doubles = {-0.01, Double.NaN, Double.POSITIVE_INFINITY})
    void rejectsInvalidTimestampBeforeStartingDecoder(double timestamp) throws Exception {
        Path command = recordingCommand();
        var guarded = new OutlineMediaExtractor(new ObjectMapper(), command.toString(), "ffprobe");
        Path source = placeholderSource();
        var probe = new OutlineMediaExtractor.Probe(3.0, false, 3.0);

        assertThatThrownBy(() -> guarded.extractFramesAt(source, directory, probe, List.of(timestamp)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("真实视频画面范围");
        assertThat(Files.exists(marker(command))).isFalse();
    }

    @Test
    void rejectsMoreThanTwelveHundredRequestsBeforeDeduplicationAndDecoderStartup() throws Exception {
        Path command = recordingCommand();
        var guarded = new OutlineMediaExtractor(new ObjectMapper(), command.toString(), "ffprobe");
        Path source = placeholderSource();
        var probe = new OutlineMediaExtractor.Probe(3.0, false, 3.0);

        assertThatThrownBy(() -> guarded.extractFramesAt(source, directory, probe, Collections.nCopies(1201, 0.52)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("1200");
        assertThat(Files.exists(marker(command))).isFalse();
    }

    @Test
    void alreadyInterruptedTaskDoesNotStartDecoderAndRetainsInterruptFlag() throws Exception {
        Path command = recordingCommand();
        var guarded = new OutlineMediaExtractor(new ObjectMapper(), command.toString(), "ffprobe");
        Path source = placeholderSource();
        var probe = new OutlineMediaExtractor.Probe(3.0, false, 3.0);

        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> guarded.extractFramesAt(source, directory, probe, List.of(0.52)))
                    .isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally {
            Thread.interrupted();
        }
        assertThat(Files.exists(marker(command))).isFalse();
    }

    private Path generateFlashes(String name, boolean delayedVideo, String origin) throws Exception {
        Path source = directory.resolve(name);
        var options = new ArrayList<String>();
        if (delayedVideo) {
            options.addAll(List.of("-f", "lavfi", "-i", "sine=sample_rate=16000:duration=4", "-itsoffset", "1"));
        }
        options.addAll(List.of("-f", "lavfi", "-i", "color=black:size=160x90:rate=25:duration=3"));
        options.addAll(delayedVideo ? List.of("-map", "1:v:0", "-map", "0:a:0") : List.of("-map", "0:v:0"));
        options.addAll(List.of("-vf", "drawbox=color=red:t=fill:enable='eq(n,13)',"
                + "drawbox=color=blue:t=fill:enable='eq(n,38)'", "-c:v", "mpeg4", "-q:v", "2", "-fps_mode", "passthrough"));
        if (delayedVideo) options.addAll(List.of("-c:a", "pcm_s16le"));
        options.addAll(List.of("-output_ts_offset", origin, source.toString()));
        generate(options);
        return source;
    }

    private void assertFlash(TimedFrame frame, Color expected) throws Exception {
        BufferedImage picture = ImageIO.read(frame.path().toFile());
        assertThat(picture).isNotNull();
        assertThat(picture.getWidth()).isLessThanOrEqualTo(640);
        assertThat(picture.getHeight()).isLessThanOrEqualTo(640);
        Color actual = new Color(picture.getRGB(picture.getWidth() / 2, picture.getHeight() / 2));
        assertThat(actual.getRed()).isCloseTo(expected.getRed(), within(20));
        assertThat(actual.getGreen()).isCloseTo(expected.getGreen(), within(20));
        assertThat(actual.getBlue()).isCloseTo(expected.getBlue(), within(20));
    }

    private Path placeholderSource() throws Exception {
        return Files.write(directory.resolve("not-decoded.mp4"), new byte[] {1});
    }

    private Path recordingCommand() throws Exception {
        Path command = directory.resolve("record-decoder-start.sh");
        Files.writeString(command, "#!/bin/sh\n: > \"$0.started\"\nexit 0\n");
        assertThat(command.toFile().setExecutable(true)).isTrue();
        return command;
    }

    private Path marker(Path command) {
        return command.resolveSibling(command.getFileName() + ".started");
    }

    private JsonNode readMetadata(Path source) throws Exception {
        Path output = directory.resolve("fixture-metadata.json");
        Process process = new ProcessBuilder("ffprobe", "-v", "error", "-show_entries",
                "format=start_time,duration:stream=codec_type,start_time", "-of", "json", source.toString())
                .redirectOutput(output.toFile()).redirectError(ProcessBuilder.Redirect.DISCARD).start();
        try {
            assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue();
            assertThat(process.exitValue()).isZero();
            return new ObjectMapper().readTree(Files.readAllBytes(output));
        } finally {
            process.destroyForcibly();
        }
    }

    private void generate(List<String> options) throws Exception {
        var command = new ArrayList<>(List.of("ffmpeg", "-hide_banner", "-loglevel", "error", "-y"));
        command.addAll(options);
        Process process = new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.DISCARD)
                .redirectOutput(ProcessBuilder.Redirect.DISCARD).start();
        try {
            assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue();
            assertThat(process.exitValue()).isZero();
        } finally {
            process.destroyForcibly();
        }
    }
}
