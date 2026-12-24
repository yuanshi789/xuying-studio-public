#!/usr/bin/env node
import { readFile, realpath } from "node:fs/promises";
import { pathToFileURL } from "node:url";

/** Count Han characters, Unicode letters and numbers; exclude punctuation/space. */
export function countWords(text) {
  if (typeof text !== "string") throw new TypeError("待计数内容必须为字符串");
  return (text.match(/[\p{Script=Han}\p{L}\p{N}]/gu) ?? []).length;
}

export function checkLength(text, target, tolerance) {
  if (!Number.isSafeInteger(target) || target <= 0) {
    throw new TypeError("目标字数必须是正整数");
  }
  if (!Number.isFinite(tolerance) || tolerance < 0 || tolerance >= 1) {
    throw new TypeError("浮动比例必须满足 0 <= tolerance < 1");
  }
  const count = countWords(text);
  // Subtract tiny floating-point noise before rounding integer boundaries.
  const lower = Math.ceil(target * (1 - tolerance) - 1e-9);
  const upper = Math.floor(target * (1 + tolerance) + 1e-9);
  return { count, target, tolerance, lower, upper, withinRange: count >= lower && count <= upper };
}

async function main(args) {
  const usage = "用法: node count-words.mjs (--text 文字 | --file 文件) [--target 字数 --tolerance 比例]";
  if (args.length === 1 && args[0] === "--help") {
    console.log(usage);
    return;
  }
  const options = new Map();
  for (let index = 0; index < args.length; index += 2) {
    const key = args[index];
    if (!["--text", "--file", "--target", "--tolerance"].includes(key) || options.has(key) || args[index + 1] === undefined) {
      throw new Error(usage);
    }
    options.set(key, args[index + 1]);
  }
  if (options.has("--text") === options.has("--file")) throw new Error(usage);
  if (options.has("--target") !== options.has("--tolerance")) {
    throw new Error("需同时提供 --target 与 --tolerance，避免隐含字数浮动口径");
  }
  const text = options.has("--text") ? options.get("--text") : await readFile(options.get("--file"), "utf8");
  const report = options.has("--target")
    ? checkLength(text, Number(options.get("--target")), Number(options.get("--tolerance")))
    : { count: countWords(text) };
  console.log(JSON.stringify(report));
  if (report.withinRange === false) process.exitCode = 1;
}

const invocationPath = process.argv[1] ? await realpath(process.argv[1]).catch(() => null) : null;
if (invocationPath && import.meta.url === pathToFileURL(invocationPath).href) {
  main(process.argv.slice(2)).catch(error => {
    console.error(error.message);
    process.exitCode = 2;
  });
}
