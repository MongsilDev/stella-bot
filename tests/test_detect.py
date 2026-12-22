from bot.detect import detect_direction


def test_korean_to_japanese():
    assert detect_direction("오늘 스크림 몇 시에 해요?") == ("KO", "JA")


def test_japanese_to_korean():
    assert detect_direction("今日のスクリムは何時ですか") == ("JA", "KO")


def test_kana_only():
    assert detect_direction("おはよう") == ("JA", "KO")


def test_kanji_only_treated_as_japanese():
    assert detect_direction("了解") == ("JA", "KO")


def test_mixed_hangul_dominant():
    assert detect_direction("아 그거 ね 진짜 웃겼음 ㅋㅋ") == ("KO", "JA")


def test_mixed_kana_dominant():
    assert detect_direction("それなーww 인정") == ("JA", "KO")


def test_english_skipped():
    assert detect_direction("gg wp") is None


def test_empty_skipped():
    assert detect_direction("") is None


def test_emoji_only_skipped():
    assert detect_direction("👍🔥") is None


def test_jamo_only_skipped():
    assert detect_direction("ㅋㅋㅋ") is None
    assert detect_direction("ㅇㅇ ㄱㄱ") is None


def test_jamo_does_not_outweigh_kana():
    assert detect_direction("ㅋㅋㅋㅋㅋ ありがとう") == ("JA", "KO")


def test_preserved_spans_do_not_decide_language():
    assert detect_direction("https://namu.wiki/w/이터널리턴") is None
    assert detect_direction("`한글코드` <:한글이모지:123>") is None
    assert detect_direction("これ見て https://namu.wiki/w/이터널리턴리턴리턴") == ("JA", "KO")


def test_shared_punctuation_is_not_japanese():
    assert detect_direction("a・b ー") is None


def test_halfwidth_kana():
    assert detect_direction("ｱﾘｶﾞﾄ") == ("JA", "KO")
    assert detect_direction("gg (ﾉ") is None
