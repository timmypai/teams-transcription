"""Read GitHub-native integration evidence for this exact default-branch dispatch."""
import os
import re
import subprocess
from urllib.parse import quote, urlencode

from pr_policy_github import EvidenceError, GitHub, REPOSITORY, pages

SHA = re.compile(r"[0-9a-f]{40}\Z")
WORKFLOW = ".github/workflows/ci.yml"
REQUIRED = {
    **dict.fromkeys(("quality", "test", "check", "verify", "devflow-ci"), "success"),
    "verify-base": "skipped",
}


def require(condition, code):
    if not condition:
        raise EvidenceError(code)


def admit():
    env = os.environ
    authorized = env.get("EXPECTED_SHA", "")
    branch = env.get("DEFAULT_BRANCH", "")
    require(env.get("GITHUB_REPOSITORY") == REPOSITORY
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and branch and env.get("GITHUB_REF") == f"refs/heads/{branch}", "new_default_branch_dispatch_required")
    require(SHA.fullmatch(authorized) and authorized == env.get("GITHUB_SHA"), "expected_sha_mismatch")
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == authorized,
            "checkout_mismatch")
    api = GitHub(env.get("GH_TOKEN"))
    prefix = f"/repos/{REPOSITORY}"
    workflow = api.request(prefix + "/actions/workflows/ci.yml")[0]
    require(workflow["path"] == WORKFLOW and workflow["state"] == "active", "integration_workflow_unavailable")
    query = urlencode({"head_sha": authorized, "branch": branch, "event": "workflow_dispatch"})
    runs_url = prefix + f"/actions/workflows/ci.yml/runs?{query}"
    runs = pages(api, runs_url, "workflow_runs")
    require(bool(runs), "integration_run_missing")
    run = max(runs, key=lambda record: record["id"])
    require(run["workflow_id"] == workflow["id"] and run["path"] == WORKFLOW
            and run["head_sha"] == authorized and run["head_branch"] == branch
            and run["event"] == "workflow_dispatch" and run["repository"]["full_name"] == REPOSITORY
            and run["head_repository"]["full_name"] == REPOSITORY and run["status"] == "completed"
            and run["conclusion"] == "success", "latest_exact_sha_integration_not_successful")
    rid, attempt = run["id"], run["run_attempt"]
    require(type(rid) is int and rid > 0 and type(attempt) is int and attempt > 0, "invalid_integration_identity")
    run_path = prefix + f"/actions/runs/{rid}"
    jobs = pages(api, run_path + f"/attempts/{attempt}/jobs?", "jobs")
    for name, conclusion in REQUIRED.items():
        actual = [(j["status"], j["conclusion"]) for j in jobs if j["name"] == name]
        require(actual == [("completed", conclusion)], "required_integration_job_not_successful:" + name)
    name = f"devflow-evidence-integration-{authorized}-{attempt}"
    artifacts = pages(api, run_path + "/artifacts?", "artifacts")
    require(sum(a["name"] == name and a["expired"] is False and a["size_in_bytes"] > 0 for a in artifacts) == 1,
            "integration_evidence_missing_or_ambiguous")
    newest = max(pages(api, runs_url, "workflow_runs"), key=lambda record: record["id"], default=None)
    require(newest == run, "integration_run_changed")
    require(api.request(prefix)[0]["default_branch"] == branch
            and api.request(prefix + "/branches/" + quote(branch, safe=""))[0]["commit"]["sha"] == authorized,
            "default_tip_changed")
    print(f"Integration verified: {authorized}, ci.yml run {rid}, attempt {attempt}")


if __name__ == "__main__":
    try:
        admit()
    except (EvidenceError, KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc) if isinstance(exc, EvidenceError) else "integration_admission_unavailable") from None
