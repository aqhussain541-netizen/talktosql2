import re

# Matches a bare SQL identifier: letters/digits/underscore, not starting with a
# digit. Used for any admin-supplied field that ends up concatenated directly
# into a raw SQL string (table/column names in access_rules.py,
# apply_row_level_filters) — these can't be parameterized like a data value,
# so the identifier itself must be restricted to a safe charset instead.
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Strips C0/C1 control characters (except \t \n \r) that have no legitimate
# place in a natural-language question or free-text field, but can be used to
# smuggle terminal escape sequences into logs or confuse downstream parsing.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def validate_identifier(value: str, field_name: str = "identifier") -> str:
    if not IDENTIFIER_PATTERN.match(value):
        raise ValueError(
            f"{field_name} must be a plain alphanumeric/underscore identifier "
            f"(got: {value!r})"
        )
    return value


def sanitize_free_text(value: str) -> str:
    """For user-facing free text (chat questions, names, etc.) — removes control
    characters and trims surrounding whitespace. Does NOT attempt to block SQL
    keywords: the question is natural language sent to an LLM, never executed
    directly — sql_validator.py is what guarantees only a safe SELECT ever runs."""
    return _CONTROL_CHARS.sub("", value).strip()
