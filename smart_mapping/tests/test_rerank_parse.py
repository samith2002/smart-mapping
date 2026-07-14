"""Tests for rerank._parse_json — the model's reply is not trustworthy JSON.

Regression origin: the assured-run1-cold tenant run silently errored 20 of 81
rows with `Extra data: line 7 column 1`. The parser used a GREEDY `\\{.*\\}`
match (first `{` .. last `}`), so when the model emitted a second object the
regex handed json.loads both and it raised. Each lost row had already cost a
full LLM call.
"""
import pytest

from smart_mapping.rerank import _parse_json

ANSWER = '{"rtx_code": "PEST-1-5-1", "pattern": "direct_match", ' \
         '"model_confidence": 0.9, "rationale": "ant control"}'


def test_plain_object():
    assert _parse_json(ANSWER)["rtx_code"] == "PEST-1-5-1"


def test_two_objects_is_what_broke_the_live_run():
    # The greedy regex spanned BOTH objects -> json.loads -> "Extra data".
    reply = ANSWER + "\n" + '{"note": "on reflection, also consider PEST-1-5-2"}'
    assert _parse_json(reply)["rtx_code"] == "PEST-1-5-1"


def test_answer_is_the_second_object():
    # Take the object that actually carries an answer, not merely the first one.
    reply = '{"thinking": "weighing candidates"}\n' + ANSWER
    assert _parse_json(reply)["rtx_code"] == "PEST-1-5-1"


def test_markdown_fenced():
    assert _parse_json("```json\n" + ANSWER + "\n```")["rtx_code"] == "PEST-1-5-1"


def test_trailing_prose():
    assert _parse_json(ANSWER + "\n\nHope this helps!")["rtx_code"] == "PEST-1-5-1"


def test_leading_prose():
    assert _parse_json("Here is the mapping:\n" + ANSWER)["rtx_code"] == "PEST-1-5-1"


def test_nested_braces_survive():
    reply = '{"rtx_code": "BB-5-5-43", "meta": {"a": {"b": 1}}, "rationale": "heat"}'
    got = _parse_json(reply)
    assert got["rtx_code"] == "BB-5-5-43"
    assert got["meta"]["a"]["b"] == 1


def test_no_rtx_code_falls_back_to_first_object():
    # Don't raise — let the caller's .get() defaults decide.
    assert _parse_json('{"pattern": "no_match"}')["pattern"] == "no_match"


def test_no_json_at_all_raises():
    with pytest.raises(ValueError):
        _parse_json("I could not determine a mapping.")
