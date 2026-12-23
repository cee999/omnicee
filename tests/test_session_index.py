"""A unique index left on ``sessions.token`` must not limit sign-in to one person."""

import mongomock
import pytest

from services import db as dbmod


def _database(monkeypatch):
    client = mongomock.MongoClient()
    client["omnicee_db"].sessions.create_index("token", unique=True)    # as older releases left it
    monkeypatch.setattr(dbmod, "MongoClient", lambda *a, **k: client)
    return client


def test_old_index_reproduces_the_failure(monkeypatch):
    sessions = _database(monkeypatch)["omnicee_db"].sessions
    sessions.insert_one({"tokenHash": "a"})
    with pytest.raises(mongomock.DuplicateKeyError):
        sessions.insert_one({"tokenHash": "b"})


def test_startup_removes_it_and_many_people_can_sign_in(monkeypatch):
    client = _database(monkeypatch)
    dbmod.Database._drop_legacy_token_index(client["omnicee_db"])
    sessions = client["omnicee_db"].sessions
    for name in ("a", "b", "c"):
        sessions.insert_one({"tokenHash": name})
    assert "token_1" not in sessions.index_information()
    assert sessions.count_documents({}) == 3
