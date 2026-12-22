import html
import re

# 괄호는 짝이 맞을 때만 주소에 포함. [글자](주소)의 닫는 괄호 보호
URL = r"https?://(?:\([^\s<>()]*\)|[^\s<>()])+"
PRESERVE = re.compile(
    r"```.*?```"
    r"|`[^`\n]+`"
    r"|<a?:\w+:\d+>"
    r"|<@!?\d+>|<@&\d+>|<#\d+>"
    r"|<t:-?\d+(?::\w)?>"
    r"|</[^:<>\n]+:\d+>"
    r"|<id:[\w:-]+>"
    rf"|<{URL}>|{URL}",
    re.S,
)
TOKEN = re.compile(r'<x i="(\d+)"\s*(?:/>|></x>)')
EMOJI = re.compile(r"<a?:(\w+):\d+>")
MENTION = re.compile(r"<@!?\d+>|<@&\d+>|<#\d+>")


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def mask(text: str) -> tuple[str, list[str]]:
    """보존 구간을 토큰으로 치환하고 나머지는 XML 이스케이프한다.

    DeepL을 tag_handling=xml로 호출하므로 본문의 홑 <, >, &가 그대로 전달되면
    파싱 실패(400)가 난다.
    """
    spans: list[str] = []
    out: list[str] = []
    last = 0
    for m in PRESERVE.finditer(text):
        out.append(_escape(text[last : m.start()]))
        spans.append(m.group(0))
        out.append(f'<x i="{len(spans) - 1}"/>')
        last = m.end()
    out.append(_escape(text[last:]))
    return "".join(out), spans


def unmask(text: str, spans: list[str], masked: str = "") -> str:
    """토큰을 원문으로 복원. masked(번역 전 글)를 주면 번역에서 늘어난 줄바꿈도 복원."""
    gaps = {int(m[1]): m[2] for m in re.finditer(TOKEN.pattern + r"(\s*)", masked)}
    out: list[str] = []
    seen: set[int] = set()
    last = 0
    for m in TOKEN.finditer(text):
        i = int(m.group(1))
        out.append(html.unescape(text[last : m.start()]))
        last = m.end()
        if i >= len(spans):
            out.append(m.group(0))
            continue
        out.append(spans[i])
        seen.add(i)
        gap = re.compile(r"\s*").match(text, last).group()
        if "\n" in gaps.get(i, "") and gap.count("\n") > gaps[i].count("\n"):
            out.append(gaps[i])
            last += len(gap)
    out.append(html.unescape(text[last:]))
    # 번역에서 빠진 멘션과 링크는 끝에 추가
    for i, span in enumerate(spans):
        if i not in seen:
            out.append(("\n" if span.startswith("```") else " ") + span)
    return "".join(out)


def strip_discord_tokens(text: str) -> str:
    """번역 문맥(context)용 정제. 이모지는 이름만 남기고 XML 특수문자를 없앤다."""
    text = EMOJI.sub(r":\1:", text)
    text = MENTION.sub("", text)
    return text.replace("<", "").replace(">", "").replace("&", " ")
