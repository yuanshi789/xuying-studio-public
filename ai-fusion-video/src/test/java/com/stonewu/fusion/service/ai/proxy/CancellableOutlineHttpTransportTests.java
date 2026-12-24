package com.stonewu.fusion.service.ai.proxy;

import io.agentscope.core.message.Msg;
import io.agentscope.core.message.MsgRole;
import io.agentscope.core.model.ExecutionConfig;
import io.agentscope.core.model.GenerateOptions;
import io.agentscope.core.model.ModelException;
import io.agentscope.core.model.transport.HttpRequest;
import io.agentscope.core.model.transport.HttpTransportConfig;
import io.agentscope.core.model.transport.HttpTransportException;
import io.agentscope.extensions.model.openai.OpenAIChatModel;
import okhttp3.Call;
import okhttp3.EventListener;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Response;
import okhttp3.ResponseBody;
import okio.BufferedSource;
import okio.ForwardingSource;
import okio.Okio;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import reactor.core.Disposable;
import reactor.core.publisher.BaseSubscriber;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.awaitility.Awaitility.await;

@Timeout(15)
class CancellableOutlineHttpTransportTests {

    private static final Duration WAIT = Duration.ofSeconds(4);
    private static final String MODEL_CHUNK = "{\"id\":\"local\",\"object\":\"chat.completion.chunk\","
            + "\"created\":1,\"model\":\"local-fixture\",\"choices\":[{\"index\":0,"
            + "\"delta\":{\"role\":\"assistant\",\"content\":\"真实连接测试🌱\"},\"finish_reason\":null}]}";

    @ParameterizedTest
    @ValueSource(strings = {"no-headers", "partial", "timeout"})
    void cancellationAndSdkTimeoutCloseTheSocketAndLetTheNextModelRun(String mode) throws Exception {
        try (Harness harness = new Harness()) {
            String path = "/" + mode;
            harness.server.plan(path, mode.equals("no-headers") ? Plan.NO_HEADERS : Plan.PARTIAL);
            harness.server.plan("/next", Plan.MODEL_SUCCESS);
            CountDownLatch content = new CountDownLatch(1);
            CountDownLatch timeout = new CountDownLatch(1);
            AtomicReference<Throwable> failure = new AtomicReference<>();
            Disposable subscription;
            if (mode.equals("timeout")) {
                subscription = harness.model(path, Duration.ofMillis(250)).stream(messages(), List.of(), null)
                        .subscribe(value -> content.countDown(), error -> {
                            failure.set(error); timeout.countDown();
                        });
            } else {
                subscription = harness.transport.stream(harness.request(path))
                        .subscribe(value -> content.countDown(), failure::set);
            }
            harness.subscriptions.add(subscription);
            await().atMost(WAIT).until(() -> harness.server.peers.containsKey(path));
            if (!mode.equals("no-headers")) assertThat(content.await(3, TimeUnit.SECONDS)).isTrue();
            if (mode.equals("timeout")) {
                assertThat(timeout.await(3, TimeUnit.SECONDS)).isTrue();
                assertThat(failure.get()).isInstanceOf(ModelException.class).hasMessageContaining("timeout");
            } else {
                // Wait for a genuine blocking read instead of cancelling between responses.
                await().atMost(WAIT).until(() -> reading(harness.traces.get(path).thread));
                subscription.dispose();
            }
            long nextStarted = System.nanoTime();
            assertThat(harness.model("/next", Duration.ofSeconds(2)).stream(messages(), List.of(), null)
                    .collectList().block(WAIT)).hasSize(1);
            assertThat(Duration.ofNanos(System.nanoTime() - nextStarted)).isLessThan(Duration.ofSeconds(2));
            Trace trace = harness.traces.get(path);
            await().atMost(WAIT).until(() -> trace.call.isCanceled() && trace.ended.get()
                    && harness.server.peers.get(path).peerClosed.get() && !reading(trace.thread));
            if (!mode.equals("no-headers")) assertThat(trace.bodyClosed).isTrue();
            assertThat(harness.server.peers).hasSize(2);
            assertThat(ExecutionConfig.MODEL_DEFAULTS.getTimeout()).isEqualTo(Duration.ofMinutes(5));
        }
    }

    @Test
    void synchronousOnNextCancellationReturnsAndReleasesItsReader() throws Exception {
        try (Harness harness = new Harness()) {
            harness.server.plan("/same-thread", Plan.PARTIAL);
            CountDownLatch cancelReturned = new CountDownLatch(1);
            BaseSubscriber<String> subscriber = new BaseSubscriber<>() {
                @Override
                protected void hookOnNext(String value) {
                    cancel();
                    cancelReturned.countDown();
                }
            };
            harness.subscriptions.add(subscriber);
            harness.transport.stream(harness.request("/same-thread")).subscribe(subscriber);
            assertThat(cancelReturned.await(3, TimeUnit.SECONDS)).isTrue();
            await().atMost(WAIT).until(() -> {
                Trace trace = harness.traces.get("/same-thread");
                return trace != null && trace.bodyClosed.get() && trace.ended.get()
                        && harness.server.peers.get("/same-thread").peerClosed.get() && !reading(trace.thread);
            });
        }
    }

    @Test
    void cancellingOneOfSixteenCallsDoesNotCloseTheSharedClientOrOtherResponses() throws Exception {
        try (Harness harness = new Harness()) {
            CountDownLatch contents = new CountDownLatch(16);
            for (int i = 0; i < 16; i++) {
                String path = "/parallel-" + i;
                harness.server.plan(path, Plan.PARTIAL);
                harness.subscriptions.add(harness.transport.stream(harness.request(path))
                        .subscribe(value -> contents.countDown(), ignored -> { }));
            }
            assertThat(contents.await(5, TimeUnit.SECONDS)).isTrue();
            harness.subscriptions.getFirst().dispose();
            await().atMost(WAIT).until(() -> harness.server.peers.get("/parallel-0").peerClosed.get());
            for (int i = 1; i < 16; i++) {
                Trace other = harness.traces.get("/parallel-" + i);
                assertThat(other.call.isCanceled()).isFalse();
                assertThat(other.bodyClosed).isFalse();
                assertThat(harness.server.peers.get("/parallel-" + i).peerClosed).isFalse();
            }
            harness.server.plan("/healthy", Plan.MODEL_SUCCESS);
            assertThat(harness.model("/healthy", Duration.ofSeconds(2)).stream(messages(), List.of(), null)
                    .collectList().block(WAIT)).hasSize(1);
        }
    }

    @Test
    void normalSseKeepsFragmentedUtf8AndRequestBytesAndClosesBeforeCompletion() throws Exception {
        try (Harness harness = new Harness()) {
            String path = "/utf8?opaque=unchanged";
            harness.server.plan(path, Plan.UTF8_SUCCESS);
            AtomicBoolean closedAtComplete = new AtomicBoolean();
            String body = "{\"中文\":\"逐字🌱\",\"stream\":true}";
            HttpRequest request = HttpRequest.builder().url(harness.server.url(path)).method("POST")
                    .header("Authorization", "Bearer fixture-only").header("X-Custom", "preserved")
                    .body(body).build();
            List<String> values = harness.transport.stream(request)
                    .doOnComplete(() -> closedAtComplete.set(harness.traces.get(path).bodyClosed.get()))
                    .collectList().block(WAIT);
            assertThat(values).containsExactly("{\"内容\":\"逐字🌱\"}", "第二句");
            assertThat(closedAtComplete).isTrue();
            Peer peer = harness.server.peers.get(path);
            assertThat(peer.method).isEqualTo("POST");
            assertThat(peer.body).isEqualTo(body);
            assertThat(peer.headers).containsEntry("authorization", "Bearer fixture-only")
                    .containsEntry("x-custom", "preserved");
        }
    }

    @Test
    void nonSuccessfulResponseKeepsStatusAndBodyAndClosesBeforeError() throws Exception {
        try (Harness harness = new Harness()) {
            harness.server.plan("/error", Plan.HTTP_ERROR);
            AtomicBoolean closedAtError = new AtomicBoolean();
            assertThatThrownBy(() -> harness.transport.stream(harness.request("/error"))
                    .doOnError(error -> closedAtError.set(harness.traces.get("/error").bodyClosed.get()))
                    .collectList().block(WAIT)).isInstanceOf(HttpTransportException.class)
                    .satisfies(error -> {
                        HttpTransportException http = (HttpTransportException) error;
                        assertThat(http.getStatusCode()).isEqualTo(429);
                        assertThat(http.getResponseBody()).isEqualTo("{\"error\":\"稍后再试🌱\"}");
                    });
            assertThat(closedAtError).isTrue();
        }
    }

    @ParameterizedTest
    @ValueSource(ints = {401, 429})
    void truncatedErrorBodyKeepsKnownHttpStatusAndRetryClassification(int status) throws Exception {
        try (Harness harness = new Harness()) {
            harness.server.plan("/truncated", status == 401 ? Plan.TRUNCATED_401 : Plan.TRUNCATED_429);
            AtomicBoolean closedAtError = new AtomicBoolean();
            assertThatThrownBy(() -> harness.transport.stream(harness.request("/truncated"))
                    .doOnError(error -> closedAtError.set(harness.traces.get("/truncated").bodyClosed.get()))
                    .collectList().block(WAIT)).isInstanceOf(HttpTransportException.class)
                    .satisfies(error -> {
                        HttpTransportException http = (HttpTransportException) error;
                        assertThat(http.getStatusCode()).isEqualTo(status);
                        assertThat(http.getResponseBody()).isNull();
                        assertThat(ExecutionConfig.RETRYABLE_ERRORS.test(http)).isEqualTo(status == 429);
                    });
            assertThat(closedAtError).isTrue();
        }
    }

    @Test
    void ndjsonModePreservesNonemptyLines() throws Exception {
        try (Harness harness = new Harness()) {
            harness.server.plan("/ndjson", Plan.NDJSON);
            HttpRequest request = HttpRequest.builder().url(harness.server.url("/ndjson")).method("POST")
                    .header("X-AgentScope-Stream-Format", "ndjson").body("{}").build();
            assertThat(harness.transport.stream(request).collectList().block(WAIT))
                    .containsExactly("{\"中文\":1}", "{\"中文\":2}");
        }
    }

    private static boolean reading(Thread thread) {
        return thread != null && Arrays.stream(thread.getStackTrace())
                .anyMatch(frame -> frame.getClassName().equals(CancellableOutlineHttpTransport.class.getName()));
    }

    private static List<Msg> messages() {
        return List.of(Msg.builder().name("fixture").role(MsgRole.USER).textContent("local fixture").build());
    }

    private static final class Trace {
        final Call call;
        volatile Thread thread;
        final AtomicBoolean ended = new AtomicBoolean();
        final AtomicBoolean bodyClosed = new AtomicBoolean();
        Trace(Call call) { this.call = call; }
    }

    private static final class Harness implements AutoCloseable {
        final RawServer server = new RawServer();
        final Map<String, Trace> traces = new ConcurrentHashMap<>();
        final List<Disposable> subscriptions = new ArrayList<>();
        final CancellableOutlineHttpTransport transport;

        Harness() throws IOException {
            OkHttpClient client = new OkHttpClient.Builder()
                    .connectTimeout(Duration.ofMinutes(1)).readTimeout(Duration.ofMinutes(25))
                    .writeTimeout(Duration.ofMinutes(1))
                    .eventListenerFactory(call -> {
                        String path = call.request().url().encodedPath();
                        if (call.request().url().encodedQuery() != null) path += "?" + call.request().url().encodedQuery();
                        Trace trace = new Trace(call);
                        traces.put(path, trace);
                        return new EventListener() {
                            public void callStart(Call ignored) { trace.thread = Thread.currentThread(); }
                            public void callEnd(Call ignored) { trace.ended.set(true); }
                            public void callFailed(Call ignored, IOException error) { trace.ended.set(true); }
                        };
                    }).addNetworkInterceptor(chain -> {
                        Response response = chain.proceed(chain.request());
                        String path = chain.request().url().encodedPath();
                        if (chain.request().url().encodedQuery() != null) path += "?" + chain.request().url().encodedQuery();
                        Trace trace = traces.get(path);
                        ResponseBody body = response.body();
                        if (body == null) return response;
                        BufferedSource observed = Okio.buffer(new ForwardingSource(body.source()) {
                            @Override
                            public void close() throws IOException {
                                try { super.close(); } finally { trace.bodyClosed.set(true); }
                            }
                        });
                        return response.newBuilder().body(new ResponseBody() {
                            public MediaType contentType() { return body.contentType(); }
                            public long contentLength() { return body.contentLength(); }
                            public BufferedSource source() { return observed; }
                        }).build();
                    }).build();
            transport = new CancellableOutlineHttpTransport(client, HttpTransportConfig.builder()
                    .connectTimeout(Duration.ofMinutes(1)).readTimeout(Duration.ofMinutes(25))
                    .writeTimeout(Duration.ofMinutes(1)).build());
        }

        HttpRequest request(String path) {
            return HttpRequest.builder().url(server.url(path)).method("POST").body("{}").build();
        }

        OpenAIChatModel model(String path, Duration timeout) {
            ExecutionConfig defaults = ExecutionConfig.MODEL_DEFAULTS;
            ExecutionConfig execution = ExecutionConfig.builder().timeout(timeout)
                    .maxAttempts(defaults.getMaxAttempts()).initialBackoff(defaults.getInitialBackoff())
                    .maxBackoff(defaults.getMaxBackoff()).backoffMultiplier(defaults.getBackoffMultiplier())
                    .retryOn(defaults.getRetryOn()).build();
            return OpenAIChatModel.builder().apiKey("fixture-only").modelName("local-fixture")
                    .baseUrl(server.url("")).endpointPath(path).stream(true).httpTransport(transport)
                    .generateOptions(GenerateOptions.builder().executionConfig(execution).build()).build();
        }

        public void close() throws Exception {
            subscriptions.forEach(Disposable::dispose);
            traces.values().forEach(trace -> trace.call.cancel());
            server.close();
            await().atMost(WAIT).until(() -> traces.values().stream().noneMatch(trace -> reading(trace.thread)));
            transport.close();
        }
    }

    private enum Plan { NO_HEADERS, PARTIAL, MODEL_SUCCESS, UTF8_SUCCESS, HTTP_ERROR, NDJSON, TRUNCATED_401, TRUNCATED_429 }

    private static final class Peer {
        final Socket socket;
        final String method;
        final Map<String, String> headers;
        final String body;
        final AtomicBoolean peerClosed = new AtomicBoolean();
        Peer(Socket socket, String method, Map<String, String> headers, String body) {
            this.socket = socket; this.method = method; this.headers = headers; this.body = body;
        }
    }

    private static final class RawServer implements AutoCloseable {
        final ServerSocket listener = new ServerSocket(0, 24, InetAddress.getByName("127.0.0.1"));
        final Map<String, Plan> plans = new ConcurrentHashMap<>();
        final Map<String, Peer> peers = new ConcurrentHashMap<>();
        final List<Thread> handlers = new CopyOnWriteArrayList<>();
        final AtomicBoolean closing = new AtomicBoolean();
        final Thread acceptor;

        RawServer() throws IOException {
            acceptor = Thread.ofPlatform().daemon().name("outline-http-test-acceptor").start(() -> {
                while (!closing.get()) {
                    try {
                        Socket socket = listener.accept();
                        Thread handler = Thread.ofPlatform().daemon().name("outline-http-test-peer").unstarted(() -> handle(socket));
                        handlers.add(handler); handler.start();
                    } catch (IOException error) {
                        if (!closing.get()) throw new IllegalStateException(error);
                    }
                }
            });
        }

        void plan(String path, Plan plan) { plans.put(path, plan); }
        String url(String path) { return "http://127.0.0.1:" + listener.getLocalPort() + path; }

        private void handle(Socket socket) {
            Peer peer = null;
            try (socket) {
                socket.setSoTimeout(250);
                InputStream input = socket.getInputStream();
                String[] request = line(input).split(" ");
                Map<String, String> headers = new ConcurrentHashMap<>();
                for (String line; !(line = line(input)).isEmpty();) {
                    int colon = line.indexOf(':');
                    headers.put(line.substring(0, colon).toLowerCase(), line.substring(colon + 1).trim());
                }
                byte[] bytes = input.readNBytes(Integer.parseInt(headers.getOrDefault("content-length", "0")));
                peer = new Peer(socket, request[0], headers, new String(bytes, StandardCharsets.UTF_8));
                peers.put(request[1], peer);
                Plan plan = plans.get(request[1]);
                if (plan != Plan.NO_HEADERS) {
                    OutputStream output = socket.getOutputStream();
                    if (plan == Plan.TRUNCATED_401 || plan == Plan.TRUNCATED_429) {
                        int status = plan == Plan.TRUNCATED_401 ? 401 : 429;
                        output.write(("HTTP/1.1 " + status + " Error\r\nContent-Length: 100\r\n"
                                + "Connection: close\r\n\r\nshort").getBytes(StandardCharsets.US_ASCII));
                        output.flush();
                        return;
                    }
                    String status = plan == Plan.HTTP_ERROR ? "429 Too Many Requests" : "200 OK";
                    output.write(("HTTP/1.1 " + status + "\r\nContent-Type: text/event-stream\r\n"
                            + "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                    String body = switch (plan) {
                        case HTTP_ERROR -> "{\"error\":\"稍后再试🌱\"}";
                        case UTF8_SUCCESS -> ": comment\r\nevent: message\r\ndata: {\"内容\":\"逐字🌱\"}\r\n\r\ndata: 第二句\n\ndata: [DONE]\n\n";
                        case NDJSON -> "{\"中文\":1}\n\n{\"中文\":2}\n";
                        default -> "data: " + MODEL_CHUNK + "\n\n";
                    };
                    byte[] payload = body.getBytes(StandardCharsets.UTF_8);
                    if (plan == Plan.UTF8_SUCCESS) {
                        for (byte value : payload) chunk(output, new byte[]{value});
                    } else chunk(output, payload);
                    if (plan != Plan.PARTIAL) {
                        if (plan == Plan.MODEL_SUCCESS) chunk(output, "data: [DONE]\n\n".getBytes(StandardCharsets.UTF_8));
                        output.write("0\r\n\r\n".getBytes(StandardCharsets.US_ASCII)); output.flush();
                        return;
                    }
                }
                while (!closing.get()) {
                    try {
                        if (input.read() == -1) { peer.peerClosed.set(true); return; }
                    } catch (SocketTimeoutException ignored) { }
                }
            } catch (IOException error) {
                if (peer != null && !closing.get()) peer.peerClosed.set(true);
            }
        }

        private static String line(InputStream input) throws IOException {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            for (int value; (value = input.read()) != -1;) {
                if (value == '\n') return bytes.toString(StandardCharsets.US_ASCII).replace("\r", "");
                bytes.write(value);
                if (bytes.size() > 16_384) throw new IOException("oversized fixture header");
            }
            throw new IOException("incomplete fixture request");
        }

        private static void chunk(OutputStream output, byte[] bytes) throws IOException {
            output.write((Integer.toHexString(bytes.length) + "\r\n").getBytes(StandardCharsets.US_ASCII));
            output.write(bytes); output.write("\r\n".getBytes(StandardCharsets.US_ASCII)); output.flush();
        }

        public void close() throws Exception {
            closing.set(true); listener.close();
            for (Peer peer : peers.values()) peer.socket.close();
            for (Thread handler : handlers) handler.join(1000);
            acceptor.join(1000);
        }
    }
}
