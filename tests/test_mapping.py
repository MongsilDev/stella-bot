import pytest

from bot.mapping import MapRow, MessageMap


@pytest.fixture
async def store():
    m = MessageMap()
    await m.open(":memory:")
    yield m
    await m.close()


ROW = MapRow(
    orig_id=100,
    trans_id=200,
    channel_id=1,
    author_id=42,
    direction="KO>JA",
    author_name="몽실",
    orig_text="오늘 21시부터 시작해도 괜찮으세요?",
    trans_text="今日は21時からで大丈夫ですか？",
    trans_ids=[200, 201],
)


@pytest.mark.parametrize("message_id, found", [(100, ROW), (200, ROW), (201, ROW), (999, None), (20, None)])
async def test_lookup(store, message_id, found):
    await store.add(ROW)
    assert await store.lookup(message_id) == found


@pytest.mark.asyncio
async def test_delete(store):
    await store.add(ROW)
    await store.delete(100)
    assert await store.lookup(100) is None
    assert await store.lookup(200) is None


async def test_update_keeps_created_at_and_purge(store):
    row = MapRow(orig_id=83, trans_id=84, channel_id=7, author_id=1, direction="KO>JA")
    await store.add(row)
    await store._db.execute(
        "UPDATE message_map SET created_at = datetime('now', '-91 days') WHERE orig_id = 83")
    row.orig_text = "수정"
    await store.add(row)
    assert (await store.lookup(83)).orig_text == "수정"
    await store.purge()
    assert await store.lookup(83) is None
