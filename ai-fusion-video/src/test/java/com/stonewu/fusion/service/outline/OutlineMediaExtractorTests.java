package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import javax.imageio.ImageIO;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineMediaExtractorTests {

    @TempDir
    Path directory;
    private final OutlineMediaExtractor extractor = new OutlineMediaExtractor(new ObjectMapper(), "ffmpeg", "ffprobe");

    @Test
    void extractsBoundedFramesAndMonoPcmAudioFromActualVideo() throws Exception {
        Path source = directory.resolve("source.mp4");
        generate(List.of("-f", "lavfi", "-i", "testsrc=size=160x90:rate=5", "-f", "lavfi", "-i",
                "sine=frequency=440:sample_rate=16000", "-t", "18.2", "-c:v", "mpeg4", "-c:a", "aac", source.toString()));

        var probe = extractor.probe(source, directory);
        var frames = extractor.extractFrames(source, directory, probe);
        Path wav = extractor.extractAudio(source, directory, probe.duration());

        assertThat(probe.duration()).isBetween(18.0, 18.5);
        assertThat(probe.hasAudio()).isTrue();
        assertThat(frames.interval()).isEqualTo(2);
        assertThat(frames.paths()).hasSize(10);
        assertThat(ImageIO.read(frames.paths().getFirst().toFile()).getWidth()).isLessThanOrEqualTo(640);
        byte[] audio = Files.readAllBytes(wav);
        assertThat(new String(audio, 0, 4)).isEqualTo("RIFF");
        assertThat(audio.length).isBetween(18 * 32000, 19 * 32000);
        assertThat(Files.size(source)).isGreaterThan(0);
    }

    @Test
    void keepsSingleFrameForShortSilentVideoAndDetectsMissingAudioExplicitly() throws Exception {
        Path source = directory.resolve("short.mp4");
        generate(List.of("-f", "lavfi", "-i", "color=red:size=80x60:rate=10", "-t", "0.3",
                "-c:v", "mpeg4", source.toString()));
        var probe = extractor.probe(source, directory);

        assertThat(probe.hasAudio()).isFalse();
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(1);
    }

    @Test
    void acceptsCompleteVideoWhenAudioExtendsNinetySixMillisecondsPastPicture() throws Exception {
        Path source = generateAudioTailVideo("audio-tail.mp4", "4.096", List.of());

        var probe = extractor.probe(source, directory);
        var frames = extractor.extractFrames(source, directory, probe);

        assertThat(probe.duration()).isBetween(4.09, 4.11);
        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThat(frames.interval()).isEqualTo(2.0);
        assertThat(frames.paths()).hasSize(2);
    }

    @Test
    void acceptsLongAudioTailWithoutInventingExtraVideoFrames() throws Exception {
        Path source = generateAudioTailVideo("long-audio-tail.mp4", "244", List.of());

        var probe = extractor.probe(source, directory);
        var frames = extractor.extractFrames(source, directory, probe);

        assertThat(probe.duration()).isEqualTo(244.0);
        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThat(frames.interval()).isEqualTo(244.0 / OutlineMediaExtractor.MAX_FRAMES);
        assertThat(frames.paths()).hasSize(2);
    }

    @Test
    void keepsFinalPictureSamplePastLastWholeInterval() throws Exception {
        Path source = directory.resolve("fractional-tail.mp4");
        generate(List.of("-f", "lavfi", "-i", "testsrc=size=80x60:rate=10:duration=4.1",
                "-c:v", "mpeg4", source.toString()));

        var probe = extractor.probe(source, directory);

        assertThat(probe.videoEndSeconds()).isEqualTo(4.1);
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(3);
    }

    @Test
    void keepsFrameCountBoundedForVideoNearTenMinuteLimit() throws Exception {
        Path source = directory.resolve("near-limit.mp4");
        generate(List.of("-f", "lavfi", "-i", "color=black:size=32x32:rate=1:duration=599",
                "-c:v", "mpeg4", source.toString()));

        var probe = extractor.probe(source, directory);
        var frames = extractor.extractFrames(source, directory, probe);

        assertThat(probe.videoEndSeconds()).isEqualTo(599.0);
        assertThat(frames.interval()).isEqualTo(599.0 / OutlineMediaExtractor.MAX_FRAMES);
        assertThat(frames.paths()).hasSize(OutlineMediaExtractor.MAX_FRAMES);
    }

    @Test
    void readsMatroskaVideoDurationTagWhenStreamDurationIsAbsent() throws Exception {
        Path source = generateAudioTailVideo("duration-tag.mkv", "4.096", List.of());
        JsonNode metadata = readMetadata(source);
        assertThat(metadata.path("streams").get(0).has("duration")).isFalse();
        assertThat(metadata.path("streams").get(0).path("tags").path("DURATION").asText())
                .startsWith("00:00:04.");

        var probe = extractor.probe(source, directory);

        assertThat(probe.duration()).isGreaterThan(4.0);
        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(2);
    }

    @Test
    void normalizesNonzeroMp4StartWhileKeepingVideoOffsetFromAudio() throws Exception {
        Path source = generateAudioTailVideo("offset.mp4", "4.096", List.of("-output_ts_offset", "5"));
        JsonNode metadata = readMetadata(source);
        assertThat(metadata.path("format").path("start_time").asDouble()).isBetween(4.9, 5.0);
        assertThat(metadata.path("streams").get(0).path("start_time").asDouble()).isEqualTo(5.0);

        var probe = extractor.probe(source, directory);

        // AAC starts at 4.936 s, so picture ends at 4.064 s on ffmpeg's normalized timeline.
        assertThat(probe.videoEndSeconds()).isBetween(4.063, 4.065);
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(3);
    }

    @Test
    void normalizesMatroskaDurationTagWithNonzeroContainerStart() throws Exception {
        Path source = generateAudioTailVideo("offset-tag.mkv", "4.096", List.of("-output_ts_offset", "5"));
        JsonNode metadata = readMetadata(source);
        assertThat(metadata.path("format").path("start_time").asDouble()).isEqualTo(5.0);
        assertThat(metadata.path("streams").get(0).path("tags").path("DURATION").asText())
                .startsWith("00:00:09.");

        var probe = extractor.probe(source, directory);

        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(2);
    }

    @Test
    void acceptsExtraTailSampleFromValidAviWithDelayedBFrames() throws Exception {
        Path source = directory.resolve("b-frames.avi");
        generate(List.of("-f", "lavfi", "-i", "testsrc2=duration=4:size=64x64:rate=25",
                "-f", "lavfi", "-i", "sine=duration=6.1:sample_rate=16000",
                "-c:v", "libx264", "-bf", "2", "-c:a", "aac", source.toString()));

        var probe = extractor.probe(source, directory);

        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        // AVI has no picture PTS; decoder reordering shifts its last displayed picture past 4 s.
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(3);
    }

    @ParameterizedTest
    @ValueSource(strings = {"15.96", "16"})
    void excludesDecoderTailBeyondTotalTimelineBeforeCreatingEvidenceChunks(String duration) throws Exception {
        Path source = directory.resolve("silent-b-frames.avi");
        generate(List.of("-f", "lavfi", "-i", "testsrc2=duration=" + duration + ":size=64x64:rate=25",
                "-c:v", "libx264", "-an", source.toString()));

        var probe = extractor.probe(source, directory);
        var frames = extractor.extractFrames(source, directory, probe);

        assertThat(probe.hasAudio()).isFalse();
        assertThat(probe.duration()).isEqualTo(Double.parseDouble(duration));
        assertThat(frames.interval()).isEqualTo(2.0);
        // A ninth decoded sample at nominal 16 s would create a second eight-frame chunk past EOF.
        assertThat(frames.paths()).hasSize(8);
        assertThat(frames.paths().getLast().getFileName().toString()).isEqualTo("frame-008.jpg");
        try (var files = Files.list(directory)) {
            assertThat(files.filter(path -> path.getFileName().toString().matches("frame-\\d{3}\\.jpg")))
                    .hasSize(9);
        }
    }

    @Test
    void scansActualVideoPacketsWhenMatroskaHasNoDurationTagOrStreamDuration() throws Exception {
        Path source = generateAudioTailVideo("no-duration-tag.mkv", "4.096",
                List.of("-output_ts_offset", "5", "-write_crc32", "0"));
        renameDurationTags(source);
        JsonNode metadata = readMetadata(source);
        assertThat(metadata.path("format").path("start_time").asDouble()).isEqualTo(5.0);
        assertThat(metadata.path("streams").get(0).has("duration")).isFalse();
        assertThat(metadata.path("streams").get(0).path("tags").has("DURATION")).isFalse();

        var probe = extractor.probe(source, directory);

        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThat(extractor.extractFrames(source, directory, probe).paths()).hasSize(2);
    }

    @Test
    void rejectsTruncatedVideoEvenWhenDecoderCouldStillProduceExpectedSampleCount() throws Exception {
        Path source = directory.resolve("truncated.mp4");
        generate(List.of("-f", "lavfi", "-i", "testsrc=size=80x60:rate=25:duration=4",
                "-c:v", "mpeg4", "-movflags", "+faststart", source.toString()));
        byte[] complete = Files.readAllBytes(source);
        Files.write(source, Arrays.copyOf(complete, complete.length - 100));

        // The faststart metadata survives; only the last compressed picture packet is truncated.
        var probe = extractor.probe(source, directory);
        assertThat(probe.videoEndSeconds()).isEqualTo(4.0);
        assertThatThrownBy(() -> extractor.extractFrames(source, directory, probe))
                .isInstanceOf(BusinessException.class).hasMessageContaining("画面抽帧失败");
    }

    @Test
    void rejectsMissingSampleCoverageEvenWhenFfmpegExitsSuccessfully() throws Exception {
        Path source = directory.resolve("shorter-than-metadata.mp4");
        generate(List.of("-f", "lavfi", "-i", "testsrc=size=80x60:rate=25:duration=4",
                "-c:v", "mpeg4", source.toString()));
        var declared = new OutlineMediaExtractor.Probe(6.0, false, 6.0);

        assertThatThrownBy(() -> extractor.extractFrames(source, directory, declared))
                .isInstanceOf(BusinessException.class).hasMessageContaining("画面抽帧数量异常")
                .hasMessageContaining("实际2帧");
    }

    @Test
    void rejectsPlaylistContentEvenWhenRenamedAsVideo() throws Exception {
        Path disguised = directory.resolve("playlist.mp4");
        Files.writeString(disguised, "#EXTM3U\n#EXTINF:5,\nhttps://example.invalid/private.ts\n");
        assertThatThrownBy(() -> extractor.probe(disguised, directory))
                .isInstanceOf(BusinessException.class).hasMessageContaining("视频格式检测失败");
    }

    @Test
    void rejectsOverlongVideoBeforeFrameOrAudioProcessing() throws Exception {
        Path source = directory.resolve("overlong.mp4");
        generate(List.of("-f", "lavfi", "-i", "color=black:size=32x32:rate=1", "-t", "601",
                "-c:v", "mpeg4", source.toString()));
        assertThatThrownBy(() -> extractor.probe(source, directory))
                .isInstanceOf(BusinessException.class).hasMessageContaining("不超过 10 分钟");
        try (var files = Files.list(directory)) {
            assertThat(files.map(path -> path.getFileName().toString()).toList())
                    .noneMatch(name -> name.startsWith("frame-") || name.equals("audio.wav"));
        }
    }

    private Path generateAudioTailVideo(String name, String audioDuration, List<String> extraOptions) throws Exception {
        Path source = directory.resolve(name);
        var options = new ArrayList<>(List.of("-f", "lavfi", "-i", "testsrc=size=80x60:rate=25:duration=4",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=" + audioDuration,
                "-c:v", "mpeg4", "-c:a", "aac"));
        options.addAll(extraOptions);
        options.add(source.toString());
        generate(options);
        return source;
    }

    private JsonNode readMetadata(Path source) throws Exception {
        Path output = directory.resolve("fixture-metadata.json");
        Process process = new ProcessBuilder("ffprobe", "-v", "error", "-show_entries",
                "format=start_time,duration:stream=codec_type,start_time,duration:stream_tags=DURATION",
                "-of", "json", source.toString()).redirectOutput(output.toFile())
                .redirectError(ProcessBuilder.Redirect.DISCARD).start();
        try {
            assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue();
            assertThat(process.exitValue()).isZero();
            return new ObjectMapper().readTree(Files.readAllBytes(output));
        } finally {
            process.destroyForcibly();
        }
    }

    private void renameDurationTags(Path source) throws Exception {
        byte[] bytes = Files.readAllBytes(source);
        byte[] duration = "DURATION".getBytes(StandardCharsets.US_ASCII);
        byte[] otherTag = "OTHEREND".getBytes(StandardCharsets.US_ASCII);
        int renamed = 0;
        for (int offset = 0; offset <= bytes.length - duration.length; offset++) {
            if (Arrays.equals(bytes, offset, offset + duration.length, duration, 0, duration.length)) {
                // Equal-length tag names preserve EBML element sizes; this fixture disables CRCs.
                System.arraycopy(otherTag, 0, bytes, offset, otherTag.length);
                renamed++;
            }
        }
        assertThat(renamed).isGreaterThan(0);
        Files.write(source, bytes);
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
