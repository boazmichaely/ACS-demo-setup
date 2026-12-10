#!/usr/bin/env python3
"""policy-as-code helper — refresh data/, disable system policies, apply CRs."""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import central as C  # noqa: E402
from lib.openshift import CENTRAL_ONLY_SC_ID, ensure_oc  # noqa: E402

MODULE_ID = "policy-as-code"
MODULE_DIR = Path(__file__).resolve().parent
DATA_DIR = MODULE_DIR / "data"
RAW_DIR = DATA_DIR / "raw-system-policies"
SYSTEM_POLICIES_DIR = DATA_DIR / "system-policies"
CACHE_ROOT = ROOT / ".cache" / MODULE_ID
SAVE_AS_ZIP_PATH = "/api/policy/custom-resource/save-as-zip"
POLICY_NAME_PREFIX = "(As Code) "
CR_NAME_PREFIX = "as-code-"
OWNERSHIP_LABEL_KEY = "acs-demo-setup/module"
OWNERSHIP_LABEL_VALUE = MODULE_ID
OWNERSHIP_LABEL = f"{OWNERSHIP_LABEL_KEY}={OWNERSHIP_LABEL_VALUE}"
GITOPS_TREE_PATH = "modules/policy-as-code/data/system-policies"
SCHEMA_VERSION = 1
DEFAULT_CENTRAL_NS = "stackrox"

OOTB_ONLY_SPEC_KEYS = ("isDefault", "criteriaLocked", "mitreVectorsLocked")
STRIP_SPEC_KEYS = OOTB_ONLY_SPEC_KEYS + (
    "id",
    "lastUpdated",
    "source",
    "SORT_name",
    "SORT_lifecycleStage",
    "SORT_enforcement",
)
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I,
)


def _load_yaml():
    try:
        import yaml  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "PyYAML required (use gui/.venv/bin/python or ACS_DEMO_PYTHON)"
        ) from exc
    return yaml


def _slug_from_metadata_name(name: str) -> str:
    s = (name or "").strip().lower()
    if s.startswith(CR_NAME_PREFIX):
        s = s[len(CR_NAME_PREFIX) :]
    return s.strip("-.") or "policy"


def _as_code_policy_name(original: str) -> str:
    name = (original or "").strip()
    if name.startswith(POLICY_NAME_PREFIX):
        return name
    return f"{POLICY_NAME_PREFIX}{name}"


def _as_code_cr_name(slug: str) -> str:
    return f"{CR_NAME_PREFIX}{_slug_from_metadata_name(slug)}"


def _reset_module_owned_dir(dest: Path) -> None:
    """Wipe dest. Module-owned snapshot dirs under data/ (not user data)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)


def emit_status_line(state: str, message: str) -> None:
    print(f"{MODULE_ID}\t{state}\t{message}")


def emit_sections(sections: list) -> None:
    print(
        "ACS_SECTIONS_JSON="
        + json.dumps({"sections": sections}, separators=(",", ":"))
    )


def _normalize_plane(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if not s or s in ("central", "both"):
        return None
    if s in ("central-api", "central-ocp"):
        return s
    raise ValueError(f"unsupported plane {raw!r} (want central-api|central-ocp or omit)")


def _wants_api(plane: str | None) -> bool:
    return plane is None or plane == "central-api"


def _wants_ocp(plane: str | None) -> bool:
    return plane is None or plane == "central-ocp"


def _lab_id(creds: dict) -> str:
    return str(creds.get("_activeLabId") or creds.get("labId") or "unknown-lab").strip()


def _endpoint_fingerprint(base: str) -> str:
    try:
        return urllib.parse.urlparse(base).netloc or base
    except Exception:
        return base


def _cache_lab_dir(lab_id: str) -> Path:
    return CACHE_ROOT / lab_id


def _latest_pointer_path(lab_id: str) -> Path:
    return _cache_lab_dir(lab_id) / "latest.json"


def _read_latest_backup(lab_id: str) -> dict[str, Any] | None:
    ptr = _latest_pointer_path(lab_id)
    if not ptr.is_file():
        return None
    try:
        meta = json.loads(ptr.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    rel = str(meta.get("dir") or "").strip()
    if not rel:
        return None
    path = _cache_lab_dir(lab_id) / rel / "install-backup.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    data["_backupPath"] = str(path)
    data["_backupDir"] = str(path.parent)
    return data


def _write_backup(lab_id: str, payload: dict[str, Any]) -> Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest_dir = _cache_lab_dir(lab_id) / stamp
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / "install-backup.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    _latest_pointer_path(lab_id).write_text(
        json.dumps({"dir": stamp, "path": str(path)}, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def _list_default_policies(
    base: str, authorization: str, creds: dict
) -> list[dict]:
    code, body = C.central_request(
        base, authorization, "GET", "/v1/policies", creds=creds
    )
    if code != 200 or not isinstance(body, dict):
        raise RuntimeError(f"GET /v1/policies failed ({code}): {body!r}")
    policies = body.get("policies") or []
    if not isinstance(policies, list):
        raise RuntimeError(f"GET /v1/policies unexpected body: {body!r}")
    defaults = [p for p in policies if isinstance(p, dict) and p.get("isDefault")]
    defaults.sort(key=lambda p: (p.get("name") or "").casefold())
    return defaults


def _download_custom_resource_zip(
    base: str,
    authorization: str,
    creds: dict,
    policy_ids: list[str],
) -> bytes:
    if not policy_ids:
        raise RuntimeError("no policy ids to export")
    url = f"{base.rstrip('/')}{SAVE_AS_ZIP_PATH}"
    data = json.dumps({"ids": policy_ids}).encode("utf-8")
    auth_header = (
        authorization
        if authorization.lower().startswith(("bearer ", "basic "))
        else f"Bearer {authorization}"
    )
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": auth_header,
            "Content-Type": "application/json",
            "Accept": "application/zip,*/*",
        },
    )
    context = C.ssl_context_for_central(creds)
    try:
        with urllib.request.urlopen(request, context=context, timeout=180) as response:
            raw = response.read()
            ctype = (response.headers.get("Content-Type") or "").lower()
            if response.status != 200:
                raise RuntimeError(
                    f"{SAVE_AS_ZIP_PATH} returned {response.status}: {raw[:200]!r}"
                )
            if "zip" not in ctype and not raw.startswith(b"PK"):
                raise RuntimeError(
                    f"{SAVE_AS_ZIP_PATH} expected zip, got Content-Type={ctype!r} "
                    f"prefix={raw[:80]!r}"
                )
            return raw
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"{SAVE_AS_ZIP_PATH} failed ({exc.code}): {err_body[:500]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"cannot reach Central for {SAVE_AS_ZIP_PATH}: {exc}") from exc


def _unzip_yamls(zip_bytes: bytes, dest: Path) -> list[str]:
    _reset_module_owned_dir(dest)
    written: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = Path(info.filename).name
            if not name.endswith(".yaml"):
                continue
            (dest / name).write_bytes(zf.read(info))
            written.append(name)
    written.sort()
    return written


def _sanitize_notifiers(notifiers: Any) -> list[str] | None:
    if not notifiers:
        return None
    if not isinstance(notifiers, list):
        return None
    kept: list[str] = []
    for n in notifiers:
        if not isinstance(n, str):
            continue
        s = n.strip()
        if not s or UUID_RE.match(s):
            continue
        kept.append(s)
    return kept or None


def transform_doc(doc: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
    """Apply §7.7 to one SecurityPolicy mapping → (doc, cr_name, policy_name)."""
    meta = doc.setdefault("metadata", {})
    if not isinstance(meta, dict):
        raise ValueError("metadata must be a mapping")
    spec = doc.setdefault("spec", {})
    if not isinstance(spec, dict):
        raise ValueError("spec must be a mapping")

    old_cr = str(meta.get("name") or "policy")
    old_pn = str(spec.get("policyName") or old_cr)
    original_pn = (
        old_pn[len(POLICY_NAME_PREFIX) :]
        if old_pn.startswith(POLICY_NAME_PREFIX)
        else old_pn
    )
    new_pn = _as_code_policy_name(original_pn)
    new_cr = _as_code_cr_name(old_cr)

    labels = meta.get("labels")
    if not isinstance(labels, dict):
        labels = {}
    labels[OWNERSHIP_LABEL_KEY] = OWNERSHIP_LABEL_VALUE
    meta["labels"] = labels
    meta["name"] = new_cr

    for key in STRIP_SPEC_KEYS:
        spec.pop(key, None)

    spec["policyName"] = new_pn
    cleaned = _sanitize_notifiers(spec.get("notifiers"))
    if cleaned is None:
        spec.pop("notifiers", None)
    else:
        spec["notifiers"] = cleaned

    return doc, new_cr, new_pn


def cmd_capture(*, dry_run: bool = False) -> int:
    """Zip export → data/raw-system-policies/ (wipes dir first)."""
    creds = C.load_lab_credentials()
    base, authorization = C.central_connection(creds)
    auth_err = C.check_central_auth(base, authorization, creds=creds)
    if auth_err:
        print(auth_err, file=sys.stderr)
        return 1

    defaults = _list_default_policies(base, authorization, creds)
    ids = [p["id"] for p in defaults if p.get("id")]
    print(
        f"{MODULE_ID}: capture — {len(defaults)} system policies via {SAVE_AS_ZIP_PATH}",
        file=sys.stderr,
    )
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would wipe module-owned {RAW_DIR} "
            f"then write {len(ids)} YAMLs",
            file=sys.stderr,
        )
        return 0

    zip_bytes = _download_custom_resource_zip(base, authorization, creds, ids)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    written = _unzip_yamls(zip_bytes, RAW_DIR)
    meta = {
        "moduleId": MODULE_ID,
        "step": "capture",
        "source": SAVE_AS_ZIP_PATH,
        "systemPolicyCount": len(ids),
        "yamlCount": len(written),
        "files": written,
    }
    (DATA_DIR / "extract-manifest.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"{MODULE_ID}: wrote {len(written)} raw YAMLs → {RAW_DIR}",
        file=sys.stderr,
    )
    if len(written) != len(ids):
        print(
            f"{MODULE_ID}: warning: requested {len(ids)}, got {len(written)} YAML files",
            file=sys.stderr,
        )
        return 1
    return 0


def _transform_raw_to_owned(*, dry_run: bool = False) -> list[dict[str, str]]:
    """Transform raw → system-policies/. Returns appliedCRs-shaped dicts."""
    yaml = _load_yaml()
    if not RAW_DIR.is_dir():
        raise RuntimeError(f"missing {RAW_DIR} — capture first")
    files = sorted(RAW_DIR.glob("*.yaml"))
    if not files:
        raise RuntimeError(f"no YAML files in {RAW_DIR}")

    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would wipe module-owned {SYSTEM_POLICIES_DIR} "
            f"then transform {len(files)} files",
            file=sys.stderr,
        )
        return []

    _reset_module_owned_dir(SYSTEM_POLICIES_DIR)
    applied: list[dict[str, str]] = []
    for path in files:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            print(f"{MODULE_ID}: skip non-mapping {path.name}", file=sys.stderr)
            continue
        try:
            out, new_cr, new_pn = transform_doc(doc)
        except ValueError as exc:
            print(f"{MODULE_ID}: skip {path.name}: {exc}", file=sys.stderr)
            continue
        out_path = SYSTEM_POLICIES_DIR / f"{new_cr}.yaml"
        out_path.write_text(
            yaml.safe_dump(out, sort_keys=False, default_flow_style=False),
            encoding="utf-8",
        )
        applied.append(
            {
                "name": new_cr,
                "policyName": new_pn,
                "sourceFile": f"system-policies/{out_path.name}",
            }
        )

    applied.sort(key=lambda x: x["name"])
    print(
        f"{MODULE_ID}: transform — wrote {len(applied)} owned-shaped YAMLs → "
        f"{SYSTEM_POLICIES_DIR}",
        file=sys.stderr,
    )
    if len(applied) != len(files):
        raise RuntimeError(
            f"transform incomplete: {len(applied)} written from {len(files)} raw"
        )
    return applied


def cmd_transform(*, dry_run: bool = False) -> int:
    try:
        _transform_raw_to_owned(dry_run=dry_run)
    except RuntimeError as exc:
        print(f"{MODULE_ID}: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_phase0(*, dry_run: bool = False) -> int:
    """Legacy spike alias: capture then transform (same refresh as --run)."""
    rc = cmd_capture(dry_run=dry_run)
    if rc != 0:
        return rc
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would then transform raw → {SYSTEM_POLICIES_DIR}",
            file=sys.stderr,
        )
        return 0
    return cmd_transform(dry_run=False)


def _refresh_data_dirs(
    *,
    dry_run: bool,
    base: str,
    authorization: str,
    creds: dict,
) -> list[dict[str, str]]:
    """Wipe raw+owned, capture, transform. Returns appliedCRs entries (sans namespace)."""
    defaults = _list_default_policies(base, authorization, creds)
    ids = [str(p["id"]) for p in defaults if p.get("id")]
    print(
        f"{MODULE_ID}: refresh — wipe data dirs, capture {len(ids)} system policies",
        file=sys.stderr,
    )
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would wipe {RAW_DIR} and {SYSTEM_POLICIES_DIR}, "
            f"then capture+transform {len(ids)} policies",
            file=sys.stderr,
        )
        return []

    _reset_module_owned_dir(RAW_DIR)
    _reset_module_owned_dir(SYSTEM_POLICIES_DIR)
    zip_bytes = _download_custom_resource_zip(base, authorization, creds, ids)
    written = _unzip_yamls(zip_bytes, RAW_DIR)
    if len(written) != len(ids):
        raise RuntimeError(f"capture incomplete: {len(written)} YAMLs for {len(ids)} ids")
    (DATA_DIR / "extract-manifest.json").write_text(
        json.dumps(
            {
                "moduleId": MODULE_ID,
                "step": "run-refresh",
                "source": SAVE_AS_ZIP_PATH,
                "systemPolicyCount": len(ids),
                "yamlCount": len(written),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return _transform_raw_to_owned(dry_run=False)


def _system_policies_backup_rows(defaults: list[dict]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in defaults:
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        rows.append(
            {
                "id": pid,
                "name": str(p.get("name") or ""),
                "disabled": bool(p.get("disabled")),
            }
        )
    return rows


def _any_system_still_enabled(defaults: list[dict]) -> bool:
    return any(not bool(p.get("disabled")) for p in defaults)


def _get_full_policy(
    base: str, authorization: str, creds: dict, policy_id: str
) -> dict[str, Any]:
    code, body = C.central_request(
        base, authorization, "GET", f"/v1/policies/{policy_id}", creds=creds
    )
    if code != 200 or not isinstance(body, dict):
        raise RuntimeError(f"GET /v1/policies/{policy_id} failed ({code}): {body!r}")
    return body


def _put_policy(
    base: str, authorization: str, creds: dict, policy: dict[str, Any]
) -> None:
    pid = str(policy.get("id") or "").strip()
    if not pid:
        raise RuntimeError("policy missing id for PUT")
    code, body = C.central_request(
        base,
        authorization,
        "PUT",
        f"/v1/policies/{pid}",
        policy,
        creds=creds,
    )
    if code not in (200, 201):
        raise RuntimeError(f"PUT /v1/policies/{pid} failed ({code}): {body!r}")


def _set_policy_disabled(
    base: str,
    authorization: str,
    creds: dict,
    policy_id: str,
    disabled: bool,
    *,
    dry_run: bool,
) -> None:
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would set policy {policy_id} disabled={disabled}",
            file=sys.stderr,
        )
        return
    full = _get_full_policy(base, authorization, creds, policy_id)
    if bool(full.get("disabled")) == disabled:
        return
    payload = dict(full)
    payload["disabled"] = disabled
    _put_policy(base, authorization, creds, payload)


def _disable_system_policies(
    base: str,
    authorization: str,
    creds: dict,
    rows: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> int:
    """Disable every system policy in rows. Returns count flipped to disabled."""
    flipped = 0
    for i, row in enumerate(rows, 1):
        pid = row["id"]
        if dry_run:
            if not row.get("disabled"):
                flipped += 1
            continue
        full = _get_full_policy(base, authorization, creds, pid)
        if bool(full.get("disabled")):
            continue
        payload = dict(full)
        payload["disabled"] = True
        _put_policy(base, authorization, creds, payload)
        flipped += 1
        if i % 20 == 0 or i == len(rows):
            print(
                f"{MODULE_ID}: disable progress {i}/{len(rows)} "
                f"(flipped={flipped})",
                file=sys.stderr,
            )
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would disable {flipped} currently-enabled "
            f"system policies ({len(rows)} total)",
            file=sys.stderr,
        )
    return flipped


def _restore_system_policies(
    base: str,
    authorization: str,
    creds: dict,
    rows: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> tuple[int, int]:
    """Restore disabled flags from backup. Returns (restored, skipped)."""
    restored = 0
    skipped = 0
    for row in rows:
        pid = str(row.get("id") or "").strip()
        if not pid:
            skipped += 1
            continue
        want = bool(row.get("disabled"))
        if dry_run:
            restored += 1
            continue
        try:
            full = _get_full_policy(base, authorization, creds, pid)
        except RuntimeError as exc:
            print(f"{MODULE_ID}: skip restore {pid}: {exc}", file=sys.stderr)
            skipped += 1
            continue
        if bool(full.get("disabled")) == want:
            continue
        payload = dict(full)
        payload["disabled"] = want
        _put_policy(base, authorization, creds, payload)
        restored += 1
    return restored, skipped


def _ensure_central_oc() -> Path:
    """Login to Central's OpenShift; fall back to password if apiToken is stale."""
    try:
        return ensure_oc(secured_cluster_id=CENTRAL_ONLY_SC_ID)
    except RuntimeError as exc:
        msg = str(exc).lower()
        if "token" not in msg and "login" not in msg:
            raise
        from lib.lab_doc import active_lab, empty_secured_cluster
        from lib.openshift import (
            _flat_creds_for_sc,
            _openshift_block,
            _run_oc,
            expected_api_url,
            kubeconfig_path_for_secured_cluster,
            oc_whoami_ok,
        )

        v2 = C.load_lab_document()
        lab = active_lab(v2)
        lab_id = str(lab.get("id") or "").strip()
        sc = empty_secured_cluster(
            sc_id=CENTRAL_ONLY_SC_ID, name="central", same_as_central=True
        )
        doc = _flat_creds_for_sc(lab, sc)
        ocp = _openshift_block(doc)
        user = (ocp.get("adminUsername") or "").strip()
        password = (ocp.get("adminPassword") or "").strip()
        if not user or not password:
            raise
        api = expected_api_url(doc)
        kc = kubeconfig_path_for_secured_cluster(lab_id, CENTRAL_ONLY_SC_ID)
        print(
            f"{MODULE_ID}: oc apiToken login failed; retrying with admin password",
            file=sys.stderr,
        )
        login = _run_oc(
            [
                "login",
                api,
                f"--username={user}",
                f"--password={password}",
                "--insecure-skip-tls-verify=true",
            ],
            kubeconfig=kc,
            timeout=90,
        )
        if login.returncode != 0 or not oc_whoami_ok(kc):
            detail = (login.stderr or login.stdout or "").strip()
            raise RuntimeError(
                f"oc password login to {api} failed: {detail or exc}"
            ) from exc
        os.environ["KUBECONFIG"] = str(kc)
        return kc


def _run_oc(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["oc", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            (proc.stderr or proc.stdout or f"oc {' '.join(args)} failed").strip()
        )
    return proc


def _detect_central_namespace() -> str:
    for ns in ("stackrox", "rhacs-operator", "acs-central"):
        proc = _run_oc(["get", "sa", "central", "-n", ns, "-o", "name"], check=False)
        if proc.returncode == 0:
            return ns
    return DEFAULT_CENTRAL_NS


def _crd_present() -> bool:
    proc = _run_oc(
        ["get", "crd", "securitypolicies.config.stackrox.io", "-o", "name"],
        check=False,
    )
    return proc.returncode == 0


def _list_owned_crs(namespace: str) -> list[dict[str, str]]:
    proc = _run_oc(
        [
            "get",
            "securitypolicies.config.stackrox.io",
            "-n",
            namespace,
            "-l",
            OWNERSHIP_LABEL,
            "-o",
            "json",
        ],
        check=False,
    )
    if proc.returncode != 0:
        return []
    try:
        items = (json.loads(proc.stdout).get("items") or [])
    except json.JSONDecodeError:
        return []
    out: list[dict[str, str]] = []
    for item in items:
        meta = item.get("metadata") or {}
        spec = item.get("spec") or {}
        name = str(meta.get("name") or "")
        if not name:
            continue
        out.append(
            {
                "name": name,
                "namespace": str(meta.get("namespace") or namespace),
                "policyName": str(spec.get("policyName") or ""),
            }
        )
    out.sort(key=lambda x: x["name"])
    return out


def _apply_owned_crs(
    namespace: str,
    applied: list[dict[str, str]],
    *,
    dry_run: bool,
) -> int:
    if not SYSTEM_POLICIES_DIR.is_dir():
        raise RuntimeError(f"missing apply source {SYSTEM_POLICIES_DIR}")
    files = sorted(SYSTEM_POLICIES_DIR.glob("*.yaml"))
    if not files:
        raise RuntimeError(f"no YAMLs to apply under {SYSTEM_POLICIES_DIR}")
    if dry_run:
        print(
            f"{MODULE_ID}: dry-run — would oc apply -n {namespace} "
            f"{len(files)} SecurityPolicy CRs from {SYSTEM_POLICIES_DIR}",
            file=sys.stderr,
        )
        return len(files)

    # Ensure namespace on each apply; directory apply is fine with -n
    proc = _run_oc(
        ["apply", "-n", namespace, "-f", str(SYSTEM_POLICIES_DIR)],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            (proc.stderr or proc.stdout or "oc apply failed").strip()
        )
    if proc.stdout.strip():
        # Keep noise low: summarize
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        print(
            f"{MODULE_ID}: oc apply — {len(lines)} resources reported "
            f"in {namespace}",
            file=sys.stderr,
        )
    # Verify label presence on allowlist
    present = {c["name"] for c in _list_owned_crs(namespace)}
    missing = [a["name"] for a in applied if a["name"] not in present]
    if missing:
        raise RuntimeError(
            f"after apply, {len(missing)} owned CRs missing "
            f"(sample: {missing[:5]})"
        )
    return len(files)


def _delete_owned_crs(
    namespace: str,
    allowlist: list[dict[str, Any]],
    *,
    dry_run: bool,
) -> tuple[int, int]:
    deleted = 0
    skipped = 0
    for entry in allowlist:
        name = str(entry.get("name") or "").strip()
        ns = str(entry.get("namespace") or namespace).strip() or namespace
        if not name:
            skipped += 1
            continue
        if dry_run:
            deleted += 1
            continue
        proc = _run_oc(
            [
                "get",
                "securitypolicies.config.stackrox.io",
                name,
                "-n",
                ns,
                "-o",
                "json",
            ],
            check=False,
        )
        if proc.returncode != 0:
            skipped += 1
            continue
        try:
            item = json.loads(proc.stdout)
        except json.JSONDecodeError:
            skipped += 1
            continue
        labels = (item.get("metadata") or {}).get("labels") or {}
        if labels.get(OWNERSHIP_LABEL_KEY) != OWNERSHIP_LABEL_VALUE:
            print(
                f"{MODULE_ID}: refuse delete {ns}/{name}: missing ownership label",
                file=sys.stderr,
            )
            skipped += 1
            continue
        del_proc = _run_oc(
            [
                "delete",
                "securitypolicies.config.stackrox.io",
                name,
                "-n",
                ns,
                "--wait=false",
            ],
            check=False,
        )
        if del_proc.returncode != 0:
            print(
                f"{MODULE_ID}: delete failed {ns}/{name}: "
                f"{(del_proc.stderr or del_proc.stdout or '').strip()}",
                file=sys.stderr,
            )
            skipped += 1
            continue
        deleted += 1
    return deleted, skipped


def _load_applied_from_disk(namespace: str) -> list[dict[str, str]]:
    yaml = _load_yaml()
    applied: list[dict[str, str]] = []
    if not SYSTEM_POLICIES_DIR.is_dir():
        return applied
    for path in sorted(SYSTEM_POLICIES_DIR.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            continue
        meta = doc.get("metadata") or {}
        spec = doc.get("spec") or {}
        name = str(meta.get("name") or path.stem)
        applied.append(
            {
                "namespace": namespace,
                "name": name,
                "policyName": str(spec.get("policyName") or ""),
                "sourceFile": f"system-policies/{path.name}",
            }
        )
    return applied


def cmd_run(*, dry_run: bool = False, plane: str | None = None) -> int:
    plane = _normalize_plane(plane)
    creds = C.load_lab_credentials()
    lab_id = _lab_id(creds)
    base = ""
    authorization = ""

    if _wants_api(plane):
        base, authorization = C.central_connection(creds)
        auth_err = C.check_central_auth(base, authorization, creds=creds)
        if auth_err:
            print(auth_err, file=sys.stderr)
            emit_status_line("error", "Central API auth failed")
            return 1

    central_ns = DEFAULT_CENTRAL_NS
    if _wants_ocp(plane):
        try:
            _ensure_central_oc()
            if not _crd_present():
                raise RuntimeError(
                    "SecurityPolicy CRD missing "
                    "(securitypolicies.config.stackrox.io)"
                )
            central_ns = _detect_central_namespace()
        except RuntimeError as exc:
            print(f"{MODULE_ID}: central-ocp: {exc}", file=sys.stderr)
            emit_status_line("error", f"central-ocp: {exc}")
            return 1

    applied_meta: list[dict[str, str]] = []
    system_rows: list[dict[str, Any]] = []

    if _wants_api(plane):
        defaults = _list_default_policies(base, authorization, creds)
        latest = _read_latest_backup(lab_id)
        if _any_system_still_enabled(defaults):
            system_rows = _system_policies_backup_rows(defaults)
        elif latest and isinstance(latest.get("systemPolicies"), list):
            print(
                f"{MODULE_ID}: system policies already disabled — "
                "reusing enablement map from latest backup",
                file=sys.stderr,
            )
            system_rows = list(latest["systemPolicies"])
        else:
            print(
                f"{MODULE_ID}: all system policies disabled but no prior "
                "enablement backup — refuse (cannot restore later)",
                file=sys.stderr,
            )
            emit_status_line("error", "no pre-disable enablement map")
            return 1

        if dry_run:
            print(
                f"{MODULE_ID}: dry-run — would wipe+refresh data/, write backup "
                f"({len(system_rows)} system policies), disable enabled ones, "
                f"then apply CRs in {central_ns}",
                file=sys.stderr,
            )
            # Still describe capture counts
            _refresh_data_dirs(
                dry_run=True, base=base, authorization=authorization, creds=creds
            )
            if _wants_ocp(plane):
                _apply_owned_crs(central_ns, [], dry_run=True)
            emit_status_line("ok", "dry-run: run plan printed")
            return 0

        applied_meta = _refresh_data_dirs(
            dry_run=False, base=base, authorization=authorization, creds=creds
        )
        for row in applied_meta:
            row["namespace"] = central_ns

        backup = {
            "schemaVersion": SCHEMA_VERSION,
            "moduleId": MODULE_ID,
            "labId": lab_id,
            "capturedAt": dt.datetime.now(dt.timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "centralEndpointFingerprint": _endpoint_fingerprint(base),
            "centralNamespace": central_ns,
            "gitopsTreePath": GITOPS_TREE_PATH,
            "ownershipLabel": OWNERSHIP_LABEL,
            "systemPolicies": system_rows,
            "appliedCRs": applied_meta,
        }
        backup_path = _write_backup(lab_id, backup)
        print(f"{MODULE_ID}: wrote install backup → {backup_path}", file=sys.stderr)

        flipped = _disable_system_policies(
            base, authorization, creds, system_rows, dry_run=False
        )
        print(
            f"{MODULE_ID}: disabled {flipped} system policies "
            f"(map size {len(system_rows)})",
            file=sys.stderr,
        )
    else:
        # central-ocp only: apply existing tree - only after system policies
        # are already disabled (Clone and Own order: export/disable then apply).
        if dry_run:
            _apply_owned_crs(central_ns, [], dry_run=True)
            emit_status_line("ok", "dry-run: would apply existing data/system-policies")
            return 0
        try:
            base, authorization = C.central_connection(creds)
            defaults = _list_default_policies(base, authorization, creds)
            still_on = sum(1 for p in defaults if not p.get("disabled"))
            if still_on:
                print(
                    f"{MODULE_ID}: refuse apply: {still_on} system policies still "
                    "enabled - run central-api plane first (export/disable before "
                    "oc apply)",
                    file=sys.stderr,
                )
                emit_status_line("error", "apply blocked: disable system policies first")
                return 1
        except RuntimeError as exc:
            print(
                f"{MODULE_ID}: cannot verify system policies before apply: {exc}",
                file=sys.stderr,
            )
            emit_status_line("error", "cannot verify disable before apply")
            return 1
        applied_meta = _load_applied_from_disk(central_ns)
        if not applied_meta:
            print(
                f"{MODULE_ID}: central-ocp-only run needs existing "
                f"{SYSTEM_POLICIES_DIR}",
                file=sys.stderr,
            )
            return 1

    if _wants_ocp(plane):
        if not applied_meta:
            applied_meta = _load_applied_from_disk(central_ns)
        n = _apply_owned_crs(central_ns, applied_meta, dry_run=dry_run)
        print(
            f"{MODULE_ID}: applied {n} SecurityPolicy CRs in {central_ns}",
            file=sys.stderr,
        )

    emit_status_line(
        "ok",
        f"owned {len(applied_meta)} CRs; system map {len(system_rows) or 'n/a'}",
    )
    return 0


def cmd_uninstall(*, dry_run: bool = False, plane: str | None = None) -> int:
    plane = _normalize_plane(plane)
    creds = C.load_lab_credentials()
    lab_id = _lab_id(creds)
    backup = _read_latest_backup(lab_id)
    if not backup:
        print(
            f"{MODULE_ID}: no install backup for lab {lab_id} — refuse uninstall",
            file=sys.stderr,
        )
        emit_status_line("error", "no install backup")
        return 1
    if backup.get("labId") and backup.get("labId") != lab_id:
        print(
            f"{MODULE_ID}: backup labId mismatch "
            f"({backup.get('labId')} != {lab_id})",
            file=sys.stderr,
        )
        emit_status_line("error", "backup lab mismatch")
        return 1

    namespace = str(backup.get("centralNamespace") or DEFAULT_CENTRAL_NS)
    allowlist = list(backup.get("appliedCRs") or [])
    system_rows = list(backup.get("systemPolicies") or [])

    if dry_run:
        print(
            f"{MODULE_ID}: dry-run uninstall\n"
            f"  backup: {backup.get('_backupPath')}\n"
            f"  would delete {len(allowlist)} owned CRs in {namespace} "
            f"(label {OWNERSHIP_LABEL})\n"
            f"  would restore {len(system_rows)} system policy enablement flags",
            file=sys.stderr,
        )
        emit_status_line("ok", "dry-run: uninstall plan printed")
        return 0

    if _wants_ocp(plane):
        try:
            _ensure_central_oc()
        except RuntimeError as exc:
            print(f"{MODULE_ID}: central-ocp: {exc}", file=sys.stderr)
            emit_status_line("error", f"central-ocp: {exc}")
            return 1
        deleted, skipped = _delete_owned_crs(
            namespace, allowlist, dry_run=False
        )
        print(
            f"{MODULE_ID}: deleted {deleted} CRs (skipped {skipped})",
            file=sys.stderr,
        )

    if _wants_api(plane):
        base, authorization = C.central_connection(creds)
        auth_err = C.check_central_auth(base, authorization, creds=creds)
        if auth_err:
            print(auth_err, file=sys.stderr)
            emit_status_line("error", "Central API auth failed")
            return 1
        fp = _endpoint_fingerprint(base)
        if backup.get("centralEndpointFingerprint") and backup[
            "centralEndpointFingerprint"
        ] != fp:
            print(
                f"{MODULE_ID}: endpoint fingerprint mismatch "
                f"({backup.get('centralEndpointFingerprint')} != {fp})",
                file=sys.stderr,
            )
            emit_status_line("error", "backup endpoint mismatch")
            return 1
        restored, skipped = _restore_system_policies(
            base, authorization, creds, system_rows, dry_run=False
        )
        print(
            f"{MODULE_ID}: restored {restored} system enablement flags "
            f"(skipped {skipped})",
            file=sys.stderr,
        )

    emit_status_line("ok", "uninstall complete")
    return 0


def cmd_status(*, plane: str | None = None) -> int:
    plane = _normalize_plane(plane)
    sections: list[dict[str, Any]] = []
    state = "ok"
    messages: list[str] = []

    n_raw = len(list(RAW_DIR.glob("*.yaml"))) if RAW_DIR.is_dir() else 0
    n_owned = (
        len(list(SYSTEM_POLICIES_DIR.glob("*.yaml")))
        if SYSTEM_POLICIES_DIR.is_dir()
        else 0
    )

    creds: dict[str, Any] | None = None
    lab_id = "unknown-lab"
    backup = None
    try:
        creds = C.load_lab_credentials()
        lab_id = _lab_id(creds)
        backup = _read_latest_backup(lab_id)
    except Exception as exc:
        state = "error"
        messages.append(f"lab credentials: {exc}")

    # Preconditions / Central API
    api_ok = False
    defaults: list[dict] = []
    enabled_left = 0
    if _wants_api(plane) and creds is not None:
        try:
            base, authorization = C.central_connection(creds)
            auth_err = C.check_central_auth(base, authorization, creds=creds)
            if auth_err:
                state = "error"
                messages.append(auth_err)
                sections.append(
                    {
                        "group": "Preconditions",
                        "title": "Central API",
                        "summary": "auth failed",
                        "tag": "error",
                        "body": {"error": auth_err},
                        "bodyFormat": "json",
                    }
                )
            else:
                api_ok = True
                defaults = _list_default_policies(base, authorization, creds)
                enabled_left = sum(1 for p in defaults if not p.get("disabled"))
                sections.append(
                    {
                        "group": "Preconditions",
                        "title": "Central API",
                        "summary": f"{len(defaults)} system policies",
                        "tag": "ok",
                        "body": {
                            "systemPolicyCount": len(defaults),
                            "stillEnabled": enabled_left,
                            "endpoint": _endpoint_fingerprint(base),
                        },
                        "bodyFormat": "json",
                    }
                )
        except Exception as exc:
            state = "error"
            messages.append(str(exc))
            sections.append(
                {
                    "group": "Preconditions",
                    "title": "Central API",
                    "summary": "error",
                    "tag": "error",
                    "body": {"error": str(exc)},
                    "bodyFormat": "json",
                }
            )

    # central-ocp / CRD
    cr_count = 0
    central_ns = DEFAULT_CENTRAL_NS
    if _wants_ocp(plane):
        try:
            _ensure_central_oc()
            crd = _crd_present()
            central_ns = _detect_central_namespace() if crd else DEFAULT_CENTRAL_NS
            owned = _list_owned_crs(central_ns) if crd else []
            cr_count = len(owned)
            sections.append(
                {
                    "group": "Preconditions",
                    "title": "Policy as code",
                    "summary": "CRD ok" if crd else "CRD missing",
                    "tag": "ok" if crd else "error",
                    "body": {
                        "crd": "securitypolicies.config.stackrox.io",
                        "present": crd,
                        "centralNamespace": central_ns,
                    },
                    "bodyFormat": "json",
                }
            )
            if not crd:
                state = "error"
                messages.append("SecurityPolicy CRD missing")
            sections.append(
                {
                    "group": "Owned policies",
                    "title": "SecurityPolicy CRs",
                    "summary": f"{cr_count} in {central_ns}",
                    "tag": "ok" if (n_owned and cr_count == n_owned) else "warn",
                    "body": {
                        "namespace": central_ns,
                        "ownedCrCount": cr_count,
                        "yamlCount": n_owned,
                    },
                    "bodyFormat": "json",
                }
            )
        except Exception as exc:
            state = "error"
            messages.append(f"central-ocp: {exc}")
            sections.append(
                {
                    "group": "Preconditions",
                    "title": "Policy as code",
                    "summary": "oc error",
                    "tag": "error",
                    "body": {"error": str(exc)},
                    "bodyFormat": "json",
                }
            )

    sections.append(
        {
            "group": "Backup",
            "title": "Install backup",
            "summary": "present" if backup else "missing",
            "tag": "ok" if backup else "warn",
            "body": {
                "path": (backup or {}).get("_backupPath"),
                "capturedAt": (backup or {}).get("capturedAt"),
                "systemPolicyCount": len((backup or {}).get("systemPolicies") or []),
                "appliedCrCount": len((backup or {}).get("appliedCRs") or []),
                "labId": lab_id,
            },
            "bodyFormat": "json",
        }
    )
    sections.append(
        {
            "group": "Artifacts",
            "title": "YAML tree",
            "summary": f"raw={n_raw} owned={n_owned}",
            "tag": "ok" if (n_raw and n_owned and n_raw == n_owned) else "warn",
            "body": {
                "rawDir": str(RAW_DIR.relative_to(ROOT)),
                "ownedDir": str(SYSTEM_POLICIES_DIR.relative_to(ROOT)),
                "rawCount": n_raw,
                "ownedCount": n_owned,
            },
            "bodyFormat": "json",
        }
    )

    if api_ok:
        expect_disabled = bool(backup) and cr_count > 0
        tag = "ok" if (expect_disabled and enabled_left == 0) else "warn"
        if expect_disabled and enabled_left:
            if state == "ok":
                state = "needs-run"
            messages.append(f"system still enabled ({enabled_left})")
        sections.append(
            {
                "group": "System policies",
                "title": "Disable state",
                "summary": f"{enabled_left} still enabled / {len(defaults)} system",
                "tag": tag,
                "body": {
                    "systemTotal": len(defaults),
                    "stillEnabled": enabled_left,
                    "disabled": len(defaults) - enabled_left,
                },
                "bodyFormat": "json",
            }
        )

    # Aggregate state
    if state != "error":
        ownership_ok = bool(
            backup
            and n_owned
            and (not _wants_ocp(plane) or cr_count == n_owned)
            and (not _wants_api(plane) or enabled_left == 0)
        )
        if ownership_ok:
            state = "ok"
            msg = (
                f"owned {cr_count or n_owned} CRs; "
                f"{len(defaults) - enabled_left if defaults else '?'} system disabled"
            )
        else:
            state = "needs-run"
            msg = "; ".join(messages) if messages else (
                f"needs-run: backup={'yes' if backup else 'no'}, "
                f"yaml={n_owned}, crs={cr_count}, systemEnabled={enabled_left}"
            )
    else:
        msg = "; ".join(messages) or "policy-as-code status error"

    emit_sections(sections)
    emit_status_line(state, msg)
    return 0 if state != "error" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=MODULE_ID)
    parser.add_argument(
        "command",
        choices=(
            "status",
            "phase0",
            "extract-system-yamls",
            "capture",
            "transform",
            "run",
            "uninstall",
        ),
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--cli", action="store_true", help="ignored; shell compatibility")
    parser.add_argument(
        "--plane",
        default="",
        help="central-api | central-ocp (omit = both)",
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            return cmd_status(plane=args.plane or None)
        if args.command in ("phase0", "extract-system-yamls"):
            return cmd_phase0(dry_run=args.dry_run)
        if args.command == "capture":
            return cmd_capture(dry_run=args.dry_run)
        if args.command == "transform":
            return cmd_transform(dry_run=args.dry_run)
        if args.command == "run":
            return cmd_run(dry_run=args.dry_run, plane=args.plane or None)
        if args.command == "uninstall":
            return cmd_uninstall(dry_run=args.dry_run, plane=args.plane or None)
    except (RuntimeError, ValueError) as exc:
        print(f"{MODULE_ID}: {exc}", file=sys.stderr)
        emit_status_line("error", str(exc))
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
