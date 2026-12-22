import pytest

from bot.formatting import build_reply_line, jump_url, split_text, webhook_name


def test_reply_line():
    assert (
        build_reply_line("몽실", "https://discord.com/channels/1/2/3")
        == "-# ↩︎ [몽실](https://discord.com/channels/1/2/3)"
    )


def test_jump_url():
    assert jump_url(1, 2, 3) == "https://discord.com/channels/1/2/3"


def test_split_short_text_single_chunk():
    assert split_text("짧다") == ["짧다"]


def test_split_prefers_newline():
    text = "a" * 1500 + "\n" + "b" * 1000
    parts = split_text(text)
    assert parts == ["a" * 1500, "b" * 1000]


def test_split_hard_cut_without_newline():
    text = "a" * 4500
    parts = split_text(text)
    assert [len(p) for p in parts] == [2000, 2000, 500]


def test_split_no_empty_chunks():
    parts = split_text("x" * 2000 + "\n")
    assert parts == ["x" * 2000]


def test_reply_line_escapes_name():
    assert build_reply_line("[A]_b_*", "u") == r"-# ↩︎ [［A］\_b\_\*](u)"


def test_webhook_name_avoids_reserved_words():
    assert webhook_name("Discord왕 CLYDE") == "Dis.cord왕 CLY.DE"
    assert webhook_name("몽실") == "몽실"


def test_split_prefers_space_over_mid_word():
    assert split_text("a" * 1500 + " " + "b" * 1000) == ["a" * 1500, "b" * 1000]


def test_split_does_not_leave_short_first_line_alone():
    parts = split_text("-# 답장\n" + "가나다 " * 700)
    assert len(parts) == 2 and len(parts[0]) > 1900


@pytest.mark.parametrize("atom", ["<:wave:1234567890>", "[여기](https://a.com/b)", "<@123456789>"])
def test_split_keeps_tokens_whole(atom):
    parts = split_text("a" * 1995 + atom + "b" * 10)
    assert parts == ["a" * 1995, atom + "b" * 10]


def test_split_moves_small_code_block_to_next_message():
    block = "```py\n" + "x = 1\n" * 50 + "```"
    parts = split_text("a" * 1900 + "\n" + block)
    assert parts == ["a" * 1900, block]


def test_split_reopens_large_code_block():
    lines = [f"line {i}" for i in range(600)]
    parts = split_text("앞\n```py\n" + "\n".join(lines) + "\n```\n뒤")
    assert all(len(p) <= 2000 and p.count("```") % 2 == 0 for p in parts)
    body = "\n".join(p.replace("```py\n", "").replace("\n```", "") for p in parts)
    assert [x for x in body.split("\n") if x.startswith("line")] == lines


def test_split_code_block_without_newline_terminates():
    parts = split_text("```" + "x" * 5000 + "```")
    assert all(len(p) <= 2000 for p in parts)
    assert sum(p.count("x") for p in parts) == 5000


def test_split_blank_text_has_no_parts():
    assert split_text(" \n ") == []
