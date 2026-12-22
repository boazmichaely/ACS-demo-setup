#!/usr/bin/env bash
# Build the webhook receiver image locally (podman preferred).
#
# Required:
#   --image REF
# Optional:
#   --file NAME     Dockerfile name under app/ (default: Dockerfile)
#   --engine NAME
#   --dry-run

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_lib.sh
source "${SCRIPT_DIR}/_lib.sh"

image=""
engine_req=""
dockerfile="Dockerfile"
dry_run=0

usage() {
  cat <<'EOF'
Build the webhook receiver image locally (podman preferred).

Required:
  --image REF

Optional:
  --file NAME     Dockerfile under app/ (default: Dockerfile; try Dockerfile.micro)
  --engine NAME   podman or docker (default: podman if on PATH)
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
    --file)
      [[ $# -ge 2 ]] || die "--file needs a value"
      dockerfile="$2"
      shift 2
      ;;
    --engine)
      [[ $# -ge 2 ]] || die "--engine needs a value"
      engine_req="$2"
      shift 2
      ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage ;;
    *) die "unknown flag: $1" ;;
  esac
done

require_nonempty "--image" "${image}"
engine="$(container_engine "${engine_req}")"
app_dir="$(webhook_app_dir)"
df_path="${app_dir}/${dockerfile}"
[[ -f "${df_path}" ]] || die "Dockerfile not found: ${df_path}"

echo "==> build ${image} (engine=${engine}, file=${dockerfile})" >&2
run_cmd "${dry_run}" "${engine}" build -f "${df_path}" -t "${image}" "${app_dir}"
echo "ok: built ${image}" >&2
