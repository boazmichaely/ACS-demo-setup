#!/usr/bin/env bash
# Apply deploy/ manifests and wait for /healthz.
#
# Required:
#   --webhook-username NAME
#   --webhook-password SECRET
# Optional:
#   --oc-context NAME
#
# Image is pinned in deploy/deployment.yaml (public Quay :micro). No pull secret.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_lib.sh
source "${SCRIPT_DIR}/_lib.sh"

# Must match metadata.namespace in deploy/*.yaml.
NAMESPACE="acs-webhook-demo"

webhook_username=""
webhook_password=""
oc_context=""

usage() {
  cat <<'EOF'
Deploy the webhook receiver to the current (or --oc-context) cluster.

Required:
  --webhook-username NAME
  --webhook-password SECRET

Optional:
  --oc-context NAME

Image: quay.io/bmichael/acs-webhook-receiver:micro (public; see deploy/deployment.yaml)
EOF
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --webhook-username)
      [[ $# -ge 2 ]] || die "--webhook-username needs a value"
      webhook_username="$2"
      shift 2
      ;;
    --webhook-password)
      [[ $# -ge 2 ]] || die "--webhook-password needs a value"
      webhook_password="$2"
      shift 2
      ;;
    --oc-context)
      [[ $# -ge 2 ]] || die "--oc-context needs a value"
      oc_context="$2"
      shift 2
      ;;
    -h|--help) usage ;;
    *) die "unknown flag: $1" ;;
  esac
done

require_nonempty "--webhook-username" "${webhook_username}"
require_nonempty "--webhook-password" "${webhook_password}"

command -v oc >/dev/null 2>&1 || die "oc not on PATH"

DEPLOY_DIR="$(webhook_deploy_dir)"
PF_LOG="$(mktemp -t acs-webhook-pf.XXXXXX)"

OC=(oc)
if [[ -n "${oc_context}" ]]; then
  OC+=( --context "${oc_context}" )
fi

cleanup() {
  if [[ -n "${PF_PID:-}" ]]; then
    kill "${PF_PID}" 2>/dev/null || true
  fi
  rm -f "${PF_LOG}"
}
trap cleanup EXIT

echo "==> namespace ${NAMESPACE}" >&2
"${OC[@]}" apply -f "${DEPLOY_DIR}/namespace.yaml"

echo "==> basic-auth Secret webhook-basic-auth" >&2
"${OC[@]}" -n "${NAMESPACE}" create secret generic webhook-basic-auth \
  --from-literal=username="${webhook_username}" \
  --from-literal=password="${webhook_password}" \
  --dry-run=client -o yaml | "${OC[@]}" apply -f -

echo "==> PVC + Service + Deployment" >&2
"${OC[@]}" apply -f "${DEPLOY_DIR}/pvc.yaml"
"${OC[@]}" apply -f "${DEPLOY_DIR}/service.yaml"
"${OC[@]}" apply -f "${DEPLOY_DIR}/deployment.yaml"

echo "==> wait rollout" >&2
"${OC[@]}" -n "${NAMESPACE}" rollout status deployment/acs-webhook-receiver --timeout=180s

echo "==> probe /healthz via port-forward" >&2
"${OC[@]}" -n "${NAMESPACE}" port-forward svc/acs-webhook-receiver 18080:8080 >"${PF_LOG}" 2>&1 &
PF_PID=$!
for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:18080/healthz" >/dev/null 2>&1; then
    echo "ok: /healthz" >&2
    break
  fi
  if [[ "${i}" -eq 30 ]]; then
    echo "ERROR: /healthz not ready; port-forward log:" >&2
    cat "${PF_LOG}" >&2 || true
    "${OC[@]}" -n "${NAMESPACE}" get pods -o wide >&2 || true
    "${OC[@]}" -n "${NAMESPACE}" logs -l app.kubernetes.io/name=acs-webhook-receiver --tail=80 >&2 || true
    exit 1
  fi
  sleep 1
done

SVC_URL="http://acs-webhook-receiver.${NAMESPACE}.svc:8080/webhook"
echo "SERVICE_URL=${SVC_URL}"
echo "ok: deployed in ${NAMESPACE}" >&2
