import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

@dataclass(frozen=True)
class SlotTemplate:
    id: str
    time: str

@dataclass(frozen=True)
class Slot:
    id: str
    date: str
    time: str

@dataclass(frozen=True)
class Settings:
    prices: dict[str, int]
    areas: list[str]
    time_slots: list[SlotTemplate]
    capacity_per_slot: int
    booking_days_ahead: int

    @classmethod
    def load(cls, path: str | Path = "config.json") -> "Settings":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        capacity = int(raw.get("capacity_per_slot", 1))
        days_ahead = int(raw.get("booking_days_ahead", 28))
        if capacity < 1:
            raise ValueError("capacity_per_slot must be at least 1")
        if days_ahead < 7:
            raise ValueError("booking_days_ahead must be at least 7")
        prices={str(k): int(v) for k, v in raw["prices"].items()}
        areas=[str(a).strip() for a in raw["areas"]]
        time_slots=[SlotTemplate(**slot) for slot in raw["time_slots"]]
        if not {"check_device","shop_with_me"}.issubset(prices) or any(price < 0 for price in prices.values()):
            raise ValueError("prices must include non-negative check_device and shop_with_me values")
        if not areas or any(not area for area in areas):
            raise ValueError("areas must contain at least one non-empty area")
        if not time_slots or len({slot.id for slot in time_slots}) != len(time_slots):
            raise ValueError("time_slots must contain unique IDs")
        if any(not slot.id or not slot.time for slot in time_slots):
            raise ValueError("each time slot needs a non-empty id and time")
        return cls(prices,areas,time_slots,capacity,days_ahead)

    def upcoming_slots(self, today: date | None = None) -> list[Slot]:
        start = today or datetime.now(ZoneInfo("Africa/Addis_Ababa")).date()
        result=[]
        for offset in range(1, self.booking_days_ahead + 1):
            day=start + timedelta(days=offset)
            for slot in self.time_slots:
                result.append(Slot(id=f"{day.isoformat()}-{slot.id}",date=day.isoformat(),time=slot.time))
        return result
