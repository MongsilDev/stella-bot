"""실제 Sentry SDK로 이벤트를 만들어 전송 직전 내용에 웹훅 토큰이 없는지 확인."""
import json
import logging

import aiohttp
import pytest
import sentry_sdk
from aiohttp import web
from sentry_sdk.transport import Transport

SECRET = "FAKE-webhook_token-0123456789abcdef"


class _Capture(Transport):
    sent = []

    def capture_envelope(self, envelope):
        self.sent.append(envelope.serialize().decode("utf-8", "replace"))


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "")
    import main

    _Capture.sent = []
    sentry_sdk.init(
        dsn="http://key@127.0.0.1:1/1",
        transport=_Capture,
        traces_sample_rate=1.0,
        include_local_variables=False,
        before_send=main._sentry_before_send,
        before_send_transaction=lambda e, h: main._redact(e),
    )
    yield _Capture.sent
    sentry_sdk.init(dsn="")


async def test_webhook_token_never_leaves(sent):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", lambda r: web.Response(text="x"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/api/v10/webhooks/123/{SECRET}"
    try:
        with sentry_sdk.start_transaction(name=f"POST {url}"):
            async with aiohttp.ClientSession() as session:
                await (await session.post(f"{url}/messages/9?wait=true")).read()
            try:
                raise RuntimeError(f"연결 실패: {url}?wait=true")
            except RuntimeError:
                logging.getLogger("stella-bot").exception("실패 %s", url)
            logging.getLogger("discord.client").error("다른 오류 '%s'", url)
    finally:
        await runner.cleanup()
    sentry_sdk.flush()
    body = "\n".join(sent)
    assert "http.client" in body and "breadcrumbs" in body and "RuntimeError" in body
    assert "webhooks/123/***" in body
    assert SECRET not in body


def test_request_url_redacted():
    import main

    event = {"request": {"url": f"https://discord.com/api/webhooks/1/{SECRET}", "headers": {"a": [f"webhooks/1/{SECRET}"]}}}
    assert SECRET not in json.dumps(main._sentry_before_send(event, {}))
