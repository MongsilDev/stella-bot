import pytest

from bot.terms import mark_terms, unmark_terms


@pytest.mark.parametrize("text, expected", [
    ("앙카 스킨 추천", "<x>ビアンカ</x> 스킨 추천"),
    ("비앙카 말고 다른 실험체", "비앙카 말고 다른 <x>実験体</x>"),
    ("디코로 알림", "<x>Discord</x>로 알림"),
    ("이리가 업데이트됨", "<x>エタリタ</x>가 업데이트됨"),
    ("이리 와서 이리저리 구경", "이리 와서 이리저리 구경"),
])
def test_korean_terms(text, expected):
    assert mark_terms(text, "KO", True) == (expected, True)


def test_common_word_turns_glossary_off_and_keeps_team_terms():
    assert mark_terms("아니, 하레 경기 시작", "KO", True) == ("아니, <x>Hare</x> 경기 시작", False)
    assert mark_terms("하레 경기 시작", "KO", True) == ("하레 경기 시작", True)


def test_unmark_keeps_masked_tokens():
    assert unmark_terms('<x i="0"/> <x>나쟈</x>를 <x i="1"/>') == '<x i="0"/> 나쟈를 <x i="1"/>'
