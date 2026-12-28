"""TOR payouts for plugin installs.

The Lab pays a plugin creator a fee when their plugin is installed.  The
old implementation posted to ``/api/transfer`` and set ``paid=True``
whether or not anything moved -- a route that does not exist on the node,
so the button reported money that was never sent.

A real payout is a signed transfer on the chain:

    GET  /api/account/<address>      -> the wallet's nonce
    POST /api/chain/tx               -> the signed transfer

The signing key never lives in this repository.  It arrives as the
``TOR_PAYOUT_SECRET_KEY`` environment variable (a Render secret) holding
the base58 secret key, with ``TOR_PAYOUT_ADDRESS`` holding the matching
address.  A payout that cannot be signed is reported as a failure, never
as a success.

Amounts are in the chain's own unit: 1 TOR = 10**8.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

#: One TOR in the chain's integer units.
TOR_DECIMALS = 8
TOR_UNITS = 10 ** TOR_DECIMALS

#: A TOR address is TOR1 + base32(sha3-256(pubkey)[:20]) + onion.
ADDRESS_RE = re.compile(r"^TOR1[a-z2-7]{32}onion$")

API = os.environ.get("TOR_API", "https://www.torblockchain.fun").rstrip("/")

_SECRET_ENV = "TOR_PAYOUT_SECRET_KEY"
_ADDRESS_ENV = "TOR_PAYOUT_ADDRESS"


class PayoutError(Exception):
    """A payout could not be made.  The message is safe to show a user."""


def address_for(pubkey: bytes) -> str:
    """The chain's own address rule for a public key."""
    digest = hashlib.sha3_256(pubkey).digest()[:20]
    body = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return "TOR1" + body + "onion"


def is_valid_address(addr: str) -> bool:
    """True when the string is shaped like a TOR address."""
    return bool(ADDRESS_RE.match((addr or "").strip()))


def _base58_decode(value: str) -> bytes:
    import base58

    return base58.b58decode(value)


def _base58_encode(value: bytes) -> str:
    import base58

    return base58.b58encode(value).decode("ascii")


def canonical(tx: Dict[str, Any]) -> bytes:
    """The exact bytes the chain signs.

    The order of the fields is part of the protocol: changing it
    invalidates the signature and the node rejects the transfer.
    """
    token = tx.get("token") or "TOR"
    note = (tx.get("note") or "").strip()
    return ("oneness-tor:v1|%s|%s|%s|%s|%s|%s|%s|%s" % (
        tx["kind"], tx["from"], tx["to"], int(tx["amount"]), token, note,
        int(tx["nonce"]), int(tx["timestamp"]))).encode("utf-8")


def _get(path: str, timeout: int = 30) -> Dict[str, Any]:
    request = urllib.request.Request(API + path,
                                     headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise PayoutError("node returned HTTP %s" % exc.code) from exc
    except Exception as exc:  # noqa: BLE001 - reported as a payout failure
        raise PayoutError("%s: %s" % (type(exc).__name__, exc)) from exc


def _post(path: str, payload: Dict[str, Any], timeout: int = 45) -> Dict[str, Any]:
    request = urllib.request.Request(
        API + path, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()[:300].decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - the status code is the evidence
            body = ""
        raise PayoutError("node returned HTTP %s %s"
                          % (exc.code, body.strip()[:200])) from exc
    except Exception as exc:  # noqa: BLE001 - reported as a payout failure
        raise PayoutError("%s: %s" % (type(exc).__name__, exc)) from exc


def wallet() -> Tuple[str, bytes]:
    """The payout wallet's address and Ed25519 seed.

    Reads the secret from the environment only.  Raises PayoutError when
    it is not configured, so an unconfigured wallet is a loud failure and
    not a silent skip.
    """
    secret = (os.environ.get(_SECRET_ENV) or "").strip()
    address = (os.environ.get(_ADDRESS_ENV) or "").strip()
    if not secret:
        raise PayoutError("payout wallet is not configured (%s not set)" % _SECRET_ENV)
    try:
        raw = _base58_decode(secret)
    except Exception as exc:  # noqa: BLE001 - reported as a payout failure
        raise PayoutError("payout secret key is not valid base58") from exc
    seed = raw[:32]
    if len(seed) != 32:
        raise PayoutError("payout secret key is the wrong length")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.from_private_bytes(seed)
    derived = address_for(private.public_key().public_bytes_raw())
    if address and derived != address:
        raise PayoutError("payout address does not match the payout key")
    return derived, seed


def balance(address: str) -> Optional[float]:
    """The wallet's TOR balance, or None when the node will not say.

    The node reports the balance in two units: ``balance_micro`` is the
    integer number of 1e-8 TOR units, while ``balance_tor`` is already
    a decimal TOR figure.  The micro field is preferred because it does
    not lose precision.
    """
    try:
        data = _get("/api/public/balances/" + address).get("data") or {}
    except PayoutError:
        return None
    micro = data.get("balance_micro")
    if micro is not None:
        try:
            return round(int(micro) / TOR_UNITS, 8)
        except (TypeError, ValueError):
            return None
    raw = data.get("balance_tor")
    if raw is None:
        raw = data.get("balance")
    try:
        return round(float(raw), 8)
    except (TypeError, ValueError):
        return None


def _nonce(address: str) -> int:
    try:
        data = (_get("/api/account/" + address).get("data") or {})
    except PayoutError as exc:
        # The node answers 404 for an address it has never seen.  That is not
        # a broken route: it means the payout wallet has never been funded,
        # so the chain holds no record of it and it has no nonce to sign
        # with.  Naming that is more useful than repeating "HTTP 404".
        if "404" in str(exc):
            raise PayoutError(
                "the payout wallet %s is not known to the chain, so it holds "
                "no TOR and cannot send: fund it once from a funded wallet and "
                "every install pays again" % address) from exc
        raise
    try:
        return int(data["nonce"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PayoutError("node did not report a nonce for the payout wallet") from exc


def pay(to_address: str, amount_tor: float, note: str = "") -> Dict[str, Any]:
    """Send ``amount_tor`` TOR to ``to_address``.

    Returns a receipt dict on success and raises PayoutError on failure.
    The transfer is submitted to the chain and is not reversible.
    """
    if not is_valid_address(to_address):
        raise PayoutError("destination is not a valid TOR address")
    if amount_tor <= 0:
        raise PayoutError("payout amount must be positive")
    address, seed = wallet()
    units = int(round(amount_tor * TOR_UNITS))
    if units <= 0:
        raise PayoutError("payout amount is below one unit")

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.from_private_bytes(seed)
    pubkey = private.public_key().public_bytes_raw()
    nonce = _nonce(address)
    tx: Dict[str, Any] = {
        "kind": "transfer",
        "from": address,
        "to": to_address.strip(),
        "amount": units,
        "token": None,
        "note": (note or "").strip()[:120],
        "external_ref": "",
        "nonce": nonce,
        "timestamp": int(time.time()),
        "pubkey_base58": _base58_encode(pubkey),
        "signature": "",
    }
    tx["signature"] = _base58_encode(private.sign(canonical(tx)))
    body = _post("/api/chain/tx", tx)
    if not body.get("ok"):
        raise PayoutError("node refused the transfer: %s"
                          % json.dumps(body.get("error") or body)[:200])
    records = (body.get("data") or {}).get("records") or []
    txid = records[0].get("txid") if records and isinstance(records[0], dict) else None
    return {"ok": True, "txid": txid, "from": address, "to": to_address.strip(),
            "amount_tor": round(amount_tor, 8), "units": units, "nonce": nonce}


def pay_safe(to_address: str, amount_tor: float,
             note: str = "") -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """``pay`` without the exception.  Returns (receipt, error)."""
    try:
        return pay(to_address, amount_tor, note), None
    except PayoutError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 - never raises to the caller
        return None, "%s: %s" % (type(exc).__name__, exc)

