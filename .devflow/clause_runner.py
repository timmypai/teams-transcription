#!/usr/bin/env python3
"""Universal, zero-hardcode per-test runner & receipt emitter for `.devflow/scenarios.json`.

Reads declared `then` / `then_clauses` test bindings dynamically (never hardcodes EPIC IDs,
scenario IDs, test filenames, or counts), executes each bound Python unittest in a subprocess,
optionally against an unmodified `--base-source-dir`, and writes `test-results.json` bound to
CI run identity (`repo`, `head_sha`, `run_id`, `run_attempt`).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import time
import unittest
from typing import Any

ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
COVERS_RE = re.compile(r"^[ \t]*Covers:[ \t]*(.*?)[ \t]*$", re.M)
DEFAULT_TIMEOUT = int(os.environ.get("DEVFLOW_CLAUSE_TEST_TIMEOUT", "120"))


def build_identity() -> dict[str, str]:
    env = os.environ.get
    return {
        "repo": env("GITHUB_REPOSITORY") or "",
        "head_sha": env("DEVFLOW_HEAD_SHA") or env("GITHUB_SHA") or "",
        "run_id": env("GITHUB_RUN_ID") or "",
        "run_attempt": env("GITHUB_RUN_ATTEMPT") or "",
        "workflow_ref": env("GITHUB_WORKFLOW_REF") or "",
    }


def _is_safe_rel(rel_path: str) -> bool:
    if not rel_path or "\x00" in rel_path or "\\" in rel_path or rel_path.startswith("/"):
        return False
    p = PurePosixPath(rel_path)
    return bool(p.parts) and ".." not in p.parts and not p.is_absolute()


def resolve_test_id(repo_root: Path, test_id: str) -> tuple[Path, str | None, str]:
    """Resolve `path/to/file.py::[Class::]func` or dotted unittest ID strictly within `repo_root`."""
    base = repo_root.resolve()
    tid = str(test_id or "").strip()
    if not tid or "\x00" in tid:
        raise ValueError(f"invalid test ID: {test_id!r}")

    if "::" in tid:
        parts = tid.split("::")
        if len(parts) not in (2, 3) or any(not p.strip() for p in parts):
            raise ValueError(f"invalid test ID format: {test_id!r}")
        rel = parts[0].strip()
        if not _is_safe_rel(rel):
            raise ValueError(f"unsafe relative path in test ID: {test_id!r}")
        cls_name = parts[1].strip() if len(parts) == 3 else None
        fn_name = parts[-1].strip()
        if cls_name and not ID_RE.fullmatch(cls_name):
            raise ValueError(f"invalid class name in test ID: {test_id!r}")
        if not ID_RE.fullmatch(fn_name):
            raise ValueError(f"invalid function name in test ID: {test_id!r}")
        cand = (base / rel).resolve()
        if not cand.is_relative_to(base) or not cand.is_file():
            raise ValueError(f"test file not found: {rel!r} (from {test_id!r})")
        return cand, cls_name, fn_name

    segs = tid.split(".")
    if len(segs) < 2 or any(not ID_RE.fullmatch(s) for s in segs):
        raise ValueError(f"invalid dotted test ID: {test_id!r}")
    for mod_end in range(len(segs) - 1, 0, -1):
        rem = segs[mod_end:]
        if len(rem) not in (1, 2):
            continue
        mod_rel = Path(*segs[:mod_end]).with_suffix(".py")
        for prefix in (base, base / "tests"):
            if not prefix.is_dir():
                continue
            cand = (prefix / mod_rel).resolve()
            if cand.is_relative_to(base) and cand.is_file():
                cls_name = rem[0] if len(rem) == 2 else None
                fn_name = rem[-1]
                return cand, cls_name, fn_name
    raise ValueError(f"test file not found for dotted test ID: {test_id!r}")


def _covers_from_pr_body() -> set[str]:
    body = os.environ.get("PR_BODY", "").replace("\r\n", "\n")
    selected: set[str] = set()
    for line in COVERS_RE.findall(body):
        for tok in re.split(r"[,\s]+", line.strip()):
            if tok:
                selected.add(tok)
    return selected


def collect_clause_tests(
    scenarios_path: Path,
    *,
    only_filters: list[str] | None = None,
    baseline_mode: bool = False,
) -> list[str]:
    """Read `.devflow/scenarios.json` and return unique declared clause test IDs in order."""
    if not scenarios_path.is_file():
        return []
    raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{scenarios_path} top-level must be a JSON object")

    filters = [f.strip() for f in (only_filters or []) if f.strip()]
    if not filters:
        env_only = os.environ.get("DEVFLOW_ONLY", "").strip()
        if env_only:
            filters = [tok for tok in re.split(r"[,\s]+", env_only) if tok]
    if not filters and baseline_mode:
        covered = sorted(_covers_from_pr_body())
        if covered:
            filters = covered

    ordered: list[str] = []
    seen: set[str] = set()
    for sid, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        if filters and not any(sid == flt or sid.startswith(flt + ".") for flt in filters):
            continue
        clauses = entry.get("then") if isinstance(entry.get("then"), list) else entry.get("then_clauses")
        if not isinstance(clauses, list):
            continue
        for clause in clauses:
            if not isinstance(clause, dict):
                continue
            for tid in clause.get("tests") or []:
                if isinstance(tid, str) and tid.strip() and tid.strip() not in seen:
                    seen.add(tid.strip())
                    ordered.append(tid.strip())
    return ordered


def _run_single_in_process(
    repo_root: Path,
    file_path: Path,
    cls_name: str | None,
    fn_name: str,
    base_source_dir: Path | None,
) -> dict[str, Any]:
    """Execute one unittest method/function in isolation (called via `--_exec-one`)."""
    head_resolved = repo_root.resolve()
    tests_dir = head_resolved / "tests"
    if base_source_dir is not None:
        base_resolved = base_source_dir.resolve()
        os.chdir(str(base_resolved))
        cleaned = [
            p for p in sys.path
            if Path(p or ".").resolve() != head_resolved
        ]
        prefixes = [str(base_resolved)]
        if tests_dir.is_dir():
            prefixes.append(str(tests_dir))
        sys.path = prefixes + cleaned
    else:
        os.chdir(str(head_resolved))
        prefixes = [str(tests_dir)] if tests_dir.is_dir() else []
        prefixes.append(str(head_resolved))
        sys.path = prefixes + sys.path

    try:
        rel = file_path.resolve().relative_to(head_resolved)
    except ValueError:
        return {"status": "error", "error": f"outside repo: {file_path}"}

    mod_name = ".".join(rel.with_suffix("").parts)
    if rel.parts and rel.parts[0] == "tests" and len(rel.parts) > 1:
        mod_name = ".".join(rel.with_suffix("").parts[1:])

    try:
        spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
        if spec is None or spec.loader is None:
            return {"status": "error", "error": f"cannot load module spec for {rel}"}
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    except Exception as exc:
        # Capture target import or runtime errors as structured `error` outcome in the receipt.
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:1500]}

    suite = unittest.TestSuite()
    if cls_name:
        cls_obj = getattr(mod, cls_name, None)
        if cls_obj is None:
            return {"status": "error", "error": f"class {cls_name!r} not found in {rel}"}
        if not hasattr(cls_obj, fn_name):
            return {"status": "error", "error": f"method {cls_name}.{fn_name} not found in {rel}"}
        suite.addTest(cls_obj(fn_name))
    else:
        fn_obj = getattr(mod, fn_name, None)
        if fn_obj is None:
            return {"status": "error", "error": f"function {fn_name!r} not found in {rel}"}
        suite.addTest(unittest.FunctionTestCase(fn_obj))

    with open(os.devnull, "w", encoding="utf-8") as sink:
        result = unittest.TextTestRunner(stream=sink, verbosity=0).run(suite)

    if result.testsRun == 0 and not (result.errors or result.failures or result.skipped):
        return {"status": "error", "error": "no test executed"}
    if result.errors:
        return {"status": "error", "error": result.errors[0][1][-1500:]}
    if result.failures:
        return {"status": "failed", "error": result.failures[0][1][-1500:]}
    if result.skipped:
        return {"status": "skipped", "error": str(result.skipped[0][1])[:500]}
    return {"status": "passed", "error": ""}


def _execute_subprocess(
    repo_root: Path,
    file_path: Path,
    cls_name: str | None,
    fn_name: str,
    base_source_dir: Path | None,
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--_exec-one",
        "--repo-root",
        str(repo_root),
        "--file",
        str(file_path),
        "--fn",
        fn_name,
    ]
    if cls_name:
        cmd.extend(["--cls", cls_name])
    if base_source_dir is not None:
        cmd.extend(["--base-source-dir", str(base_source_dir)])

    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=DEFAULT_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return {"status": "error", "duration_ms": int((time.monotonic() - started) * 1000), "error": "timeout"}

    duration_ms = int((time.monotonic() - started) * 1000)
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                parsed = json.loads(ln)
                if isinstance(parsed, dict) and parsed.get("status") in ("passed", "failed", "error", "skipped"):
                    parsed["duration_ms"] = duration_ms
                    return parsed
            except ValueError:
                pass
    detail = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()[-1500:]
    return {"status": "error", "duration_ms": duration_ms, "error": detail}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute scenario clause tests and emit per-test receipts.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--scenarios", default="")
    parser.add_argument("--kind", default=os.environ.get("DEVFLOW_KIND", "pr"))
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--test", action="append", default=[])
    parser.add_argument("--base-source-dir", default=os.environ.get("DEVFLOW_BASE_ROOT", ""))
    parser.add_argument("--allow-failures", action="store_true")
    parser.add_argument("--output", default="")
    # Internal single-test runner flags:
    parser.add_argument("--_exec-one", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--file", default="", help=argparse.SUPPRESS)
    parser.add_argument("--cls", default="", help=argparse.SUPPRESS)
    parser.add_argument("--fn", default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    base_dir = Path(args.base_source_dir).resolve() if args.base_source_dir else None

    if args._exec_one:
        payload = _run_single_in_process(
            repo_root,
            Path(args.file).resolve(),
            args.cls or None,
            args.fn,
            base_dir,
        )
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    scenarios_path = Path(args.scenarios) if args.scenarios else (repo_root / ".devflow" / "scenarios.json")
    baseline_mode = (args.kind == "base") or (os.environ.get("DEVFLOW_BASELINE") == "1")
    test_ids: list[str] = []
    if args.test:
        test_ids = [t.strip() for t in args.test if t.strip()]
    else:
        try:
            test_ids = collect_clause_tests(scenarios_path, only_filters=args.only, baseline_mode=baseline_mode)
        except (OSError, ValueError) as err:
            print(f"clause_runner: invalid scenarios.json: {err}", file=sys.stderr)
            return 2

    results: dict[str, dict[str, Any]] = {}
    summary = {"total": len(test_ids), "passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for tid in test_ids:
        try:
            fpath, cls_name, fn_name = resolve_test_id(repo_root, tid)
        except ValueError as err:
            print(f"clause_runner: {err}", file=sys.stderr)
            return 2
        res = _execute_subprocess(repo_root, fpath, cls_name, fn_name, base_dir)
        results[tid] = res
        st = res.get("status", "error")
        summary[st] = summary.get(st, 0) + 1

    ev_dir = Path(os.environ.get("DEVFLOW_EVIDENCE") or (repo_root / ".devflow" / "evidence"))
    out_path = Path(args.output) if args.output else (ev_dir / "test-results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    receipt = {
        "version": 1,
        "kind": args.kind,
        "identity": build_identity(),
        "base_source_dir": str(base_dir) if base_dir else None,
        "tests": results,
        "summary": summary,
    }
    out_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out_path.chmod(0o644)
    print(json.dumps({"output": str(out_path), "kind": args.kind, "summary": summary}, ensure_ascii=False))

    bad = summary["failed"] + summary["error"] + summary["skipped"]
    if bad > 0 and not args.allow_failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
