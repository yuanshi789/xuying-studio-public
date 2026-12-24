import importlib.util
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import sys
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location("gateway", Path(__file__).parents[1] / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.received.append((self.path, self.headers["Authorization"]))
        self.server.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.respond is not None:
            self.server.respond(self)
            return
        if self.server.fail:
            self.send_error(403, "private-provider-key-must-not-escape Bearer sk-provider-secret")
        else:
            body = b'data: {"type":"response.completed"}\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.received = []
        self.upstream.bodies = []
        self.upstream.fail = False
        self.upstream.respond = None
        self.service = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Gateway)
        self.service.token = "local-test-token"
        self.service.keys = {"extract": "extract-test-key", "replace": "replace-test-key"}
        self.service.base_url = "http://127.0.0.1:" + str(self.upstream.server_port) + "/v1"
        self.service.transport_route = "direct_https"
        self.origin_patch = patch("effective_execution_config._approved_origin", return_value="https://sub2.jubaohuyuxlb.com")
        self.origin_patch.start()
        self.service.opener = urllib.request.build_opener(gateway.NoRedirect())
        self.service.admission = gateway.AccountAdmission()
        self.records = []
        self.record_condition = threading.Condition()

        def record(event, values):
            with self.record_condition:
                self.records.append((event, deepcopy(values)))
                self.record_condition.notify_all()

        self.log_patch = patch.object(gateway, "log_record", side_effect=record)
        self.log_patch.start()
        self.threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (self.upstream, self.service)]
        for thread in self.threads:
            thread.start()

    def tearDown(self):
        for server in (self.service, self.upstream):
            server.shutdown(); server.server_close()
        for thread in self.threads:
            thread.join(timeout=2)
        self.log_patch.stop()
        self.origin_patch.stop()

    def request(self, route, auth="local-test-token", model="gpt-6.1-sol", payload=None):
        req = urllib.request.Request("http://127.0.0.1:" + str(self.service.server_port) + route,
                                     json.dumps(payload or {"model": model, "input": "test", "reasoning": {"effort": "max"}}).encode(),
                                     {"Authorization": "Bearer " + auth, "Content-Type": "application/json"})
        try:
            response = urllib.request.urlopen(req, timeout=3)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()

    def wait_records(self, event, count=1):
        def matching():
            return [values for label, values in self.records
                    if label == "request_metric" and values.get("event") == event]
        with self.record_condition:
            self.assertTrue(self.record_condition.wait_for(lambda: len(matching()) >= count, timeout=3),
                            f"missing {event} metrics")
            return deepcopy(matching())

    def test_modes_inject_distinct_credentials_and_preserve_stream(self):
        for mode in ("extract", "replace"):
            code, data = self.request("/" + mode + "/v1/responses")
            self.assertEqual(200, code)
            self.assertIn(b"response.completed", data)
        self.assertEqual([("/v1/responses", "Bearer extract-test-key"), ("/v1/responses", "Bearer replace-test-key")], self.upstream.received)

    def test_null_content_items_are_safe_for_transport_metrics(self):
        payload = {"model": "gpt-6.1-sol", "input": [{"role": "user", "content": None}], "reasoning": {"effort": "max"}}
        code, _ = self.request("/extract/v1/responses", payload=payload)
        self.assertEqual(200, code)
        request = next(values for event, values in self.records
                       if event == "request" and values.get("mode") == "extract")
        self.assertEqual(0, request["imageItems"])

    def test_rejected_auth_paths_and_model_never_reach_provider(self):
        self.assertEqual(401, self.request("/extract/v1/responses", auth="wrong")[0])
        self.assertEqual(404, self.request("/extract/v1/files")[0])
        self.assertEqual(422, self.request("/extract/v1/responses", model="other")[0])
        self.assertEqual([], self.upstream.received)
        ends = self.wait_records("end", 3)
        self.assertEqual([401, 404, 422], [row["status"] for row in ends])
        self.assertTrue(all(row["outcome"] == "rejected" and row["upstreamStatus"] is None for row in ends))

    def test_errors_do_not_relay_sensitive_provider_content(self):
        self.upstream.fail = True
        code, data = self.request("/extract/v1/responses")
        self.assertEqual(403, code)
        self.assertNotIn(b"private-provider-key", data)

    def test_error_diagnostics_never_log_provider_error_body_or_credentials(self):
        self.upstream.fail = True
        code, _ = self.request("/extract/v1/responses")
        self.assertEqual(403, code)
        end = self.wait_records("end")[0]
        logs = json.dumps(self.records)
        self.assertNotIn("private-provider-key", logs)
        self.assertNotIn("sk-provider-secret", logs)
        self.assertEqual("upstream_http_error", end["outcome"])
        self.assertEqual(403, end["upstreamStatus"])
        self.assertEqual(403, end["status"])
        self.assertIsNone(end["firstBodyByteMs"])
        self.assertEqual(0, end["upstreamBodyBytes"])
        diagnostic = next(values for label, values in self.records if label == "upstream_error")
        self.assertEqual(end["requestId"], diagnostic["requestId"])

    def test_compaction_uses_same_scoped_provider(self):
        self.assertEqual(200, self.request("/replace/v1/responses/compact")[0])
        self.assertEqual([("/v1/responses/compact", "Bearer replace-test-key")], self.upstream.received)

    def test_sol_max_reaches_both_modes_and_compaction(self):
        payload = {"model": "gpt-6.1-sol", "input": "test", "reasoning": {"effort": "max"}}
        forwarded = {**payload, "reasoning": {"effort": "max"}}
        for mode, endpoint in (("extract", "responses"), ("replace", "responses"),
                               ("replace", "responses/compact")):
            with self.subTest(mode=mode, endpoint=endpoint):
                self.assertEqual(200, self.request(f"/{mode}/v1/{endpoint}", payload=payload)[0])
                self.assertEqual(forwarded, json.loads(self.upstream.bodies[-1]))
                self.assertEqual((f"/v1/{endpoint}", f"Bearer {mode}-test-key"), self.upstream.received[-1])

    def test_gateway_rejects_wrong_gpt_roles_and_retired_gemini_text_routes(self):
        for model in ("gpt-6-astra", "gemini-3.1-pro-low"):
            self.assertEqual(422, self.request("/extract/v1/responses", model=model)[0])
        for effort in ("ultra", "high", None, True, {"content": "PRIVATE-EFFORT"}):
            payload = {"model": "gpt-6.1-sol", "input": "test", "reasoning": {"effort": effort}}
            self.assertEqual(422, self.request("/extract/v1/responses", payload=payload)[0])
        self.assertEqual(404, self.request("/native_video/v1beta/models/gemini-3.1-pro-low:generateContent")[0])
        for route in ("native_text/extract", "native_text/replace"):
            self.assertEqual(404, self.request(f"/{route}/v1beta/models/gemini-3.1-pro-low:generateContent")[0])
        self.assertEqual([], self.upstream.received)
        self.assertEqual(0, self.service.admission.reserved)

    def test_schema_types_are_inferred_for_strict_provider(self):
        body = json.dumps({
            "model": "gpt-6.1-sol", "input": "test", "reasoning": {"effort": "max"},
            "text": {"format": {"type": "json_schema", "name": "codex_output_schema",
                                  "schema": {"type": "object", "properties": {
                                      "kind": {"enum": ["episode_body"]},
                                      "items": {"type": "array", "items": {"enum": [1]}}
                                  }}}}
        }).encode()
        req = urllib.request.Request(
            "http://127.0.0.1:" + str(self.service.server_port) + "/extract/v1/responses",
            body, {"Authorization": "Bearer local-test-token", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3):
            pass
        forwarded = json.loads(self.upstream.bodies[-1])
        schema = forwarded["text"]["format"]["schema"]
        self.assertEqual("string", schema["properties"]["kind"]["type"])
        self.assertEqual("array", schema["properties"]["items"]["type"])
        self.assertEqual("integer", schema["properties"]["items"]["items"]["type"])

    def test_success_records_transport_phases_and_exact_byte_counts_without_content(self):
        payload = {"model": "gpt-6.1-sol", "input": "PRIVATE-PROMPT", "stream": True,
                   "reasoning": {"effort": "max"}}
        code, data = self.request("/extract/v1/responses", payload=payload)
        self.assertEqual(200, code)
        self.assertEqual(payload, json.loads(self.upstream.bodies[0]))
        end = self.wait_records("end")[0]
        starts = self.wait_records("start")
        self.assertEqual([end["requestId"]], [item["requestId"] for item in starts])
        self.assertEqual("extract", end["mode"])
        self.assertEqual("transport_complete", end["outcome"])
        self.assertEqual(len(json.dumps(payload).encode()), end["inputBytes"])
        self.assertEqual(len(self.upstream.bodies[0]), end["upstreamRequestBytes"])
        self.assertEqual(len(data), end["upstreamBodyBytes"])
        self.assertEqual(len(data), end["outputBytes"])
        self.assertTrue(end["responseHeadersSent"])
        self.assertGreaterEqual(end["firstBodyByteMs"], end["upstreamHeadersMs"])
        self.assertGreaterEqual(end["elapsedMs"], end["upstreamStartMs"] + end["firstBodyByteMs"] - 0.01)
        self.assertEqual(["start", "queue_entered", "admitted", "upstream_headers", "upstream_first_byte", "end"],
                         [value["event"] for label, value in self.records if label == "request_metric"])
        logs = json.dumps(self.records)
        for secret in ("PRIVATE-PROMPT", "response.completed", "local-test-token", "extract-test-key"):
            self.assertNotIn(secret, logs)
        self.assertNotIn("firstToken", logs)

    def test_stream_first_chunk_is_forwarded_before_the_upstream_finishes(self):
        header_gate, tail_gate, first_received = threading.Event(), threading.Event(), threading.Event()
        first, last = b"PRIVATE-FIRST-CHUNK", b"PRIVATE-LAST-CHUNK"
        self.addCleanup(header_gate.set)
        self.addCleanup(tail_gate.set)

        def respond(handler):
            if not header_gate.wait(3):
                return
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(first) + len(last)))
            handler.end_headers()
            handler.wfile.write(first)
            handler.wfile.flush()
            if tail_gate.wait(3):
                handler.wfile.write(last)

        def consume():
            req = urllib.request.Request("http://127.0.0.1:" + str(self.service.server_port) + "/extract/v1/responses",
                b'{"model":"gpt-6.1-sol","reasoning":{"effort":"max"}}', {"Authorization": "Bearer local-test-token"})
            with urllib.request.urlopen(req, timeout=3) as response:
                chunk = response.read1(len(first))
                self.assertEqual(first, chunk)
                first_received.set()
                return chunk + response.read()

        self.upstream.respond = respond
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(consume)
            start = self.wait_records("start")[0]
            self.assertIsNone(start["firstBodyByteMs"])
            self.assertEqual([], [v for k, v in self.records if k == "request_metric" and v["event"] == "upstream_headers"])
            header_gate.set()
            self.assertTrue(first_received.wait(3))
            self.assertFalse(future.done())
            self.assertEqual([], [v for k, v in self.records if k == "request_metric" and v["event"] == "end"])
            tail_gate.set()
            self.assertEqual(first + last, future.result(timeout=3))
        end = self.wait_records("end")[0]
        self.assertEqual(len(first + last), end["outputBytes"])
        self.assertEqual(1, len(self.wait_records("upstream_first_byte")))
        self.assertNotIn("PRIVATE-FIRST", json.dumps(self.records))

    def test_transport_failure_before_headers_is_distinct_from_a_completed_response(self):
        with patch.object(self.service.opener, "open", side_effect=urllib.error.URLError("PRIVATE-ERROR-MESSAGE")):
            code, data = self.request("/replace/v1/responses")
        self.assertEqual(502, code)
        self.assertIn(b"Model provider unavailable", data)
        end = self.wait_records("end")[0]
        self.assertEqual("upstream_transport_error", end["outcome"])
        self.assertEqual("URLError", end["errorType"])
        self.assertIsNone(end["upstreamStatus"])
        self.assertIsNone(end["upstreamHeadersMs"])
        self.assertIsNone(end["firstBodyByteMs"])
        self.assertEqual(502, end["status"])
        self.assertNotIn("PRIVATE-ERROR-MESSAGE", json.dumps(self.records))

    def test_200_headers_and_a_truncated_body_are_not_logged_as_transport_complete(self):
        def respond(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b"partial")
            handler.close_connection = True

        self.upstream.respond = respond
        code, data = self.request("/extract/v1/responses")
        self.assertEqual((200, b"partial"), (code, data))
        end = self.wait_records("end")[0]
        self.assertTrue(end["responseHeadersSent"])
        self.assertEqual(200, end["status"])
        self.assertEqual("upstream_incomplete", end["outcome"])
        self.assertEqual(7, end["upstreamBodyBytes"])
        self.assertEqual(7, end["outputBytes"])

    def test_exception_after_200_headers_preserves_partial_stream_and_records_failure(self):
        class BrokenStream:
            status = 200
            headers = {"Content-Type": "text/event-stream"}

            def __init__(self):
                self.reads = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read1(self, size):
                self.reads += 1
                if self.reads == 1:
                    return b"partial"
                raise OSError("PRIVATE-UPSTREAM-ERROR")

        with patch.object(self.service.opener, "open", return_value=BrokenStream()):
            code, data = self.request("/replace/v1/responses")
        self.assertEqual((200, b"partial"), (code, data))
        end = self.wait_records("end")[0]
        self.assertEqual("upstream_transport_error", end["outcome"])
        self.assertEqual("OSError", end["errorType"])
        self.assertTrue(end["responseHeadersSent"])
        self.assertEqual(200, end["status"])
        self.assertEqual(7, end["outputBytes"])
        self.assertNotIn("PRIVATE-UPSTREAM-ERROR", json.dumps(self.records))

    def test_client_cancellation_interrupts_idle_upstream_and_is_not_a_success(self):
        upstream_closed = threading.Event()

        def respond(handler):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.flush()
            handler.connection.settimeout(3)
            try:
                if handler.connection.recv(1) == b"":
                    upstream_closed.set()
            except (OSError, TimeoutError):
                pass

        self.upstream.respond = respond
        client = socket.create_connection(("127.0.0.1", self.service.server_port), timeout=3)
        body = b'{"model":"gpt-6.1-sol","reasoning":{"effort":"max"}}'
        client.sendall(b"POST /extract/v1/responses HTTP/1.1\r\nHost: localhost\r\n"
                       b"Authorization: Bearer local-test-token\r\nContent-Length: " + str(len(body)).encode()
                       + b"\r\n\r\n" + body)
        received = b""
        while b"\r\n\r\n" not in received:
            received += client.recv(4096)
        client.shutdown(socket.SHUT_RDWR)
        client.close()
        self.assertTrue(upstream_closed.wait(3))
        end = self.wait_records("end")[0]
        self.assertEqual("client_cancelled", end["outcome"])
        self.assertEqual(200, end["upstreamStatus"])
        self.assertIsNone(end["firstBodyByteMs"])
        self.assertEqual(0, end["upstreamBodyBytes"])
        self.assertEqual(0, end["outputBytes"])

    def test_concurrent_requests_have_unique_ids_and_consistent_scoped_logs(self):
        modes = ["extract", "replace", "extract", "replace"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda mode: self.request("/" + mode + "/v1/responses"), modes))
        self.assertTrue(all(code == 200 for code, _ in results))
        ends = self.wait_records("end", 4)
        self.assertEqual(4, len({row["requestId"] for row in ends}))
        for end in ends:
            group = [(event, values) for event, values in self.records if values["requestId"] == end["requestId"]]
            self.assertEqual(["start", "queue_entered", "admitted", "upstream_headers", "upstream_first_byte", "end"],
                             [values["event"] for event, values in group if event == "request_metric"])
            self.assertEqual({end["mode"]}, {values["mode"] for _, values in group})

    def test_untrusted_metadata_values_cannot_become_log_content(self):
        payload = {"model": "gpt-6.1-sol", "input": "PRIVATE-PROMPT", "stream": "PRIVATE-STREAM-VALUE",
                   "reasoning": {"effort": {"content": "PRIVATE-EFFORT-VALUE"}}}
        self.assertEqual(422, self.request("/extract/v1/responses", payload=payload)[0])
        self.wait_records("end")
        self.assertNotIn("PRIVATE-", json.dumps(self.records))
        self.assertEqual([], self.upstream.received)
        self.assertEqual([], [values for event, values in self.records if event == "request"])

    def open_raw(self, mode="extract"):
        client = socket.create_connection(("127.0.0.1", self.service.server_port), timeout=3)
        self.addCleanup(client.close)
        body = b'{"model":"gpt-6.1-sol","reasoning":{"effort":"max"}}'
        client.sendall(b"POST /" + mode.encode() + b"/v1/responses HTTP/1.1\r\nHost: localhost\r\n"
                       b"Authorization: Bearer local-test-token\r\nContent-Length: " + str(len(body)).encode()
                       + b"\r\n\r\n" + body)
        return client

    def test_queued_disconnect_never_sends_an_upstream_request(self):
        self.service.admission = gateway.AccountAdmission(capacity=1)
        provider_wait = threading.Event()
        self.addCleanup(provider_wait.set)

        def respond(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "2")
            handler.end_headers()
            handler.wfile.flush()
            if provider_wait.wait(3):
                try:
                    handler.wfile.write(b"OK")
                except OSError:
                    pass

        self.upstream.respond = respond
        active = self.open_raw()
        self.wait_records("upstream_headers")
        queued = self.open_raw("replace")
        self.wait_records("queue_entered", 2)
        queued.shutdown(socket.SHUT_RDWR)
        queued.close()
        end = self.wait_records("end")[0]
        self.assertEqual("cancelled_while_queued", end["admissionOutcome"])
        self.assertIsNone(end["upstreamStartMs"])
        self.assertEqual(1, len(self.upstream.received))
        self.assertEqual(1, self.service.admission.in_flight)
        provider_wait.set()
        while active.recv(4096):
            pass
        self.wait_records("end", 2)
        self.assertEqual((0, 0), (self.service.admission.in_flight, self.service.admission.reserved))

    def test_disconnect_before_upstream_headers_holds_permit_until_response_is_closed(self):
        self.service.admission = gateway.AccountAdmission(capacity=1)
        provider_entered, provider_release = threading.Event(), threading.Event()
        self.addCleanup(provider_release.set)

        def respond(handler):
            provider_entered.set()
            if provider_release.wait(3):
                handler.send_response(200)
                handler.send_header("Content-Length", "0")
                handler.end_headers()

        self.upstream.respond = respond
        client = self.open_raw()
        self.assertTrue(provider_entered.wait(3))
        client.shutdown(socket.SHUT_RDWR)
        client.close()
        self.assertEqual(1, self.service.admission.in_flight)
        self.assertEqual([], [v for k, v in self.records if k == "request_metric" and v["event"] == "end"])
        provider_release.set()
        end = self.wait_records("end")[0]
        self.assertEqual("client_cancelled", end["outcome"])
        self.assertEqual(0, self.service.admission.in_flight)
        self.assertEqual(1, len(self.upstream.received))

    def test_queue_timeout_and_provider_failure_release_without_hidden_retry(self):
        self.service.admission = gateway.AccountAdmission(capacity=1, timeout=0.02)
        held = self.service.admission.reserve(1)
        self.service.admission.enqueue(held, "extract")
        self.service.admission.acquire(held, lambda: False)
        try:
            self.assertEqual(503, self.request("/replace/v1/responses")[0])
            self.assertEqual([], self.upstream.received)
            self.assertEqual("queue_timeout", self.wait_records("end")[0]["admissionOutcome"])
        finally:
            self.service.admission.release(held)
        self.upstream.fail = True
        self.assertEqual(403, self.request("/extract/v1/responses")[0])
        self.wait_records("end", 2)
        self.assertEqual(1, len(self.upstream.received))
        self.assertEqual((0, 0, 0), (self.service.admission.in_flight,
                         self.service.admission.reserved, self.service.admission.reserved_bytes))

    def test_compact_and_both_modes_share_two_real_upstream_slots(self):
        provider_release = threading.Event()
        self.addCleanup(provider_release.set)

        def respond(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "2")
            handler.end_headers()
            handler.wfile.flush()
            if provider_release.wait(3):
                handler.wfile.write(b"OK")

        self.upstream.respond = respond
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.request, "/extract/v1/responses")
            second = pool.submit(self.request, "/replace/v1/responses")
            try:
                self.wait_records("upstream_headers", 2)
                third = pool.submit(self.request, "/extract/v1/responses/compact")
                self.wait_records("queue_entered", 3)
                self.assertEqual(2, len(self.upstream.received))
                self.assertEqual(2, self.service.admission.in_flight)
            finally:
                provider_release.set()
            for future in (first, second, third):
                self.assertEqual((200, b"OK"), future.result(timeout=3))
        self.wait_records("end", 3)
        self.assertEqual((0, 0, 0), (self.service.admission.in_flight,
                         self.service.admission.reserved, self.service.admission.reserved_bytes))


if __name__ == "__main__":
    unittest.main()
