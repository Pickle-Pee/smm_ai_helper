"""Shared boundary between a self-contained request and saved business context."""
import re


_ISOLATED_BRIEF = re.compile(
    r"\b(?:(?:для|о|об)\s+(?:вымышленн|гипотетическ|синтетическ)\w*\s+\w+"
    r"|(?:for|about)\s+(?:a |an |the )?(?:fictional|hypothetical|imaginary)\s+\w+"
    r"|не используй(?:те)? (?:мой )?(?:бренд|профиль)\b)", re.I,
)


def excludes_saved_brand(text: str) -> bool:
    return _ISOLATED_BRIEF.search(text) is not None
