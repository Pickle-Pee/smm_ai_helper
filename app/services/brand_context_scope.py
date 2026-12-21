"""Shared boundary between a self-contained request and saved business context."""
import re


_ISOLATED_BRIEF = re.compile(
    r"\b(?:(?:для|о|об)\s+(?:вымышленн|гипотетическ|синтетическ)\w*\s+\w+"
    r"|(?:for|about)\s+(?:a |an |the )?(?:fictional|hypothetical|imaginary)\s+\w+"
    r"|не\s+используй(?:те)?\s+(?:(?:мой|наш)\s+)?(?:сохран[её]нный\s+)?(?:бренд|профиль)\b"
    r"|(?:(?:do\s+not|don['’]t)\s+use|ignore)\s+(?:(?:my|our|the)\s+)?(?:saved\s+)?(?:brand|profile)\b)", re.I,
)
_FICTIONAL_BUSINESS = re.compile(
    r"\bвымышленн\w*\s+(?:бизнес\w*|компани\w*|мастерск\w*|студи\w*|киоск\w*|"
    r"магазин\w*|торгов\w*\s+точк\w*|салон\w*|сервис\w*|бренд\w*|кафе)\b", re.I,
)


def excludes_saved_brand(text: str, *, document_edit=False) -> bool:
    # A fictional business mentioned inside a document may be quoted
    # material. Preserve explicit opt-outs for every route.
    return bool(_ISOLATED_BRIEF.search(text) or (not document_edit and _FICTIONAL_BUSINESS.search(text)))
