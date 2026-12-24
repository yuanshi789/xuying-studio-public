"""A review keeps its source context, but every round keeps its own verdict."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_rpc import CodexClient
from run_store import RunCancelled, RunnerError
import test_rpc as rpc_fixtures
import test_workflow as workflow_fixtures
import validation as v
from workflow import Workflow


class ReviewThreadReuseRPCTests(unittest.TestCase):
    setUp = rpc_fixtures.RPCTest.setUp
    client = rpc_fixtures.RPCTest.client

    def setUp(self):
        rpc_fixtures.RPCTest.setUp(self)
        self.context.client_scope = "review-1-0-0"
        script = Path(self.command[-1])
        script.write_text(script.read_text().replace(
            "'text': '{\"answer\":42}'",
            "'text': json.dumps({'prompt': event['params']['input'][0]['text']})"))

    def test_next_round_shares_thread_but_never_copies_result_cache_or_tool_audit(self):
        client = self.client()
        client.start()
        old_prompt = "review body digest=old; all fields; issue=wrong identity"
        new_prompt = "review body digest=new; all fields; resolve wrong identity"
        self.assertEqual({"prompt": old_prompt}, client.ask(old_prompt, session="review-1-0-0"))
        first = self.context.session("review-1-0-0")

        self.assertTrue(client.reuse_review_thread("review-1-0-1", "review-1-0-0"))
        before = self.context.session("review-1-0-1")
        self.assertEqual({"threadId", "clientScope", "previousReviewSession"}, set(before))
        self.assertNotIn("result", before)
        self.assertNotIn("requestHash", before)
        self.assertEqual({"prompt": new_prompt}, client.ask(new_prompt, session="review-1-0-1"))
        second = self.context.session("review-1-0-1")
        self.assertEqual(2, self.context.calls)
        self.assertEqual(first["threadId"], second["threadId"])
        self.assertNotEqual(first["turnId"], second["turnId"])
        self.assertNotEqual(first["requestHash"], second["requestHash"])
        self.assertEqual(first, self.context.session("review-1-0-0"))
        self.assertTrue(second["toolActivity"])
        self.assertTrue(all(row["turnId"] == second["turnId"] for row in second["toolActivity"]))
        self.assertEqual({"prompt": new_prompt}, client.ask(new_prompt, session="review-1-0-1"))
        self.assertEqual(2, self.context.calls)
        # Even a repeated round name must execute a new turn for a changed
        # draft/input instead of returning that round's earlier verdict.
        self.assertEqual({"prompt": new_prompt + " changed again"},
                         client.ask(new_prompt + " changed again", session="review-1-0-1"))
        self.assertEqual(3, self.context.calls)

    def test_resumed_client_continues_the_saved_review_thread_with_a_new_round(self):
        first = self.client()
        first.start()
        first.ask("first body", session="review-1-0-0")
        saved = self.context.session("review-1-0-0")
        first.close()
        resumed = self.client()
        resumed.start()
        self.assertTrue(resumed.reuse_review_thread("review-1-0-1", "review-1-0-0"))
        with patch.object(resumed.rpc, "request", wraps=resumed.rpc.request) as request:
            self.assertEqual({"prompt": "revised body"}, resumed.ask("revised body", session="review-1-0-1"))
        methods = [call.args[0] for call in request.call_args_list]
        self.assertIn("thread/resume", methods)
        self.assertNotIn("thread/start", methods)
        self.assertEqual(saved, self.context.session("review-1-0-0"))
        self.assertEqual(saved["threadId"], self.context.session("review-1-0-1")["threadId"])

    def test_reuse_rejects_author_other_episode_other_scope_and_unfinished_source(self):
        client = self.client()
        for source in ("writer", "review-2-0-0", "review-1-1-0", "review-1-0-2"):
            with self.subTest(source=source), self.assertRaises(RunnerError):
                client.reuse_review_thread("review-1-0-1", source)
        for source in ({"status": "completed", "threadId": "author", "clientScope": "primary"},
                       {"status": "running", "threadId": "review", "clientScope": client.scope},
                       {"status": "failed", "threadId": "review", "clientScope": client.scope}):
            self.context.save_session("review-1-0-0", source)
            self.assertFalse(client.reuse_review_thread("review-1-0-1", "review-1-0-0"))
            self.assertEqual({}, self.context.session("review-1-0-1"))
        self.context.cancel_event.set()
        with self.assertRaises(RunCancelled):
            client.reuse_review_thread("review-1-0-1", "review-1-0-0")


class ReviewThreadReuseWorkflowTests(unittest.TestCase):
    setUp = workflow_fixtures.WorkflowTests.setUp
    tearDown = workflow_fixtures.WorkflowTests.tearDown

    def test_recheck_keeps_current_body_all_old_issues_and_separate_validated_checkpoints(self):
        workflow = Workflow(self.ctx, self.client)
        old = {"episode": 1, "summary": "甲" * 50, "synopsis": "乙" * 200, "content": "丙" * 500}
        current = {**old, "content": "丁" * 500}
        prior_issues = [{"field": "content", "code": "attribution", "quote": old["content"],
                         "detail": "需要核销的原问题", "references": [workflow_fixtures.ref(self.frame)]}]
        reuse = []
        self.client.reuse_review_thread = lambda session, previous: reuse.append((session, previous))
        workflow.prepare()
        first, _, first_session = workflow.review_body(old, "0-0")
        second, issues, second_session = workflow.review_body(current, "0-1", previous_issues=prior_issues)
        self.assertEqual([], issues)
        self.assertEqual([("review-1-0-1", "review-1-0-0")], reuse)
        prompts = dict(self.client.calls)
        recheck = prompts[second_session]
        binding = json.JSONDecoder().raw_decode(recheck.split("本轮审查绑定：", 1)[1])[0]
        self.assertEqual({"episode": 1, "round": "0-1", "bodySha256": v.digest(current)}, binding)
        self.assertEqual(current, json.JSONDecoder().raw_decode(recheck.split("当前待审稿：", 1)[1])[0])
        self.assertEqual(prior_issues, json.JSONDecoder().raw_decode(
            recheck.split("前轮待核销问题（历史审查定位，不能代替本轮原始证据）：", 1)[1])[0])
        self.assertIn("summary、synopsis、content全部字段", recheck)
        checkpoints = [row for key, row in self.ctx.checkpoints.items() if key.startswith("model-")]
        self.assertEqual({first_session, second_session}, {row["session"] for row in checkpoints})
        self.assertTrue(all(row["sha256"] == v.digest(row["response"]) for row in checkpoints))
        self.assertEqual({"summary", "synopsis", "content"}, {row["field"] for row in second["checks"]})
        # Reusing the same reviewer cannot make a fabricated source pass.
        original_ask = self.client.ask
        def invalid_reference(*args, **kwargs):
            result = original_ask(*args, **kwargs)
            for check in result["checks"]:
                check["references"][0]["sha256"] = "0" * 64
            return result
        with patch.object(self.client, "ask", side_effect=invalid_reference):
            from workflow import WorkflowBlocked
            with self.assertRaises(WorkflowBlocked):
                workflow.review_body({**current, "content": "戊" * 500}, "0-2", previous_issues=prior_issues)


if __name__ == "__main__":
    unittest.main()
