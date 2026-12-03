"""Committed defaults for Slack channel / Central notifier name.

User-facing lab fields are webhookUrl + channelUrl (Slack channel, e.g.
``#acs-demo-notifier``). Central's notifier ``name`` is always that channel
string. webhookUrl is credentials-only (never shipped in shared defaults).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULTS_REL = Path("config") / "slack-notifier.defaults.json"

_DEFAULT_CHANNEL = "#acs-demo-notifier"

_FALLBACK = {
    "webhookUrl": "",
    "notifierName": _DEFAULT_CHANNEL,
    "channelUrl": _DEFAULT_CHANNEL,
}


def defaults_path(repo_root: Path | None = None) -> Path:
    return (repo_root or _REPO_ROOT) / _DEFAULTS_REL


def _is_http_url(value: str) -> bool:
    v = (value or "").strip().lower()
    return v.startswith("http://") or v.startswith("https://")


def channel_from_stored(src: dict[str, Any], *, default: str = _DEFAULT_CHANNEL) -> str:
    """Canonical Slack channel label used as Central notifier name.

    Prefers ``channelUrl`` when it is a channel label (not an https archive
    link). Legacy rows that only had ``notifierName``, or that stuffed an
    archive URL into ``channelUrl``, fall back to ``notifierName`` / default.
    """
    ch = (src.get("channelUrl") or "").strip()
    name = (src.get("notifierName") or "").strip()
    if ch and not _is_http_url(ch):
        return ch
    if name:
        return name
    if ch and _is_http_url(ch):
        # Legacy deep link only - no usable channel label.
        return default
    return default


def load_defaults(repo_root: Path | None = None) -> dict[str, str]:
    path = defaults_path(repo_root)
    out = dict(_FALLBACK)
    if not path.is_file():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(raw, dict):
        return out
    for key in ("webhookUrl", "notifierName", "channelUrl"):
        val = (raw.get(key) or "").strip()
        if val:
            out[key] = val
    channel = channel_from_stored(out, default=_DEFAULT_CHANNEL)
    out["channelUrl"] = channel
    out["notifierName"] = channel
    return out


def effective_slack_notifier(
    raw: Any,
    *,
    repo_root: Path | None = None,
    defaults: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge lab override with committed defaults. notifierName == channel."""
    base = defaults if defaults is not None else load_defaults(repo_root)
    src = raw if isinstance(raw, dict) else {}
    wh = (src.get("webhookUrl") or "").strip() or (base.get("webhookUrl") or "")
    # Lab channel wins; else default channel. Ignore bare https in channelUrl
    # for the label (legacy archive links).
    lab_channel = channel_from_stored(src, default="")
    base_channel = channel_from_stored(base, default=_DEFAULT_CHANNEL)
    channel = lab_channel or base_channel or _DEFAULT_CHANNEL
    return {
        "webhookUrl": wh,
        "channelUrl": channel,
        "notifierName": channel,
    }


def store_slack_notifier_override(
    raw: Any,
    *,
    repo_root: Path | None = None,
    defaults: dict[str, str] | None = None,
) -> dict[str, str]:
    """Persist webhook + channel; notifierName mirrored from channel."""
    base = defaults if defaults is not None else load_defaults(repo_root)
    src = raw if isinstance(raw, dict) else {}
    wh_in = (src.get("webhookUrl") or "").strip()
    ch_in = channel_from_stored(src, default="")
    wh_def = (base.get("webhookUrl") or "").strip()
    ch_def = channel_from_stored(base, default=_DEFAULT_CHANNEL)
    wh_out = "" if (not wh_in or wh_in == wh_def) else wh_in
    # Always store channel when set; empty channel → empty override (default wins).
    if not ch_in or ch_in == ch_def:
        ch_out = ""
    else:
        ch_out = ch_in
    return {
        "webhookUrl": wh_out,
        "channelUrl": ch_out,
        # Mirror for older readers; empty when channel uses the shared default.
        "notifierName": ch_out,
    }
