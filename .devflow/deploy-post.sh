#!/usr/bin/env bash
# Prepare control/readiness state from a verified candidate snapshot, or
# synchronize it from the prior release after rollback. The deploy caller
# holds operation.lock and publishes the prepared state only on success.
set -euo pipefail
cd "$(dirname "$0")/.."

python3 - <<'PY'
import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

REPO = "timmypai/teams-transcription"
APP = "devflow-teams-transcription-app"
VOLUME = "devflow-teams-transcription-data"
NETWORK = "devflow-teams-transcription"

state_root = Path.home() / ".devflow-live" / "timmypai-teams-transcription"
os.umask(0o077)
state_root.parent.mkdir(mode=0o700, exist_ok=True)
state_root.mkdir(mode=0o700, exist_ok=True)
os.chmod(state_root, 0o700)

owner_path = state_root / "owner.json"
owner_expected = {"repository": REPO, "uid": os.getuid()}
if owner_path.exists():
    existing_owner = json.loads(owner_path.read_text(encoding="utf-8"))
    if existing_owner != owner_expected:
        raise SystemExit(f"deploy-post: state_owner_collision: {existing_owner}")
else:
    tmp = owner_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(owner_expected) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(owner_path)


def docker_json(*args: str):
    raw = subprocess.check_output(["docker", *args], text=True, timeout=30)
    data = json.loads(raw)
    return data[0] if isinstance(data, list) else data


phase = os.environ["DEVFLOW_DEPLOY_PHASE"]
if phase not in {"deploy", "rollback"}:
    raise SystemExit("deploy-post: unsupported deployment phase")
release_dir = Path(os.environ["DEVFLOW_RELEASE_DIR"])
source_sha = os.environ["DEVFLOW_SOURCE_SHA"]
container = docker_json("inspect", "--type", "container", APP)
image = container["Image"]
container_id = container["Id"]
labels = container["Config"]["Labels"]
if (
    not container["State"]["Running"]
    or labels.get("io.devflow.source") != source_sha
    or (release_dir / "source_sha").read_text().strip() != source_sha
    or (release_dir / "image").read_text().strip() != image
    or (phase == "deploy" and os.environ["DEVFLOW_TARGET_CONTAINER_ID"] != container_id)
):
    raise SystemExit("deploy-post: running container does not match the exact release")
volume = docker_json("volume", "inspect", VOLUME)
network = docker_json("network", "inspect", NETWORK)

compose_src = release_dir / "compose.yml"
config_src = release_dir / "config.env"
seccomp_src = release_dir / "docker" / "chromium-seccomp.json"
if phase == "rollback" and (release_dir / "chromium-seccomp.json").is_file():
    seccomp_src = release_dir / "chromium-seccomp.json"

releases_dir = state_root / "releases"
releases_dir.mkdir(mode=0o700, exist_ok=True)
rel_name = f"{source_sha}-std-{int(time.time())}-{uuid.uuid4().hex[:8]}"
rel_dir = releases_dir / rel_name
rel_dir.mkdir(mode=0o700)
(rel_dir / "docker").mkdir(mode=0o700)

files_map = {
    "compose.yml": compose_src.read_bytes(),
    "config.env": config_src.read_bytes(),
    "chromium-seccomp.json": seccomp_src.read_bytes(),
}
for name, data in files_map.items():
    p = rel_dir / name
    p.write_bytes(data)
    os.chmod(p, 0o600)
(rel_dir / "docker" / "chromium-seccomp.json").write_bytes(files_map["chromium-seccomp.json"])
os.chmod(rel_dir / "docker" / "chromium-seccomp.json", 0o600)

rel_info = {
    "repository": REPO,
    "source_sha": source_sha,
    "image": image,
    "phase": phase,
    "files": {name: hashlib.sha256(data).hexdigest() for name, data in files_map.items()},
}
rel_json = rel_dir / "release.json"
rel_json.write_text(json.dumps(rel_info, indent=2) + "\n", encoding="utf-8")
os.chmod(rel_json, 0o600)

state = {
    "phase": "healthy",
    "source_sha": source_sha,
    "image": image,
    "container_id": container_id,
    "volume_created_at": volume["CreatedAt"],
    "network_id": network["Id"],
    "release": rel_name,
    "updated_by": "devflow-standard-deploy",
    "deploy_phase": phase,
}
state_path = state_root / "state.json"
prepared = state_path.with_name("state.json.next")
prepared.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
os.chmod(prepared, 0o600)
if phase == "deploy":
    print(prepared)
else:
    prepared.replace(state_path)
PY
