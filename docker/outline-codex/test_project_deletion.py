"""Project deletion contracts using real temporary files and local authenticated HTTP."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_store import RunStore, RunnerError, digest, normalize_request
from server import RunManager, make_server


def make_request(source, job_id="job1", revision=0, fingerprint="a" * 64):
    for name in ("template.xlsx", "episode.mp4"):
        (source / name).write_bytes(name.encode())
    return normalize_request({
        "jobId": job_id, "workerToken": "worker1", "revision": revision,
        "inputFingerprint": fingerprint, "kind": "original", "title": "测试剧",
        "input": {"template": {"path": "template.xlsx", "sha256": "b" * 64},
                  "expectedEpisodes": [1],
                  "videos": [{"episode": 1, "path": "episode.mp4", "sha256": "c" * 64}]},
    }, source)


def finished(store, request, status="completed"):
    state, _ = store.create(request)
    store.update(state["runId"], lambda value: value.update(status=status, quiescent=True, process=None))
    directory = store.directory(state["runId"])
    (directory / "work" / "frames").mkdir(parents=True)
    (directory / "work" / "frames" / "frame.png").write_bytes(b"private image")
    (directory / "checkpoints").mkdir()
    (directory / "checkpoints" / "draft.json").write_text('{"content":"private draft"}')
    return directory


class ProjectDeletionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.store = RunStore(self.root / "runs")
        self.request = make_request(self.source)

    def assert_deleted(self, action):
        with self.assertRaises(RunnerError) as caught:
            action()
        self.assertEqual((caught.exception.code, caught.exception.http_status), ("JOB_DELETED", 410))

    def test_all_revisions_and_fingerprints_are_removed_but_other_job_and_sources_remain(self):
        directories = [finished(self.store, self.request)]
        directories += [finished(self.store, dict(self.request, revision=1), "needs_review"),
                        finished(self.store, dict(self.request, revision=1, inputFingerprint="d" * 64), "stopped")]
        other = finished(self.store, dict(self.request, jobId="unrelated"), "failed")
        self.assertEqual(self.store.delete_job("job1"), {"jobId": "job1", "deleted": True})
        for directory in directories:
            self.assertFalse(directory.exists())
        self.assertTrue((other / "work" / "frames" / "frame.png").is_file())
        self.assertEqual((self.source / "episode.mp4").read_bytes(), b"episode.mp4")
        marker = self.store.root / "deleted-jobs" / "job1.json"
        record = json.loads(marker.read_text())
        self.assertEqual(set(record), {"jobId", "deletedAt"})
        self.assertLess(marker.stat().st_size, 200)
        reopened = RunStore(self.store.root)
        for revision in (0, 1, 999):
            late = dict(self.request, revision=revision)
            self.assert_deleted(lambda: reopened.create(late))
            self.assert_deleted(lambda: reopened.stop_by_input(late))
        self.assertEqual(reopened.delete_job("job1"), {"jobId": "job1", "deleted": True})
        self.assertEqual(json.loads(marker.read_text()), record)
        self.assertEqual(len(reopened.all()), 1)

    def test_delete_before_any_create_is_durable_and_idempotent(self):
        self.store.delete_job("never_started")
        reopened = RunStore(self.store.root)
        self.assertEqual(reopened.delete_job("never_started"), {"jobId": "never_started", "deleted": True})
        self.assert_deleted(lambda: reopened.create(dict(self.request, jobId="never_started")))
        self.assert_deleted(lambda: reopened.stop_by_input(dict(self.request, jobId="never_started")))
        self.assertEqual(reopened.all(), [])

    def test_job_named_state_does_not_turn_deletion_marker_into_a_run_on_restart(self):
        self.store.delete_job("state")
        self.assertEqual(RunStore(self.store.root).all(), [])
        manager = RunManager(self.store.root, self.source)
        self.addCleanup(manager.shutdown)
        self.assertEqual(manager.delete_job("state"), {"jobId": "state", "deleted": True})

    def test_any_unfinished_revision_refuses_deletion_without_partial_cleanup_or_marker(self):
        for changes in ({"status": "queued"}, {"status": "running"}, {"status": "stopping"},
                        {"status": "recoverable"}, {"quiescent": False}, {"process": {"pid": 123}}):
            with self.subTest(changes=changes):
                store = RunStore(self.root / ("case-" + digest(changes)))
                old = finished(store, self.request)
                latest = finished(store, dict(self.request, revision=1))
                store.update(latest.name, lambda state: state.update(changes))
                before = (latest / "state.json").read_bytes()
                with self.assertRaises(RunnerError) as caught:
                    store.delete_job("job1")
                self.assertEqual((caught.exception.code, caught.exception.http_status), ("RUN_NOT_QUIESCENT", 409))
                self.assertTrue((old / "work" / "frames" / "frame.png").is_file())
                self.assertEqual((latest / "state.json").read_bytes(), before)
                self.assertFalse((store.root / "deleted-jobs" / "job1.json").exists())

    def test_interrupted_cleanup_keeps_fence_and_retries_even_after_identity_files_removed(self):
        directory = finished(self.store, self.request)
        real_rmtree = shutil.rmtree

        def partial_cleanup(path):
            marker = self.store.root / "deleted-jobs" / "job1.json"
            self.assertIn(directory.name, json.loads(marker.read_text())["pendingRunIds"])
            (path / "state.json").unlink()
            (path / "request.json").unlink()
            raise OSError("simulated interrupted directory removal")

        with patch("run_store.shutil.rmtree", side_effect=partial_cleanup):
            with self.assertRaises(OSError):
                self.store.delete_job("job1")
        reopened = RunStore(self.store.root)
        self.assertTrue((directory / "work" / "frames" / "frame.png").exists())
        self.assert_deleted(lambda: reopened.create(self.request))
        self.assert_deleted(lambda: reopened.stop_by_input(self.request))
        with patch("run_store.shutil.rmtree", wraps=real_rmtree) as removed:
            reopened.delete_job("job1")
        removed.assert_called_once_with(directory)
        self.assertFalse(directory.exists())
        self.assertNotIn("pendingRunIds", json.loads((self.store.root / "deleted-jobs" / "job1.json").read_text()))

    def test_request_only_admission_left_by_crash_is_cleaned(self):
        run_id = digest(["job1", 0, "a" * 64])[:32]
        directory = self.store.directory(run_id)
        directory.mkdir()
        (directory / "request.json").write_text(json.dumps(self.request))
        self.store.delete_job("job1")
        self.assertFalse(directory.exists())

    def test_pending_deletion_fences_late_state_writes_before_retry_finishes_cleanup(self):
        directory = finished(self.store, self.request)
        before = (directory / "state.json").read_bytes()
        with patch("run_store.shutil.rmtree", side_effect=OSError("temporarily unavailable")):
            with self.assertRaises(OSError):
                self.store.delete_job("job1")
        self.assert_deleted(lambda: self.store.update(directory.name, lambda state: state.update(status="queued")))
        self.assertEqual((directory / "state.json").read_bytes(), before)
        self.store.delete_job("job1")
        self.assertFalse(directory.exists())

    def test_concurrent_store_cannot_create_during_directory_cleanup(self):
        finished(self.store, self.request)
        entered, release = threading.Event(), threading.Event()
        real_rmtree = shutil.rmtree
        failures = []

        def paused_remove(path):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test cleanup was not released")
            real_rmtree(path)

        def delete():
            try:
                self.store.delete_job("job1")
            except BaseException as error:
                failures.append(error)

        def late_create():
            try:
                RunStore(self.store.root).create(dict(self.request, revision=2))
            except RunnerError as error:
                failures.append(error)

        with patch("run_store.shutil.rmtree", side_effect=paused_remove):
            deletion = threading.Thread(target=delete)
            creation = None
            deletion.start()
            try:
                self.assertTrue(entered.wait(2))
                creation = threading.Thread(target=late_create)
                creation.start()
            finally:
                release.set()
                deletion.join(3)
            if creation is not None:
                creation.join(3)
        self.assertFalse(deletion.is_alive())
        self.assertIsNotNone(creation)
        self.assertFalse(creation.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], RunnerError)
        self.assertEqual(failures[0].code, "JOB_DELETED")
        self.assertEqual(self.store.all(), [])

    def test_invalid_job_ids_cannot_escape_marker_directory(self):
        for job_id in ("../outside", "/tmp/outside", "a/b", "", "x" * 65, None):
            with self.subTest(job_id=job_id), self.assertRaises(RunnerError):
                self.store.delete_job(job_id)
        self.assertFalse((self.store.root / "deleted-jobs").exists())


class ProjectDeletionHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.request = make_request(self.source)
        self.entered = threading.Event()

        class NoModelClient:
            def __init__(self, context):
                pass

            def start(self):
                pass

            def cancel(self):
                return True

            def close(self):
                return True

        def waiting(context, client):
            self.entered.set()
            while True:
                context.require_active()
                time.sleep(.01)

        self.manager = RunManager(self.root / "runs", self.source, waiting, NoModelClient)
        self.addCleanup(self.manager.shutdown)
        self.http = make_server(self.manager, "test-token", ("127.0.0.1", 0))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.base = f"http://127.0.0.1:{self.http.server_port}"

    def call(self, path, method="GET", body=None, token="test-token"):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.base + path, method=method, headers=headers,
                          data=None if body is None else json.dumps(body).encode())
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_deletion_requires_auth_and_delete_method_and_preserves_single_run_api(self):
        directory = finished(self.manager.store, self.request)
        for token in (None, "wrong"):
            self.assertEqual(self.call("/v1/jobs/job1", "DELETE", token=token)[0], 401)
        self.assertEqual(self.call("/v1/jobs/job1")[0], 404)
        self.assertTrue(directory.exists())
        status, result = self.call(f"/v1/runs/{directory.name}/delete", "DELETE")
        self.assertEqual((status, result), (200, {"runId": directory.name, "deleted": True}))
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE"), (200, {"jobId": "job1", "deleted": True}))
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE")[0], 200)

    def test_manager_rejects_retained_execution_control_even_if_state_claims_quiescence(self):
        directory = finished(self.manager.store, self.request)
        self.manager._controls[directory.name] = object()
        try:
            self.assertEqual(self.call("/v1/jobs/job1", "DELETE")[0], 409)
            self.assertTrue(directory.exists())
            self.assertFalse((self.manager.store.root / "deleted-jobs" / "job1.json").exists())
        finally:
            self.manager._controls.pop(directory.name)
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE")[0], 200)

    def test_http_refuses_active_then_deletes_all_and_rejects_late_create_and_stop(self):
        older = finished(self.manager.store, dict(self.request, revision=1))
        status, state = self.call("/v1/runs", "POST", self.request)
        self.assertEqual(status, 201)
        self.assertTrue(self.entered.wait(2))
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE")[0], 409)
        self.assertTrue(older.exists())
        self.assertFalse((self.manager.store.root / "deleted-jobs" / "job1.json").exists())
        self.assertEqual(self.call("/v1/runs/stop-by-input", "POST", self.request)[0], 202)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if self.manager.store.get(state["runId"])["quiescent"]:
                break
            time.sleep(.01)
        self.assertTrue(self.manager.store.get(state["runId"])["quiescent"])
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE"), (200, {"jobId": "job1", "deleted": True}))
        self.assertFalse(older.exists())
        self.assertEqual(self.manager.store.all(), [])
        # Project deletion also removes uploads. A late create must still report
        # its durable deletion instead of trying to re-admit missing sources.
        shutil.rmtree(self.source)
        late = dict(self.request, revision=2)
        for path in ("/v1/runs", "/v1/runs/stop-by-input"):
            status, result = self.call(path, "POST", late)
            self.assertEqual((status, result["error"]["code"]), (410, "JOB_DELETED"))
        self.assertEqual(self.call("/v1/jobs/job1", "DELETE")[0], 200)
        self.assertEqual(self.manager.store.all(), [])


if __name__ == "__main__":
    unittest.main()
