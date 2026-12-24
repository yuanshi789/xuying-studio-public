package com.stonewu.fusion.service.outline;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;

class OutlineCanonicalRealWorkbookTests {
    @Test
    void retainedRealWorkbooksParseWithoutChangingTheirBytes() throws Exception {
        String manifest = System.getProperty("canonical.real.manifest");
        if (manifest == null) return;
        ObjectMapper mapper = new ObjectMapper();
        var inputs = mapper.readTree(Files.readString(Path.of(manifest)));
        var processor = new OutlineWorkbookProcessor();
        for (var input : inputs) {
            Path source = Path.of(input.path("source").asText());
            byte[] before = Files.readAllBytes(source);
            var canonical = processor.parseCanonical(before);
            Files.writeString(Path.of(input.path("javaCanonical").asText()), mapper.writerWithDefaultPrettyPrinter().writeValueAsString(canonical));
            assertThat(Files.readAllBytes(source)).isEqualTo(before);
        }
    }
}
