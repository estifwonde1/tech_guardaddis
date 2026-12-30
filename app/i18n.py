import json
from functools import lru_cache
from pathlib import Path

@lru_cache(maxsize=2)
def _load(language: str) -> dict[str, str]:
    locale_path = Path(__file__).parent / "locales" / f"{language}.json"
    if not locale_path.exists():
        locale_path = Path.cwd() / "app" / "locales" / f"{language}.json"
    return json.loads(locale_path.read_text(encoding="utf-8"))

def tr(language: str, key: str, **values: object) -> str:
    return _load(language if language in {"en", "am"} else "en")[key].format(**values)
