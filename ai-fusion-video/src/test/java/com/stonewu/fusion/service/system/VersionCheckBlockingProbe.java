package com.stonewu.fusion.service.system;

import com.stonewu.fusion.controller.system.vo.VersionInfoRespVO;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import org.springframework.boot.info.BuildProperties;
import org.springframework.core.env.StandardEnvironment;

import java.io.IOException;
import java.lang.reflect.Field;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public class VersionCheckBlockingProbe {
    private static final String RELEASE = "[{\"tag_name\":\"v1.2.0\",\"draft\":false,\"prerelease\":false}]";
    private static int checks;
    private static final List<String> evidence = new ArrayList<>();

    private static void check(boolean condition, String message) {
        checks++;
        if (!condition) throw new AssertionError(message);
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.sendResponseHeaders(status, bytes.length);
        exchange.getResponseBody().write(bytes);
        exchange.close();
    }

    private static final class Fixture implements AutoCloseable {
        final HttpServer server;
        final AtomicInteger requests = new AtomicInteger();
        final CountDownLatch dockerEntered = new CountDownLatch(1);
        final CountDownLatch releaseDocker = new CountDownLatch(1);
        volatile boolean stall;
        volatile long delayMillis;
        volatile int dockerStatus = 200;
        volatile int releaseStatus = 200;
        volatile String releaseBody = RELEASE;

        Fixture() throws IOException {
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.setExecutor(Executors.newCachedThreadPool(Thread.ofPlatform().daemon().factory()));
            server.createContext("/", exchange -> {
                try {
                    String path = exchange.getRequestURI().getPath();
                    if (path.equals("/fast")) { respond(exchange, 200, "ok"); return; }
                    requests.incrementAndGet();
                    if (path.contains("/releases")) { respond(exchange, releaseStatus, releaseBody); return; }
                    dockerEntered.countDown();
                    if (stall) releaseDocker.await(30, TimeUnit.SECONDS);
                    if (delayMillis > 0) Thread.sleep(delayMillis);
                    respond(exchange, dockerStatus, "{}");
                } catch (Exception ignored) { exchange.close(); }
            });
            server.start();
        }

        VersionCheckService service() throws Exception {
            Properties props = new Properties(); props.setProperty("version", "1.1.2");
            VersionCheckService service = new VersionCheckService(new BuildProperties(props), new StandardEnvironment());
            Field field = VersionCheckService.class.getDeclaredField("httpClient"); field.setAccessible(true);
            OkHttpClient original = (OkHttpClient) field.get(service);
            OkHttpClient routed = original.newBuilder().addInterceptor(chain -> chain.proceed(chain.request().newBuilder()
                    .url(chain.request().url().newBuilder().scheme("http").host("127.0.0.1")
                            .port(server.getAddress().getPort()).build()).build())).build();
            field.set(service, routed);
            return service;
        }

        int fastHttp() throws IOException {
            OkHttpClient client = new OkHttpClient.Builder().callTimeout(2, TimeUnit.SECONDS).build();
            try (Response response = client.newCall(new Request.Builder()
                    .url("http://127.0.0.1:" + server.getAddress().getPort() + "/fast").build()).execute()) {
                return response.code();
            }
        }

        @Override public void close() { releaseDocker.countDown(); server.stop(0); }
    }

    private static void carrierProbe(boolean baseline) throws Exception {
        try (Fixture f = new Fixture()) {
            f.stall = true;
            VersionCheckService service = f.service();
            List<FutureTask<VersionInfoRespVO>> tasks = new ArrayList<>();
            FutureTask<VersionInfoRespVO> first = new FutureTask<>(() -> service.getVersionInfo(false));
            tasks.add(first); Thread.startVirtualThread(first);
            check(f.dockerEntered.await(3, TimeUnit.SECONDS), "real Docker HTTP request reached local blocking socket");
            CountDownLatch callers = new CountDownLatch(3);
            for (int index = 0; index < 3; index++) {
                FutureTask<VersionInfoRespVO> task = new FutureTask<>(() -> {
                    callers.countDown(); return service.getVersionInfo(false);
                });
                tasks.add(task); Thread.startVirtualThread(task);
            }
            check(callers.await(1, TimeUnit.SECONDS), "three concurrent lock waiters entered");
            Thread.sleep(150);
            long start = System.nanoTime();
            FutureTask<Integer> independent = new FutureTask<>(f::fastHttp); Thread.startVirtualThread(independent);
            boolean starved = false;
            try { check(independent.get(1, TimeUnit.SECONDS) == 200, "independent real HTTP response"); }
            catch (TimeoutException expected) { starved = true; }
            long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            check(starved == baseline, "carrier starvation must occur only in exact baseline");
            evidence.add((baseline ? "baseline-starvation=" : "fixed-independent-http=") + millis + "ms");
            f.releaseDocker.countDown();
            for (FutureTask<VersionInfoRespVO> task : tasks) check(task.get(5, TimeUnit.SECONDS).getCheckSucceeded(), "released request succeeds");
            check(f.requests.get() == 3, "concurrent non-force requests share one refresh");
        }
    }

    private static void normalSemantics() throws Exception {
        try (Fixture f = new Fixture()) {
            VersionCheckService s = f.service();
            VersionInfoRespVO first = s.getVersionInfo(false);
            check(first.getCheckSucceeded() && first.getUpdateAvailable() && "1.2.0".equals(first.getLatestVersion()), "normal update comparison");
            check(f.requests.get() == 3, "GitHub and both Docker images checked");
            check(s.getVersionInfo(false).getCheckedAt().equals(first.getCheckedAt()) && f.requests.get() == 3, "cache retained");
            check(s.getVersionInfo(true).getCheckSucceeded() && f.requests.get() == 6, "force refresh retained");
            f.dockerStatus = 404;
            VersionInfoRespVO missing = s.getVersionInfo(true);
            check(missing.getCheckSucceeded() && !missing.getLatestReleaseDockerReady() && !missing.getUpdateAvailable(), "404 is legitimately not ready");
            f.dockerStatus = 503;
            VersionInfoRespVO unavailable = s.getVersionInfo(true);
            check(!unavailable.getCheckSucceeded() && !unavailable.getComparisonEnabled() && unavailable.getMessage().contains("HTTP 503"), "Docker outage is check failure");
            f.releaseStatus = 500;
            check(!s.getVersionInfo(true).getCheckSucceeded(), "GitHub failure retained");
        }
    }

    private static void timeoutAndBudget() throws Exception {
        try (Fixture f = new Fixture()) {
            f.stall = true;
            VersionCheckService s = f.service(); long start = System.nanoTime();
            VersionInfoRespVO result = s.getVersionInfo(true);
            long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            check(!result.getCheckSucceeded() && result.getMessage().contains("失败"), "real stalled socket fails honestly");
            check(millis >= 2500 && millis < 5000, "version read timeout is short");
            evidence.add("real-stalled-socket-timeout=" + millis + "ms");
        }
        try (Fixture f = new Fixture()) {
            f.dockerStatus = 404; f.delayMillis = 2500;
            f.releaseBody = "[" + String.join(",", Collections.nCopies(10, RELEASE.substring(1, RELEASE.length() - 1))) + "]";
            VersionCheckService s = f.service(); long start = System.nanoTime();
            VersionInfoRespVO result = s.getVersionInfo(true);
            long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            check(!result.getCheckSucceeded(), "overall budget exhaustion is failure");
            check(millis >= 9000 && millis < 11000 && f.requests.get() <= 5, "all subrequests share 10-second budget");
            evidence.add("whole-check-budget=" + millis + "ms; requests=" + f.requests.get());
        }
    }

    private static void interruptWaiter() throws Exception {
        try (Fixture f = new Fixture()) {
            f.stall = true; VersionCheckService s = f.service();
            FutureTask<VersionInfoRespVO> owner = new FutureTask<>(() -> s.getVersionInfo(true)); Thread.startVirtualThread(owner);
            check(f.dockerEntered.await(2, TimeUnit.SECONDS), "owner entered HTTP");
            AtomicReference<VersionInfoRespVO> result = new AtomicReference<>();
            AtomicReference<Boolean> interrupted = new AtomicReference<>();
            Thread waiter = Thread.startVirtualThread(() -> { result.set(s.getVersionInfo(true)); interrupted.set(Thread.currentThread().isInterrupted()); });
            Thread.sleep(100); waiter.interrupt(); waiter.join(1000);
            check(!waiter.isAlive() && !result.get().getCheckSucceeded() && interrupted.get(), "lock wait interruption preserved");
            f.releaseDocker.countDown(); check(owner.get(3, TimeUnit.SECONDS).getCheckSucceeded(), "interrupted waiter does not unlock owner");
        }
    }

    public static void main(String[] args) throws Exception {
        boolean baseline = args.length > 0 && args[0].equals("baseline");
        carrierProbe(baseline);
        if (!baseline) { normalSemantics(); timeoutAndBudget(); interruptWaiter(); }
        System.out.println("RESULT {\"passed\":true,\"checks\":" + checks + ",\"baseline\":" + baseline + ",\"evidence\":\"" + evidence + "\"}");
    }
}
