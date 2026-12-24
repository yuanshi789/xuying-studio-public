package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.stonewu.fusion.service.storage.MediaStorageService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;
import org.springframework.mock.web.MockMultipartFile;

import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** 显式传入真实原片才执行；验证原生抽帧/音轨等价，不冒充真实ASR或模型质量验收。 */
@EnabledIfSystemProperty(named = "outline.native.source", matches = ".+")
class OutlineSourceReuseNativeTests {
    @Test
    void directSourceAndCopiedUploadProduceIdenticalFramesAudioAndEvidence() throws Exception {
        Path source = Path.of(System.getProperty("outline.native.source"));
        byte[] original = Files.readAllBytes(source);
        String hash = digest(original);
        var mapper = new ObjectMapper();
        var extractor = new OutlineMediaExtractor(mapper, "ffmpeg", "ffprobe");
        var storage = mock(MediaStorageService.class);
        var asr = mock(OutlineAsrClient.class);
        List<String> audioHashes = new ArrayList<>();
        when(storage.storeFile(any(), anyString(), anyString())).thenAnswer(call ->
                "/media/" + digest(Files.readAllBytes(call.getArgument(0, Path.class))));
        when(storage.storeBytes(any(), anyString(), anyString())).thenAnswer(call ->
                "/media/" + digest(call.getArgument(0, byte[].class)));
        when(asr.transcribe(any(), anyDouble())).thenAnswer(call -> {
            audioHashes.add(digest(Files.readAllBytes(call.getArgument(0, Path.class))));
            return new OutlineAsrClient.Transcript("", List.of(), "zh");
        });
        var processor = new OutlineVideoEvidenceProcessor(extractor, asr, storage, mapper);
        String name = source.getFileName().toString();
        var baseline = processor.prepare(new MockMultipartFile("file", name, "video/mp4", original), 7, 11);
        clearInvocations(storage);
        var optimized = processor.prepare(source, name, "/media/" + hash, 7, 11);

        JsonNode optimizedEvidence = mapper.valueToTree(optimized);
        assertThat(optimizedEvidence).isEqualTo(mapper.valueToTree(baseline));
        assertThat(audioHashes).hasSize(2);
        assertThat(audioHashes.get(0)).isEqualTo(audioHashes.get(1));
        assertThat(digest(Files.readAllBytes(source))).isEqualTo(hash);
        verify(storage, never()).storeFile(any(), contains("/original"), anyString());
        long frames = optimized.chunks().stream().mapToLong(chunk -> chunk.frames().size()).sum();
        System.out.printf("Native source reuse: duration=%.3f frames=%d sourceSha=%s audioSha=%s evidenceEqual=true%n",
                optimized.durationSeconds(), frames, hash, audioHashes.get(0));
    }

    private static String digest(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }
}
