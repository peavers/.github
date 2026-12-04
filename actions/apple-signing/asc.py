#!/usr/bin/env python3
"""Minimal App Store Connect API client for CI.

    asc.py token                      # print a 15-minute ES256 JWT
    asc.py app-exists <bundle-id>     # print "true" or "false"
    asc.py ensure-push <bundle-id>    # register the bundle ID if missing, turn on Push
                                      # Notifications, print "true"
    asc.py ensure-capability <bundle-id> <TYPE>
                                      # turn on one more capability on a registered bundle ID;
                                      # print "true". Only types in Apple's capabilityType list:
                                      # time-sensitive notifications are NOT one (409).

Reads APP_STORE_CONNECT_API_KEY_ID, APP_STORE_CONNECT_API_ISSUER_ID and the key at
~/.private_keys/AuthKey_<id>.p8 (where the apple-signing action puts it). Signs with
`openssl`, so there is nothing to install on the runner. The provisioning tool registers bundle
IDs without capabilities; Push is the one capability the API can turn on reliably, so
ensure-push exists for apps that need it.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.appstoreconnect.apple.com"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def der_to_raw(der: bytes) -> bytes:
    """openssl emits an ASN.1 SEQUENCE of two INTEGERs; ES256 wants raw r||s, 32 bytes each."""
    if der[0] != 0x30:
        raise ValueError("not a DER sequence")
    body = der[2:] if der[1] < 0x80 else der[3:]
    out = b""
    for _ in range(2):
        if body[0] != 0x02:
            raise ValueError("not a DER integer")
        length = body[1]
        value = body[2:2 + length].lstrip(b"\x00")
        out += value.rjust(32, b"\x00")
        body = body[2 + length:]
    return out


def es256_jwt(header: dict, claims: dict, key_path: str) -> str:
    """A JWT signed with an Apple .p8 key: App Store Connect and APNs both take this form."""
    signing_input = f"{b64(json.dumps(header).encode())}.{b64(json.dumps(claims).encode())}"
    der = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key_path, "-binary"],
        input=signing_input.encode(), capture_output=True, check=True,
    ).stdout
    return f"{signing_input}.{b64(der_to_raw(der))}"


def token() -> str:
    key_id = os.environ["APP_STORE_CONNECT_API_KEY_ID"]
    issuer = os.environ["APP_STORE_CONNECT_API_ISSUER_ID"]
    key_path = os.environ.get(
        "APP_STORE_CONNECT_API_KEY_PATH",
        os.path.expanduser(f"~/.private_keys/AuthKey_{key_id}.p8"),
    )
    now = int(time.time())
    return es256_jwt(
        {"alg": "ES256", "kid": key_id, "typ": "JWT"},
        {"iss": issuer, "iat": now, "exp": now + 900, "aud": "appstoreconnect-v1"},
        key_path,
    )


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token()}",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def find_bundle(api, identifier: str) -> dict | None:
    # The filter matches by prefix, so com.example.framekeeper also returns its extensions.
    query = urllib.parse.urlencode({"filter[identifier]": identifier, "limit": "200"})
    found = api("GET", f"/v1/bundleIds?{query}").get("data", [])
    return next((b for b in found if b["attributes"]["identifier"] == identifier), None)


def ensure_capability(api, bundle_id: str, capability: str, log=lambda message: print(message, file=sys.stderr)) -> str:
    """Turns on one capability for a bundle ID record (by its API id). Returns "already" or
    "enabled", and never touches any other capability."""
    # No `limit` here: this relationship refuses it with 400 PARAMETER_ERROR.ILLEGAL, and a bundle
    # ID has a handful of capabilities at most.
    capabilities = api("GET", f"/v1/bundleIds/{bundle_id}/bundleIdCapabilities").get("data", [])
    if any(c["attributes"].get("capabilityType") == capability for c in capabilities):
        return "already"
    api("POST", "/v1/bundleIdCapabilities", {"data": {
        "type": "bundleIdCapabilities",
        "attributes": {"capabilityType": capability},
        "relationships": {"bundleId": {"data": {"type": "bundleIds", "id": bundle_id}}},
    }})
    log(f"Turned on {capability}")
    return "enabled"


def ensure_push(api, identifier: str, log=lambda message: print(message, file=sys.stderr)) -> str:
    """Registers the bundle ID if it is missing, then turns on Push. Returns "already" or "enabled"."""
    bundle = find_bundle(api, identifier)
    if bundle is None:
        # Apple rejects dots and other punctuation in the portal's display name.
        name = "".join(c if c.isalnum() else " " for c in identifier)
        bundle = api("POST", "/v1/bundleIds", {"data": {
            "type": "bundleIds",
            "attributes": {"identifier": identifier, "name": name, "platform": "IOS"},
        }})["data"]
        log(f"Registered bundle ID {identifier}")
    result = ensure_capability(api, bundle["id"], "PUSH_NOTIFICATIONS", log=lambda _: None)
    if result == "enabled":
        log(f"Turned on Push Notifications for {identifier}")
    return result


def ensure_named_capability(api, identifier: str, capability: str, log=lambda message: print(message, file=sys.stderr)) -> str:
    """Like ensure_capability, for a bundle ID by its identifier. The bundle must already exist:
    ensure-push registers it."""
    bundle = find_bundle(api, identifier)
    if bundle is None:
        raise LookupError(f"bundle ID {identifier} isn't registered; run ensure-push first")
    result = ensure_capability(api, bundle["id"], capability, log=lambda _: None)
    if result == "enabled":
        log(f"Turned on {capability} for {identifier}")
    return result


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 64
    command = sys.argv[1]
    try:
        if command == "token":
            print(token())
        elif command == "app-exists":
            query = urllib.parse.urlencode({"filter[bundleId]": sys.argv[2]})
            print("true" if call("GET", f"/v1/apps?{query}").get("data") else "false")
        elif command == "ensure-push":
            ensure_push(call, sys.argv[2])
            print("true")
        elif command == "ensure-capability":
            ensure_named_capability(call, sys.argv[2], sys.argv[3])
            print("true")
        else:
            print(f"unknown command: {command}", file=sys.stderr)
            return 64
    except urllib.error.HTTPError as error:
        print(f"error: {error.code} {error.read().decode(errors='replace')}", file=sys.stderr)
        return 1
    except LookupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
