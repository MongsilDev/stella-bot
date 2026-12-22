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
)


@pytest.mark.asyncio
async def test_lookup_by_orig(store):
    await store.add(ROW)
    assert await store.lookup(100) == ROW


@pytest.mark.asyncio
async def test_lookup_by_trans(store):
    await store.add(ROW)
    assert await store.lookup(200) == ROW


@pytest.mark.asyncio
async def test_lookup_missing_returns_none(store):
    assert await store.lookup(999) is None


@pytest.mark.asyncio
async def test_author_name_roundtrip(store):
    await store.add(ROW)
    found = await store.lookup(100)
    assert found.author_name == "몽실"


@pytest.mark.asyncio
async def test_delete(store):
    await store.add(ROW)
    await store.delete(100)
    assert await store.lookup(100) is None
    assert await store.lookup(200) is None


@pytest.mark.asyncio
async def test_texts_roundtrip(store):
    row = MapRow(
        orig_id=300,
        trans_id=400,
        channel_id=1,
        author_id=42,
        direction="JA>KO",
        author_name="Taro",
        orig_text="今日は21時からで大丈夫ですか？",
        trans_text="오늘 21시부터 시작해도 괜찮으세요?",
    )
    await store.add(row)
    found = await store.lookup(300)
    assert found.orig_text == row.orig_text
    assert found.trans_text == row.trans_text


@pytest.mark.asyncio
async def test_chunk_ids_roundtrip(store):
    row = MapRow(orig_id=500, trans_id=600, channel_id=1, author_id=42,
                 direction="KO>JA", trans_ids=[600, 601, 602])
    await store.add(row)
    found = await store.lookup(500)
    assert found.trans_ids == [600, 601, 602]


async def test_lookup_by_later_chunk(store):
    await store.add(MapRow(orig_id=80, trans_id=81, channel_id=7, author_id=1,
                           direction="KO>JA", trans_ids=[81, 82]))
    assert (await store.lookup(82)).orig_id == 80
    assert await store.lookup(8) is None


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
