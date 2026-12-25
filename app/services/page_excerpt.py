"""Length-bounded evidence without silently dropping the end of a condition."""


def complete_lines(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    # Include a separator exactly at the boundary, preserving the preceding line.
    return text[:limit + 1].rpartition("\n")[0]
