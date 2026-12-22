import os
from dataclasses import dataclass, field

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS message_map (
    orig_id INTEGER PRIMARY KEY,
    trans_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    author_name TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL,
    orig_text TEXT NOT NULL DEFAULT '',
    trans_text TEXT NOT NULL DEFAULT '',
    trans_ids TEXT NOT NULL DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_message_map_trans ON message_map (trans_id);
"""

# 원문과 번역문을 보관하는 기간. 지나면 그 메시지의 수정과 삭제는 번역에 반영되지 않음
RETENTION_DAYS = 90


@dataclass
class MapRow:
    orig_id: int
    trans_id: int
    channel_id: int
    author_id: int
    direction: str
    author_name: str = ""
    orig_text: str = ""
    trans_text: str = ""
    # 2000자를 넘어 나눠 보낸 번역문의 전체 메시지 ID. trans_id는 첫 조각, 번역문만 지웠으면 0
    trans_ids: list[int] = field(default_factory=list)

    def chunk_ids(self) -> list[int]:
        return self.trans_ids or ([self.trans_id] if self.trans_id else [])


class MessageMap:
    _db: aiosqlite.Connection

    async def open(self, path: str):
        self._db = await aiosqlite.connect(path)
        if path != ":memory:":
            os.chmod(path, 0o600)
        await self._db.executescript(SCHEMA)
        cur = await self._db.execute("PRAGMA table_info(message_map)")
        columns = [c[1] for c in await cur.fetchall()]
        for missing in {"author_name", "orig_text", "trans_text", "trans_ids"} - set(columns):
            await self._db.execute(
                f"ALTER TABLE message_map ADD COLUMN {missing} TEXT NOT NULL DEFAULT ''"
            )
        if "created_at" not in columns:
            # ADD COLUMN은 CURRENT_TIMESTAMP 기본값을 받지 않아 add()에서 직접 채움
            await self._db.execute("ALTER TABLE message_map ADD COLUMN created_at TEXT")
            await self._db.execute("UPDATE message_map SET created_at = CURRENT_TIMESTAMP")
        await self._db.commit()
        await self.purge()

    async def purge(self):
        await self._db.execute(
            "DELETE FROM message_map WHERE created_at < datetime('now', ?)", (f"-{RETENTION_DAYS} days",))
        await self._db.commit()

    async def add(self, row: MapRow):
        await self._db.execute(
            "INSERT INTO message_map"
            " (orig_id, trans_id, channel_id, author_id, direction, author_name,"
            " orig_text, trans_text, trans_ids, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)"
            # created_at은 처음 저장한 시각으로 유지. 수정해도 보관 기간은 그대로
            " ON CONFLICT(orig_id) DO UPDATE SET trans_id = excluded.trans_id,"
            " direction = excluded.direction, author_name = excluded.author_name,"
            " orig_text = excluded.orig_text, trans_text = excluded.trans_text,"
            " trans_ids = excluded.trans_ids",
            (
                row.orig_id,
                row.trans_id,
                row.channel_id,
                row.author_id,
                row.direction,
                row.author_name,
                row.orig_text,
                row.trans_text,
                ",".join(map(str, row.trans_ids)),
            ),
        )
        await self._db.commit()

    async def lookup(self, message_id: int) -> MapRow | None:
        cur = await self._db.execute(
            "SELECT orig_id, trans_id, channel_id, author_id, direction, author_name,"
            " orig_text, trans_text, trans_ids"
            " FROM message_map WHERE orig_id = ? OR trans_id = ?"
            " OR ',' || trans_ids || ',' LIKE '%,' || ? || ',%'",
            (message_id, message_id, message_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        ids = [int(x) for x in row[8].split(",") if x]
        return MapRow(*row[:8], trans_ids=ids)

    async def delete(self, orig_id: int):
        await self._db.execute("DELETE FROM message_map WHERE orig_id = ?", (orig_id,))
        await self._db.commit()

    async def close(self):
        await self._db.close()
