import pytest

from bot.detect import detect_direction

KO, JA = ("KO", "JA"), ("JA", "KO")


@pytest.mark.parametrize("text, direction", [
    ("오늘 스크림 몇 시에 합니까?", KO),
    ("今日のスクリムは何時ですか", JA),
    ("おはよう", JA),
    # 한자만 있으면 일본어
    ("了解", JA),
    # 섞이면 많은 쪽
    ("아 그거 ね 진짜 웃겼음 ㅋㅋ", KO),
    ("それなーww 인정", JA),
    ("gg wp", None),
    ("", None),
    ("👍🔥", None),
    # 자음만 쓴 글자는 제외
    ("ㅋㅋㅋ", None),
    ("ㅇㅇ ㄱㄱ", None),
    ("ㅋㅋㅋㅋㅋ ありがとう", JA),
    # 주소, 코드, 이모지 안의 글자는 제외
    ("https://namu.wiki/w/이터널리턴", None),
    ("`한글코드` <:한글이모지:123>", None),
    ("これ見て https://namu.wiki/w/이터널리턴리턴리턴", JA),
    ("a・b ー", None),
    ("ｱﾘｶﾞﾄ", JA),
    ("gg (ﾉ", None),
])
def test_detect_direction(text, direction):
    assert detect_direction(text) == direction
