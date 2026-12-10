#!/usr/bin/env bash
# Module: policy-as-code — own system policies as SecurityPolicy CRs
set -euo pipefail

MODULE_ID="policy-as-code"
MODULE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${MODULE_DIR}/../.." && pwd)"
[[ -f "$ROOT/config/modules.json" ]] || { echo "ROOT miscomputed: $ROOT" >&2; exit 1; }
HELPER="${MODULE_DIR}/policy_as_code.py"
PYTHON="${ACS_DEMO_PYTHON:-}"
if [[ -z "$PYTHON" ]]; then
  if [[ -x "${ROOT}/gui/.venv/bin/python" ]]; then
    PYTHON="${ROOT}/gui/.venv/bin/python"
  else
    PYTHON="$(command -v python3)"
  fi
fi

PLANE=""
SC_IDS=()

usage() {
  cat <<EOF
# ${MODULE_ID}

Implements **Clone and Own:**

1. Exports system policies into \`SecurityPolicy\` YAML, renames them, and
   removes unnecessary fields
2. Disables all system policies
3. Applies the CRs on the Central cluster (emulating an Argo CD action)

Talk track and clone recipe:
https://github.com/boazmichaely/acs-demo-setup/blob/main/modules/policy-as-code/policy-as-code.md

Catalog: \`impactPlanes: ["central-api", "central-ocp"]\` (needs Central OpenShift;
not for ACS Cloud Service).

## Usage

\`\`\`
$(basename "$0") --help
$(basename "$0") --status [--plane central-api|central-ocp]
$(basename "$0") --run [--dry-run] [--plane central-api|central-ocp]
$(basename "$0") --uninstall [--dry-run] [--plane central-api|central-ocp]
\`\`\`

## Flags

- \`--run\` - Do all three Clone and Own steps (export + reshape YAML, disable
  system policies, apply CRs)
- \`--uninstall\` - Delete the CRs this module applied and restore each system
  policy to its previous on/off state
- \`--dry-run\` - Print the plan; change nothing
- \`--plane central-api\` - Steps 1-2 only (export / reshape / disable; restore
  on uninstall)
- \`--plane central-ocp\` - Step 3 only (apply / delete CRs)
- Omit \`--plane\` to do both planes (full Clone and Own)
- \`--secured-cluster-id\` - Ignored (this module is Central-only; warns)

## Status Info

- Whether an install backup exists (needed for a clean uninstall)
- How many custom policy YAMLs are on disk
- How many built-in policies are still enabled
- How many owned \`SecurityPolicy\` CRs are on the Central cluster

## Pre Conditions

- Lab Central API credentials work
- Lab can \`oc login\` to the Central OpenShift cluster
- RHACS with the SecurityPolicy CRD (config-controller) available

## Side effects

- \`--run\` replaces this module's YAML under \`modules/policy-as-code/data/\`
  with a fresh export from the active lab, saves a small install backup under
  \`.cache/policy-as-code/\`, disables built-in (system) policies, and applies
  custom \`(As Code) …\` SecurityPolicy CRs in Central's namespace
- \`--uninstall\` deletes only those labeled CRs from the backup allowlist and
  restores each built-in policy's previous enabled/disabled flag; leaves the
  backup and on-disk YAMLs in place
- Does not install Argo CD or change other modules' policies
EOF
}

run_helper() {
  "$PYTHON" "$HELPER" "$@"
}

emit_status() {
  local output state
  local args=(status --cli)
  [[ -n "$PLANE" ]] && args+=(--plane "$PLANE")
  output="$(run_helper "${args[@]}")"
  printf '%s\n' "$output"
  state="$(printf '%s\n' "$output" | awk -F'\t' 'NF >= 3 { s=$2 } END { print s }')"
  [[ "$state" != "error" ]]
}

_helper_cmd() {
  local cmd="$1" dry_run="${2:-false}"
  local args=("$cmd" --cli)
  [[ -n "$PLANE" ]] && args+=(--plane "$PLANE")
  if [[ "$dry_run" == "true" ]]; then
    args+=(--dry-run)
  fi
  run_helper "${args[@]}"
}

main() {
  local action="" dry_run=false

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --help|-h) usage; exit 0 ;;
      --status) action=status ;;
      --run) action=run ;;
      --uninstall) action=uninstall ;;
      --phase0|--extract-system-yamls) action=phase0 ;;
      --capture) action=capture ;;
      --transform) action=transform ;;
      --dry-run) dry_run=true ;;
      --plane)
        shift
        [[ $# -gt 0 ]] || { echo "$(basename "$0"): --plane needs a value" >&2; exit 1; }
        PLANE="$1"
        case "$PLANE" in
          central-api|central-ocp|central) ;;
          secured-cluster|openshift)
            echo "$(basename "$0"): warning: --plane ${PLANE} ignored (Central-only module)" >&2
            PLANE=""
            ;;
          *)
            echo "$(basename "$0"): --plane must be central-api or central-ocp (got ${PLANE})" >&2
            exit 1
            ;;
        esac
        ;;
      --secured-cluster-id)
        shift
        [[ $# -gt 0 ]] || { echo "$(basename "$0"): --secured-cluster-id needs an id" >&2; exit 1; }
        SC_IDS+=("$1")
        echo "$(basename "$0"): warning: --secured-cluster-id ignored (Central-only module)" >&2
        ;;
      *)
        echo "$(basename "$0"): unknown option: $1" >&2
        usage >&2
        exit 1
        ;;
    esac
    shift
  done

  [[ -n "$action" ]] || { usage; exit 0; }

  case "$action" in
    status) emit_status ;;
    phase0) _helper_cmd phase0 "$dry_run" ;;
    capture) _helper_cmd capture "$dry_run" ;;
    transform) _helper_cmd transform "$dry_run" ;;
    run) _helper_cmd run "$dry_run" ;;
    uninstall) _helper_cmd uninstall "$dry_run" ;;
  esac
}

main "$@"
