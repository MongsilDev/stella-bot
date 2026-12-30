import asyncio
import datetime
import logging
import time
from collections import deque
from weakref import WeakValueDictionary

import discord
from discord.ext import tasks

from bot.detect import detect_direction
from bot.formatting import build_reply_line, jump_url, split_text, webhook_name
from bot.mapping import MapRow, MessageMap
from bot.masking import mask, strip_discord_tokens, unmask
from bot.translator import DeepLClient, QuotaExceeded, TranslationError

log = logging.getLogger("stella-bot")
WEBHOOK_NAME = "stella-bot"
NO_MENTIONS = discord.AllowedMentions.none()
QUOTA_REPORT_INTERVAL = 3600
WARNING = "⚠️"
# 재시작하거나 연결이 끊긴 사이에 올라온 글을 찾는 범위
CATCH_UP = datetime.timedelta(minutes=10)
# 번역이 없던 글을 수정했을 때 새로 번역하는 기한. 번역이 대화 맨 아래에 올라가 오래된 글은 제외
RETRY_LIMIT = datetime.timedelta(hours=1)
# 글을 수정할 때마다 DeepL 월 한도에서 차감. 한 사람이 한 시간에 번역할 수 있는 글자 수
AUTHOR_WINDOW = 3600
AUTHOR_CHARS = 10_000

# 음성 기능을 쓰지 않아 PyNaCl, davey 미설치 경고를 끔
discord.VoiceClient.warn_nacl = False
discord.VoiceClient.warn_dave = False


class AuthorLimitExceeded(Exception):
    pass


class StellaBot(discord.Client):
    def __init__(
        self,
        *,
        channel_id: int,
        translator: DeepLClient,
        mapping: MessageMap,
    ):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.channel_id = channel_id
        self.translator = translator
        self.mapping = mapping
        self._webhook: discord.Webhook | None = None
        self._webhook_lock = asyncio.Lock()
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._recent: deque[str] = deque(maxlen=5)
        # 마지막으로 받은 글의 처리가 끝나면 켜지는 이벤트. 번역문을 원문 순서대로 게시하는 용도
        self._last_done: asyncio.Event | None = None
        self._quota_reported_at: float | None = None
        self._spent: dict[int, deque[tuple[float, int]]] = {}

    async def setup_hook(self):
        self._purge.start()

    @tasks.loop(hours=24)
    async def _purge(self):
        try:
            await self.mapping.purge()
        except Exception:
            log.exception("보관 기간이 지난 기록 삭제 실패")

    async def on_ready(self):
        log.info("로그인: %s", self.user)
        await asyncio.gather(self._get_webhook(), self.translator.warmup())
        log.info("워밍업 완료")
        await self._catch_up()

    async def _catch_up(self):
        channel = await self._get_channel()
        after = discord.utils.utcnow() - CATCH_UP
        async for message in channel.history(after=after, limit=None, oldest_first=True):
            if not self._should_skip(message) and not self._warned(message):
                await self._handle_new(message, refetch=True)

    def _lock(self, message_id: int) -> asyncio.Lock:
        """같은 원문의 게시, 수정, 삭제가 겹치지 않게 하는 잠금."""
        return self._locks.setdefault(message_id, asyncio.Lock())

    async def _get_channel(self):
        return self.get_channel(self.channel_id) or await self.fetch_channel(self.channel_id)

    async def _get_webhook(self) -> discord.Webhook:
        async with self._webhook_lock:
            if self._webhook is None:
                channel = await self._get_channel()
                for wh in await channel.webhooks():
                    if wh.name == WEBHOOK_NAME and wh.user == self.user:
                        self._webhook = wh
                        break
                else:
                    self._webhook = await channel.create_webhook(name=WEBHOOK_NAME)
            return self._webhook

    async def _member(self, message: discord.Message):
        """서버 별명과 서버 아바타가 있는 작성자. 기록에서 읽은 메시지에는 전역 이름뿐."""
        author = message.author
        if isinstance(author, discord.Member) or message.webhook_id or message.guild is None:
            return author
        try:
            return await message.guild.fetch_member(author.id)
        except discord.HTTPException:
            return author

    def _should_skip(self, message: discord.Message) -> bool:
        if message.channel.id != self.channel_id:
            return True
        reason = None
        if message.author.bot or message.webhook_id:
            reason = "bot author"
        elif message.is_system():
            reason = "system message"
        elif not message.content.strip():
            reason = "empty content"
        if reason:
            log.debug("건너뜀 (메시지 %s): %s", message.id, reason)
            return True
        return False

    def _charge(self, author_id: int, chars: int) -> None:
        now = time.monotonic()
        spent = self._spent.setdefault(author_id, deque())
        while spent and now - spent[0][0] >= AUTHOR_WINDOW:
            spent.popleft()
        if sum(n for _, n in spent) + chars > AUTHOR_CHARS:
            raise AuthorLimitExceeded(f"한 시간에 {AUTHOR_CHARS}자 초과")
        spent.append((now, chars))

    def _report_failure(self, e: Exception, kind: str, ref: int) -> None:
        if isinstance(e, AuthorLimitExceeded):
            log.warning("번역 건너뜀 (%s %s): %s", kind, ref, e)
            return
        if isinstance(e, QuotaExceeded):
            now = time.monotonic()
            last = self._quota_reported_at
            if last is not None and now - last < QUOTA_REPORT_INTERVAL:
                log.warning("번역 실패 (%s %s): %s: %s", kind, ref, type(e).__name__, e)
                return
            self._quota_reported_at = now
        log.error("번역 실패 (%s %s): %s: %s", kind, ref, type(e).__name__, e, exc_info=e)

    async def _send_parts(self, author, parts: list[str]) -> list[int]:
        """웹훅으로 조각을 순서대로 게시. 웹훅이 지워졌으면 다시 만들어 남은 조각을 한 번 더 전송."""
        ids: list[int] = []
        retried = False
        try:
            while len(ids) < len(parts):
                webhook = await self._get_webhook()
                try:
                    sent = await webhook.send(
                        parts[len(ids)],
                        username=webhook_name(author.display_name),
                        avatar_url=author.display_avatar.url,
                        wait=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                except discord.NotFound:
                    if retried:
                        raise
                    retried = True
                    log.warning("웹훅이 없어 다시 가져옴")
                    self._webhook = None
                    continue
                ids.append(sent.id)
        except Exception:
            # 앞부분만 남은 번역문은 대응 기록이 없어 나중에 삭제 불가
            await self._delete_parts(ids)
            raise
        return ids

    async def _delete_parts(self, ids: list[int]) -> None:
        """한 조각이 실패해도 나머지는 계속 삭제."""
        for mid in ids:
            try:
                try:
                    await (await self._get_webhook()).delete_message(mid)
                except discord.NotFound:
                    # 웹훅이 바뀌었으면 예전 웹훅의 글은 봇 권한으로만 삭제 가능
                    await (await self._get_channel()).get_partial_message(mid).delete()
            except discord.NotFound:
                pass
            except Exception as e:
                self._report_failure(e, "번역문 삭제", mid)

    async def _render(
        self, message: discord.Message, context: str | None
    ) -> tuple[str, str] | None:
        """게시할 본문과 방향 문자열을 반환. 번역 대상이 아니면 None."""
        direction = detect_direction(message.content)
        if direction is None:
            return None
        source, target = direction
        masked, spans = mask(message.content)
        # &, <, >는 이스케이프로 최대 5배까지 길어져 실제로 보내는 글자 수로 계산
        self._charge(message.author.id, len(masked))
        translated, line = await asyncio.gather(
            self.translator.translate(masked, source, target, context=context),
            self._reply_line(message, target),
        )
        translated = unmask(translated, spans, masked)
        if not translated.strip():
            raise TranslationError("빈 번역문")
        if line:
            translated = f"{line}\n{translated}"
        return translated, f"{source}>{target}"

    async def _reply_line(self, message: discord.Message, target: str) -> str | None:
        ref = message.reference
        if ref is None or ref.message_id is None:
            return None
        row = await self.mapping.lookup(ref.message_id)
        if row is None:
            link_id = ref.message_id
        elif row.direction.endswith(target):
            link_id = row.trans_id
        else:
            link_id = row.orig_id
        url = jump_url(message.guild.id, self.channel_id, link_id)
        name = row.author_name if row else ""
        if not name:
            replied = ref.resolved
            try:
                if not isinstance(replied, discord.Message):
                    replied = await message.channel.fetch_message(ref.message_id)
                name = (await self._member(replied)).display_name
            except discord.HTTPException:
                name = "原文" if target == "JA" else "원문"
        return build_reply_line(name, url)

    async def on_message(self, message: discord.Message):
        if not self._should_skip(message):
            await self._handle_new(message)

    async def _handle_new(self, message: discord.Message, refetch: bool = False):
        previous, done = self._last_done, asyncio.Event()
        self._last_done = done
        try:
            await self._translate_new(message, refetch, previous)
        finally:
            # 게시 없이 끝난 글도 앞 글을 기다려야 뒤의 글이 앞 글을 앞지르지 않음
            try:
                if previous:
                    await previous.wait()
            finally:
                done.set()

    async def _translate_new(
        self, message: discord.Message, refetch: bool, previous: asyncio.Event | None
    ):
        async with self._lock(message.id):
            try:
                if await self.mapping.lookup(message.id):
                    return
                if refetch:
                    # 앞의 글을 번역하는 동안 수정되거나 지워졌을 수 있음
                    try:
                        message = await message.channel.fetch_message(message.id)
                    except discord.NotFound:
                        return
                context = "\n".join(self._recent) or None
                self._recent.append(
                    strip_discord_tokens(f"{message.author.display_name}: {message.content}")
                )
                await self._post(message, context, previous)
            except Exception as e:
                self._report_failure(e, "메시지", message.id)
                await self._warn(message)

    async def _post(
        self, message: discord.Message, context: str | None, previous: asyncio.Event | None = None
    ):
        started = time.monotonic()
        # 번역 중에 원문이 수정되면 discord.py가 이 객체의 content를 바꿈
        content = message.content
        result = await self._render(message, context)
        if result is None:
            return
        translated, direction = result
        author = await self._member(message)
        if previous:
            await previous.wait()
        ids = await self._send_parts(author, split_text(translated))
        log.info("번역 게시 %dms", (time.monotonic() - started) * 1000)
        try:
            await self.mapping.add(
                MapRow(
                    orig_id=message.id,
                    trans_id=ids[0],
                    channel_id=self.channel_id,
                    author_id=message.author.id,
                    direction=direction,
                    author_name=author.display_name,
                    orig_text=content,
                    trans_text=translated,
                    trans_ids=ids,
                )
            )
        except Exception:
            await self._delete_parts(ids)
            raise

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        if payload.channel_id != self.channel_id:
            return
        if payload.data.get("webhook_id"):
            return
        content = payload.data.get("content")
        cached = payload.cached_message
        # 임베드 미리보기가 추가될 때도 수정 이벤트 발생
        if cached and cached.content == content:
            return
        async with self._lock(payload.message_id):
            message = None
            try:
                row = await self.mapping.lookup(payload.message_id)
                if row is None:
                    if self._too_old(payload.message_id):
                        return
                elif row.orig_id != payload.message_id or not row.trans_ids:
                    return
                elif not cached and row.orig_text and content == row.orig_text:
                    return
                try:
                    message = await (await self._get_channel()).fetch_message(payload.message_id)
                except discord.NotFound:
                    return
                if row:
                    await self._update(row, message)
                elif self._should_skip(message):
                    return
                else:
                    await self._post(message, "\n".join(self._recent) or None)
                await self._clear_warning(message)
            except Exception as e:
                self._report_failure(e, "수정", payload.message_id)
                if message is not None:
                    await self._warn(message)

    @staticmethod
    def _too_old(message_id: int) -> bool:
        return discord.utils.utcnow() - discord.utils.snowflake_time(message_id) > RETRY_LIMIT

    async def _update(self, row: MapRow, message: discord.Message):
        if row.orig_text and message.content == row.orig_text:
            return
        result = await self._render(message, "\n".join(self._recent) or None)
        if result is None:
            await self._delete_parts(row.trans_ids)
            await self.mapping.delete(row.orig_id)
            return
        translated, direction = result
        parts = split_text(translated)
        old_ids = row.trans_ids
        webhook = await self._get_webhook()
        # 일부 조각만 고치고 실패하면 원문을 되돌려도 다시 번역하도록 비워 둠
        row.orig_text = ""
        await self.mapping.add(row)
        try:
            for mid, part in zip(old_ids, parts):
                await webhook.edit_message(mid, content=part, allowed_mentions=NO_MENTIONS)
            kept = old_ids[: len(parts)]
        except discord.NotFound:
            # 웹훅이 바뀌었으면 예전 번역문은 수정 불가. 새로 올리고 삭제
            log.warning("번역문을 고칠 수 없어 다시 게시 (메시지 %s)", row.orig_id)
            self._webhook = None
            kept = []
        new_ids = list(kept)
        if len(parts) > len(kept):
            new_ids += await self._send_parts(await self._member(message), parts[len(kept):])
        row.trans_id = new_ids[0]
        row.trans_ids = new_ids
        row.direction = direction
        row.orig_text = message.content
        row.trans_text = translated
        await self.mapping.add(row)
        await self._delete_parts(old_ids[len(kept):])

    @staticmethod
    def _warned(message: discord.Message) -> bool:
        return any(str(r.emoji) == WARNING and r.me for r in message.reactions)

    async def _warn(self, message: discord.Message):
        try:
            await message.add_reaction(WARNING)
        except discord.HTTPException as e:
            log.warning("경고 반응 추가 실패 (메시지 %s): %s", message.id, e)

    async def _clear_warning(self, message: discord.Message):
        if self._warned(message):
            try:
                await message.remove_reaction(WARNING, self.user)
            except discord.HTTPException:
                pass

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if payload.channel_id == self.channel_id:
            await self._on_deleted(payload.message_id)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        if payload.channel_id == self.channel_id:
            for mid in payload.message_ids:
                await self._on_deleted(mid)

    async def _on_deleted(self, message_id: int):
        try:
            # 번역 중에 지운 글은 게시가 끝난 뒤 함께 삭제
            async with self._lock(message_id):
                row = await self.mapping.lookup(message_id)
                if row is None:
                    return
                if row.orig_id == message_id:
                    await self._delete_parts(row.trans_ids)
                    await self.mapping.delete(message_id)
                    return
            async with self._lock(row.orig_id):
                row = await self.mapping.lookup(message_id)
                if row is None:
                    return
                row.trans_ids = [i for i in row.trans_ids if i != message_id]
                row.trans_id = row.trans_ids[0] if row.trans_ids else 0
                if not row.trans_ids:
                    # 번역문만 지운 글은 다시 번역하지 않도록 빈 기록 유지
                    row.direction = row.orig_text = row.trans_text = ""
                await self.mapping.add(row)
        except Exception as e:
            self._report_failure(e, "삭제", message_id)
