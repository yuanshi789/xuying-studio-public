import assert from "node:assert/strict";
import test from "node:test";
import { ExtractionUploadLimiter } from "./extraction-upload-limiter";

test("only three dramas upload at once and waiting dramas enter in FIFO order", async () => {
  const limiter = new ExtractionUploadLimiter();
  const signals = Array.from({ length: 5 }, () => new AbortController());
  const releases = await Promise.all(signals.slice(0, 3).map((controller) => limiter.acquire(controller.signal)));
  const entered: number[] = [];
  const fourth = limiter.acquire(signals[3].signal).then((release) => { entered.push(4); return release; });
  const fifth = limiter.acquire(signals[4].signal).then((release) => { entered.push(5); return release; });
  await Promise.resolve();
  assert.deepEqual(entered, []);
  releases[1]();
  const releaseFourth = await fourth;
  assert.deepEqual(entered, [4]);
  releaseFourth();
  const releaseFifth = await fifth;
  assert.deepEqual(entered, [4, 5]);
  releases[0](); releases[2](); releaseFifth();
});

test("cancelling a waiting drama removes it without consuming the next slot", async () => {
  const limiter = new ExtractionUploadLimiter(1);
  const active = new AbortController();
  const release = await limiter.acquire(active.signal);
  const cancelled = new AbortController();
  const waiting = limiter.acquire(cancelled.signal);
  const rejected = assert.rejects(waiting, (cause) => cause === cancelled.signal.reason);
  const next = limiter.acquire(new AbortController().signal);
  cancelled.abort();
  await rejected;
  release();
  (await next)();
});

test("aborting an active upload releases once and admits the next drama", async () => {
  const limiter = new ExtractionUploadLimiter(1);
  const active = new AbortController();
  const release = await limiter.acquire(active.signal);
  let entered = false;
  const next = limiter.acquire(new AbortController().signal).then((value) => { entered = true; return value; });
  active.abort();
  const releaseNext = await next;
  assert.equal(entered, true);
  release(); release();
  let thirdEntered = false;
  const third = limiter.acquire(new AbortController().signal).then((value) => { thirdEntered = true; return value; });
  await Promise.resolve();
  assert.equal(thirdEntered, false);
  releaseNext();
  (await third)();
});

test("an already aborted upload never enters or blocks the queue", async () => {
  const limiter = new ExtractionUploadLimiter(1);
  const cancelled = new AbortController();
  cancelled.abort();
  await assert.rejects(limiter.acquire(cancelled.signal), (cause) => cause === cancelled.signal.reason);
  (await limiter.acquire(new AbortController().signal))();
});
