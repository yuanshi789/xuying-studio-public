#!/usr/bin/env python3
"""Run the real-socket version-check regression with exactly four Java 21 carriers.

Requires an existing project Spring Boot JAR for runtime dependencies/response DTOs,
Java 21, and Lombok from the Maven cache (or --lombok). No server is contacted.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
STEM = "com/stonewu/fusion/service/system/VersionCheckService"
PROBE = "com.stonewu.fusion.service.system.VersionCheckBlockingProbe"
BASELINE_SHA = "6a067ded5a328aad5cea7b7b05ef9affacd2ab42af412611d6e3517ae755a1a6"


def run(command, timeout=60):
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-jar", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, default=os.environ.get("JAVA_HOME"))
    parser.add_argument("--lombok", type=Path)
    args = parser.parse_args()
    java = args.java_home / "bin/java" if args.java_home else Path(shutil.which("java") or "java")
    javac = args.java_home / "bin/javac" if args.java_home else Path(shutil.which("javac") or "javac")
    if not run([javac, "-version"]).startswith("javac 21."):
        raise RuntimeError("Use Java 21: the pre-fix carrier-pinning negative control depends on its monitor behavior.")
    candidates = list((Path.home() / ".m2/repository/org/projectlombok/lombok").glob("*/*.jar"))
    candidates = [p for p in candidates if re.fullmatch(r"lombok-[\d.]+\.jar", p.name)]
    lombok = args.lombok or max(candidates, key=lambda p: tuple(map(int, p.parent.name.split("."))), default=None)
    if lombok is None or not lombok.is_file():
        raise RuntimeError("Lombok not found; resolve project Maven dependencies or pass --lombok.")
    baseline = ROOT / "ai-fusion-video/src/test/resources/version-check/pre-fix/VersionCheckService.java"
    candidate = ROOT / ("ai-fusion-video/src/main/java/" + STEM + ".java")
    probe = ROOT / "ai-fusion-video/src/test/java/com/stonewu/fusion/service/system/VersionCheckBlockingProbe.java"
    if sha(baseline) != BASELINE_SHA:
        raise RuntimeError("The immutable pre-fix negative control changed.")
    with tempfile.TemporaryDirectory(prefix="version-check-regression-") as directory:
        temp = Path(directory)
        runtime = temp / "runtime"
        with zipfile.ZipFile(args.runtime_jar) as jar:
            # Extract only dependencies and application classes into a disposable directory.
            for item in jar.infolist():
                if item.is_dir() or not item.filename.startswith(("BOOT-INF/lib/", "BOOT-INF/classes/")):
                    continue
                target = runtime / item.filename
                if ".." in Path(item.filename).parts:
                    raise RuntimeError("Unexpected archive path")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(jar.read(item))
        classes = runtime / "BOOT-INF/classes"
        libs = runtime / "BOOT-INF/lib/*"
        empty = temp / "empty-source"; empty.mkdir()
        base_cp = os.pathsep.join(map(str, [classes, libs, lombok]))
        for label, source in [("baseline", baseline), ("candidate", candidate)]:
            output = temp / label; output.mkdir()
            run([javac, "--release", "21", "-parameters", "-g", "-encoding", "UTF-8", "-cp", base_cp,
                 "-processorpath", lombok, "-sourcepath", empty, "-implicit:none", "-d", output, source])
        # Match the hotfix arrangement: new main class and retained baseline inner classes.
        release = temp / "release"
        target = release / (STEM + ".class"); target.parent.mkdir(parents=True)
        shutil.copy2(temp / "candidate" / (STEM + ".class"), target)
        test_classes = temp / "test-classes"; test_classes.mkdir()
        compile_cp = os.pathsep.join(map(str, [release, temp / "baseline", classes, libs]))
        run([javac, "--release", "21", "-encoding", "UTF-8", "-proc:none", "-sourcepath", empty,
             "-cp", compile_cp, "-d", test_classes, probe])
        reports = {}
        for label in ["baseline", "candidate"]:
            entries = [test_classes]
            if label == "candidate": entries.append(release)
            entries.extend([temp / "baseline", classes, libs])
            cp = os.pathsep.join(map(str, entries))
            output = run([java, "-Djdk.virtualThreadScheduler.parallelism=4", "-Djdk.virtualThreadScheduler.maxPoolSize=4",
                          "-cp", cp, PROBE, *(["baseline"] if label == "baseline" else [])])
            reports[label] = json.loads(next(line[7:] for line in output.splitlines() if line.startswith("RESULT ")))
        report = {"passed": all(r["passed"] for r in reports.values()),
                  "testCount": sum(r["checks"] for r in reports.values()), "reports": reports,
                  "sourceSha256": sha(candidate), "baselineSourceSha256": sha(baseline),
                  "runtimeJarSha256": sha(args.runtime_jar), "productionWrites": 0}
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
