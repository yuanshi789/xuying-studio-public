package com.stonewu.fusion.service.outline.workflow;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.core.env.MapPropertySource;

import java.lang.reflect.Field;
import java.net.URI;
import java.nio.file.Path;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

class OutlineNativeSpringConstructorTests {
    @Test void actualSpringContextSelectsInjectedConstructorWithoutDefaultConstructor() throws Exception {
        try (var context = new AnnotationConfigApplicationContext()) {
            context.getEnvironment().getPropertySources().addFirst(new MapPropertySource("offline-constructor-contract",
                    Map.of("OUTLINE_CODEX_RUNNER_URL", "http://legacy.invalid:8093",
                            "OUTLINE_CODEX_NATIVE_RUNNER_URL", "http://native.invalid:8093",
                            "OUTLINE_CODEX_AUTH_TOKEN_FILE", "/offline/no-real-token")));
            context.registerBean(ObjectMapper.class, () -> new ObjectMapper());
            context.register(OutlineCodexClient.class);
            context.refresh();
            var client = context.getBean(OutlineCodexClient.class);
            assertNotNull(client);
            assertEquals(2, OutlineCodexClient.class.getDeclaredConstructors().length);
            assertEquals(URI.create("http://legacy.invalid:8093/"), field(client, "base"));
            assertEquals(Path.of("/offline/no-real-token"), field(client, "tokenFile"));
            assertEquals("http://native.invalid:8093", field(client, "nativeRunnerUrl"));
        }
    }

    private static Object field(OutlineCodexClient client, String name) throws Exception {
        Field field = OutlineCodexClient.class.getDeclaredField(name);
        field.setAccessible(true);
        return field.get(client);
    }
}
