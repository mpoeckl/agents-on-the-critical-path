from critical_path.core.ids import IdPrefix, accept_or_generate, is_generated_id, new_id


def test_generated_ids_match_format_and_prefix() -> None:
    value = new_id(IdPrefix.CASE)

    assert is_generated_id(value)
    assert is_generated_id(value, IdPrefix.CASE)
    assert not is_generated_id(value, IdPrefix.RUN)
    assert len(value.split("-", maxsplit=1)[1]) == 26
    assert is_generated_id(new_id(IdPrefix.AUDIT_EXPORT), IdPrefix.AUDIT_EXPORT)


def test_one_thousand_generated_ids_are_distinct() -> None:
    values = {new_id(IdPrefix.RUN) for _ in range(1000)}

    assert len(values) == 1000


def test_accept_or_generate_keeps_only_valid_matching_ids() -> None:
    valid = new_id(IdPrefix.CORRELATION)

    assert accept_or_generate(valid, IdPrefix.CORRELATION) == valid
    invalid = accept_or_generate("not-an-id", IdPrefix.CORRELATION)
    assert is_generated_id(invalid, IdPrefix.CORRELATION)
    assert is_generated_id(accept_or_generate(valid, IdPrefix.RUN), IdPrefix.RUN)


def test_released_reference_ids_use_reference_prefix() -> None:
    value = new_id(IdPrefix.REFERENCE)

    assert value.startswith("ref-")
    assert is_generated_id(value, IdPrefix.REFERENCE)
    assert not is_generated_id(value, IdPrefix.ACTION)
    assert accept_or_generate(value, IdPrefix.REFERENCE) == value
    assert is_generated_id(accept_or_generate("invalid", IdPrefix.REFERENCE), IdPrefix.REFERENCE)
