"""Shared lightweight utilities usable across cleaning, processing, and database layers."""


def normalize_spec(v):
    """Make specs canonical so 15 and 15.0 compare equal (JSONB treats them as equal)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: normalize_spec(x) for k, x in v.items()}
    if isinstance(v, list):
        return [normalize_spec(x) for x in v]
    return v

