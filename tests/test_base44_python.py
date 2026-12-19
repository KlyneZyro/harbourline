from __future__ import annotations

import json

import httpx

from base44.python.base44_api import Base44
from base44.python.examples import import_clients, to_e164_au


def make(handler):
    return Base44(app_id="app1", token="pat", app_domain="studio.base44.app",
                  client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_list_follows_cursor_and_sends_filter():
    seen = []

    def handler(req: httpx.Request):
        assert req.headers["Authorization"] == "Bearer pat"
        assert req.url.path == "/api/apps/app1/entities/Session/v2/list"
        seen.append(dict(req.url.params))
        if "cursor" not in req.url.params:
            return httpx.Response(200, json={"records": [{"id": "1"}], "has_more": True, "next_cursor": "c2"})
        return httpx.Response(200, json={"records": [{"id": "2"}], "has_more": False})

    out = list(make(handler).iter_records("Session", q={"status": "booked"}))
    assert [r["id"] for r in out] == ["1", "2"]
    assert json.loads(seen[0]["q"]) == {"status": "booked"} and seen[1]["cursor"] == "c2"


def test_import_clients_normalises_and_skips_duplicates(tmp_path):
    created = []

    def handler(req: httpx.Request):
        if req.method == "GET":
            return httpx.Response(200, json={"records": [{"id": "c1", "phone_e164": "+61412345678"}], "has_more": False})
        created.append(json.loads(req.content))
        return httpx.Response(200, json={"id": "new", **created[-1]})

    csv = tmp_path / "clients.csv"
    csv.write_text("name,phone,email\nMia,0412 345 678,mia@x.com\nJack,0423-456-789,JACK@x.com\nBad,02 9999 9999,b@x.com\n")
    n, errors = import_clients(make(handler), str(csv))
    assert n == 1 and created[0] == {"name": "Jack", "phone_e164": "+61423456789", "email": "jack@x.com", "sms_opt_out": False}
    assert len(errors) == 1 and "line 4" in errors[0]
    assert to_e164_au("+61 412 345 678") == "+61412345678"


def test_invoke_function_posts_to_app_domain():
    def handler(req: httpx.Request):
        assert str(req.url) == "https://studio.base44.app/functions/sendSessionConfirmations"
        assert req.headers["X-Cron-Token"] == "t"
        return httpx.Response(200, json={"sent": 3})

    assert make(handler).invoke("sendSessionConfirmations", {}, {"X-Cron-Token": "t"}) == {"sent": 3}
