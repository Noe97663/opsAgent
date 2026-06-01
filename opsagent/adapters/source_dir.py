"""Directory source adapter — the mock source.

Yields raw items (parsed JSON dicts) from a directory of ``*.json`` files. Each item is
returned with a ``raw_ref`` pointing back to its file so lineage can be recorded.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class RawItem:
    raw_ref: str
    data: dict[str, Any]


class DirectorySource:
    name = "sample_items"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def __iter__(self) -> Iterator[RawItem]:
        if not self.path.exists():
            raise FileNotFoundError(f"Source directory does not exist: {self.path}")
        for file in sorted(self.path.glob("*.json")):
            with file.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            yield RawItem(raw_ref=str(file.name), data=data)
