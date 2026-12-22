#!/usr/bin/env bash
# Push an image to a normal registry.
#
# Required:
#   --image REF
#   registry auth (exactly one style):
#     --registry-user NAME --registry-password SECRET
#     --registry-auth-file PATH
#     --already-logged-in
# Optional:
#   --engine NAME
#   --dry-run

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

usage() {
  cat <<'EOF'
Push an image to a normal registry.

Required:
  --image REF
  Auth (choose one):
    --registry-user NAME --registry-password SECRET
    --registry-auth-file PATH
    --already-logged-in

Optional:
  --engine NAME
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
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage ;;
    *) die "unknown flag: $1" ;;
  esac
done

require_nonempty "--image" "${image}"
engine="$(container_engine "${engine_req}")"
registry_login "${engine}" "${image}" "${dry_run}" \
  "${reg_user}" "${reg_password}" "${reg_auth_file}" "${already_logged_in}"

echo "==> push ${image}" >&2
run_cmd "${dry_run}" "${engine}" push "${image}"
echo "ok: pushed ${image}" >&2
