import asyncio
import logging
import random

import httpx

from bot.terms import left_untranslated, mark_terms, unmark_terms

log = logging.getLogger("stella-bot")


class QuotaExceeded(Exception):
    pass


class TranslationError(Exception):
    pass


class DeepLClient:
    MAX_ATTEMPTS = 3
    RETRY_BASE_DELAY = 1.0
    RATE_LIMIT_MAX_DELAY = 30.0
    # 요청이 몰려 받은 429를 기다리는 최대 시간(초)
    RATE_LIMIT_WAIT = 300.0

    def __init__(
        self,
        api_key: str,
        client: httpx.AsyncClient | None = None,
        glossary_id: str | None = None,
    ):
        host = "api-free.deepl.com" if api_key.endswith(":fx") else "api.deepl.com"
        self._url = f"https://{host}/v2/translate"
        self._usage_url = f"https://{host}/v2/usage"
        self._headers = {"Authorization": f"DeepL-Auth-Key {api_key}"}
        self._client = client or httpx.AsyncClient(
            timeout=15,
            # DeepL은 유휴 25초까지 연결 유지, 30초에는 끊음
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=20),
        )
        self._glossary_id = glossary_id

    async def warmup(self):
        """TLS 연결을 미리 열어 첫 번역의 핸드셰이크 지연을 없앤다."""
        try:
            await self._client.get(self._usage_url, headers=self._headers)
        except httpx.HTTPError as e:
            log.warning("DeepL 워밍업 실패: %s: %s", type(e).__name__, e)

    async def translate(
        self, text: str, source: str, target: str, context: str | None = None, *, terms: bool = True
    ) -> str:
        marked, use_glossary = mark_terms(text, source, bool(self._glossary_id))
        if not terms:
            marked = text
        body = {
            "text": [marked],
            "source_lang": source,
            "target_lang": target,
            "tag_handling": "xml",
            "ignore_tags": ["x"],
            "model_type": "prefer_quality_optimized",
        }
        if context:
            body["context"] = context
        if use_glossary:
            body["glossary_id"] = self._glossary_id
        last_error: Exception | None = None
        attempt = limited = 0
        waited = 0.0
        while attempt < self.MAX_ATTEMPTS:
            if attempt and not limited:
                await asyncio.sleep(self.RETRY_BASE_DELAY * 2 ** (attempt - 1))
            try:
                resp = await self._client.post(
                    self._url, json=body, headers=self._headers
                )
            except httpx.HTTPError as e:
                last_error = e
                attempt += 1
                limited = 0
                log.debug("DeepL 재시도 %d/%d: %s: %s", attempt, self.MAX_ATTEMPTS, type(e).__name__, e)
                continue
            if resp.status_code == 456:
                raise QuotaExceeded("DeepL 월 한도 초과")
            if resp.status_code == 429:
                last_error = TranslationError("HTTP 429")
                delay = self._rate_limit_delay(resp, limited)
                limited += 1
                waited += delay
                if waited > self.RATE_LIMIT_WAIT:
                    break
                log.warning("DeepL 요청 제한(429), %.1f초 뒤 재시도", delay)
                await asyncio.sleep(delay)
                continue
            if resp.status_code >= 500:
                last_error = TranslationError(f"HTTP {resp.status_code}")
                attempt += 1
                limited = 0
                log.debug("DeepL 재시도 %d/%d: HTTP %d", attempt, self.MAX_ATTEMPTS, resp.status_code)
                continue
            if resp.status_code == 404 and "glossary_id" in body and "lossary" in resp.text:
                if self._glossary_id:
                    log.error("DeepL 용어집 %s이 없어 용어집 없이 번역", self._glossary_id)
                self._glossary_id = None
                return await self.translate(text, source, target, context, terms=terms)
            if resp.status_code >= 400:
                raise TranslationError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            result = unmark_terms(resp.json()["translations"][0]["text"])
            if marked != text and left_untranslated(result, source):
                try:
                    plain = await self.translate(text, source, target, context, terms=False)
                except (QuotaExceeded, TranslationError):
                    return result
                return result if left_untranslated(plain, source) else plain
            return result
        raise TranslationError(f"재시도 소진: {last_error}") from last_error

    def _rate_limit_delay(self, resp: httpx.Response, limited: int) -> float:
        try:
            return max(float(resp.headers["Retry-After"]), self.RETRY_BASE_DELAY)
        except (KeyError, ValueError):
            # 동시에 기다리던 요청이 한꺼번에 다시 몰리지 않도록 간격을 흩뜨림
            delay = min(self.RETRY_BASE_DELAY * 2 ** limited, self.RATE_LIMIT_MAX_DELAY)
            return delay * random.uniform(1, 1.25)

    async def close(self):
        await self._client.aclose()
