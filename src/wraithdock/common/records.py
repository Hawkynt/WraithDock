"""Versioned, size-bounded JSON for everything persisted or exchanged (PRD-00 X-06).

Every document carries `v`. Decoding refuses oversized input, other versions and unknown fields,
so a peer can neither smuggle keys nor make a reader allocate without bound.
"""

from __future__ import annotations

import json
from dataclasses import asdict, fields, is_dataclass
from typing import Any

LIMIT = 64 * 1024


class RecordError(ValueError):
    pass


def dumps(record: object, version: int = 1) -> str:
    if not is_dataclass(record) or isinstance(record, type):
        raise TypeError("records are dataclass instances")
    return json.dumps({"v": version, **asdict(record)}, separators=(",", ":"), sort_keys=True)


def parse(text: str | bytes, limit: int = LIMIT) -> dict[str, Any]:
    if len(text) > limit:
        raise RecordError(f"document larger than {limit} bytes")
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as e:
        raise RecordError(f"not JSON: {e}") from None
    if not isinstance(data, dict):
        raise RecordError("not a JSON object")
    return data


def loads[T](cls: type[T], text: str | bytes, version: int = 1, limit: int = LIMIT) -> T:
    data = parse(text, limit)
    if data.pop("v", None) != version:
        raise RecordError(f"{cls.__name__}: expected version {version}")
    names = {f.name: f for f in fields(cls)}  # type: ignore[arg-type]
    if unknown := set(data) - set(names):
        raise RecordError(f"{cls.__name__}: unknown fields {sorted(unknown)}")
    for name, value in data.items():
        if not isinstance(value, str | int | float | bool | list | dict | None):
            raise RecordError(f"{cls.__name__}.{name}: unsupported value")
        if isinstance(value, list):
            data[name] = tuple(value)
    try:
        return cls(**data)
    except TypeError as e:
        raise RecordError(f"{cls.__name__}: {e}") from None
