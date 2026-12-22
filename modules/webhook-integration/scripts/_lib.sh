# shellcheck shell=bash
# Shared helpers for webhook-integration scripts. Source only; do not exec.
# Callers pass explicit values; helpers do not read IMAGE / ROX_* / REGISTRY_* env.

_webhook_scripts_dir() {
  cd "$(dirname "${BASH_SOURCE[0]}")" && pwd
}

webhook_app_dir() {
  printf '%s\n' "$(cd "$(_webhook_scripts_dir)/../app" && pwd)"
}

webhook_deploy_dir() {
  printf '%s\n' "$(cd "$(_webhook_scripts_dir)/../deploy" && pwd)"
}

die() {
  echo "ERROR: $*" >&2
  exit 2
}

require_nonempty() {
  local label="$1"
  local value="$2"
  if [[ -z "${value}" ]]; then
    die "${label} is required"
  fi
}

# Prints engine name. Prefer --engine value; else podman; else docker (with note).
# Usage: container_engine [requested_engine]
container_engine() {
  local want="${1:-}"
  if [[ -n "${want}" ]]; then
    command -v "${want}" >/dev/null 2>&1 || die "engine '${want}' not on PATH"
    printf '%s\n' "${want}"
    return 0
  fi
  if command -v podman >/dev/null 2>&1; then
    printf '%s\n' podman
    return 0
  fi
  if command -v docker >/dev/null 2>&1; then
    echo "note: podman not found; falling back to docker" >&2
    printf '%s\n' docker
    return 0
  fi
  die "need podman (preferred) or docker on PATH"
}

# Usage: run_cmd <dry_run 0|1> <command> [args...]
run_cmd() {
  local dry_run="${1:-0}"
  shift
  if [[ "${dry_run}" -eq 1 ]]; then
    printf '+ %s\n' "$*" >&2
  else
    "$@"
  fi
}

# Normalize host or URL to host:port (adds :443 when port missing).
# Usage: normalize_endpoint <raw>
normalize_endpoint() {
  local ep="${1:-}"
  require_nonempty "--rox-endpoint" "${ep}"
  ep="${ep#https://}"
  ep="${ep#http://}"
  ep="${ep%/}"
  if [[ "${ep}" != *:* ]]; then
    ep="${ep}:443"
  fi
  printf '%s\n' "${ep}"
}

# Usage: registry_login <engine> <image> <dry_run> <user> <password> <auth_file> <already_logged_in 0|1>
registry_login() {
  local engine="$1"
  local image="$2"
  local dry_run="${3:-0}"
  local user="${4:-}"
  local password="${5:-}"
  local auth_file="${6:-}"
  local already="${7:-0}"

  if [[ -n "${auth_file}" ]]; then
    [[ -f "${auth_file}" ]] || die "registry auth file not found: ${auth_file}"
    echo "using --registry-auth-file=${auth_file}" >&2
    if [[ "${dry_run}" -eq 1 ]]; then
      echo "+ REGISTRY_AUTH_FILE=${auth_file} ${engine} push (login via auth file)" >&2
      return 0
    fi
    export REGISTRY_AUTH_FILE="${auth_file}"
    return 0
  fi

  if [[ -n "${user}" || -n "${password}" ]]; then
    [[ -n "${user}" && -n "${password}" ]] || die "--registry-user and --registry-password are required together"
    local host="${image%%/*}"
    echo "logging into registry host ${host} as ${user}" >&2
    run_cmd "${dry_run}" "${engine}" login --username "${user}" --password-stdin "${host}" <<<"${password}"
    return 0
  fi

  if [[ "${already}" -eq 1 ]]; then
    echo "using --already-logged-in (${engine})" >&2
    return 0
  fi

  die "registry auth required: pass --registry-user/--registry-password, or --registry-auth-file, or --already-logged-in"
}
