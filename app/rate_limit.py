from collections import OrderedDict


_local_hits: OrderedDict[str, int] = OrderedDict()
_LOCAL_MAX_KEYS = 10_000


def hit_local_counter(key: str) -> int:
    """Increment a fixed-window counter for memory storage / tests."""

    value = _local_hits.get(key, 0) + 1
    _local_hits[key] = value
    _local_hits.move_to_end(key)
    while len(_local_hits) > _LOCAL_MAX_KEYS:
        _local_hits.popitem(last=False)
    return value


def reset_local_counters() -> None:
    _local_hits.clear()
