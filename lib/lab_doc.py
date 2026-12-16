"""lab-credentials.json document helpers (migrate → current; flatten active lab for modules)."""

from __future__ import annotations

import re
import uuid
from typing import Any
from urllib.parse import urlparse

# Keep in sync with config/lab-credentials.schema.json ``version``.
LAB_CREDENTIALS_VERSION = 3


def _slug(text: str, fallback: str = "lab") -> str:
    raw = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return raw[:48] or fallback


def _host_hint(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    return urlparse(raw).hostname or raw


def empty_openshift() -> dict[str, str]:
    return {
        "consoleUrl": "",
        "adminUsername": "",
        "adminPassword": "",
        "apiToken": "",
        # Default prefer password (SSO tokens expire; kubeadmin password is stable in labs).
        "authPreference": "password",
    }


def normalize_openshift(raw: dict[str, Any] | None) -> dict[str, str]:
    """Ensure OpenShift access block has all known keys (including authPreference)."""
    src = raw or {}
    pref = (src.get("authPreference") or "password").strip()
    if pref not in ("apiToken", "password"):
        pref = "password"
    return {
        "consoleUrl": (src.get("consoleUrl") or "").strip(),
        "adminUsername": (src.get("adminUsername") or "").strip(),
        "adminPassword": src.get("adminPassword") or "",
        "apiToken": src.get("apiToken") or "",
        "authPreference": pref,
    }


def empty_central() -> dict[str, Any]:
    return {
        "consoleUrl": "",
        "apiToken": "",
        "apiTokenName": "",
        "apiTokenExpires": "",
        "adminUsername": "",
        "adminPassword": "",
        "authPreference": "apiToken",
    }


def empty_secured_cluster(
    *,
    sc_id: str | None = None,
    name: str = "production",
    same_as_central: bool = True,
) -> dict[str, Any]:
    return {
        "id": sc_id or str(uuid.uuid4()),
        "name": name,
        "sameAsCentralCluster": same_as_central,
        "openshift": empty_openshift(),
    }


def empty_slack_notifier() -> dict[str, Any]:
    from lib.slack_notifier_defaults import effective_slack_notifier

    return effective_slack_notifier({})


def normalize_slack_notifier(raw: Any) -> dict[str, Any]:
    from lib.slack_notifier_defaults import effective_slack_notifier

    return effective_slack_notifier(raw)


def empty_open_shift_lightspeed() -> dict[str, Any]:
    from lib.acs_lightspeed_defaults import load_defaults

    d = load_defaults()
    return {
        "provider": d.get("provider") or "openai",
        "model": d.get("model") or "",
        "url": d.get("url") or "",
        "apiToken": "",
    }


def normalize_open_shift_lightspeed(raw: Any) -> dict[str, Any]:
    from lib.acs_lightspeed_defaults import load_defaults

    d = load_defaults()
    src = raw if isinstance(raw, dict) else {}
    provider = (src.get("provider") or "").strip().lower() or (
        d.get("provider") or "openai"
    )
    if provider not in ("openai",):
        provider = "openai"
    return {
        "provider": provider,
        "model": (src.get("model") or "").strip() or (d.get("model") or ""),
        "url": (src.get("url") or "").strip() or (d.get("url") or ""),
        "apiToken": (src.get("apiToken") or "").strip(),
    }


def empty_redhat_registry_service_account() -> dict[str, str]:
    return {"username": "", "token": ""}


def empty_registry_auth() -> dict[str, Any]:
    return {
        "openshiftPullSecret": "",
        "redhatRegistryServiceAccount": empty_redhat_registry_service_account(),
    }


def normalize_registry_auth(raw: Any) -> dict[str, Any]:
    """Ensure registryAuth shape; never invent secrets."""
    src = raw if isinstance(raw, dict) else {}
    rsa = src.get("redhatRegistryServiceAccount")
    rsa_src = rsa if isinstance(rsa, dict) else {}
    return {
        "openshiftPullSecret": src.get("openshiftPullSecret") or "",
        "redhatRegistryServiceAccount": {
            "username": (rsa_src.get("username") or "").strip(),
            "token": (rsa_src.get("token") or "").strip(),
        },
    }


def empty_lab(*, lab_id: str | None = None, name: str = "default") -> dict[str, Any]:
    lid = lab_id or "default"
    return {
        "id": lid,
        "name": name,
        "insecureSkipTlsVerify": False,
        "centralCluster": {
            "openshift": empty_openshift(),
            "central": empty_central(),
        },
        "securedClusters": [],
        "activeSecuredClusterId": "",
        "slackNotifier": empty_slack_notifier(),
        "openShiftLightspeed": empty_open_shift_lightspeed(),
        "registryAuth": empty_registry_auth(),
    }


def empty_v2_document() -> dict[str, Any]:
    """Backward-compatible alias; returns current-version empty document."""
    return empty_document()


def empty_document() -> dict[str, Any]:
    lab = empty_lab(lab_id="default", name="default")
    return {
        "$schema": "./config/lab-credentials.schema.json",
        "version": LAB_CREDENTIALS_VERSION,
        "activeLabId": lab["id"],
        "labs": [lab],
    }


def _lab_name_from_url(url: str) -> str:
    """Prefer apps.<cluster> first DNS label (e.g. bm-50rc4-on-ocp5) over full host slug."""
    host = _host_hint(url)
    if not host:
        return "default"
    m = re.match(
        r"^(?:central-stackrox|console-openshift-console)\.apps\.(.+)$",
        host,
        flags=re.IGNORECASE,
    )
    if m:
        return _slug(m.group(1).split(".")[0], "default")
    return _slug(host, "default")


def migrate_v1_to_v2(raw: dict[str, Any]) -> dict[str, Any]:
    """Map flat v1 {centralCluster, securedCluster} into a single-lab v2 document."""
    central = raw.get("centralCluster") or {}
    secured = raw.get("securedCluster") or {}
    central_url = ((central.get("central") or {}).get("consoleUrl") or "").strip()
    name = _lab_name_from_url(central_url)
    lab_id = name

    sc = empty_secured_cluster(
        name="production",
        same_as_central=bool(secured.get("sameAsCentralCluster", True)),
    )
    sc["openshift"] = normalize_openshift(secured.get("openshift"))

    c_central = dict(central.get("central") or empty_central())
    lab = {
        "id": lab_id,
        "name": name if name != "default" else "default",
        "insecureSkipTlsVerify": bool(raw.get("insecureSkipTlsVerify", False)),
        "centralCluster": {
            "openshift": normalize_openshift(central.get("openshift")),
            "central": c_central,
        },
        "securedClusters": [sc],
        "activeSecuredClusterId": sc["id"],
        "slackNotifier": empty_slack_notifier(),
        "openShiftLightspeed": empty_open_shift_lightspeed(),
        "registryAuth": empty_registry_auth(),
    }
    return migrate_v2_to_current(
        {
            "$schema": "./config/lab-credentials.schema.json",
            "version": 2,
            "activeLabId": lab_id,
            "labs": [lab],
        }
    )


def _normalize_labs_in_place(doc: dict[str, Any], *, raw_insecure_fallback: Any = None) -> None:
    """Fill securedClusters / slack / OLS / registryAuth on each lab."""
    if not doc.get("activeLabId"):
        doc["activeLabId"] = doc["labs"][0].get("id") or "default"
    for lab in doc["labs"]:
        clusters = lab.get("securedClusters")
        if not isinstance(clusters, list):
            sc = empty_secured_cluster()
            lab["securedClusters"] = [sc]
            lab["activeSecuredClusterId"] = sc["id"]
        elif not clusters:
            lab["securedClusters"] = []
            lab["activeSecuredClusterId"] = ""
        else:
            aid = (lab.get("activeSecuredClusterId") or "").strip()
            ids = {c.get("id") for c in clusters if c.get("id")}
            if not aid or aid not in ids:
                central_same = next(
                    (
                        c.get("id") or ""
                        for c in clusters
                        if c.get("sameAsCentralCluster", True)
                    ),
                    "",
                )
                lab["activeSecuredClusterId"] = central_same or (
                    clusters[0].get("id") or ""
                )
        if "insecureSkipTlsVerify" not in lab and raw_insecure_fallback is not None:
            lab["insecureSkipTlsVerify"] = bool(raw_insecure_fallback)
        cc = lab.setdefault("centralCluster", {})
        cc["openshift"] = normalize_openshift(cc.get("openshift"))
        for sc in lab.get("securedClusters") or []:
            sc["openshift"] = normalize_openshift(sc.get("openshift"))
        lab["slackNotifier"] = normalize_slack_notifier(lab.get("slackNotifier"))
        lab["openShiftLightspeed"] = normalize_open_shift_lightspeed(
            lab.get("openShiftLightspeed")
        )
        lab["registryAuth"] = normalize_registry_auth(lab.get("registryAuth"))


def migrate_v2_to_current(raw: dict[str, Any]) -> dict[str, Any]:
    """v2 → current: add registryAuth defaults; bump version."""
    doc = dict(raw)
    doc["$schema"] = "./config/lab-credentials.schema.json"
    doc["version"] = LAB_CREDENTIALS_VERSION
    if not isinstance(doc.get("labs"), list) or not doc["labs"]:
        # Do not invent an empty default lab during migration of a broken file.
        # Callers that need a blank template should call empty_document() explicitly.
        raise ValueError(
            "lab-credentials migration: labs must be a non-empty array "
            f"(version={raw.get('version')!r})"
        )
    _normalize_labs_in_place(doc, raw_insecure_fallback=raw.get("insecureSkipTlsVerify"))
    return doc


def normalize_document(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Return a current-version document; migrate older or empty/legacy shapes."""
    if not raw:
        return empty_document()
    if (
        raw.get("version") in (2, LAB_CREDENTIALS_VERSION)
        and isinstance(raw.get("labs"), list)
        and raw["labs"]
    ):
        return migrate_v2_to_current(raw)
    if "centralCluster" in raw:
        return migrate_v1_to_v2(raw)
    # Legacy {endpoint, token}
    v1 = {
        "version": 1,
        "insecureSkipTlsVerify": False,
        "centralCluster": {
            "openshift": empty_openshift(),
            "central": empty_central(),
        },
        "securedCluster": {
            "sameAsCentralCluster": True,
            "openshift": empty_openshift(),
        },
    }
    endpoint = (raw.get("endpoint") or raw.get("centralEndpoint") or "").strip()
    token = (raw.get("token") or raw.get("apiToken") or "").strip()
    if endpoint:
        v1["centralCluster"]["central"]["consoleUrl"] = endpoint
    if token:
        v1["centralCluster"]["central"]["apiToken"] = token
        v1["centralCluster"]["central"]["authPreference"] = "apiToken"
    return migrate_v1_to_v2(v1)


def active_lab(doc: dict[str, Any]) -> dict[str, Any]:
    doc = normalize_document(doc)
    aid = doc.get("activeLabId")
    for lab in doc.get("labs") or []:
        if lab.get("id") == aid:
            return lab
    labs = doc.get("labs") or []
    if not labs:
        raise RuntimeError("lab-credentials.json has no labs")
    return labs[0]


def preferred_secured_cluster(lab: dict[str, Any]) -> dict[str, Any]:
    """OpenShift creds for module ``oc`` from the lab's soft-default secured cluster.

    Uses ``activeSecuredClusterId`` when it still matches a row; otherwise
    same-as-Central, else first SC. Empty securedClusters → Central OpenShift.
    """
    clusters = lab.get("securedClusters") or []
    if not clusters:
        # Central-only lab: modules that need oc fall back to Central OpenShift.
        return empty_secured_cluster(name="", same_as_central=True)
    aid = (lab.get("activeSecuredClusterId") or "").strip()
    if aid:
        for sc in clusters:
            if sc.get("id") == aid:
                return sc
    central_same = next(
        (
            c
            for c in clusters
            if c.get("sameAsCentralCluster", True)
        ),
        None,
    )
    return central_same or clusters[0]


def active_secured_cluster(lab: dict[str, Any]) -> dict[str, Any]:
    return preferred_secured_cluster(lab)


def flatten_active_lab(doc: dict[str, Any]) -> dict[str, Any]:
    """v1-shaped view of the active lab for module helpers (centralCluster + securedCluster)."""
    from lib.acs_lightspeed_defaults import effective_open_shift_lightspeed
    from lib.slack_notifier_defaults import effective_slack_notifier

    lab = active_lab(doc)
    sc = active_secured_cluster(lab)
    slack = effective_slack_notifier(lab.get("slackNotifier"))
    ols = effective_open_shift_lightspeed(lab.get("openShiftLightspeed"))
    registry_auth = normalize_registry_auth(lab.get("registryAuth"))
    return {
        "version": 1,
        "insecureSkipTlsVerify": bool(lab.get("insecureSkipTlsVerify", False)),
        "centralCluster": lab.get("centralCluster")
        or {"openshift": empty_openshift(), "central": empty_central()},
        "securedCluster": {
            "sameAsCentralCluster": bool(sc.get("sameAsCentralCluster", True)),
            "openshift": sc.get("openshift") or empty_openshift(),
        },
        "slackNotifier": slack,
        "openShiftLightspeed": ols,
        "registryAuth": registry_auth,
        # Extras for logging (ignored by old readers)
        "_activeLabId": lab.get("id") or "",
        "_activeLabName": lab.get("name") or "",
        "_activeSecuredClusterId": sc.get("id") or "",
        "_activeSecuredClusterName": sc.get("name") or "",
    }


def lab_log_blurb(doc: dict[str, Any] | None = None) -> str:
    """Short lab context for tee'd log dividers."""
    try:
        flat = flatten_active_lab(doc or {})
    except Exception:
        return "lab=? central=? sc=?"
    lab_id = flat.get("_activeLabId") or "?"
    central = _host_hint(
        ((flat.get("centralCluster") or {}).get("central") or {}).get("consoleUrl") or ""
    ) or "?"
    sc_name = flat.get("_activeSecuredClusterName") or "?"
    same = bool((flat.get("securedCluster") or {}).get("sameAsCentralCluster", True))
    if same:
        sc_bit = f"{sc_name}(same-as-central)"
    else:
        sc_bit = sc_name
    return f"lab={lab_id} central={central} sc={sc_bit}"
