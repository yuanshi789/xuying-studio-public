package com.stonewu.fusion.service.ai.provider;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.stonewu.fusion.entity.ai.ApiConfig;
import com.sun.net.httpserver.HttpServer;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.MsgRole;
import io.agentscope.core.message.TextBlock;
import io.agentscope.core.model.ChatModelBase;
import io.agentscope.core.model.GenerateOptions;
import io.agentscope.core.model.transport.HttpTransport;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Field;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.*;

class OutlineJsonModeTransportTests {
    @Test void verifiedFixedOutlineSendsJsonObjectThroughActualSdkTransport() throws Exception {
        JsonNode body = request(true, Map.of("outlineJsonObject", true, "temperature", 0.2));
        assertEquals("json_object", body.path("response_format").path("type").asText());
        assertEquals(1, body.path("response_format").size());
        assertEquals("gpt-6-astra", body.path("model").asText());
        assertEquals(0.2, body.path("temperature").asDouble());
        assertTrue(body.path("stream").asBoolean());
    }

    @Test void ordinaryChatDoesNotInheritOutlineOnlyFormat() throws Exception {
        assertFalse(request(false, Map.of("outlineJsonObject", true)).has("response_format"));
    }

    @Test void unverifiedProvidersRetainTheirExistingRequest() throws Exception {
        assertFalse(request(true, Map.of()).has("response_format"));
        assertFalse(request(true, Map.of("outlineJsonObject", false)).has("response_format"));
    }

    @Test void rejectsIncompatibleProtocolRatherThanSilentlyIgnoringJsonMode() {
        AiProviderContext context = AiProviderContext.builder().platform("openai_compatible")
                .apiKey("test-key").baseUrl("https://example.invalid").modelName("gpt-6-astra")
                .config(Map.of("outlineJsonObject", true, "useResponsesApi", true)).build();
        assertThrows(IllegalArgumentException.class,
                () -> new OpenAiCompatibleAiProvider().createFixedOutlineAgentScopeModel(context));
    }

    private JsonNode request(boolean fixed, Map<String, Object> config) throws Exception {
        AtomicReference<JsonNode> sent = new AtomicReference<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", exchange -> {
            sent.set(new ObjectMapper().readTree(exchange.getRequestBody().readAllBytes()));
            byte[] reply = ("data: {\"id\":\"test\",\"object\":\"chat.completion.chunk\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\"{}\"},\"finish_reason\":\"stop\"}]}\n\n"
                    + "data: [DONE]\n\n").getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "text/event-stream");
            exchange.sendResponseHeaders(200, reply.length);
            exchange.getResponseBody().write(reply);
            exchange.close();
        });
        server.start();
        String url = "http://127.0.0.1:" + server.getAddress().getPort();
        AiProviderContext context = AiProviderContext.builder().platform("openai_compatible")
                .apiKey("test-key").baseUrl(url).modelName("gpt-6-astra").config(config)
                .apiConfig(ApiConfig.builder().platform("openai_compatible").apiUrl(url).build()).build();
        OpenAiCompatibleAiProvider provider = new OpenAiCompatibleAiProvider();
        ChatModelBase model = fixed ? provider.createFixedOutlineAgentScopeModel(context) : provider.createAgentScopeModel(context);
        try {
            Msg message = Msg.builder().role(MsgRole.USER).content(TextBlock.builder().text("Return JSON").build()).build();
            assertNotNull(model.stream(List.of(message), List.of(), GenerateOptions.builder().build())
                    .collectList().block(Duration.ofSeconds(10)));
            assertNotNull(sent.get());
            return sent.get();
        } finally {
            Field clientField = model.getClass().getDeclaredField("client"); clientField.setAccessible(true);
            Object client = clientField.get(model);
            ((HttpTransport) client.getClass().getMethod("getTransport").invoke(client)).close();
            server.stop(0);
        }
    }
}
