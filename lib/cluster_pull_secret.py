#!/usr/bin/env python3
"""Ensure the secured cluster global pull-secret can pull registry.redhat.io.

Uses the lab Registry Service Account already stored under
``registryAuth.redhatRegistryServiceAccount`` (Integration Secrets). Merges
that identity into ``openshift-config/pull-secret`` for
``registry.redhat.io`` and ``registry.connect.redhat.com`` so OLM / OperatorHub
bundle unpack works. Does not add a third lab credential.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib.central import load_lab_credentials  # noqa: E402
from lib.openshift import _run_oc, ensure_oc  # noqa: E402

# Reuse the same RSA validation as the registries module (Central integration).
from modules.registries.registries import parse_rhel_from_service_account  # noqa: E402

PULL_SECRET_NS = "openshift-config"
PULL_SECRET_NAME = "pull-secret"
RH_REGISTRY_HOSTS = ("registry.redhat.io", "registry.connect.redhat.com")
# Small public RH image used only to prove cluster pulls work after merge.
VERIFY_IMAGE = "registry.redhat.io/ubi9/ubi-minimal:latest"
VERIFY_NS = "openshift-marketplace"


def _auth_b64(username: str, token: str) -> str:
    return base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")


def _decode_auth_user(auth_b64: str) -> str:
    try:
        raw = base64.b64decode(auth_b64).decode("utf-8", errors="replace")
        return raw.split(":", 1)[0]
    except Exception:  # noqa: BLE001
        return ""


def lab_rsa_credentials(creds: dict[str, Any] | None = None) -> tuple[str, str]:
    """Return (username, token) from active lab registryAuth RSA."""
    if creds is None:
        creds = load_lab_credentials()
    reg = creds.get("registryAuth") if isinstance(creds.get("registryAuth"), dict) else {}
    rsa = (
        reg.get("redhatRegistryServiceAccount")
        if isinstance(reg.get("redhatRegistryServiceAccount"), dict)
        else {}
    )
    return parse_rhel_from_service_account(rsa)


def merge_rsa_into_dockerconfig(
    dockerconfig: dict[str, Any], username: str, token: str
) -> tuple[dict[str, Any], bool, dict[str, str]]:
    """Merge RSA into registry.redhat.io (+ connect). Returns (new, changed, host->user)."""
    auths_in = dockerconfig.get("auths") if isinstance(dockerconfig, dict) else None
    auths: dict[str, Any] = dict(auths_in) if isinstance(auths_in, dict) else {}
    entry = {"auth": _auth_b64(username, token)}
    changed = False
    before_users: dict[str, str] = {}
    for host in RH_REGISTRY_HOSTS:
        old = auths.get(host) if isinstance(auths.get(host), dict) else {}
        old_auth = str((old or {}).get("auth") or "")
        before_users[host] = _decode_auth_user(old_auth) if old_auth else ""
        if old_auth != entry["auth"]:
            changed = True
        auths[host] = dict(entry)
    out = dict(dockerconfig) if isinstance(dockerconfig, dict) else {}
    out["auths"] = auths
    return out, changed, before_users


def _oc_json(args: list[str], *, kubeconfig: Path, timeout: int = 60) -> dict[str, Any]:
    result = _run_oc(args, kubeconfig=kubeconfig, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"oc {' '.join(args)} failed: {detail}")
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"oc {' '.join(args)} returned non-JSON: {exc}") from exc


def read_cluster_dockerconfig(kubeconfig: Path) -> dict[str, Any]:
    sec = _oc_json(
        [
            "get",
            "secret",
            PULL_SECRET_NAME,
            "-n",
            PULL_SECRET_NS,
            "-o",
            "json",
        ],
        kubeconfig=kubeconfig,
    )
    data = (sec.get("data") or {}).get(".dockerconfigjson") or ""
    if not data:
        raise RuntimeError(
            f"{PULL_SECRET_NS}/{PULL_SECRET_NAME} missing .dockerconfigjson"
        )
    raw = base64.b64decode(data)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{PULL_SECRET_NS}/{PULL_SECRET_NAME} .dockerconfigjson is not JSON ({exc})"
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"{PULL_SECRET_NS}/{PULL_SECRET_NAME} .dockerconfigjson must be an object"
        )
    return payload


def write_cluster_dockerconfig(kubeconfig: Path, dockerconfig: dict[str, Any]) -> None:
    raw = json.dumps(dockerconfig, separators=(",", ":")).encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="acs-demo-pull-secret-") as tmp:
        path = Path(tmp) / ".dockerconfigjson"
        path.write_bytes(raw)
        result = _run_oc(
            [
                "set",
                "data",
                f"secret/{PULL_SECRET_NAME}",
                "-n",
                PULL_SECRET_NS,
                f"--from-file=.dockerconfigjson={path}",
            ],
            kubeconfig=kubeconfig,
            timeout=90,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"failed to update {PULL_SECRET_NS}/{PULL_SECRET_NAME}: {detail}"
            )


def _delete_pod(kubeconfig: Path, name: str, namespace: str) -> None:
    _run_oc(
        ["delete", "pod", name, "-n", namespace, "--ignore-not-found", "--wait=false"],
        kubeconfig=kubeconfig,
        timeout=30,
    )


def _controllerconfig_registry_user(kubeconfig: Path) -> str:
    """Username for registry.redhat.io embedded in Machine Config ControllerConfig."""
    try:
        cc = _oc_json(
            [
                "get",
                "controllerconfig",
                "machine-config-controller",
                "-o",
                "json",
            ],
            kubeconfig=kubeconfig,
            timeout=60,
        )
    except RuntimeError:
        return ""
    raw = (cc.get("spec") or {}).get("internalRegistryPullSecret") or ""
    if not raw:
        return ""
    try:
        if isinstance(raw, str):
            try:
                payload = json.loads(base64.b64decode(raw))
            except Exception:  # noqa: BLE001
                payload = json.loads(raw)
        else:
            payload = json.loads(base64.b64decode(raw))
    except Exception:  # noqa: BLE001
        return ""
    auth = (
        ((payload.get("auths") or {}).get("registry.redhat.io") or {}).get("auth") or ""
    )
    return _decode_auth_user(auth) if auth else ""


def wait_for_mco_pull_secret_user(
    kubeconfig: Path, username: str, *, timeout_s: int = 120
) -> bool:
    """Wait until ControllerConfig embeds ``username`` for registry.redhat.io."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if _controllerconfig_registry_user(kubeconfig) == username:
            return True
        time.sleep(3)
    return _controllerconfig_registry_user(kubeconfig) == username


def verify_registry_pull(
    kubeconfig: Path,
    *,
    image: str = VERIFY_IMAGE,
    namespace: str = VERIFY_NS,
    timeout_s: int = 90,
) -> None:
    """Run a one-shot pod that must pull ``image`` using the node/global pull secret.

    Treats ErrImagePull / ImagePullBackOff as retryable within ``timeout_s`` (MCO
    may still be syncing ``/var/lib/kubelet/config.json`` to nodes).
    """
    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        name = f"acs-demo-rh-pull-{uuid.uuid4().hex[:8]}"
        _delete_pod(kubeconfig, name, namespace)
        create = _run_oc(
            [
                "run",
                name,
                "-n",
                namespace,
                "--restart=Never",
                f"--image={image}",
                "--command",
                "--",
                "/bin/true",
            ],
            kubeconfig=kubeconfig,
            timeout=60,
        )
        if create.returncode != 0:
            detail = (create.stderr or create.stdout or "").strip()
            last = f"oc run failed: {detail}"
            time.sleep(5)
            continue

        pod_deadline = min(time.time() + 45, deadline)
        pull_failed = False
        try:
            while time.time() < pod_deadline:
                pod = _oc_json(
                    ["get", "pod", name, "-n", namespace, "-o", "json"],
                    kubeconfig=kubeconfig,
                    timeout=30,
                )
                phase = (pod.get("status") or {}).get("phase") or ""
                statuses = (pod.get("status") or {}).get("containerStatuses") or []
                waiting = ""
                if statuses:
                    waiting = (
                        ((statuses[0].get("state") or {}).get("waiting") or {}).get(
                            "reason"
                        )
                        or ""
                    )
                last = f"phase={phase} waiting={waiting or '-'}"
                if phase in ("Succeeded", "Running"):
                    return
                if waiting in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName"):
                    pull_failed = True
                    break
                time.sleep(3)
        finally:
            _delete_pod(kubeconfig, name, namespace)

        if pull_failed:
            time.sleep(8)
            continue
        time.sleep(5)

    raise RuntimeError(f"verify pull timed out for {image} ({last})")


def ensure_cluster_redhat_registry_auth(
    *,
    secured_cluster_id: str | None = None,
    verify: bool = True,
    force_login: bool = False,
) -> dict[str, Any]:
    """Merge lab RSA into cluster pull-secret; optionally verify a registry.redhat.io pull.

    Idempotent when the cluster secret already has the same RSA auth bytes.
    """
    creds = load_lab_credentials()
    username, token = lab_rsa_credentials(creds)

    kc = ensure_oc(
        force=force_login,
        secured_cluster_id=(secured_cluster_id or "").strip() or None,
    )
    current = read_cluster_dockerconfig(kc)
    merged, changed, before_users = merge_rsa_into_dockerconfig(
        current, username, token
    )

    result: dict[str, Any] = {
        "kubeconfig": str(kc),
        "changed": changed,
        "rsaUsername": username,
        "hosts": list(RH_REGISTRY_HOSTS),
        "previousUsers": before_users,
        "verified": False,
    }

    if changed:
        write_cluster_dockerconfig(kc, merged)
        result["updated"] = True
    else:
        result["updated"] = False

    # Machine Config Operator re-embeds the secret into ControllerConfig and
    # writes /var/lib/kubelet/config.json on nodes (often without a reboot).
    # Do not treat API secret update alone as "nodes can pull."
    mco_ok = wait_for_mco_pull_secret_user(kc, username, timeout_s=120)
    result["mcoEmbedded"] = mco_ok
    if not mco_ok:
        raise RuntimeError(
            "updated "
            f"{PULL_SECRET_NS}/{PULL_SECRET_NAME} with lab RSA, but Machine Config "
            "ControllerConfig has not embedded that username for registry.redhat.io "
            "yet. Retry in a minute; if it persists, check "
            "`oc get mcp` / machine-config-controller logs."
        )

    if verify:
        try:
            # Nodes can lag tens of seconds after ControllerConfig updates.
            verify_registry_pull(kc, timeout_s=240)
            result["verified"] = True
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "lab Registry Service Account is in "
                f"{PULL_SECRET_NS}/{PULL_SECRET_NAME} and ControllerConfig, but a "
                f"registry.redhat.io pull still failed ({exc}). Check the RSA token "
                "under Lab credentials → Integration Secrets, then retry."
            ) from exc

    return result


def format_ensure_report(info: dict[str, Any]) -> str:
    lines = [
        "OK - cluster registry.redhat.io auth from lab RSA",
        f"  rsa user   : {info.get('rsaUsername')}",
        f"  hosts      : {', '.join(info.get('hosts') or [])}",
        f"  pull-secret: {'updated' if info.get('updated') else 'already matched'}",
    ]
    prev = info.get("previousUsers") or {}
    if prev:
        bits = [f"{h}={u or '(none)'}" for h, u in prev.items()]
        lines.append(f"  previous   : {', '.join(bits)}")
    lines.append(
        f"  mco embed  : {'yes' if info.get('mcoEmbedded') else 'no'}"
    )
    if info.get("verified"):
        lines.append("  verify     : pull ok")
    else:
        lines.append("  verify     : skipped")
    lines.append(f"  kubeconfig : {info.get('kubeconfig')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m lib.cluster_pull_secret",
        description=(
            "Merge lab Registry Service Account into the cluster global "
            "pull-secret for registry.redhat.io (OLM / OperatorHub)."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ensure = sub.add_parser(
        "ensure",
        help="Merge lab RSA into openshift-config/pull-secret and verify pull",
    )
    p_ensure.add_argument(
        "--secured-cluster-id",
        default="",
        help="Secured cluster id (default: soft-default SC)",
    )
    p_ensure.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip one-shot registry.redhat.io pull probe",
    )
    p_ensure.add_argument(
        "--force-login",
        action="store_true",
        help="Force oc login refresh before reading/writing the pull-secret",
    )
    p_ensure.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON",
    )
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    if args.cmd == "ensure":
        try:
            info = ensure_cluster_redhat_registry_auth(
                secured_cluster_id=(args.secured_cluster_id or "").strip() or None,
                verify=not bool(args.no_verify),
                force_login=bool(args.force_login),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR - {exc}", file=sys.stderr)
            return 1
        if args.json:
            # Never echo token material; report is already sanitized.
            print(json.dumps(info, indent=2))
        else:
            print(format_ensure_report(info))
        return 0

    parser.error(f"unknown command {args.cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
