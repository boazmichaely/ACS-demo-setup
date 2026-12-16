#!/usr/bin/env python3
"""Unit tests for cluster pull-secret RSA merge (no cluster required)."""

from __future__ import annotations

import base64
import unittest

from lib.cluster_pull_secret import merge_rsa_into_dockerconfig


def _auth(user: str, token: str) -> str:
    return base64.b64encode(f"{user}:{token}".encode()).decode()


class MergeRsaTests(unittest.TestCase):
    def test_merge_adds_both_hosts(self) -> None:
        current = {"auths": {"quay.io": {"auth": _auth("q", "p")}}}
        out, changed, before = merge_rsa_into_dockerconfig(
            current, "11009103|demo", "tok"
        )
        self.assertTrue(changed)
        self.assertEqual(before["registry.redhat.io"], "")
        self.assertIn("quay.io", out["auths"])
        self.assertEqual(
            out["auths"]["registry.redhat.io"]["auth"],
            _auth("11009103|demo", "tok"),
        )
        self.assertEqual(
            out["auths"]["registry.connect.redhat.com"]["auth"],
            _auth("11009103|demo", "tok"),
        )

    def test_idempotent_when_same_auth(self) -> None:
        auth = _auth("11009103|demo", "tok")
        current = {
            "auths": {
                "registry.redhat.io": {"auth": auth},
                "registry.connect.redhat.com": {"auth": auth},
            }
        }
        out, changed, before = merge_rsa_into_dockerconfig(
            current, "11009103|demo", "tok"
        )
        self.assertFalse(changed)
        self.assertEqual(before["registry.redhat.io"], "11009103|demo")
        self.assertEqual(out["auths"]["registry.redhat.io"]["auth"], auth)

    def test_replaces_uhc_pool(self) -> None:
        current = {
            "auths": {
                "registry.redhat.io": {"auth": _auth("|uhc-pool-x", "old")},
            }
        }
        out, changed, before = merge_rsa_into_dockerconfig(
            current, "11009103|demo", "tok"
        )
        self.assertTrue(changed)
        self.assertEqual(before["registry.redhat.io"], "|uhc-pool-x")
        self.assertEqual(
            out["auths"]["registry.redhat.io"]["auth"],
            _auth("11009103|demo", "tok"),
        )


if __name__ == "__main__":
    unittest.main()
