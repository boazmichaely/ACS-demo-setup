#!/usr/bin/env bash
# Convenience wrapper: build → push → scan (push before scan so Central can pull).
# All inputs are explicit flags; forwarded to the step scripts. No env fallbacks.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_lib.sh
source "${SCRIPT_DIR}/_lib.sh"

image=""
engine_req=""
dry_run=0
reg_user=""
reg_password=""
reg_auth_file=""
already_logged_in=0
rox_endpoint_raw=""
rox_username="admin"
rox_password=""
rox_token_file=""
skip_tls=0

usage() {
  cat <<'EOF'
build → push → scan

Required:
  --image REF
  --rox-endpoint HOST[:PORT]
  Registry auth (choose one):
    --registry-user NAME --registry-password SECRET
    --registry-auth-file PATH
    --already-logged-in
  Central auth (choose one):
    --rox-password SECRET [--rox-username NAME]
    --rox-token-file PATH

Optional:
  --engine NAME
  --insecure-skip-tls-verify
  --dry-run

Or run the step scripts yourself:
  build-image.sh / push-image.sh / scan-image.sh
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
    --engine)
      [[ $# -ge 2 ]] || die "--engine needs a value"
      engine_req="$2"
      shift 2
      ;;
    --registry-user)
      [[ $# -ge 2 ]] || die "--registry-user needs a value"
      reg_user="$2"
      shift 2
      ;;
    --registry-password)
      [[ $# -ge 2 ]] || die "--registry-password needs a value"
      reg_password="$2"
      shift 2
      ;;
    --registry-auth-file)
      [[ $# -ge 2 ]] || die "--registry-auth-file needs a value"
      reg_auth_file="$2"
      shift 2
      ;;
    --already-logged-in) already_logged_in=1; shift ;;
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
require_nonempty "--rox-endpoint" "${rox_endpoint_raw}"

build_args=(--image "${image}")
push_args=(--image "${image}")
scan_args=(--image "${image}" --rox-endpoint "${rox_endpoint_raw}" --rox-username "${rox_username}")

if [[ -n "${engine_req}" ]]; then
  build_args+=(--engine "${engine_req}")
  push_args+=(--engine "${engine_req}")
fi
if [[ "${dry_run}" -eq 1 ]]; then
  build_args+=(--dry-run)
  push_args+=(--dry-run)
  scan_args+=(--dry-run)
fi
if [[ -n "${reg_auth_file}" ]]; then
  push_args+=(--registry-auth-file "${reg_auth_file}")
elif [[ -n "${reg_user}" || -n "${reg_password}" ]]; then
  push_args+=(--registry-user "${reg_user}" --registry-password "${reg_password}")
elif [[ "${already_logged_in}" -eq 1 ]]; then
  push_args+=(--already-logged-in)
fi
if [[ -n "${rox_token_file}" ]]; then
  scan_args+=(--rox-token-file "${rox_token_file}")
elif [[ -n "${rox_password}" ]]; then
  scan_args+=(--rox-password "${rox_password}")
fi
if [[ "${skip_tls}" -eq 1 ]]; then
  scan_args+=(--insecure-skip-tls-verify)
fi

"${SCRIPT_DIR}/build-image.sh" "${build_args[@]}"
"${SCRIPT_DIR}/push-image.sh" "${push_args[@]}"
"${SCRIPT_DIR}/scan-image.sh" "${scan_args[@]}"
echo "ok: build → push → scan complete for ${image}" >&2
