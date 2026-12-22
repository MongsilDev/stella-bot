import re

from bot.masking import PRESERVE

_MARKDOWN = re.compile(r"([\\*_~|`])")
_LINK = re.compile(rf"\[[^\[\]\n]*\]\((?:{PRESERVE.pattern})\)|{PRESERVE.pattern}", re.S)
_FENCE_HEAD = re.compile(r"```(?:[\w+#.-]{0,20}\n)?")
_FENCE_END = "\n```"


def build_reply_line(name: str, url: str) -> str:
    # 링크 글자 안의 대괄호는 이스케이프해도 링크가 풀려 전각으로 변환
    name = _MARKDOWN.sub(r"\\\1", name).replace("[", "［").replace("]", "］")
    return f"-# ↩︎ [{name}]({url})"


def webhook_name(name: str) -> str:
    """discord, clyde가 들어간 웹훅 이름은 디스코드가 400으로 거절."""
    return re.sub(r"(?i)(dis)(cord)|(cly)(de)", lambda m: ".".join(filter(None, m.groups())), name)


def jump_url(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def _cut(text: str, limit: int) -> int:
    """limit 이하에서 자를 위치. 링크, 이모지, 코드 안은 제외, 줄바꿈과 공백 순."""
    spans = [m.span() for m in _LINK.finditer(text)]
    end = next((a for a, b in spans if 0 < a < limit < b), limit)

    def last(ch: str) -> int:
        p = text.rfind(ch, 0, end + 1)
        while p > 0 and any(a < p < b for a, b in spans):
            p = text.rfind(ch, 0, p)
        return p

    line, space = last("\n"), last(" ")
    # 답장 줄처럼 첫 줄이 짧으면 공백에서 자름
    if line >= limit // 4 or line > 0 and line >= space:
        return line
    return space if space > 0 else end


def split_text(text: str, limit: int = 2000) -> list[str]:
    parts: list[str] = []
    while len(text) > limit:
        fence = next((m for m in PRESERVE.finditer(text) if m.start() == 0), None)
        if fence and fence.end() > limit and text.startswith("```"):
            # 한 메시지에 안 들어가는 코드 블록은 닫고 다음 메시지에서 다시 시작
            head = _FENCE_HEAD.match(text).group()
            room = limit - len(_FENCE_END)
            cut = text.rfind("\n", len(head), room + 1)
            if cut <= len(head):
                cut = room
            parts.append(text[:cut] + _FENCE_END)
            text = head.rstrip("\n") + "\n" + text[cut:].removeprefix("\n")
            continue
        cut = _cut(text, limit)
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n ")
    parts.append(text)
    return [p for p in parts if p.strip()]
