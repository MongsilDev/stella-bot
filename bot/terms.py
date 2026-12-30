import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
PAIRS = {"KO": "ko_ja", "JA": "ja_ko"}
# DeepL 단어장에 게임 용어로만 들어 있어 일반 문장을 잘못 바꾸는 말. 이 말이 있으면 단어장 없이 번역
GLOSSARY_OFF = {
    "KO": re.compile("아니,|갈증|대구|대담|대부|부적|사이다|상자|성수|응징|일본도|저항|지원|혼돈"),
    "JA": re.compile("刀|川|制服|吸血鬼|後方支援|投げ|教会|渇望|素手"),
}
# "이리 와"의 이리와 구분하려고 조사가 붙은 경우만
IRI = "이리(?=[가는를의](?![가-힣]))"
MARK = re.compile(r"<x>(.*?)</x>", re.S)
SOURCE_LETTERS = {"KO": re.compile("[가-힣]"), "JA": re.compile("[ぁ-んァ-ヺ]")}


def _load(path: Path) -> dict[str, str]:
    terms = {}
    if not path.exists():
        return terms
    for line in path.read_text(encoding="utf-8").splitlines():
        src, _, dst = (part.strip() for part in line.partition("\t"))
        if src and dst:
            terms[src] = dst
    return terms


def _pattern(source: str, terms: dict[str, str]) -> re.Pattern:
    words = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    if source == "KO":
        # 비앙카의 "앙카"처럼 다른 말의 뒷부분은 제외
        return re.compile(f"(?<![가-힣])(?:{IRI}|{words})")
    return re.compile(words)


# data의 파일은 참가자 호칭처럼 공개 레포에 올리지 않는 용어
BOT_TERMS = {
    s: _load(CONFIG / f"bot_terms_{p}.tsv") | _load(ROOT / "data" / f"bot_terms_{p}.tsv") for s, p in PAIRS.items()
}
ALL_TERMS = {s: _load(CONFIG / f"team_terms_{p}.tsv") | BOT_TERMS[s] for s, p in PAIRS.items()}
BOT_PATTERN = {s: _pattern(s, t) for s, t in BOT_TERMS.items()}
ALL_PATTERN = {s: _pattern(s, t) for s, t in ALL_TERMS.items()}


def mark_terms(text: str, source: str, glossary: bool) -> tuple[str, bool]:
    """번역하지 않는 태그에 담은 용어로 바꾼 글과 단어장 사용 여부. 단어장을 끄면 단어장의 팀 용어도 교체."""
    glossary = glossary and not GLOSSARY_OFF[source].search(text)
    pattern = (BOT_PATTERN if glossary else ALL_PATTERN)[source]
    terms = ALL_TERMS[source]
    return pattern.sub(lambda m: f"<x>{terms.get(m[0], 'エタリタ')}</x>", text), glossary


def unmark_terms(text: str) -> str:
    return MARK.sub(r"\1", text)


def left_untranslated(text: str, source: str) -> bool:
    """용어 태그에 붙은 조사나 문장이 원문 그대로 남는 경우가 있어 확인용."""
    return bool(SOURCE_LETTERS[source].search(text))
