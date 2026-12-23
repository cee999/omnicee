from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.server import _require_admin


def _request(email, admins):
    auth = SimpleNamespace(check_app_token=lambda t: False, session_email=lambda t: email)
    cfg = SimpleNamespace(ADMIN_EMAILS=admins, NODE_ENV="production")
    return SimpleNamespace(headers={}, app=SimpleNamespace(state=SimpleNamespace(auth=auth, settings=cfg)))


def test_only_listed_owners_may_change_shared_data():
    _require_admin(_request("Me@x.com", "me@x.com"))
    for email, admins in (("other@x.com", "me@x.com"), ("me@x.com", "")):
        with pytest.raises(HTTPException) as err:
            _require_admin(_request(email, admins))
        assert err.value.status_code == 403
