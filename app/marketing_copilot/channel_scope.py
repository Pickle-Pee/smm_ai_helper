"""Closed, explicit channel choices from owner text; no model-derived authority."""
from collections import Counter

from app.channel_preferences import (
    allowed_channels as _allowed_channels,
    channel_change,
    channel_names,
    explicit_channel_scope,
    needs_channel_choice,
    owner_channel_update,
    resolve_channel_history,
)
from app.publication_targets import recommendations, outside_channels, publication_targets


def current_channel_scope(packet):
    return resolve_channel_history(packet.get("channel_scope"), [
        *(turn["user"] for turn in packet["dialogue"]), packet["current_question"],
    ])


def _consistent(observed, claims):
    """Match one claim to each recommendation, independent of wire order."""
    if len(observed) != len(claims):
        return False
    # A name only in a quote, comparison or negative may be mentioned at
    # block level. A name from another action cannot supply a missing topic.
    local_names = set().union(*(names for _, names in observed))
    options = []
    for (targets, sources, kind), names in observed:
        kinds = {"copy", "move"} if kind == "transfer" else (
            {"publish", "promote"} if kind == "publish" else {kind}
        )
        options.append([
            i for i, item in enumerate(claims)
            if item.action in kinds and set(item.target_channels) == targets
            and set(item.source_channels) == sources
            and set(item.mentioned_channels) & local_names <= names
        ])

    # At most 24 claims. Reassign an ambiguous transfer when another
    # action needs its exact declaration. Never consume a claim twice.
    owner = {}

    def match(index, seen):
        for i in options[index]:
            if i not in seen:
                seen.add(i)
                if i not in owner or match(owner[i], seen):
                    owner[i] = index
                    return True
        return False

    return all(match(index, set()) for index in range(len(options)))


def valid_publications(prose, actions, scope):
    """Treat structured targets and independently reconstructed text as two vetoes."""
    allowed = _allowed_channels(scope)
    declared = [[] for _ in prose]
    for item in actions:
        index = item.block_index
        if index >= len(prose) or not (text := prose[index]):
            return False
        targets = set(item.target_channels)
        sources = frozenset(item.source_channels)
        mentions = set(item.mentioned_channels)
        if not targets <= allowed or not (targets | sources | mentions) <= channel_names(text):
            return False
        if targets & sources or mentions & (targets | sources):
            return False
        if sources and item.action not in {"copy", "move", "crosspost"}:
            return False
        declared[index].append(item)

    # Count recommendations rather than merging their destinations. In
    # particular two transfers in one block may have different origins.
    verified = Counter()
    for text, items in zip(prose, declared, strict=True):
        if not text:
            continue
        observed = list(recommendations(text))
        if not _consistent(observed, items):
            return False
        verified.update(key for key, _ in observed)

    # A split imperative may be invisible in both individual blocks. Require
    # every recovered destination to have an authorized declaration as well.
    combined = "\n".join(text or "." for text in prose)
    return Counter(key for key, _ in recommendations(combined)) <= verified
