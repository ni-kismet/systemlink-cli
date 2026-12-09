"""Tests for shared system query helpers."""

from string import ascii_letters, digits

from hypothesis import given, strategies as st

from slcli.system_query_utils import (
    build_materialized_system_search_filter,
    parse_system_property_filter,
    quote_search_value,
)


def _decode_search_value(encoded_value: str) -> str:
    decoded_chars: list[str] = []
    index = 0
    while index < len(encoded_value):
        char = encoded_value[index]
        if char == "\\":
            index += 1
            if index == len(encoded_value) or encoded_value[index] not in {"\\", '"'}:
                raise AssertionError("Search value contains an invalid escape")
            char = encoded_value[index]
        elif char == '"':
            raise AssertionError("Search value contains an unescaped quote")
        decoded_chars.append(char)
        index += 1
    return "".join(decoded_chars)


@given(value=st.text(max_size=100))
def test_quote_search_value_round_trips_arbitrary_values(value: str) -> None:
    """Quoted search values escape arbitrary content without losing information."""
    value = f'{value} "café"\\='
    quoted = quote_search_value(value)

    assert quoted.startswith('"') and quoted.endswith('"')
    assert _decode_search_value(quoted[1:-1]) == value


@given(value=st.text(max_size=100))
def test_quote_search_value_contains_wraps_only_the_encoded_value(value: str) -> None:
    """Contains wildcards surround, rather than replace, the encoded value."""
    value = f'{value} "café"\\='
    quoted = quote_search_value(value, contains=True)
    encoded_value = quoted[1:-1]

    assert quoted.startswith('"') and quoted.endswith('"')
    assert encoded_value.startswith("*") and encoded_value.endswith("*")
    assert _decode_search_value(encoded_value[1:-1]) == value


@given(
    key=st.text(alphabet=ascii_letters + digits + "._", min_size=1, max_size=40),
    value=st.text(max_size=100),
)
def test_parse_system_property_filter_splits_on_first_equals(key: str, value: str) -> None:
    """Property filters trim boundaries and preserve equals signs in values."""
    property_value = f'{value} "café"\\=tail'

    assert parse_system_property_filter(f" {key} = {property_value} ") == (
        key,
        property_value.strip(),
    )


@given(
    key=st.text(alphabet=ascii_letters + digits + "._", min_size=1, max_size=40),
    value=st.text(max_size=100),
)
def test_materialized_property_filter_quotes_generated_values(key: str, value: str) -> None:
    """Valid property keys compose with safely quoted generated values."""
    property_value = f'{value} "café"\\=tail'
    result = build_materialized_system_search_filter(property_filters=(f"{key}={property_value}",))

    assert result == f"properties.{key}:{quote_search_value(property_value.strip())}"
