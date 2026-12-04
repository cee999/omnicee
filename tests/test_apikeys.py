"""API key service: hashed at rest, outage-aware, revocation-aware."""

from __future__ import annotations

import pytest

from services.apikeys import KEY_RE, ApiKeyService, Verdict, clean_name


class Store:
    """In-memory KeyStore that counts lookups and can simulate an outage."""

    def __init__(self) -> None:
        self.keys: dict[str, dict] = {}
        self.reachable = True
        self.lookups = 0

    def insert_api_key(self, doc):
        if not self.reachable:
            return False
        self.keys[doc["keyId"]] = dict(doc)
        return True

    def get_api_key(self, key_id):
        self.lookups += 1
        if not self.reachable:
            return False, None
        return True, self.keys.get(key_id)

    def list_api_keys(self):
        if not self.reachable:
            return None
        return [{k: v for k, v in d.items() if k != "hash"} for d in self.keys.values()]

    def revoke_api_key(self, key_id, at_ms):
        d = self.keys.get(key_id)
        if not self.reachable or not d or d["revokedAt"] is not None:
            return False
        d["revokedAt"] = at_ms
        return True


@pytest.fixture
def env():
    store = Store()
    return store, ApiKeyService(store)


def test_created_key_has_the_documented_shape_and_verifies(env):
    _, svc = env
    rec = svc.create("Acme Bank")
    assert rec and KEY_RE.match(rec["apiKey"])
    res = svc.verify(rec["apiKey"])
    assert res.verdict is Verdict.OK and res.key_id == rec["keyId"]


def test_plaintext_secret_is_never_stored(env):
    store, svc = env
    rec = svc.create("Acme")
    secret = rec["apiKey"].split("_")[2]
    stored = store.keys[rec["keyId"]]
    assert secret not in str(stored) and rec["apiKey"] not in str(stored)
    assert len(stored["hash"]) == 64 and stored["revokedAt"] is None


def test_each_key_is_unique(env):
    _, svc = env
    assert len({svc.create("x")["apiKey"] for _ in range(20)}) == 20


@pytest.mark.parametrize("raw", [None, "", "omk_", "garbage", "omk_12345678_short",
                                 "omk_ZZZZZZZZ_" + "0" * 64, "omk_12345678_" + "G" * 64,
                                 " omk_12345678_" + "0" * 64])
def test_malformed_keys_are_rejected_without_touching_the_store(env, raw):
    store, svc = env
    assert svc.verify(raw).verdict is Verdict.INVALID
    assert store.lookups == 0


def test_wrong_secret_and_unknown_key_are_invalid(env):
    _, svc = env
    rec = svc.create("x")
    kid = rec["keyId"]
    assert svc.verify(f"omk_{kid}_" + "0" * 64).verdict is Verdict.INVALID
    assert svc.verify("omk_deadbeef_" + "1" * 64).verdict is Verdict.INVALID


def test_a_key_cannot_be_used_under_another_keys_id(env):
    _, svc = env
    a, b = svc.create("a"), svc.create("b")
    forged = f"omk_{b['keyId']}_{a['apiKey'].split('_')[2]}"
    assert svc.verify(forged).verdict is Verdict.INVALID


def test_revocation_takes_effect_immediately_on_this_instance(env):
    _, svc = env
    rec = svc.create("x")
    assert svc.verify(rec["apiKey"]).verdict is Verdict.OK      # now cached
    assert svc.revoke(rec["keyId"]) is True
    assert svc.verify(rec["apiKey"]).verdict is Verdict.INVALID  # cache was evicted


def test_revoking_twice_reports_false(env):
    _, svc = env
    rec = svc.create("x")
    assert svc.revoke(rec["keyId"]) is True
    assert svc.revoke(rec["keyId"]) is False


def test_cache_avoids_a_store_read_per_request(env):
    store, svc = env
    rec = svc.create("x")
    for _ in range(5):
        assert svc.verify(rec["apiKey"]).verdict is Verdict.OK
    assert store.lookups == 1


def test_outage_is_unavailable_not_invalid(env):
    store, svc = env
    rec = svc.create("x")
    store.reachable = False
    assert svc.verify(rec["apiKey"]).verdict is Verdict.UNAVAILABLE


def test_failed_verification_is_not_cached(env):
    store, svc = env
    rec = svc.create("x")
    bad = f"omk_{rec['keyId']}_" + "0" * 64
    svc.verify(bad)
    svc.verify(bad)
    assert store.lookups == 2


def test_create_returns_none_when_nothing_was_persisted(env):
    store, svc = env
    store.reachable = False
    assert svc.create("x") is None


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "bad\nname", None, 5])
def test_bad_names_are_rejected(env, name):
    _, svc = env
    assert clean_name(name) is None
    with pytest.raises(ValueError):
        svc.create(name)  # type: ignore[arg-type]


def test_list_never_exposes_hashes(env):
    _, svc = env
    svc.create("x")
    rows = svc.list_keys()
    assert rows and all("hash" not in r and "apiKey" not in r for r in rows)
