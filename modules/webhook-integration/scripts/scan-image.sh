#!/usr/bin/env bash
# Run roxctl image check against an image Central can pull.
#
# Required:
#   --image REF
#   --rox-endpoint HOST[:PORT]
#   auth: --rox-password SECRET  OR  --rox-token-file PATH
# Optional:
#   --rox-username NAME          (default: admin; password auth only)
#   --insecure-skip-tls-verify
#   --dry-run
#
# Note: roxctl has no --username flag; --rox-username is passed to the roxctl
# child only as ROX_ADMIN_USERNAME for that process. Ambient ROX_* env is cleared.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_lib.sh
source "${SCRIPT_DIR}/_lib.sh"

image=""
rox_endpoint_raw=""
rox_username="admin"
rox_password=""
rox_token_file=""
skip_tls=0
dry_run=0

usage() {
  cat <<'EOF'
Run roxctl image check (image must be pullable by Central).

Required:
  --image REF
  --rox-endpoint HOST[:PORT]
  Auth (choose one):
    --rox-password SECRET [--rox-username NAME]
    --rox-token-file PATH

Optional:
  --insecure-skip-tls-verify
  --dry-run
EOF
  exit 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --image)
      [[ $# -ge 2 ]] || die "--image needs a value"
      image="$2"
      shift 2
      ;;
    --rox-endpoint)
      [[ $# -ge 2 ]] || die "--rox-endpoint needs a value"
      rox_endpoint_raw="$2"
      shift 2
      ;;
    --rox-username)
      [[ $# -ge 2 ]] || die "--rox-username needs a value"
      rox_username="$2"
      shift 2
      ;;
    --rox-password)
      [[ $# -ge 2 ]] || die "--rox-password needs a value"
      rox_password="$2"
      shift 2
      ;;
    --rox-token-file)
      [[ $# -ge 2 ]] || die "--rox-token-file needs a value"
      rox_token_file="$2"
      shift 2
      ;;
    --insecure-skip-tls-verify) skip_tls=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage ;;
    *) die "unknown flag: $1" ;;
  esac
done

require_nonempty "--image" "${image}"
endpoint="$(normalize_endpoint "${rox_endpoint_raw}")"

if [[ -n "${rox_token_file}" && -n "${rox_password}" ]]; then
  die "use either --rox-token-file or --rox-password, not both"
fi
if [[ -z "${rox_token_file}" && -z "${rox_password}" ]]; then
  die "Central auth required: --rox-password or --rox-token-file"
fi
if [[ -n "${rox_token_file}" && ! -f "${rox_token_file}" ]]; then
  die "token file not found: ${rox_token_file}"
fi

command -v roxctl >/dev/null 2>&1 || die "roxctl not on PATH"

rox_args=(image check --image "${image}" --endpoint "${endpoint}")
if [[ "${skip_tls}" -eq 1 ]]; then
  rox_args+=(--insecure-skip-tls-verify)
fi
if [[ -n "${rox_token_file}" ]]; then
  rox_args+=(--token-file "${rox_token_file}")
else
  rox_args+=(--password "${rox_password}")
fi

echo "==> roxctl image check ${image} (endpoint=${endpoint})" >&2

if [[ "${dry_run}" -eq 1 ]]; then
  printf '+ roxctl' >&2
  printf ' %q' "${rox_args[@]}" >&2
  printf '\n' >&2
  exit 0
fi

# Clear ambient roxctl env so shell exports cannot silently authenticate.
env_clear=(
  -u ROX_ENDPOINT
  -u ROX_API_TOKEN
  -u ROX_API_TOKEN_FILE
  -u ROX_ADMIN_PASSWORD
  -u ROX_ADMIN_USERNAME
  -u ROX_INSECURE_CLIENT_SKIP_TLS_VERIFY
  -u ROX_INSECURE_CLIENT
)

set +e
if [[ -n "${rox_password}" ]]; then
  CHECK_OUT="$(
    env "${env_clear[@]}" \
      ROX_ADMIN_USERNAME="${rox_username}" \
      roxctl "${rox_args[@]}" 2>&1
  )"
else
  CHECK_OUT="$(
    env "${env_clear[@]}" roxctl "${rox_args[@]}" 2>&1
  )"
fi
CHECK_RC=$?
set -e
printf '%s\n' "${CHECK_OUT}"
if [[ "${CHECK_RC}" -ne 0 ]]; then
  cat >&2 <<EOF

ERROR: roxctl image check failed (exit ${CHECK_RC}).
Edit modules/webhook-integration/app/Dockerfile (healthy package / base pins),
then rebuild, push, and scan again.
EOF
  exit "${CHECK_RC}"
fi

echo "ok: image check passed for ${image}" >&2
