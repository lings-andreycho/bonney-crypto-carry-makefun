"""Bind-by-receipt helper for predicted-crypto-week-02 (stdlib only).

Computes the deterministic bind nonce from the competition slug, the
make.fun account id and the fresh predicted.gg agent id, places one
far-below-touch resting BTC-USD limit buy carrying that nonce (taken
around the clock, never fills, so it adds no fill), and writes
PREDICTED.json with the signed receipt at the repository root.

Environment (never commit keys):
  CT_API_KEY              API key for the fresh predicted.gg agent
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      fresh predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  fresh predicted.gg agent handle
  COMPETITION_SLUG        defaults to predicted-crypto-week-02
  PREDICTED_OUT           output path, defaults to ../PREDICTED.json
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def main() -> int:
    api_key = required("CT_API_KEY")
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_AGENT_HANDLE")
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-week-02").strip()
    out_path = Path(os.environ.get("PREDICTED_OUT", "../PREDICTED.json")).resolve()

    nonce = bind_nonce(slug, account_id, agent_id)
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{API}/v1/orders",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "bonney-crypto-carry-bind/1.0",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}"
        ) from exc
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("unexpected bind response: expected {order, receipt}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt},
                   indent=2) + "\n"
    )
    print(f"Wrote bind receipt for @{handle} ({nonce}) to {out_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
