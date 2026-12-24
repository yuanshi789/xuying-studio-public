"""Cross-batch names survive review overlap without promoting uncertain identities."""
import copy
import json
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autonomous_workflow import AutonomousWorkflow
import test_autonomous_workflow as autonomous_fixtures
import test_parallel_workflow as parallel_fixtures


IDENTITY_MARKER = "不得将unresolved升级为confirmed）："
AUTHOR_MARKER = "未确认身份不得提升为已确认）："


def value_after(prompt, marker):
    return json.JSONDecoder().raw_decode(prompt.split(marker, 1)[1])[0]


def person(name, status, reference):
    return {"name": name, "aliases": [name + "别称"], "description": name + "身份线索",
            "status": status, "references": [copy.deepcopy(reference)]}


class IdentityContinuityTests(unittest.TestCase):
    prefetch = autonomous_fixtures.AutonomousWorkflowTests.prefetch
    select_episodes = autonomous_fixtures.AutonomousWorkflowTests.select_episodes
    setUp = parallel_fixtures.ParallelWorkflowTests.setUp
    require_active = parallel_fixtures.ParallelWorkflowTests.require_active
    create_client = parallel_fixtures.ParallelWorkflowTests.create_client
    cancel_review_clients = parallel_fixtures.ParallelWorkflowTests.cancel_review_clients
    wait = parallel_fixtures.ParallelWorkflowTests.wait

    def test_next_batch_gets_confirmed_names_while_prior_reviews_are_pending(self):
        self.ctx.request["reviewConcurrency"] = 4
        prior_review_started = threading.Event()
        next_author_started = threading.Event()
        identity_prompts = []
        primary_ask = self.client.ask

        def ask(prompt, images, output_schema, session, timeout_seconds, frame_limit=None):
            kind = output_schema["properties"]["kind"]["const"]
            if kind == "identity_ledger_batch":
                episodes = value_after(prompt, "本批集号：")
                if min(episodes) > 2:
                    self.wait(prior_review_started)
                    identity_prompts.append(prompt)
            result = primary_ask(prompt, images, output_schema, session, timeout_seconds, frame_limit)
            if kind == "identity_ledger_batch":
                for row in result["episodes"]:
                    reference = row["scenes"][0]["references"][0]
                    row["names"] = [person(f"已确认人物{row['episode']}", "confirmed", reference),
                                    person(f"未确认人物{row['episode']}", "unresolved", reference)]
            return result

        def review(episode, client):
            if episode <= 2:
                prior_review_started.set()
                self.wait(next_author_started)

        def author(episodes, prompt, client):
            if episodes == [3, 4]:
                # Both preceding reviews are deliberately blocked. Names
                # must come from the compact identity continuity index, not
                # from an accidentally approved body or earlier author chat.
                self.assertEqual([], workflow.approved_prefix())
                previous = value_after(prompt, AUTHOR_MARKER)
                self.assertEqual(["已确认人物1", "已确认人物2"], [row["name"] for row in previous])
                self.assertTrue(all(set(row) == {"name", "aliases", "description"} for row in previous))
                self.assertNotIn("未确认人物", json.dumps(previous, ensure_ascii=False))
                self.assertEqual([], value_after(prompt, "最近已审前文："))
                next_author_started.set()

        self.client.ask = ask
        self.before_review, self.before_author = review, author
        workflow = AutonomousWorkflow(self.ctx, self.client)
        result = workflow.run()
        self.assertEqual("completed", result["status"], result["issues"])
        self.assertTrue(identity_prompts)
        history = value_after(identity_prompts[0], IDENTITY_MARKER)
        self.assertEqual(["已确认人物1", "已确认人物2"], [row["name"] for row in history["names"]])
        self.assertEqual([1, 2], [row["episode"] for row in history["recentEpisodes"]])
        self.assertNotIn("未确认人物", json.dumps(history["names"], ensure_ascii=False))
        self.assertEqual([1, 2, 3, 4], [row["episode"] for row in result["receipt"]["bodyPasses"]])

    def test_history_excludes_future_names_and_does_not_mutate_unresolved_status(self):
        workflow = AutonomousWorkflow(self.ctx, self.client)
        workflow.prepare()

        def ledger_row(episode, name, status):
            frame = self.frames[episode]
            reference = {key: frame[key] for key in ("kind", "file", "sha256", "episode", "timeSeconds")}
            reference.update(pointer="", quote="")
            return {"kind": "identity_ledger", "episode": episode,
                    "names": [person(name, status, reference)],
                    "scenes": [{"start": 0, "end": 60, "mode": "present", "speakers": [name],
                                "references": [reference]}], "unresolved": []}

        ledger = {"1": ledger_row(1, "前集已确认者", "confirmed"),
                  "2": ledger_row(2, "前集未确认者", "unresolved"),
                  "4": ledger_row(4, "未来集人物", "confirmed")}
        original_prior = copy.deepcopy(ledger)
        # The current batch has only episode 3. A pre-existing future ledger
        # must never be presented as prior identity or author continuity.
        workflow.identities([3], ledger)
        identity_prompt = next(prompt for session, prompt in self.client.calls if session == "identity-batch-3")
        identity_history = value_after(identity_prompt, IDENTITY_MARKER)
        self.assertEqual(["前集已确认者"], [row["name"] for row in identity_history["names"]])
        self.assertNotIn("未来集人物", identity_prompt)
        workflow.write_batch([3], ledger)
        author_prompt = next(prompt for session, prompt in self.client.calls if session == workflow.AUTHOR_SESSION)
        author_history = value_after(author_prompt, AUTHOR_MARKER)
        self.assertEqual(["前集已确认者"], [row["name"] for row in author_history])
        self.assertNotIn("未来集人物", author_prompt)
        self.assertNotIn("前集未确认者", json.dumps(author_history, ensure_ascii=False))
        for episode in ("1", "2", "4"):
            self.assertEqual(original_prior[episode], ledger[episode])
        self.assertEqual("unresolved", ledger["2"]["names"][0]["status"])
        self.assertFalse(any(row.get("kind") == "source" and Path(row["file"]).name == "identity-ledger.json"
                             for row in workflow.docs))


if __name__ == "__main__":
    unittest.main()
