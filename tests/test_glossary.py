import json

import httpx
import pytest

from scripts.build_glossary import replace_glossary

BASE = "https://api.deepl.com"


def _run(existing, put_status=200):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"glossaries": existing})
        if request.method == "PUT":
            assert set(json.loads(request.content)) == {
                "source_lang", "target_lang", "entries", "entries_format"}
            return httpx.Response(put_status, json={})
        return httpx.Response(201, json={"glossary_id": "new", "dictionaries": []})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        try:
            gid = replace_glossary(client, {}, BASE, {"가": "あ"}, {"あ": "가"})
        except httpx.HTTPStatusError:
            gid = None
    return gid, calls


def test_existing_glossary_keeps_its_id():
    gid, calls = _run([{"name": "other", "glossary_id": "o"}, {"name": "stella", "glossary_id": "g"}])
    assert gid == "g"
    assert [c for c in calls if c[0] != "GET"] == [("PUT", "/v3/glossaries/g/dictionaries")] * 2


def test_created_when_missing():
    gid, calls = _run([])
    assert gid == "new" and calls[-1][0] == "POST"


@pytest.mark.parametrize("status", [400, 500])
def test_failure_never_deletes(status):
    gid, calls = _run([{"name": "stella", "glossary_id": "g"}], status)
    assert gid is None and all(c[0] != "DELETE" for c in calls)
