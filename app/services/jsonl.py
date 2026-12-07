from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.core.exceptions import ConfigurationError

T = TypeVar("T", bound=BaseModel)


def read_jsonl(path: str | Path, model: type[T]) -> list[T]:
    source = Path(path)
    if not source.exists():
        raise ConfigurationError(f"Input file not found: {source}")
    records: list[T] = []
    with source.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ConfigurationError(
                    f"{source}:{line_number}: invalid JSON ({exc.msg} at character {exc.pos})"
                ) from exc
            try:
                records.append(model.model_validate(payload))
            except ValidationError as exc:
                raise ConfigurationError(
                    f"{source}:{line_number}: invalid record: {exc.errors()}"
                ) from exc
    return records


def read_raw_jsonl(path: str | Path) -> list[tuple[int, str, dict]]:
    """Return (line number, raw line, parsed object) for rejection logging."""
    source = Path(path)
    if not source.exists():
        raise ConfigurationError(f"Input file not found: {source}")
    rows: list[tuple[int, str, dict]] = []
    with source.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ConfigurationError(
                    f"{source}:{line_number}: invalid JSON ({exc.msg} at character {exc.pos})"
                ) from exc
            rows.append((line_number, line, payload))
    return rows
