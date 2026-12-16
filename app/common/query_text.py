"""Input checks shared by the search routes."""
import unicodedata

# Marks, format characters, separators and controls: after NFKC a query made
# only of these (a lone combining accent, a zero-width space) has nothing to look up.
_BLANK_CATEGORIES = frozenset({"Mn", "Mc", "Me", "Cf", "Zs", "Zl", "Zp", "Cc", "Cn", "Co", "Cs"})
def has_content(text: str) -> bool:
    """True when `text` holds at least one letter, number, symbol or punctuation mark."""
    return any(unicodedata.category(ch) not in _BLANK_CATEGORIES for ch in unicodedata.normalize("NFKC", text))
def require_content(text: str) -> str:
    """Query validator: reject input that is blank after normalisation (a 422, like an empty query)."""
    if not has_content(text):
        raise ValueError("Query must contain at least one letter, number or symbol")
    return text
