import json
from dataclasses import dataclass
from pathlib import Path

@dataclass(frozen=True)
class Slot:
    id: str
    date: str
    label: str

@dataclass(frozen=True)
class Settings:
    prices: dict[str, int]
    areas: list[str]
    slots: list[Slot]

    @classmethod
    def load(cls, path: str | Path = "config.json") -> "Settings":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls({str(k): int(v) for k, v in raw["prices"].items()}, [str(a) for a in raw["areas"]], [Slot(**s) for s in raw["slots"]])
