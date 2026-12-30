import asyncio
import datetime
import logging
from types import SimpleNamespace
from unittest import mock

import discord
import pytest

from bot.client import AUTHOR_CHARS, AUTHOR_WINDOW, StellaBot
from bot.mapping import MapRow, MessageMap
from bot.translator import QuotaExceeded


def _http_error(cls, status):
    resp = SimpleNamespace(status=status, reason="x")
    return cls(resp, "x")


class _Webhook:
    def __init__(self, wid=1, fail_send=0):
        self.id = wid
        self.fail_edit = None
        self.fail_delete = {}
        self.names = []
        self.fail_send = fail_send
        self.sent, self.edited, self.deleted = [], [], []
        self._next = 1000

    async def send(self, content, **kw):
        if self.fail_send:
            self.fail_send -= 1
            raise _http_error(discord.NotFound, 404)
        self._next += 1
        self.sent.append(content)
        self.names.append(kw["username"])
        assert kw["allowed_mentions"].to_dict() == {"parse": []}
        return SimpleNamespace(id=self._next)

    async def edit_message(self, mid, content=None, **kw):
        if self.fail_edit:
            raise self.fail_edit
        self.edited.append((mid, content))

    async def delete_message(self, mid):
        if mid in self.fail_delete:
            raise self.fail_delete[mid]
        self.deleted.append(mid)


class _Translator:
    def __init__(self, exc=None):
        self.exc = exc

    async def translate(self, text, source, target, context=None):
        if self.exc:
            raise self.exc
        return f"T:{text}"


class _Message:
    def __init__(self, mid, content):
        self.id = mid
        self.content = content
        self.author = SimpleNamespace(
            display_name="몽실", bot=False, id=42,
            display_avatar=SimpleNamespace(url="http://a"))
        self.channel = SimpleNamespace(id=7)
        self.guild = SimpleNamespace(id=9, fetch_member=self._fetch_member)
        self.webhook_id = None
        self.reference = None
        self.reactions = []

    async def _fetch_member(self, uid):
        return SimpleNamespace(
            display_name="몽실별명", display_avatar=SimpleNamespace(url="http://b"))

    def is_system(self):
        return False

    async def add_reaction(self, emoji):
        self.reactions.append(SimpleNamespace(emoji=emoji, me=True))

    async def remove_reaction(self, emoji, user):
        self.reactions.clear()

    def marks(self):
        return [r.emoji for r in self.reactions]


@pytest.fixture
async def bot():
    m = MessageMap()
    await m.open(":memory:")
    b = StellaBot(channel_id=7, translator=_Translator(), mapping=m)
    b.hooks = [_Webhook(1), _Webhook(2)]

    async def _get_webhook():
        if b._webhook is None:
            b._webhook = b.hooks.pop(0)
        return b._webhook

    b._get_webhook = _get_webhook
    yield b
    await m.close()


async def test_deleted_webhook_is_recreated_once(bot):
    bot.hooks[0].fail_send = 1
    msg = _Message(10, "안녕하세요")
    await bot.on_message(msg)
    assert bot._webhook.id == 2 and bot._webhook.sent == ["T:안녕하세요"]
    row = await bot.mapping.lookup(10)
    assert row.trans_ids == [1001]
    assert msg.marks() == []


async def test_other_http_error_adds_warning_reaction(bot):
    async def _boom(*a, **kw):
        raise _http_error(discord.Forbidden, 403)

    bot.hooks[0].send = _boom
    msg = _Message(11, "안녕하세요")
    await bot.on_message(msg)
    assert msg.marks() == ["⚠️"]


async def test_quota_reported_once_per_hour(bot, caplog):
    bot.translator = _Translator(QuotaExceeded("quota"))
    await bot.on_message(_Message(12, "하나"))
    await bot.on_message(_Message(13, "둘"))
    levels = [r.levelno for r in caplog.records if r.getMessage().startswith("번역 실패")]
    assert levels == [logging.ERROR, logging.WARNING]


def _edit_payload(mid, content, before=None):
    cached = SimpleNamespace(content=before) if before is not None else None
    return SimpleNamespace(
        channel_id=7, message_id=mid, data={"content": content}, cached_message=cached)


def _channel_with(msg):
    async def fetch_message(mid):
        return msg
    deleted = []

    def get_partial_message(mid):
        async def delete():
            deleted.append(mid)
        return SimpleNamespace(delete=delete)
    return SimpleNamespace(
        fetch_message=fetch_message, get_partial_message=get_partial_message, deleted=deleted)


def _recent_id(minutes=1):
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=minutes)
    return discord.utils.time_snowflake(at)


async def test_author_limit_counts_edits_and_expires(bot, caplog):
    caplog.set_level(logging.WARNING, logger="stella-bot")
    clock = mock.patch("bot.client.time.monotonic", return_value=1000.0)
    half = "가" * (AUTHOR_CHARS // 2)
    with clock as now:
        msg = _Message(10, half)
        await bot.on_message(msg)
        row = await bot.mapping.lookup(10)
        msg.content = half[:-1] + "나"
        await bot._update(row, msg)
        over = _Message(11, "다")
        await bot.on_message(over)
        assert over.marks() == ["⚠️"]
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

        other = _Message(12, "라")
        other.author.id = 43
        await bot.on_message(other)
        assert other.marks() == []

        now.return_value += AUTHOR_WINDOW
        later = _Message(13, "마")
        await bot.on_message(later)
        assert later.marks() == []


async def test_author_limit_counts_escaped_text(bot):
    msg = _Message(14, "가" + "&" * (AUTHOR_CHARS // 5))
    await bot.on_message(msg)
    assert msg.marks() == ["⚠️"]


async def test_edit_with_same_content_is_ignored(bot, caplog):
    await bot.mapping.add(MapRow(orig_id=20, trans_id=30, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[30]))
    bot.translator = _Translator(RuntimeError("must not translate"))
    await bot.on_raw_message_edit(_edit_payload(20, "안녕"))
    assert not caplog.records


async def test_edit_to_untranslatable_deletes_all_chunks(bot):
    await bot.mapping.add(MapRow(orig_id=21, trans_id=31, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[31, 32]))
    bot.get_channel = lambda cid: _channel_with(_Message(21, "gg"))
    await bot.on_raw_message_edit(_edit_payload(21, "gg"))
    assert bot._webhook.deleted == [31, 32]
    assert await bot.mapping.lookup(21) is None


async def test_edit_updates_every_chunk_and_trims_extra(bot):
    await bot.mapping.add(MapRow(orig_id=22, trans_id=33, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[33, 34]))
    bot.get_channel = lambda cid: _channel_with(_Message(22, "반가워"))
    await bot.on_raw_message_edit(_edit_payload(22, "반가워"))
    assert bot._webhook.edited == [(33, "T:반가워")]
    assert bot._webhook.deleted == [34]
    row = await bot.mapping.lookup(22)
    assert row.trans_ids == [33] and row.orig_text == "반가워"


async def test_delete_removes_every_chunk(bot):
    await bot.mapping.add(MapRow(orig_id=23, trans_id=35, channel_id=7, author_id=42,
                                 direction="KO>JA", trans_ids=[35, 36, 37]))
    await bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=23))
    assert bot._webhook.deleted == [35, 36, 37]
    assert await bot.mapping.lookup(23) is None


async def test_failed_edit_translation_adds_warning_reaction(bot):
    await bot.mapping.add(MapRow(orig_id=24, trans_id=38, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[38]))
    msg = _Message(24, "반가워")
    bot.get_channel = lambda cid: _channel_with(msg)
    bot.translator = _Translator(QuotaExceeded("quota"))
    await bot.on_raw_message_edit(_edit_payload(24, "반가워"))
    assert msg.marks() == ["⚠️"]
    assert (await bot.mapping.lookup(24)).orig_text == "안녕"


@pytest.mark.parametrize("exc", [OSError("net"), ValueError("bad json"), IndexError()])
async def test_unexpected_error_adds_warning_reaction(bot, exc):
    bot.translator = _Translator(exc)
    msg = _Message(40, "안녕하세요")
    await bot.on_message(msg)
    assert msg.marks() == ["⚠️"]


async def test_webhook_lookup_failure_adds_warning_reaction(bot):
    async def _boom():
        raise _http_error(discord.Forbidden, 403)

    bot._get_webhook = _boom
    msg = _Message(41, "안녕하세요")
    await bot.on_message(msg)
    assert msg.marks() == ["⚠️"]


async def test_same_message_translated_once(bot):
    msg = _Message(42, "안녕하세요")
    await asyncio.gather(bot.on_message(msg), bot.on_message(msg))
    assert bot._webhook.sent == ["T:안녕하세요"]


async def test_system_bot_and_other_channel_messages_skipped(bot):
    system, hook, robot, other = (_Message(i, "번역문") for i in (43, 44, 45, 46))
    system.is_system = lambda: True
    hook.webhook_id = 99
    robot.author.bot = True
    other.channel = SimpleNamespace(id=8)
    for msg in (system, hook, robot, other):
        await bot.on_message(msg)
    hook.id = discord.utils.time_snowflake(discord.utils.utcnow())
    payload = _edit_payload(hook.id, "안녕하세요", before="번역문")
    payload.data["webhook_id"] = "99"
    bot.get_channel = mock.Mock(side_effect=AssertionError)
    await bot.on_raw_message_edit(payload)
    bot.get_channel.assert_not_called()
    assert bot._webhook is None


class _SlowTranslator(_Translator):
    def __init__(self):
        super().__init__()
        self.started, self.go = asyncio.Event(), asyncio.Event()

    async def translate(self, text, *a, **kw):
        self.started.set()
        await self.go.wait()
        return f"T:{text}"


async def test_delete_while_translating_removes_translation(bot):
    bot.translator = _SlowTranslator()
    posting = asyncio.create_task(bot.on_message(_Message(45, "안녕하세요")))
    await bot.translator.started.wait()
    deleting = asyncio.create_task(
        bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=45)))
    await asyncio.sleep(0)
    bot.translator.go.set()
    await asyncio.gather(posting, deleting)
    assert bot._webhook.deleted == [1001]
    assert await bot.mapping.lookup(45) is None


async def test_edit_while_translating_updates_translation(bot):
    bot.translator = _SlowTranslator()
    msg = _Message(46, "안녕하세요")
    posting = asyncio.create_task(bot.on_message(msg))
    await bot.translator.started.wait()
    msg.content = "반갑습니다"
    bot.get_channel = lambda cid: _channel_with(_Message(46, "반갑습니다"))
    editing = asyncio.create_task(
        bot.on_raw_message_edit(_edit_payload(46, "반갑습니다", before="안녕하세요")))
    await asyncio.sleep(0)
    bot.translator.go.set()
    await asyncio.gather(posting, editing)
    assert bot._webhook.edited == [(1001, "T:반갑습니다")]


async def test_partial_send_is_rolled_back(bot):
    hook = bot.hooks[0]
    send = hook.send

    async def _second_fails(content, **kw):
        if hook.sent:
            raise _http_error(discord.HTTPException, 400)
        return await send(content, **kw)

    hook.send = _second_fails
    msg = _Message(47, "가" * 3000)
    await bot.on_message(msg)
    assert hook.deleted == [1001] and msg.marks() == ["⚠️"]
    assert await bot.mapping.lookup(47) is None


async def test_edit_retries_failed_message_and_clears_warning(bot):
    msg = _Message(_recent_id(), "다시 씁니다")
    await msg.add_reaction("⚠️")
    bot.get_channel = lambda cid: _channel_with(msg)
    await bot.on_raw_message_edit(_edit_payload(msg.id, msg.content))
    assert bot._webhook.sent == ["T:다시 씁니다"] and bot._webhook.names == ["몽실별명"]
    assert msg.marks() == []


@pytest.mark.parametrize("before, minutes, sent", [
    ("gg", 1, 1),
    ("gg", 120, 0),
    (None, 1, 1),
])
async def test_edit_without_row(bot, before, minutes, sent):
    msg = _Message(_recent_id(minutes), "안녕하세요")
    bot.get_channel = lambda cid: _channel_with(msg)
    await bot.on_raw_message_edit(_edit_payload(msg.id, msg.content, before=before))
    assert len(bot._webhook.sent if bot._webhook else []) == sent


async def test_edit_back_to_translated_text_clears_warning(bot):
    await bot.mapping.add(MapRow(orig_id=48, trans_id=50, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[50]))
    msg = _Message(48, "안녕")
    await msg.add_reaction("⚠️")
    bot.get_channel = lambda cid: _channel_with(msg)
    await bot.on_raw_message_edit(_edit_payload(48, "안녕", before="반가워"))
    assert msg.marks() == [] and bot._webhook is None


async def test_edit_after_webhook_replaced_reposts(bot):
    await bot.mapping.add(MapRow(orig_id=49, trans_id=51, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[51, 52]))
    channel = _channel_with(_Message(49, "반가워"))
    bot.get_channel = lambda cid: channel
    gone = _http_error(discord.NotFound, 404)
    bot.hooks[0].fail_edit = gone
    bot.hooks[1].fail_delete = {51: gone, 52: gone}
    await bot.on_raw_message_edit(_edit_payload(49, "반가워"))
    assert channel.deleted == [51, 52]
    assert (await bot.mapping.lookup(49)).trans_ids == [1001]


async def test_delete_continues_after_one_part_fails(bot, caplog):
    await bot.mapping.add(MapRow(orig_id=60, trans_id=61, channel_id=7, author_id=42,
                                 direction="KO>JA", trans_ids=[61, 62]))
    bot.hooks[0].fail_delete = {61: _http_error(discord.HTTPException, 500)}
    await bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=60))
    assert bot._webhook.deleted == [62]
    assert any(r.levelno == logging.ERROR for r in caplog.records)


async def test_bulk_delete_removes_translations(bot):
    for i in (70, 71):
        await bot.mapping.add(MapRow(orig_id=i, trans_id=i + 10, channel_id=7, author_id=42,
                                     direction="KO>JA", trans_ids=[i + 10]))
    await bot.on_raw_bulk_message_delete(
        SimpleNamespace(channel_id=7, message_ids={70, 71}))
    assert sorted(bot._webhook.deleted) == [80, 81]


async def test_deleting_one_part_keeps_the_rest(bot):
    await bot.mapping.add(MapRow(orig_id=72, trans_id=73, channel_id=7, author_id=42,
                                 direction="KO>JA", trans_ids=[73, 74]))
    await bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=73))
    row = await bot.mapping.lookup(72)
    assert row.trans_id == 74 and row.trans_ids == [74]


async def test_dismissed_translation_is_not_revived(bot):
    msg = _Message(_recent_id(), "안녕하세요")
    await bot.on_message(msg)
    await bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=1001))
    bot.get_channel = lambda cid: _channel_with(msg)
    await bot.on_raw_message_edit(_edit_payload(msg.id, "반가워", before="안녕하세요"))
    await bot._handle_new(msg, refetch=True)
    assert msg.marks() == []
    assert len(bot._webhook.sent) == 1 and bot._webhook.edited == []
    await bot.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=msg.id))
    assert bot._webhook.deleted == [] and await bot.mapping.lookup(msg.id) is None


async def test_revert_after_partial_edit_is_translated_again(bot):
    await bot.mapping.add(MapRow(orig_id=90, trans_id=91, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="안녕", trans_ids=[91]))
    msg = _Message(90, "반가워")
    bot.get_channel = lambda cid: _channel_with(msg)
    bot.hooks[0].fail_edit = _http_error(discord.HTTPException, 500)
    await bot.on_raw_message_edit(_edit_payload(90, "반가워", before="안녕"))
    assert msg.marks() == ["⚠️"]
    msg.content, bot._webhook.fail_edit = "안녕", None
    await bot.on_raw_message_edit(_edit_payload(90, "안녕", before="반가워"))
    assert bot._webhook.edited == [(91, "T:안녕")] and msg.marks() == []


async def test_catch_up_translates_only_missed_messages(bot):
    done, failed, missed, gone = (_Message(i, "안녕하세요") for i in (75, 76, 77, 79))
    edited = _Message(77, "수정한 글")

    async def fetch_message(mid):
        if mid == 77:
            return edited
        raise _http_error(discord.NotFound, 404)

    missed.channel.fetch_message = gone.channel.fetch_message = fetch_message
    await bot.mapping.add(MapRow(orig_id=75, trans_id=78, channel_id=7, author_id=42,
                                 direction="KO>JA", trans_ids=[78]))
    await failed.add_reaction("⚠️")

    async def history(**kw):
        for m in (done, failed, missed, gone):
            yield m

    bot.get_channel = lambda cid: SimpleNamespace(history=history)
    await bot._catch_up()
    assert bot._webhook.sent == ["T:수정한 글"] and gone.marks() == []
    assert await bot.mapping.lookup(77) and await bot.mapping.lookup(76) is None


async def test_webhook_created_once_when_requested_together(bot):
    created = []

    async def webhooks():
        await asyncio.sleep(0)
        return []

    async def create_webhook(name):
        await asyncio.sleep(0)
        created.append(name)
        return _Webhook()

    bot.get_channel = lambda cid: SimpleNamespace(
        webhooks=webhooks, create_webhook=create_webhook)
    get = StellaBot._get_webhook
    a, b = await asyncio.gather(get(bot), get(bot))
    assert a is b and len(created) == 1


@pytest.mark.parametrize("before", ["반가워", None])
async def test_text_removed_after_failed_edit_deletes_translation(bot, before):
    await bot.mapping.add(MapRow(orig_id=93, trans_id=94, channel_id=7, author_id=42,
                                 direction="KO>JA", orig_text="", trans_ids=[94]))
    bot.get_channel = lambda cid: _channel_with(_Message(93, ""))
    await bot.on_raw_message_edit(_edit_payload(93, "", before=before))
    assert bot._webhook.deleted == [94] and await bot.mapping.lookup(93) is None


async def test_later_message_waits_for_slow_earlier_one(bot):
    release = asyncio.Event()
    translated = []

    class _Slow(_Translator):
        async def translate(self, text, source, target, context=None):
            if text == "첫째":
                await release.wait()
            translated.append(text)
            return f"T:{text}"

    bot.translator = _Slow()
    tasks = [asyncio.create_task(bot.on_message(_Message(i, t))) for i, t in ((901, "첫째"), (902, "둘째"), (903, "셋째"))]
    while len(translated) < 2:
        await asyncio.sleep(0)
    for _ in range(20):
        await asyncio.sleep(0)
    assert bot._webhook is None or bot._webhook.sent == []
    release.set()
    await asyncio.gather(*tasks)
    assert bot._webhook.sent == ["T:첫째", "T:둘째", "T:셋째"]


async def test_untranslated_message_keeps_order(bot):
    release = asyncio.Event()

    class _Slow(_Translator):
        async def translate(self, text, source, target, context=None):
            if text == "첫째":
                await release.wait()
            return f"T:{text}"

    bot.translator = _Slow()
    tasks = [asyncio.create_task(bot.on_message(_Message(i, t))) for i, t in ((921, "첫째"), (922, "gg"), (923, "셋째"))]
    await asyncio.sleep(0.05)
    assert bot._webhook is None or bot._webhook.sent == []
    release.set()
    await asyncio.gather(*tasks)
    assert bot._webhook.sent == ["T:첫째", "T:셋째"]


async def test_failed_message_does_not_block_next(bot):
    class _FailFirst(_Translator):
        async def translate(self, text, source, target, context=None):
            if text == "첫째":
                raise QuotaExceeded("x")
            return f"T:{text}"

    bot.translator = _FailFirst()
    await asyncio.gather(bot.on_message(_Message(911, "첫째")), bot.on_message(_Message(912, "둘째")))
    assert bot._webhook.sent == ["T:둘째"]
