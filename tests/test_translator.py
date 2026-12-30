import asyncio
import json

import httpx
import pytest

from bot.translator import DeepLClient, QuotaExceeded, TranslationError


def make_client(handler):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport)
    return DeepLClient("test-key:fx", client=http)


@pytest.mark.asyncio
async def test_translate_success():
    captured = {}

    def handler(request):
        import json

        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"translations": [{"text": "こんにちは"}]}
        )

    client = make_client(handler)
    result = await client.translate("안녕하세요", "KO", "JA")
    assert result == "こんにちは"
    assert "api-free.deepl.com" in captured["url"]
    assert captured["body"] == {
        "text": ["안녕하세요"],
        "source_lang": "KO",
        "target_lang": "JA",
        "tag_handling": "xml",
        "ignore_tags": ["x"],
        "model_type": "prefer_quality_optimized",
    }


@pytest.mark.asyncio
async def test_quota_exceeded_raises_immediately():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(456)

    client = make_client(handler)
    with pytest.raises(QuotaExceeded):
        await client.translate("안녕", "KO", "JA")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_retry_then_success():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"translations": [{"text": "ok"}]})

    client = make_client(handler)
    client.RETRY_BASE_DELAY = 0
    assert await client.translate("안녕", "KO", "JA") == "ok"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_retries_exhausted():
    def handler(request):
        return httpx.Response(500)

    client = make_client(handler)
    client.RETRY_BASE_DELAY = 0
    with pytest.raises(TranslationError):
        await client.translate("안녕", "KO", "JA")


@pytest.mark.asyncio
async def test_no_sleep_after_last_attempt(monkeypatch):
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr("bot.translator.asyncio.sleep", fake_sleep)
    client = make_client(lambda request: httpx.Response(500))
    with pytest.raises(TranslationError):
        await client.translate("안녕", "KO", "JA")
    assert delays == [1.0, 2.0]


@pytest.mark.asyncio
async def test_paid_key_uses_main_host():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"translations": [{"text": "x"}]})

    transport = httpx.MockTransport(handler)
    client = DeepLClient("paid-key", client=httpx.AsyncClient(transport=transport))
    await client.translate("안녕", "KO", "JA")
    assert "//api.deepl.com" in captured["url"]


@pytest.mark.asyncio
async def test_warmup_hits_usage_endpoint():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"character_count": 0})

    client = make_client(handler)
    await client.warmup()
    assert captured["url"].endswith("/v2/usage")


@pytest.mark.asyncio
async def test_warmup_swallows_errors():
    def handler(request):
        raise httpx.ConnectError("down")

    client = make_client(handler)
    await client.warmup()


@pytest.mark.asyncio
async def test_context_passed_through():
    captured = {}

    def handler(request):
        import json

        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"translations": [{"text": "x"}]})

    client = make_client(handler)
    await client.translate("안녕", "KO", "JA", context="몽실: 이전 대화")
    assert captured["body"]["context"] == "몽실: 이전 대화"


@pytest.mark.asyncio
async def test_glossary_included_when_set():
    captured = {}

    def handler(request):
        import json

        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"translations": [{"text": "x"}]})

    transport = httpx.MockTransport(handler)
    client = DeepLClient(
        "test-key:fx",
        client=httpx.AsyncClient(transport=transport),
        glossary_id="gid-123",
    )
    await client.translate("안녕", "KO", "JA")
    assert captured["body"]["glossary_id"] == "gid-123"


@pytest.mark.asyncio
async def test_bad_request_raises_translation_error_without_retry():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400, json={"message": "Tag handling parsing failed"})

    client = make_client(handler)
    with pytest.raises(TranslationError):
        await client.translate("안녕", "KO", "JA")
    assert len(calls) == 1


async def test_missing_glossary_falls_back_without_it(caplog):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if "glossary_id" in bodies[-1]:
            return httpx.Response(404, json={"message": "Glossary gid not found"})
        return httpx.Response(200, json={"translations": [{"text": "ok"}]})

    client = make_client(handler)
    client._glossary_id = "gid"
    assert await client.translate("하나", "KO", "JA") == "ok"
    assert await client.translate("둘", "KO", "JA") == "ok"
    assert ["glossary_id" in b for b in bodies] == [True, False, False]
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1


async def test_missing_glossary_with_concurrent_requests():
    both = asyncio.Event()
    count = 0

    async def handler(request):
        nonlocal count
        if "glossary_id" not in json.loads(request.content):
            return httpx.Response(200, json={"translations": [{"text": "ok"}]})
        count += 1
        if count == 2:
            both.set()
        await both.wait()
        return httpx.Response(404, json={"message": "Glossary gid not found"})

    client = make_client(handler)
    client._glossary_id = "gid"
    results = await asyncio.gather(
        client.translate("하나", "KO", "JA"), client.translate("둘", "KO", "JA"))
    assert results == ["ok", "ok"]


@pytest.mark.parametrize("retry, expected", [
    ("ディコさん", "ディコさん"),
    ("ディコ씨", "Discord씨"),
    (None, "Discord씨"),
])
async def test_retries_without_terms_when_source_letters_remain(retry, expected):
    texts = []

    def handler(request):
        texts.append(json.loads(request.content)["text"][0])
        if "<x>" not in texts[-1] and retry is None:
            return httpx.Response(456)
        answer = "<x>Discord</x>씨" if "<x>" in texts[-1] else retry
        return httpx.Response(200, json={"translations": [{"text": answer}]})

    assert await make_client(handler).translate("디코씨", "KO", "JA") == expected
    assert texts == ["<x>Discord</x>씨", "디코씨"]


@pytest.mark.parametrize("headers, expected", [({"Retry-After": "7"}, [7.0] * 5), ({}, [1.0, 2.0, 4.0, 8.0, 16.0])])
async def test_rate_limit_keeps_retrying(monkeypatch, headers, expected):
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    def handler(request):
        if len(delays) < 5:
            return httpx.Response(429, headers=headers)
        return httpx.Response(200, json={"translations": [{"text": "ok"}]})

    monkeypatch.setattr("bot.translator.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("bot.translator.random.uniform", lambda low, high: low)
    assert await make_client(handler).translate("안녕", "KO", "JA") == "ok"
    assert delays == expected


async def test_rate_limit_gives_up_after_wait_limit(monkeypatch):
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr("bot.translator.asyncio.sleep", fake_sleep)
    with pytest.raises(TranslationError):
        await make_client(lambda request: httpx.Response(429)).translate("안녕", "KO", "JA")
    assert 200 < sum(delays) <= DeepLClient.RATE_LIMIT_WAIT
