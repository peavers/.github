import os
import subprocess
import tempfile
import unittest

import asc


class FakeAPI:
    def __init__(self, bundles, capabilities=()):
        self.bundles = list(bundles)
        self.capabilities = list(capabilities)
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/v1/bundleIds?"):
            return {"data": self.bundles}
        if method == "POST" and path == "/v1/bundleIds":
            created = {"id": "NEW", "attributes": body["data"]["attributes"]}
            self.bundles.append(created)
            return {"data": created}
        if method == "GET" and "/bundleIdCapabilities" in path:
            # Apple answers 400 PARAMETER_ERROR.ILLEGAL to any query on this relationship.
            assert "?" not in path, f"query on a relationship that refuses one: {path}"
            return {"data": [{"attributes": {"capabilityType": c}} for c in self.capabilities]}
        if method == "POST" and path == "/v1/bundleIdCapabilities":
            return {"data": {"id": "CAP"}}
        raise AssertionError(f"unexpected {method} {path}")

    def posts(self):
        return [(path, body) for method, path, body in self.calls if method == "POST"]


def bundle(identifier, id_="B1"):
    return {"id": id_, "attributes": {"identifier": identifier}}


class EnsurePushTests(unittest.TestCase):
    def test_push_already_on_changes_nothing(self):
        api = FakeAPI([bundle("com.example.framekeeper")], ["PUSH_NOTIFICATIONS"])
        self.assertEqual(asc.ensure_push(api, "com.example.framekeeper", log=lambda _: None), "already")
        self.assertEqual(api.posts(), [])

    def test_push_is_turned_on_for_the_exact_bundle(self):
        # The filter matches by prefix: the extension comes back first and must not be chosen.
        api = FakeAPI([bundle("com.example.framekeeper.widgets", "EXT"), bundle("com.example.framekeeper", "APP")])
        self.assertEqual(asc.ensure_push(api, "com.example.framekeeper", log=lambda _: None), "enabled")
        ((path, body),) = api.posts()
        self.assertEqual(path, "/v1/bundleIdCapabilities")
        self.assertEqual(body["data"]["attributes"], {"capabilityType": "PUSH_NOTIFICATIONS"})
        self.assertEqual(body["data"]["relationships"]["bundleId"]["data"], {"type": "bundleIds", "id": "APP"})

    def test_a_missing_bundle_is_registered_first(self):
        api = FakeAPI([])
        self.assertEqual(asc.ensure_push(api, "com.example.framekeeper", log=lambda _: None), "enabled")
        (register, capability) = api.posts()
        self.assertEqual(register[0], "/v1/bundleIds")
        self.assertEqual(register[1]["data"]["attributes"]["name"], "com example framekeeper")
        self.assertEqual(capability[1]["data"]["relationships"]["bundleId"]["data"]["id"], "NEW")


class EnsureCapabilityTests(unittest.TestCase):
    def test_time_sensitive_is_turned_on_beside_push(self):
        api = FakeAPI([bundle("com.example.framekeeper", "APP")], ["PUSH_NOTIFICATIONS"])
        result = asc.ensure_named_capability(api, "com.example.framekeeper", "USERNOTIFICATIONS_TIMESENSITIVE", log=lambda _: None)
        self.assertEqual(result, "enabled")
        ((path, body),) = api.posts()
        self.assertEqual(path, "/v1/bundleIdCapabilities")
        self.assertEqual(body["data"]["attributes"], {"capabilityType": "USERNOTIFICATIONS_TIMESENSITIVE"})
        self.assertEqual(body["data"]["relationships"]["bundleId"]["data"], {"type": "bundleIds", "id": "APP"})

    def test_an_enabled_capability_changes_nothing(self):
        api = FakeAPI([bundle("com.example.framekeeper")], ["PUSH_NOTIFICATIONS", "USERNOTIFICATIONS_TIMESENSITIVE"])
        result = asc.ensure_named_capability(api, "com.example.framekeeper", "USERNOTIFICATIONS_TIMESENSITIVE", log=lambda _: None)
        self.assertEqual(result, "already")
        self.assertEqual(api.posts(), [])

    def test_a_missing_bundle_is_not_registered_here(self):
        api = FakeAPI([])
        with self.assertRaises(LookupError):
            asc.ensure_named_capability(api, "com.example.framekeeper", "USERNOTIFICATIONS_TIMESENSITIVE", log=lambda _: None)
        self.assertEqual(api.posts(), [])


class SigningTests(unittest.TestCase):
    def test_der_signatures_become_64_raw_bytes(self):
        # r has a leading zero byte (high bit set), s is short and needs padding.
        r = b"\x00" + b"\x80" + b"\x11" * 31
        s = b"\x22" * 30
        der = b"\x30" + bytes([4 + len(r) + len(s)]) + b"\x02" + bytes([len(r)]) + r + b"\x02" + bytes([len(s)]) + s
        raw = asc.der_to_raw(der)
        self.assertEqual(len(raw), 64)
        self.assertEqual(raw[:32], b"\x80" + b"\x11" * 31)
        self.assertEqual(raw[32:], b"\x00\x00" + b"\x22" * 30)

    def test_a_jwt_verifies_against_its_key(self):
        with tempfile.TemporaryDirectory() as directory:
            key = os.path.join(directory, "key.pem")
            public = os.path.join(directory, "public.pem")
            subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key], check=True)
            subprocess.run(["openssl", "ec", "-in", key, "-pubout", "-out", public], check=True, capture_output=True)
            jwt = asc.es256_jwt({"alg": "ES256", "kid": "K"}, {"iss": "T", "iat": 1}, key)
            header, claims, signature = jwt.split(".")
            raw = asc.base64.urlsafe_b64decode(signature + "==")
            self.assertEqual(len(raw), 64)
            # Back to DER, and let openssl check it.
            def integer(value):
                value = value.lstrip(b"\x00")
                if value[0] & 0x80:
                    value = b"\x00" + value
                return b"\x02" + bytes([len(value)]) + value
            body = integer(raw[:32]) + integer(raw[32:])
            der = os.path.join(directory, "sig.der")
            with open(der, "wb") as handle:
                handle.write(b"\x30" + bytes([len(body)]) + body)
            verified = subprocess.run(
                ["openssl", "dgst", "-sha256", "-verify", public, "-signature", der],
                input=f"{header}.{claims}".encode(), capture_output=True,
            )
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)


if __name__ == "__main__":
    unittest.main()
