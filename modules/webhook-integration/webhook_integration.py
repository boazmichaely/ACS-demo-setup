#!/usr/bin/env python3
"""Phase 1 helper: create/update/test a Central Generic Webhook notifier (no policy wiring)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from lib.central import (  # noqa: E402
    central_connection,
    central_request,
    check_central_auth,
    load_lab_credentials,
)

MODULE_ID = "webhook-integration"
DEFAULT_NAME = "ACS Demo Webhook CSV"


def list_notifiers(base: str, authorization: str, creds: dict[str, Any]) -> list[dict[str, Any]]:
    code, body = central_request(
        base, authorization, "GET", "/v1/notifiers", creds=creds
    )
    if code != 200:
        raise RuntimeError(f"GET /v1/notifiers failed ({code}): {body}")
    if not isinstance(body, dict):
        raise RuntimeError(f"GET /v1/notifiers unexpected body: {body!r}")
    raw = body.get("notifiers") or []
    return [n for n in raw if isinstance(n, dict)]


def find_generic(notifiers: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    want = (name or "").strip()
    for n in notifiers:
        if (n.get("name") or "").strip() != want:
            continue
        if (n.get("type") or "").lower() != "generic":
            continue
        return n
    return None


def notifier_body(
    *,
    name: str,
    endpoint: str,
    username: str,
    password: str,
    ui_endpoint: str,
    notifier_id: str = "",
    skip_tls_verify: bool = True,
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "name": name,
        "type": "generic",
        "uiEndpoint": ui_endpoint.rstrip("/"),
        "generic": {
            "endpoint": endpoint,
            "username": username,
            "password": password,
            "skipTLSVerify": bool(skip_tls_verify),
            "auditLoggingEnabled": False,
        },
    }
    if notifier_id:
        obj["id"] = notifier_id
    return obj


def _ui_endpoint(creds: dict[str, Any], api_base: str) -> str:
    central = (
        ((creds.get("centralCluster") or {}).get("central") or {})
        if isinstance(creds, dict)
        else {}
    )
    url = (central.get("consoleUrl") or api_base or "").strip()
    return url.rstrip("/")


def upsert_and_test(args: argparse.Namespace) -> int:
    creds = load_lab_credentials()
    base, authorization = central_connection(creds)
    auth_err = check_central_auth(base, authorization, creds=creds)
    if auth_err:
        raise RuntimeError(auth_err)
    ui = _ui_endpoint(creds, base)

    existing = find_generic(list_notifiers(base, authorization, creds), args.name)
    body = notifier_body(
        name=args.name,
        endpoint=args.endpoint,
        username=args.username,
        password=args.password,
        ui_endpoint=ui,
        notifier_id=(existing or {}).get("id") or "",
        skip_tls_verify=not args.require_tls_verify,
    )

    if args.dry_run:
        action = "PUT" if existing else "POST"
        print(
            json.dumps(
                {
                    "action": action,
                    "notifier": {
                        **body,
                        "generic": {**body["generic"], "password": "***"},
                    },
                },
                indent=2,
            )
        )
        return 0

    if existing:
        nid = existing["id"]
        code, resp = central_request(
            base,
            authorization,
            "PUT",
            f"/v1/notifiers/{nid}",
            body,
            creds=creds,
        )
        if code not in (200, 204):
            raise RuntimeError(f"PUT /v1/notifiers/{nid} failed ({code}): {resp}")
        print(f"updated notifier id={nid} name={args.name}", file=sys.stderr)
    else:
        code, resp = central_request(
            base,
            authorization,
            "POST",
            "/v1/notifiers",
            body,
            creds=creds,
        )
        if code not in (200, 201):
            raise RuntimeError(f"POST /v1/notifiers failed ({code}): {resp}")
        nid = (resp or {}).get("id") if isinstance(resp, dict) else None
        if not nid and isinstance(resp, dict):
            nid = (resp.get("notifier") or {}).get("id") or resp.get("id")
        if not nid:
            found = find_generic(list_notifiers(base, authorization, creds), args.name)
            nid = (found or {}).get("id")
        if not nid:
            raise RuntimeError(
                f"POST /v1/notifiers succeeded but no id in response: {resp!r}"
            )
        print(f"created notifier id={nid} name={args.name}", file=sys.stderr)
        body["id"] = nid

    test_body = dict(body)
    test_body["id"] = nid
    code, resp = central_request(
        base,
        authorization,
        "POST",
        "/v1/notifiers/test",
        test_body,
        creds=creds,
    )
    if code not in (200, 204):
        raise RuntimeError(f"POST /v1/notifiers/test failed ({code}): {resp}")
    print(f"ok: notifier test passed id={nid}", file=sys.stderr)
    print(f"{MODULE_ID}\tok\tgeneric notifier {args.name} tested")
    return 0


def delete_notifier(args: argparse.Namespace) -> int:
    creds = load_lab_credentials()
    base, authorization = central_connection(creds)
    auth_err = check_central_auth(base, authorization, creds=creds)
    if auth_err:
        raise RuntimeError(auth_err)
    existing = find_generic(list_notifiers(base, authorization, creds), args.name)
    if not existing:
        print(f"ok: no generic notifier named {args.name!r}", file=sys.stderr)
        return 0
    nid = existing["id"]
    if args.dry_run:
        print(f"would DELETE /v1/notifiers/{nid}", file=sys.stderr)
        return 0
    code, resp = central_request(
        base, authorization, "DELETE", f"/v1/notifiers/{nid}", creds=creds
    )
    if code not in (200, 204):
        raise RuntimeError(f"DELETE /v1/notifiers/{nid} failed ({code}): {resp}")
    print(f"ok: deleted notifier id={nid}", file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("upsert-test", help="Create/update Generic Webhook and test")
    up.add_argument("--name", default=DEFAULT_NAME)
    up.add_argument("--endpoint", required=True, help="http://svc.ns.svc:8080/webhook")
    up.add_argument("--username", default="acs")
    up.add_argument("--password", required=True)
    up.add_argument(
        "--require-tls-verify",
        action="store_true",
        help="Do not set skipTLSVerify (default: skip, for in-cluster http)",
    )
    up.add_argument("--dry-run", action="store_true")

    delete = sub.add_parser("delete", help="Delete Generic Webhook by name")
    delete.add_argument("--name", default=DEFAULT_NAME)
    delete.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    try:
        if args.cmd == "upsert-test":
            return upsert_and_test(args)
        if args.cmd == "delete":
            return delete_notifier(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"{MODULE_ID}\terror\t{exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
