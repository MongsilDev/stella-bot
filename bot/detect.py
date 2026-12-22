import re

from bot.masking import PRESERVE

# ㅋㅋ 같은 자모만으로는 한국어 문장으로 보지 않음
HANGUL = re.compile(r"[가-힣]")
# 가운뎃점과 장음 부호는 한국어 글에도 쓰여 제외. 반각 가나는 이모티콘에 한 글자씩 쓰여 둘 이상만
KANA = re.compile(r"[ぁ-ゖゝ-ゟァ-ヺヽ-ヿ]|[ｦ-ﾝ]{2,}")
HAN = re.compile(r"[一-鿿]")


def detect_direction(text: str) -> tuple[str, str] | None:
    """한글과 가나 문자 수로 원문 언어를 판정한다. 한자만 있으면 일본어로 간주."""
    # 번역 제외 구간(링크, 코드, 이모지, 멘션)의 글자는 집계 제외
    text = PRESERVE.sub(" ", text)
    hangul = len(HANGUL.findall(text))
    kana = sum(map(len, KANA.findall(text)))
    if hangul and kana:
        return ("KO", "JA") if hangul >= kana else ("JA", "KO")
    if hangul:
        return ("KO", "JA")
    if kana:
        return ("JA", "KO")
    if HAN.search(text):
        return ("JA", "KO")
    return None
