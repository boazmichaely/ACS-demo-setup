"""Load and save lab-credentials.json (see config/lab-credentials.schema.json)."""

from __future__ import annotations

import base64
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT_FOR_LIB = Path(__file__).resolve().parent.parent
if str(REPO_ROOT_FOR_LIB) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT_FOR_LIB))

from lib.lab_doc import (  # noqa: E402
    LAB_CREDENTIALS_VERSION,
    active_lab,
    active_secured_cluster,
    empty_lab,
    empty_openshift,
    empty_secured_cluster,
    empty_v2_document,
    flatten_active_lab,
    lab_log_blurb,
    normalize_document,
    normalize_registry_auth,
)
from lib.acs_lightspeed_defaults import (  # noqa: E402
    effective_open_shift_lightspeed,
    load_defaults as load_acs_lightspeed_defaults,
    store_open_shift_lightspeed_override,
)
from lib.slack_notifier_defaults import (  # noqa: E402
    effective_slack_notifier,
    load_defaults as load_slack_notifier_defaults,
    store_slack_notifier_override,
)

DEFAULT_RELATIVE_PATH = "lab-credentials.json"
LEGACY_RELATIVE_PATH = "central-credentials.json"
BACKUP_DIR_RELATIVE = Path(".cache") / "lab-credentials-backups"
BACKUP_KEEP = 30


def credentials_path(repo_root: Path) -> Path:
    override = os.environ.get("ACS_LAB_CREDENTIALS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return repo_root / DEFAULT_RELATIVE_PATH


def empty_document(repo_root: Path) -> dict[str, Any]:
    return empty_v2_document()  # alias → current LAB_CREDENTIALS_VERSION


def _backup_credentials_file(
    path: Path, *, reason: str, repo_root: Path | None = None
) -> Path | None:
    """Copy credentials file aside before migration/replace. Returns backup path or None."""
    if not path.is_file():
        return None
    safe_reason = (
        "".join(c if c.isalnum() or c in "-_" else "-" for c in (reason or "backup"))[:48]
        or "backup"
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # Prefer repo .cache when we know the repo root; otherwise a sibling folder.
    if repo_root is not None:
        bak_dir = Path(repo_root) / BACKUP_DIR_RELATIVE
    else:
        bak_dir = path.parent / ".lab-credentials-backups"
    bak_dir.mkdir(parents=True, exist_ok=True)
    dest = bak_dir / f"lab-credentials.{safe_reason}.{stamp}.json"
    dest.write_bytes(path.read_bytes())
    dest.chmod(0o600)
    backups = sorted(
        bak_dir.glob("lab-credentials.*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in backups[BACKUP_KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def _jwt_token_meta(token: str) -> tuple[str, str]:
    parts = token.strip().split(".")
    if len(parts) != 3:
        return "", ""
    try:
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
    except (json.JSONDecodeError, ValueError, TypeError):
        return "", ""

    name = str(payload.get("name") or "").strip()
    exp = payload.get("exp")
    exp_date = ""
    if isinstance(exp, (int, float)) and exp > 0:
        exp_date = datetime.fromtimestamp(exp, tz=timezone.utc).strftime("%Y-%m-%d")
    return name, exp_date


def _enrich_central_token_fields(central: dict[str, Any]) -> dict[str, Any]:
    out = dict(central)
    token = (out.get("apiToken") or "").strip()
    jwt_name, jwt_exp = _jwt_token_meta(token) if token else ("", "")
    name = (out.get("apiTokenName") or "").strip() or jwt_name
    exp = (out.get("apiTokenExpires") or "").strip() or jwt_exp
    out["apiTokenName"] = name
    out["apiTokenExpires"] = exp
    return out


def _enrich_doc_tokens(doc: dict[str, Any]) -> dict[str, Any]:
    for lab in doc.get("labs") or []:
        central = (lab.get("centralCluster") or {}).get("central") or {}
        enriched = _enrich_central_token_fields(central)
        lab.setdefault("centralCluster", {})["central"] = enriched
    return doc


def load_raw(repo_root: Path) -> dict[str, Any]:
    """Load credentials file as normalized current-version document."""
    path = credentials_path(repo_root)
    raw: dict[str, Any] | None = None
    legacy = repo_root / LEGACY_RELATIVE_PATH
    from_legacy = False
    if path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8"))
    elif legacy.is_file():
        raw = json.loads(legacy.read_text(encoding="utf-8"))
        from_legacy = True

    incoming_lab_count = len(raw.get("labs") or []) if isinstance(raw, dict) else 0
    if isinstance(raw, dict) and "centralCluster" in raw and "labs" not in raw:
        incoming_lab_count = 1  # v1 single-lab shape

    doc = _enrich_doc_tokens(normalize_document(raw))
    migrated_lab_count = len(doc.get("labs") or [])

    # Never persist a collapse to the empty default template over a richer file.
    if (
        path.is_file()
        and raw is not None
        and incoming_lab_count > 1
        and migrated_lab_count <= 1
        and (doc.get("activeLabId") == "default" or (doc.get("labs") or [{}])[0].get("id") == "default")
    ):
        raise RuntimeError(
            "lab-credentials migration refused to replace a multi-lab file with the "
            "empty default template; file left unchanged. "
            f"Restore from {BACKUP_DIR_RELATIVE}/ if needed."
        )

    # Persist migration when on-disk version is older than current schema
    if path.is_file() and raw is not None and raw.get("version") != LAB_CREDENTIALS_VERSION:
        from_ver = raw.get("version")
        _backup_credentials_file(
            path,
            reason=f"pre-migrate-v{from_ver}-to-v{LAB_CREDENTIALS_VERSION}",
            repo_root=repo_root,
        )
        _write_doc(path, doc)
    elif from_legacy and raw is not None:
        # Migrated from legacy path — backup legacy, write modern file
        _backup_credentials_file(
            legacy,
            reason="pre-migrate-legacy-central-credentials",
            repo_root=repo_root,
        )
        _write_doc(path, doc)

    return doc


def load_flat(repo_root: Path) -> dict[str, Any]:
    """Active-lab view in v1 shape for modules / lib.central."""
    return flatten_active_lab(load_raw(repo_root))


def _write_doc(path: Path, doc: dict[str, Any]) -> None:
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _merge_secret(incoming: str, existing: str) -> str:
    return incoming.strip() if incoming.strip() else existing


def _merge_openshift(incoming: dict[str, Any], existing: dict[str, Any]) -> dict[str, str]:
    pref = (
        incoming.get("authPreference")
        or existing.get("authPreference")
        or "password"
    )
    if pref not in ("apiToken", "password"):
        pref = "password"
    return {
        "consoleUrl": (incoming.get("consoleUrl") or existing.get("consoleUrl") or "").strip(),
        "adminUsername": (
            incoming.get("adminUsername") or existing.get("adminUsername") or ""
        ).strip(),
        "adminPassword": _merge_secret(
            incoming.get("adminPassword") or "",
            existing.get("adminPassword") or "",
        ),
        "apiToken": _merge_secret(
            incoming.get("apiToken") or "",
            existing.get("apiToken") or "",
        ),
        "authPreference": pref,
    }


def _merge_central(incoming: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    central = {
        "consoleUrl": (incoming.get("consoleUrl") or existing.get("consoleUrl") or "").strip(),
        "apiToken": _merge_secret(incoming.get("apiToken") or "", existing.get("apiToken") or ""),
        "apiTokenName": (incoming.get("apiTokenName") or "").strip(),
        "apiTokenExpires": (incoming.get("apiTokenExpires") or "").strip(),
        "adminUsername": (
            incoming.get("adminUsername") or existing.get("adminUsername") or ""
        ).strip(),
        "adminPassword": _merge_secret(
            incoming.get("adminPassword") or "",
            existing.get("adminPassword") or "",
        ),
        "authPreference": incoming.get("authPreference")
        or existing.get("authPreference")
        or "apiToken",
    }
    if central["authPreference"] not in ("apiToken", "password"):
        central["authPreference"] = "apiToken"
    return _enrich_central_token_fields(central)


def merge_and_save(repo_root: Path, incoming: dict[str, Any]) -> Path:
    """Save full v2 document from GUI payload (activeLabId + labs[])."""
    existing = load_raw(repo_root)
    existing_by_id = {lab.get("id"): lab for lab in existing.get("labs") or []}
    existing_labs = existing.get("labs") or []

    incoming_labs = incoming.get("labs")
    if not isinstance(incoming_labs, list) or not incoming_labs:
        raise ValueError("labs must be a non-empty array")

    # Guard: do not let a stale/empty GUI payload wipe a multi-lab file down to
    # the blank "default" template.
    if len(existing_labs) > 1 and len(incoming_labs) == 1:
        only = incoming_labs[0] if isinstance(incoming_labs[0], dict) else {}
        only_id = (only.get("id") or "").strip()
        only_name = (only.get("name") or "").strip().lower()
        if only_id == "default" or only_name == "default":
            raise ValueError(
                "refusing to replace multi-lab credentials with a single "
                "'default' lab; reload the page and try Save again "
                f"(backups: {BACKUP_DIR_RELATIVE}/)"
            )

    path = credentials_path(repo_root)
    _backup_credentials_file(path, reason="pre-save", repo_root=repo_root)

    merged_labs: list[dict[str, Any]] = []
    for lab_in in incoming_labs:
        lab_id = (lab_in.get("id") or "").strip() or str(uuid.uuid4())
        prev = existing_by_id.get(lab_id) or empty_lab(lab_id=lab_id, name=lab_id)
        name = (lab_in.get("name") or prev.get("name") or lab_id).strip()

        if "insecureSkipTlsVerify" in lab_in:
            skip = bool(lab_in.get("insecureSkipTlsVerify"))
        else:
            skip = bool(prev.get("insecureSkipTlsVerify", False))

        cc_in = lab_in.get("centralCluster") or {}
        cc_prev = prev.get("centralCluster") or {}
        central_ocp = _merge_openshift(cc_in.get("openshift") or {}, cc_prev.get("openshift") or {})
        central = _merge_central(cc_in.get("central") or {}, cc_prev.get("central") or {})

        prev_sc_by_id = {
            sc.get("id"): sc for sc in (prev.get("securedClusters") or []) if sc.get("id")
        }
        sc_list_in = lab_in.get("securedClusters")
        if not isinstance(sc_list_in, list):
            sc_list_in = prev.get("securedClusters") or []

        merged_scs: list[dict[str, Any]] = []
        for sc_in in sc_list_in:
            sc_id = (sc_in.get("id") or "").strip() or str(uuid.uuid4())
            sc_prev = prev_sc_by_id.get(sc_id) or empty_secured_cluster(sc_id=sc_id)
            merged_scs.append(
                {
                    "id": sc_id,
                    "name": (sc_in.get("name") or sc_prev.get("name") or "secured").strip(),
                    "sameAsCentralCluster": bool(
                        sc_in.get(
                            "sameAsCentralCluster",
                            sc_prev.get("sameAsCentralCluster", True),
                        )
                    ),
                    "openshift": _merge_openshift(
                        sc_in.get("openshift") or {},
                        sc_prev.get("openshift") or empty_openshift(),
                    ),
                }
            )

        active_sc = (lab_in.get("activeSecuredClusterId") or "").strip()
        if merged_scs and not any(sc["id"] == active_sc for sc in merged_scs):
            active_sc = merged_scs[0]["id"]
        if not merged_scs:
            active_sc = ""

        # Blank / equal-to-default → empty override so config/slack-notifier.defaults.json wins.
        # Missing key (older clients) keeps the previously stored override.
        if isinstance(lab_in.get("slackNotifier"), dict):
            slack_notifier = store_slack_notifier_override(
                lab_in.get("slackNotifier"),
                repo_root=repo_root,
            )
        else:
            slack_notifier = store_slack_notifier_override(
                prev.get("slackNotifier") if isinstance(prev.get("slackNotifier"), dict) else {},
                repo_root=repo_root,
            )

        prev_ols = (
            prev.get("openShiftLightspeed")
            if isinstance(prev.get("openShiftLightspeed"), dict)
            else {}
        )
        if isinstance(lab_in.get("openShiftLightspeed"), dict):
            open_shift_lightspeed = store_open_shift_lightspeed_override(
                lab_in.get("openShiftLightspeed"),
                existing=prev_ols,
                repo_root=repo_root,
            )
        else:
            open_shift_lightspeed = store_open_shift_lightspeed_override(
                prev_ols,
                existing=prev_ols,
                repo_root=repo_root,
            )

        prev_reg = normalize_registry_auth(prev.get("registryAuth"))
        if isinstance(lab_in.get("registryAuth"), dict):
            reg_in = lab_in["registryAuth"]
            rsa_in = (
                reg_in.get("redhatRegistryServiceAccount")
                if isinstance(reg_in.get("redhatRegistryServiceAccount"), dict)
                else {}
            )
            rsa_prev = prev_reg["redhatRegistryServiceAccount"]
            registry_auth = {
                "openshiftPullSecret": _merge_secret(
                    reg_in.get("openshiftPullSecret") or "",
                    prev_reg.get("openshiftPullSecret") or "",
                ),
                "redhatRegistryServiceAccount": {
                    "username": _merge_secret(
                        rsa_in.get("username") or "",
                        rsa_prev.get("username") or "",
                    ),
                    "token": _merge_secret(
                        rsa_in.get("token") or "",
                        rsa_prev.get("token") or "",
                    ),
                },
            }
        else:
            registry_auth = prev_reg

        merged_labs.append(
            {
                "id": lab_id,
                "name": name,
                "insecureSkipTlsVerify": skip,
                "centralCluster": {"openshift": central_ocp, "central": central},
                "securedClusters": merged_scs,
                "activeSecuredClusterId": active_sc,
                "slackNotifier": slack_notifier,
                "openShiftLightspeed": open_shift_lightspeed,
                "registryAuth": registry_auth,
            }
        )

    active_lab_id = (incoming.get("activeLabId") or "").strip()
    if not any(lab["id"] == active_lab_id for lab in merged_labs):
        active_lab_id = merged_labs[0]["id"]

    doc = {
        "$schema": "./config/lab-credentials.schema.json",
        "version": LAB_CREDENTIALS_VERSION,
        "activeLabId": active_lab_id,
        "labs": merged_labs,
    }
    _write_doc(path, doc)
    return path


def set_active_lab(repo_root: Path, lab_id: str) -> dict[str, Any]:
    doc = load_raw(repo_root)
    if not any(lab.get("id") == lab_id for lab in doc.get("labs") or []):
        raise ValueError(f"unknown lab id: {lab_id}")
    doc["activeLabId"] = lab_id
    _write_doc(credentials_path(repo_root), doc)
    return doc


def for_api_response(repo_root: Path) -> dict[str, Any]:
    raw = load_raw(repo_root)
    slack_defaults = load_slack_notifier_defaults(repo_root)
    ols_defaults = load_acs_lightspeed_defaults(repo_root)
    labs_out: list[dict[str, Any]] = []
    for lab in raw.get("labs") or []:
        cc = lab.get("centralCluster") or {}
        c_central = _enrich_central_token_fields(cc.get("central") or {})
        scs = []
        for sc in lab.get("securedClusters") or []:
            ocp = sc.get("openshift") or {}
            scs.append(
                {
                    "id": sc.get("id") or "",
                    "name": sc.get("name") or "",
                    "sameAsCentralCluster": bool(sc.get("sameAsCentralCluster", True)),
                    "openshift": {
                        "consoleUrl": ocp.get("consoleUrl") or "",
                        "adminUsername": ocp.get("adminUsername") or "",
                        "adminPassword": ocp.get("adminPassword") or "",
                        "apiToken": ocp.get("apiToken") or "",
                        "authPreference": ocp.get("authPreference") or "password",
                    },
                }
            )
        c_ocp = cc.get("openshift") or {}
        sn_eff = effective_slack_notifier(
            lab.get("slackNotifier"),
            repo_root=repo_root,
            defaults=slack_defaults,
        )
        ols_eff = effective_open_shift_lightspeed(
            lab.get("openShiftLightspeed"),
            repo_root=repo_root,
            defaults=ols_defaults,
        )
        labs_out.append(
            {
                "id": lab.get("id") or "",
                "name": lab.get("name") or "",
                "insecureSkipTlsVerify": bool(lab.get("insecureSkipTlsVerify", False)),
                "centralCluster": {
                    "openshift": {
                        "consoleUrl": c_ocp.get("consoleUrl") or "",
                        "adminUsername": c_ocp.get("adminUsername") or "",
                        "adminPassword": c_ocp.get("adminPassword") or "",
                        "apiToken": c_ocp.get("apiToken") or "",
                        "authPreference": c_ocp.get("authPreference") or "password",
                    },
                    "central": {
                        "consoleUrl": c_central.get("consoleUrl") or "",
                        "adminUsername": c_central.get("adminUsername") or "",
                        "authPreference": c_central.get("authPreference") or "apiToken",
                        "apiToken": c_central.get("apiToken") or "",
                        "apiTokenName": c_central.get("apiTokenName") or "",
                        "apiTokenExpires": c_central.get("apiTokenExpires") or "",
                        "adminPassword": c_central.get("adminPassword") or "",
                    },
                },
                "securedClusters": scs,
                "activeSecuredClusterId": lab.get("activeSecuredClusterId") or (
                    scs[0]["id"] if scs else ""
                ),
                "slackNotifier": sn_eff,
                "openShiftLightspeed": ols_eff,
                "registryAuth": normalize_registry_auth(lab.get("registryAuth")),
            }
        )

    active = active_lab(raw)
    sc = active_secured_cluster(active)
    central_host = ""
    try:
        cu = ((active.get("centralCluster") or {}).get("central") or {}).get("consoleUrl") or ""
        if cu:
            if not cu.startswith(("http://", "https://")):
                cu = f"https://{cu}"
            central_host = urlparse(cu).hostname or cu
    except Exception:
        central_host = ""

    path = credentials_path(repo_root)
    file_modified = ""
    if path.is_file():
        file_modified = datetime.fromtimestamp(
            path.stat().st_mtime
        ).strftime("%Y-%m-%d %H:%M")
    schema_version = int(raw.get("version") or LAB_CREDENTIALS_VERSION)

    return {
        "filePath": str(path),
        "fileSchemaVersion": schema_version,
        "fileModifiedAt": file_modified,
        "saved": path.is_file() or (repo_root / LEGACY_RELATIVE_PATH).is_file(),
        "version": LAB_CREDENTIALS_VERSION,
        "activeLabId": raw.get("activeLabId") or (labs_out[0]["id"] if labs_out else ""),
        "labs": labs_out,
        "slackNotifierDefaults": slack_defaults,
        "acsLightspeedDefaults": ols_defaults,
        "activeLabSummary": {
            "id": active.get("id") or "",
            "name": active.get("name") or "",
            "centralHost": central_host,
            "activeSecuredClusterName": sc.get("name") or "",
            "activeSecuredSameAsCentral": bool(sc.get("sameAsCentralCluster", True)),
        },
        "logBlurb": lab_log_blurb(raw),
    }


def central_api_token(repo_root: Path) -> str:
    flat = load_flat(repo_root)
    central = flat["centralCluster"]["central"]
    token = (central.get("apiToken") or "").strip()
    password = (central.get("adminPassword") or "").strip()
    pref = (central.get("authPreference") or "apiToken").strip()
    if token and password:
        return token if pref != "password" else ""
    return token


def central_console_url(repo_root: Path) -> str:
    flat = load_flat(repo_root)
    return (flat["centralCluster"]["central"].get("consoleUrl") or "").strip()
