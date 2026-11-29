#!/usr/bin/env bash
# Build and replace the target under its shared operation lock. Only publish
# deployment evidence after live readback and the project post hook succeed.
# Keep the previous exact release (image and runtime files) until commit; on
# failure capture the candidate before restoring that release. Volumes are external.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . .devflow/config.env; set +a

: "${DEVFLOW_APP:?}" "${DEVFLOW_SERVICE:?}" "${DEVFLOW_PORT:?}" "${DEVFLOW_APP_PORT:?}" \
  "${DEVFLOW_HEALTH_PATH:?}" "${DEVFLOW_LOCK_FILE:?}"
SHA=$(git rev-parse --verify HEAD)
REPO_IMAGE="devflow/${DEVFLOW_APP}"
export DEVFLOW_IMAGE="${REPO_IMAGE}:${SHA:0:12}"
export DEVFLOW_SOURCE_SHA="$SHA"
export DEVFLOW_RELEASE_DIR="$PWD"
PROJECT="devflow-${DEVFLOW_APP}"
COMPOSE=(docker compose -p "$PROJECT" -f deploy/compose.yml)
LIVE="${DEVFLOW_LIVE_DIR:-$HOME/.devflow-live/$DEVFLOW_APP}"
umask 077
mkdir -p "$(dirname "$DEVFLOW_LOCK_FILE")"
exec 9>"$DEVFLOW_LOCK_FILE"
flock 9

proof=.devflow/evidence/deployment.json
rm -f "$proof"
rm -rf .devflow/diagnostics
proof_tmp="" pending_state="" candidate_dir="" previous_target="" previous_image="" previous_sha=""
release_published=false
_deploy_flag="${DEVFLOW_DEPLOY:-false}"
_deploy_flag="${_deploy_flag#"${_deploy_flag%%[![:space:]]*}"}"
_deploy_flag="${_deploy_flag%"${_deploy_flag##*[![:space:]]}"}"
case "${_deploy_flag,,}" in
  true|1|yes|on) ;;
  *) echo "::error::DEVFLOW_DEPLOY=${_deploy_flag}; not deploying" >&2; exit 1 ;;
esac
[[ $DEVFLOW_HEALTH_PATH == /* ]] || { echo "::error::health path must begin with /" >&2; exit 1; }
[[ ${GITHUB_SHA-$SHA} == "$SHA" ]] || { echo "::error::checkout HEAD differs from GITHUB_SHA" >&2; exit 1; }
touch deploy/.env   # The workflow writes this from DEVFLOW_APP_ENV after authorization.
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)

capture() { bash .devflow/capture.sh "$PROJECT" "$1" "$SINCE"; }

health_probe() {
  HEALTH_URL="http://127.0.0.1:${DEVFLOW_PORT}${DEVFLOW_HEALTH_PATH}"
  HEALTH_STATUS=$(curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}' "$HEALTH_URL") &&
    [[ $HEALTH_STATUS =~ ^2[0-9][0-9]$ ]]
}

healthy() {
  local tries="${DEVFLOW_HEALTH_TRIES:-60}" i
  for ((i = 1; i <= tries; i++)); do
    if health_probe; then return 0; fi
    if ((i < tries)); then sleep 2; fi
  done
  return 1
}

read_target() {
  local cid properties running user read_only capabilities source_label binding
  cid=$("${COMPOSE[@]}" ps --status running -q "$DEVFLOW_SERVICE") || return 1
  [[ -n $cid && $cid != *$'\n'* ]] || return 1
  properties=$(docker inspect --type container --format \
    '{{.Id}} {{.Image}} {{.State.Running}} {{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}} {{index .Config.Labels "io.devflow.source"}}' "$cid") || return 1
  read -r CONTAINER_ID IMAGE_ID running user read_only capabilities source_label <<<"$properties"
  [[ $running == true && $CONTAINER_ID =~ ^[0-9a-f]{64}$ && $IMAGE_ID == "$BUILT_IMAGE" &&
     $user == 10001:10001 && $read_only == true && $capabilities == '["ALL"]' &&
     $source_label == "$SHA" ]] || return 1
  SOURCE_SHA=$(docker image inspect "$IMAGE_ID" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') || return 1
  [[ $SOURCE_SHA == "$SHA" ]] || return 1
  binding=$(docker port "$CONTAINER_ID" "$DEVFLOW_APP_PORT/tcp") || return 1
  [[ $binding == "127.0.0.1:$DEVFLOW_PORT" ]] || return 1
  health_probe
}

stage_proof() {
  mkdir -p "$(dirname "$proof")" || return 1
  proof_tmp=$(mktemp "$proof.XXXXXXXX") || return 1
  python3 - "$proof_tmp" "$DEVFLOW_SERVICE" "$CONTAINER_ID" "$IMAGE_ID" "$SOURCE_SHA" "$HEALTH_URL" "$HEALTH_STATUS" <<'PY'
import json
import os
import sys
from pathlib import Path

path, service, container_id, image_id, revision, url, status = sys.argv[1:]
identity = {key: os.environ.get(env, "") for key, env in (
    ("repo", "GITHUB_REPOSITORY"), ("run_id", "GITHUB_RUN_ID"),
    ("run_attempt", "GITHUB_RUN_ATTEMPT"), ("workflow_ref", "GITHUB_WORKFLOW_REF"))}
identity["head_sha"] = revision
data = {"version": 1, "kind": "deploy", "identity": identity, "service": service,
        "container_id": container_id, "image_id": image_id, "source_sha": revision,
        "health": "passed", "health_url": url, "health_status": int(status)}
Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}

# 失敗：先採證（回滾會重建容器，候選版本的 log 就不在了），印出遮罩後的 log 尾端，再回滾。
fail() {
  echo "::error::devflow: ${DEVFLOW_APP} ${SHA:0:12} $1" >&2
  rm -f "$proof" "$proof_tmp" "$pending_state" "$LIVE.new" || true
  capture candidate || true   # 採證失敗也要回滾
  local f
  for f in .devflow/diagnostics/candidate/logs/*.log; do
    [[ -f $f ]] || continue
    echo "--- ${f##*/}（最後 80 行，已遮罩）" >&2
    tail -n 80 "$f" >&2 || true
  done
  # If publication failed after moving LIVE, restore its old pointer before
  # invoking rollback. Never treat the failed candidate as the known release.
  if $release_published; then
    if [[ -n $previous_target ]]; then
      if ! (ln -sfn "$previous_target" "$LIVE.new" && mv -Tf "$LIVE.new" "$LIVE"); then
        echo "::error::devflow: could not restore the known release pointer" >&2
        exit 1
      fi
    else
      rm -f "$LIVE" || exit 1
    fi
  fi
  if [[ -n $candidate_dir ]]; then rm -rf "$candidate_dir" || true; fi
  if [[ -n $previous_target ]]; then
    echo "devflow: rolling back to release ${previous_target##*/} (image ${previous_image#sha256:})" >&2
    if rollback_release && healthy_release; then
      if DEVFLOW_DEPLOY_PHASE=rollback DEVFLOW_SOURCE_SHA="$previous_sha" DEVFLOW_RELEASE_DIR="$LIVE" \
        bash .devflow/deploy-post.sh; then
        echo "devflow: rollback healthy" >&2
      else
        echo "::error::devflow: rollback state reconciliation failed" >&2
      fi
    else
      echo "::error::devflow: rollback also unhealthy" >&2
    fi
    capture rollback || true
  else
    echo "::error::devflow: no verified prior release to roll back to" >&2
  fi
  exit 1
}

# 上一個成功的 release：它的映像 ID（重新標成 :live）配它的 compose、.env、config.env 與 source_sha。
rollback_release() {
  docker tag "$previous_image" "${REPO_IMAGE}:live" || return 1
  cp "$LIVE/.env" deploy/.env || return 1
  (set -a; . "$LIVE/config.env" || exit 1; set +a
    DEVFLOW_IMAGE="${REPO_IMAGE}:live" DEVFLOW_RELEASE_DIR="$LIVE" \
      DEVFLOW_SOURCE_SHA="$previous_sha" \
      docker compose -p "$PROJECT" -f "$LIVE/compose.yml" --project-directory deploy \
      up -d --no-build --remove-orphans)
}

# 用那個 release 的 config.env（埠、健康路徑）檢查。
healthy_release() {
  (set -a; . "$LIVE/config.env" || exit 1; set +a; healthy)
}

# Prepare an exact private snapshot for the post hook without changing LIVE.
stage_release() {
  local rel
  local -a release_files=()
  mkdir -p "$LIVE.d" || return 1
  candidate_dir=$(mktemp -d "$LIVE.d/${SHA:0:12}-XXXXXXXX") || return 1
  cp deploy/compose.yml deploy/.env .devflow/config.env "$candidate_dir/" || return 1
  if [[ -n "${DEVFLOW_RELEASE_FILES:-}" ]]; then
    IFS=',' read -r -a release_files <<<"$DEVFLOW_RELEASE_FILES"
    for rel in "${release_files[@]}"; do
      rel="${rel#"${rel%%[![:space:]]*}"}"
      rel="${rel%"${rel##*[![:space:]]}"}"
      [[ -n "$rel" && -f "$rel" ]] || return 1
      mkdir -p "$candidate_dir/$(dirname "$rel")" || return 1
      cp "$rel" "$candidate_dir/$rel" || return 1
    done
  fi
  echo "$IMAGE_ID" >"$candidate_dir/image" || return 1
  echo "$SOURCE_SHA" >"$candidate_dir/source_sha" || return 1
  ln -sfn "$candidate_dir" "$LIVE.new"
}

echo "::group::build ${DEVFLOW_IMAGE}"
if ! bash .devflow/deploy-build.sh ||
   ! BUILT_IMAGE=$(docker image inspect "$DEVFLOW_IMAGE" --format '{{.Id}}') ||
   [[ ! $BUILT_IMAGE =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "::endgroup::"
  # build 不動到執行中的容器，不需回滾；仍記下目前（舊版）狀態。
  echo "::error::devflow: ${DEVFLOW_APP} ${SHA:0:12} build failed; running version unchanged" >&2
  capture build-failed || true
  exit 1
fi
echo "::endgroup::"

# The project build hook imports any verified pre-cutover release without
# replacing the live service. Keep that exact rollback pointer until success.
if [[ -L $LIVE || -e $LIVE ]]; then
  if ! previous_target=$(readlink "$LIVE") ||
     [[ ! -f $LIVE/image || ! -f $LIVE/source_sha || ! -f $LIVE/compose.yml ||
        ! -f $LIVE/.env || ! -f $LIVE/config.env ||
        ( ! -f $LIVE/docker/chromium-seccomp.json && ! -f $LIVE/chromium-seccomp.json ) ]]; then
    echo "::error::devflow: existing release snapshot is incomplete; not replacing the service" >&2
    exit 1
  fi
  previous_image=$(<"$LIVE/image")
  previous_sha=$(<"$LIVE/source_sha")
  if [[ ! $previous_image =~ ^sha256:[0-9a-f]{64}$ ||
        ! $previous_sha =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] ||
     ! docker image inspect "$previous_image" >/dev/null; then
    echo "::error::devflow: previous release image or revision is unavailable; not replacing the service" >&2
    exit 1
  fi
fi

echo "::group::up"
up_ok=true
"${COMPOSE[@]}" up -d --no-build --remove-orphans || up_ok=false
echo "::endgroup::"
$up_ok || fail "up failed"
healthy || fail "failed health check"
read_target || fail "deployed container, security shape, immutable image, revision or health did not match"
stage_release || fail "could not stage the exact release"
stage_proof || fail "could not stage deployment evidence"
pending_state=$(DEVFLOW_DEPLOY_PHASE=deploy DEVFLOW_RELEASE_DIR="$candidate_dir" \
  DEVFLOW_TARGET_CONTAINER_ID="$CONTAINER_ID" bash .devflow/deploy-post.sh) || fail "post-deploy hook failed"
[[ -f $pending_state && $pending_state == *.next ]] || fail "post-deploy hook did not stage state"

docker tag "$IMAGE_ID" "${REPO_IMAGE}:live" || fail "could not tag the release"
mv -Tf "$LIVE.new" "$LIVE" || fail "could not publish the release"
release_published=true
mv -Tf "$proof_tmp" "$proof" || fail "could not publish deployment evidence"
mv -Tf "$pending_state" "${pending_state%.next}" || fail "could not publish the control state"
echo "devflow: ${DEVFLOW_APP} ${SOURCE_SHA} image=${IMAGE_ID} health=${HEALTH_STATUS}"
find "$LIVE.d" -mindepth 1 -maxdepth 1 ! -path "$candidate_dir" -exec rm -rf {} + || true
# 保留 live 與最近 3 個版本
docker images "${REPO_IMAGE}" --format '{{.Tag}}' | grep -vx live | tail -n +4 \
  | xargs -r -I{} docker rmi "${REPO_IMAGE}:{}" >/dev/null 2>&1 || true
