type WaitingUpload = {
  signal: AbortSignal;
  resolve: (release: () => void) => void;
  reject: (reason: unknown) => void;
  onAbort: () => void;
};

/** One slot covers one drama's sequential uploads, including draft creation. */
export class ExtractionUploadLimiter {
  private active = 0;
  private waiting: WaitingUpload[] = [];

  constructor(private readonly maximum = 3) {
    if (!Number.isInteger(maximum) || maximum < 1)
      throw new Error("上传并发数量必须为正整数");
  }

  acquire(signal: AbortSignal): Promise<() => void> {
    if (signal.aborted) return Promise.reject(signal.reason);
    return new Promise((resolve, reject) => {
      const entry: WaitingUpload = {
        signal,
        resolve,
        reject,
        onAbort: () => {
          this.waiting = this.waiting.filter((value) => value !== entry);
          reject(signal.reason);
        },
      };
      signal.addEventListener("abort", entry.onAbort, { once: true });
      this.waiting.push(entry);
      this.drain();
    });
  }

  private drain() {
    while (this.active < this.maximum && this.waiting.length) {
      const entry = this.waiting.shift()!;
      entry.signal.removeEventListener("abort", entry.onAbort);
      if (entry.signal.aborted) {
        entry.reject(entry.signal.reason);
        continue;
      }
      this.active += 1;
      let released = false;
      const release = () => {
        if (released) return;
        released = true;
        entry.signal.removeEventListener("abort", release);
        this.active -= 1;
        this.drain();
      };
      entry.signal.addEventListener("abort", release, { once: true });
      entry.resolve(release);
    }
  }
}
