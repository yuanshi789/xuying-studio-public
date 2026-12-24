package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.common.BusinessException;
import com.stonewu.fusion.service.outline.OutlineMediaExtractor.Probe;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.io.RandomAccessFile;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class OutlineSceneFrameExtractorTests {
    @TempDir Path directory;
    private final OutlineMediaExtractor extractor = new OutlineMediaExtractor(new ObjectMapper(), "ffmpeg", "ffprobe");

    @ParameterizedTest
    @ValueSource(strings = {"0", "5"})
    void coversBriefShotUsingActualPtsAndNormalizesContainerOrigin(String origin) throws Exception {
        Path source = flashVideo(origin, false);
        byte[] unchanged = Files.readAllBytes(source);
        Probe probe = extractor.probe(source, directory);
        var samples = extractor.extractSceneFrames(source, directory, probe, List.of(0.0, 2.0));

        assertThat(samples.detectedShotCount()).isEqualTo(3);
        assertThat(samples.uncoveredShotCount()).isEqualTo(1);
        assertThat(samples.notes()).isEmpty();
        assertThat(samples.frames()).hasSize(1);
        var gap = samples.gaps().getFirst();
        assertThat(gap.startSeconds()).isEqualTo(0.52);
        assertThat(gap.endSeconds()).isEqualTo(0.8);
        assertThat(gap.actualTimestampSeconds()).isBetween(0.52, 0.799);
        var image = ImageIO.read(samples.frames().getFirst().path().toFile());
        assertThat(new Color(image.getRGB(image.getWidth() / 2, image.getHeight() / 2)).getRed()).isGreaterThan(230);
        assertThat(Files.readAllBytes(source)).isEqualTo(unchanged);
    }

    @Test
    void retainsVideoDelayAndSkipsShortShotAlreadyCoveredBySubtitleFrame() throws Exception {
        Path source = flashVideo("5", true);
        Probe probe = extractor.probe(source, directory);
        var needed = extractor.extractSceneFrames(source, directory, probe, List.of(1.0, 3.0));
        assertThat(needed.gaps().getFirst().startSeconds()).isEqualTo(1.52);
        assertThat(needed.gaps().getFirst().endSeconds()).isEqualTo(1.8);
        var covered = extractor.extractSceneFrames(source, directory, probe,
                List.of(1.0, 1.52, 3.0));
        assertThat(covered.uncoveredShotCount()).isZero();
        assertThat(covered.frames()).isEmpty();
    }

    @Test
    void preservesSingleFrameShortShotAndDoesNotTreatNextShotBoundaryAsCoverage() throws Exception {
        Path decoder = metadataDecoder(List.of(0.0, 0.52, 0.56, 1.0), List.of(0.0, 0.8, 0.8, 0.0));
        var result = OutlineSceneFrameExtractor.extract(decoder.toString(), placeholder(), directory,
                new Probe(2, false, 2), List.of(0.0, 0.56));
        assertThat(result.uncoveredShotCount()).isEqualTo(1);
        assertThat(result.gaps().getFirst().targetSeconds()).isEqualTo(0.52);
        assertThat(result.gaps().getFirst().actualTimestampSeconds()).isEqualTo(0.52);
    }

    @Test
    void limitsSupplementTo120AndReportsEveryOmittedShot() throws Exception {
        List<Double> times = new ArrayList<>();
        List<Double> scores = new ArrayList<>();
        for (int index = 0; index < 125; index++) {
            times.add((double) index);
            scores.add(index == 0 ? 0.0 : 0.8);
        }
        Path decoder = metadataDecoder(times, scores);
        var result = OutlineSceneFrameExtractor.extract(decoder.toString(), placeholder(), directory,
                new Probe(125, false, 125), List.of());
        assertThat(result.detectedShotCount()).isEqualTo(125);
        assertThat(result.uncoveredShotCount()).isEqualTo(125);
        assertThat(result.frames()).hasSize(120);
        assertThat(result.gaps()).hasSize(120);
        assertThat(result.frames().getFirst().timestampSeconds()).isZero();
        assertThat(result.frames().getLast().timestampSeconds()).isEqualTo(119);
        assertThat(result.notes()).singleElement().asString().contains("125", "120帧", "5个镜头未补帧核实");
    }

    @Test
    void rejectsOversizedSourceAndOverlongProbeBeforeStartingDecoder() throws Exception {
        Path decoder = script(": > \"$0.started\"\nexit 0\n");
        Path source = placeholder();
        try (var file = new RandomAccessFile(source.toFile(), "rw")) { file.setLength(100L * 1024 * 1024 + 1); }
        assertThatThrownBy(() -> OutlineSceneFrameExtractor.extract(decoder.toString(), source, directory,
                new Probe(2, false, 2), List.of())).isInstanceOf(BusinessException.class).hasMessageContaining("100MB");
        assertThatThrownBy(() -> OutlineSceneFrameExtractor.extract(decoder.toString(), source, directory,
                new Probe(601, false, 601), List.of())).isInstanceOf(BusinessException.class).hasMessageContaining("600秒");
        assertThat(Files.exists(Path.of(decoder + ".started"))).isFalse();
    }

    @Test
    void rejectsOversizedMetadataInsteadOfReadingUnboundedLog() throws Exception {
        Path decoder = script("dd if=/dev/zero of=scene-metadata.txt bs=1048576 count=17 2>/dev/null\n");
        assertThatThrownBy(() -> OutlineSceneFrameExtractor.extract(decoder.toString(), placeholder(), directory,
                new Probe(2, false, 2), List.of())).isInstanceOf(BusinessException.class).hasMessageContaining("16MB");
    }

    @Test
    void timesOutAndTerminatesDecoderWithoutDeletingSource() throws Exception {
        Path source = placeholder();
        Path decoder = script("echo $$ > \"$0.pid\"\nexec sleep 30\n");
        assertThatThrownBy(() -> OutlineSceneFrameExtractor.extract(decoder.toString(), source, directory,
                new Probe(2, false, 2), List.of(), Duration.ofSeconds(1)))
                .isInstanceOf(BusinessException.class).hasMessageContaining("超时");
        assertThat(Files.size(source)).isEqualTo(1);
        awaitTerminated(decoder);
    }

    @Test
    void interruptionStopsActiveDecoderAndRetainsInterruptFlag() throws Exception {
        Path source = placeholder();
        Path decoder = script("echo $$ > \"$0.pid\"\nexec sleep 30\n");
        AtomicReference<Throwable> failure = new AtomicReference<>();
        CountDownLatch ended = new CountDownLatch(1);
        Thread worker = new Thread(() -> {
            try { OutlineSceneFrameExtractor.extract(decoder.toString(), source, directory, new Probe(2, false, 2), List.of()); }
            catch (Throwable exception) { failure.set(exception); assertThat(Thread.currentThread().isInterrupted()).isTrue(); }
            finally { ended.countDown(); }
        });
        worker.start();
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (!Files.exists(Path.of(decoder + ".pid")) && System.nanoTime() < deadline) Thread.sleep(10);
        try {
            assertThat(Files.exists(Path.of(decoder + ".pid"))).isTrue();
            worker.interrupt();
            assertThat(ended.await(5, TimeUnit.SECONDS)).isTrue();
            assertThat(failure.get()).isInstanceOf(CancellationException.class);
            awaitTerminated(decoder);
        } finally { worker.interrupt(); worker.join(5_000); }
    }

    @Test
    void alreadyInterruptedRequestDoesNotStartDecoder() throws Exception {
        Path decoder = script(": > \"$0.started\"\n");
        Path source = placeholder();
        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> OutlineSceneFrameExtractor.extract(decoder.toString(), source, directory,
                    new Probe(2, false, 2), List.of())).isInstanceOf(CancellationException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally { Thread.interrupted(); }
        assertThat(Files.exists(Path.of(decoder + ".started"))).isFalse();
    }

    private Path flashVideo(String origin, boolean delayed) throws Exception {
        Path source = directory.resolve("flash-" + origin + "-" + delayed + ".mkv");
        List<String> command = new ArrayList<>(List.of("ffmpeg", "-hide_banner", "-loglevel", "error", "-y"));
        if (delayed) command.addAll(List.of("-f", "lavfi", "-i", "sine=sample_rate=16000:duration=4", "-itsoffset", "1"));
        command.addAll(List.of("-f", "lavfi", "-i", "color=black:size=160x90:rate=25:duration=3"));
        command.addAll(delayed ? List.of("-map", "1:v:0", "-map", "0:a:0") : List.of("-map", "0:v:0"));
        command.addAll(List.of("-vf", "drawbox=color=white:t=fill:enable='between(n,13,19)'", "-c:v", "mpeg4", "-q:v", "2", "-fps_mode", "passthrough"));
        if (delayed) command.addAll(List.of("-c:a", "pcm_s16le"));
        command.addAll(List.of("-output_ts_offset", origin, source.toString()));
        Process process = new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.DISCARD).start();
        try { assertThat(process.waitFor(30, TimeUnit.SECONDS)).isTrue(); assertThat(process.exitValue()).isZero(); }
        finally { process.destroyForcibly(); }
        return source;
    }

    private Path metadataDecoder(List<Double> times, List<Double> scores) throws Exception {
        StringBuilder metadata = new StringBuilder();
        for (int index = 0; index < times.size(); index++) metadata.append("frame:").append(index)
                .append(" pts:0 pts_time:").append(times.get(index)).append("\nlavfi.scene_score=").append(scores.get(index)).append('\n');
        // The second invocation implements only timestamp/image plumbing, not detection or selection logic.
        return script("case \"$*\" in\n*scene-metadata.txt*) cat > scene-metadata.txt <<'DATA'\n" + metadata + "DATA\n;;\n*)\n"
                + "for arg do case \"$arg\" in select=*) filter=\"$arg\";; *) last=\"$arg\";; esac; done\n"
                + "printf '%s' \"$filter\" | sed 's/gte(t,/\\n/g' | tail -n +2 | cut -d ')' -f1 | awk -F, '{print $1}' > targets.txt\n"
                + "i=0; while read target; do t=$(awk -v t=\"$target\" 'BEGIN {printf \"%.6f\", (t==0 ? 0 : t+0.0005)}'); file=$(printf \"$last\" \"$((i+1))\"); printf x > \"$file\"; echo \"[showinfo] n: $i pts: 0 pts_time:$t\" >&2; i=$((i+1)); done < targets.txt\n;;\nesac\n");
    }

    private Path script(String body) throws Exception {
        Path command = Files.createTempFile(directory, "scene-decoder-", ".sh");
        Files.writeString(command, "#!/bin/sh\n" + body);
        assertThat(command.toFile().setExecutable(true)).isTrue();
        return command;
    }
    private Path placeholder() throws Exception { return Files.write(directory.resolve("source.mp4"), new byte[] {1}); }
    private void awaitTerminated(Path decoder) throws Exception {
        long pid = Long.parseLong(Files.readString(Path.of(decoder + ".pid")).trim());
        var process = ProcessHandle.of(pid);
        if (process.isPresent()) process.get().onExit().get(5, TimeUnit.SECONDS);
        assertThat(ProcessHandle.of(pid).map(ProcessHandle::isAlive).orElse(false)).isFalse();
    }
}
