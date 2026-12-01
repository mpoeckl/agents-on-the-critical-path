from datetime import UTC, datetime

import pytest
from critical_path.core.canonical import (
    canonical_json,
    content_hash,
    digest,
    is_digest,
    proposal_content_hash,
)
from critical_path.core.errors import ContentFreeError


def test_rfc8785_numbers_and_string_escapes() -> None:
    value = {
        "numbers": [333333333.33333329, 1e30, 4.50, 2e-3, 1e-27],
        "string": '€$\x0f\nA\'B"\\\\"/',
        "literals": [None, True, False],
    }

    assert canonical_json(value) == (
        b'{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
        b'"string":"\xe2\x82\xac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
    )


def test_rfc8785_sorts_properties_by_utf16_code_units() -> None:
    value = {"ab": 3, "aa": 2, "a": 1, "": 0}

    assert canonical_json(value) == b'{"":0,"a":1,"aa":2,"ab":3}'


def test_rfc8785_sorts_non_ascii_properties_by_utf16_code_units() -> None:
    value = {
        "\u20ac": "Euro Sign",
        "\r": "Carriage Return",
        "\ufb33": "Hebrew Letter Dalet With Dagesh",
        "1": "One",
        "\U0001f600": "Emoji: Grinning Face",
        "\u0080": "Control",
        "\u00f6": "Latin Small Letter O With Diaeresis",
    }

    assert canonical_json(value) == (
        b'{"\\r":"Carriage Return","1":"One","\xc2\x80":"Control",'
        b'"\xc3\xb6":"Latin Small Letter O With Diaeresis",'
        b'"\xe2\x82\xac":"Euro Sign","\xf0\x9f\x98\x80":"Emoji: Grinning Face",'
        b'"\xef\xac\xb3":"Hebrew Letter Dalet With Dagesh"}'
    )


def test_content_hash_is_independent_of_mapping_order() -> None:
    assert content_hash({"a": 1, "b": 2}) == content_hash({"b": 2, "a": 1})


def test_proposal_content_hash_excludes_only_top_level_api_fields() -> None:
    content = {"version": 1, "options": [{"status": "pass", "value": 2}]}
    representation = {
        **content,
        "contentHash": "ignored",
        "status": "superseded",
        "handoff": {"handoffId": "ignored"},
        "reconciliations": [{"outcome": "ignored"}],
    }

    assert proposal_content_hash(representation) == content_hash(content)
    assert proposal_content_hash({**content, "options": [{"status": "fail", "value": 2}]}) != (
        proposal_content_hash(content)
    )
    assert "contentHash" in representation


@pytest.mark.parametrize(
    "value",
    [
        {"created": datetime(2026, 1, 1, tzinfo=UTC)},
        {"large": 2**53},
        {1: "not a string key"},
        {"values": {1, 2}},
    ],
)
def test_non_json_values_are_refused_without_content(value: object) -> None:
    with pytest.raises(ContentFreeError) as error:
        canonical_json(value)

    assert str(error.value) == "invalid-arguments {}"
    assert "2026" not in repr(error.value)


def test_digest_format() -> None:
    value = digest(b"canonical")

    assert is_digest(value)
    assert not is_digest(value.upper())
