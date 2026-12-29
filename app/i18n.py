import json
from functools import lru_cache
from pathlib import Path

@lru_cache(maxsize=2)
def _load(language: str) -> dict[str, str]:
    return json.loads((Path(__file__).parent / "locales" / f"{language}.json").read_text(encoding="utf-8"))

def tr(language: str, key: str, **values: object) -> str:
    return _load(language if language in {"en", "am"} else "en")[key].format(**values)
