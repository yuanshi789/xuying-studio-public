import assert from "node:assert/strict";
import test from "node:test";
import {
  filterNotificationHistory,
  hasMoreNotificationHistory,
  isInternalOutlineStep,
} from "./pipeline-notification-visibility";

test("hides internal outline steps regardless of their title or status", () => {
  for (const status of ["running", "completed", "failed", "cancelled"]) {
    const step = {
      category: "outline-workflow",
      conversationId: `quality-${status}`,
      title: "SyntheticProject · quality-repair-1-3443659f2e2219f66",
      status,
    };
    assert.equal(isInternalOutlineStep(step), true);
    assert.deepEqual(filterNotificationHistory([step], new Set()), []);
  }
});

test("preserves normal user tasks even when the model or title resembles a step", () => {
  const tasks = [
    { conversationId: "outline-user", agentType: "video_outline", category: "pipeline", title: "quality-1-123", status: "completed" },
    { conversationId: "script-user", agentType: "story_to_script", status: "failed" },
    { conversationId: "cancelled-user", category: "pipeline", status: "cancelled" },
  ];
  assert.ok(tasks.every((task) => !isInternalOutlineStep(task)));
  assert.deepEqual(filterNotificationHistory(tasks, new Set()), tasks);
});

test("retains existing exclusions for assistants, running and already listed tasks", () => {
  const tasks = [
    { conversationId: "assistant", category: "assistant", status: "completed" },
    { conversationId: "running", category: "pipeline", status: "running" },
    { conversationId: "listed", category: "pipeline", status: "completed" },
    { conversationId: "history", category: "pipeline", status: "completed" },
  ];
  assert.deepEqual(filterNotificationHistory(tasks, new Set(["listed"])), [tasks[3]]);
});

test("continues past an entirely internal page to reach user task history", () => {
  const hiddenPage = Array.from({ length: 20 }, (_, index) => ({
    conversationId: `quality-${index}`,
    category: "outline-workflow",
    status: "completed",
  }));
  assert.deepEqual(filterNotificationHistory(hiddenPage, new Set()), []);
  assert.equal(hasMoreNotificationHistory(1, 20, 21), true);
  const userTask = { conversationId: "original-user-task", status: "completed" };
  assert.deepEqual(filterNotificationHistory([userTask], new Set()), [userTask]);
  assert.equal(hasMoreNotificationHistory(2, 20, 21), false);
});

test("stops paging once all raw records have been read, including fully hidden history", () => {
  assert.equal(hasMoreNotificationHistory(1, 20, 0), false);
  assert.equal(hasMoreNotificationHistory(1, 20, 20), false);
  assert.equal(hasMoreNotificationHistory(2, 20, 40), false);
});
