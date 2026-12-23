"""Version numbers as release tags and `package.json` spell them."""
import json
import re
from typing import Iterable, NamedTuple, Optional, Tuple

CHRONVER, SEMVER = "chronver", "semver"
SCHEMES = (CHRONVER, SEMVER)
NUMBERS = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?")


def numbers(version: str) -> Optional[Tuple[int, ...]]:
    found = NUMBERS.fullmatch(version)
    return tuple(int(part or 0) for part in found.groups()) if found else None


def plain(version: str) -> str:
    """The version without the `v` that a tag may start with."""
    return version[1:] if version.startswith("v") else version


def newest(tags: Iterable[str]) -> Optional[str]:
    """The highest release among `tags`; a tag that is no plain version, such as a pre-release, is no release."""
    return max((tag for tag in tags if numbers(tag)), key=numbers, default=None)


def scheme(version: Optional[str], recorded: Optional[str]) -> Optional[str]:
    """The scheme that the project recorded, else the one its version looks like; None when it looks like neither."""
    if recorded in SCHEMES:
        return recorded
    parts = numbers(version or "")
    if not parts:
        return None
    return CHRONVER if parts[0] >= 1000 else SEMVER


class Manifest(NamedTuple):
    version: Optional[str] = None
    versioning: Optional[str] = None
    test: Optional[str] = None


def manifest(text: Optional[str]) -> Manifest:
    """What a `package.json` with this text says; nothing when there is none or it is broken."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return Manifest()
    if not isinstance(data, dict):
        return Manifest()
    suede, scripts = data.get("suede"), data.get("scripts")
    return Manifest(data.get("version") if isinstance(data.get("version"), str) else None,
                    suede.get("versioning") if isinstance(suede, dict) else None,
                    scripts.get("test") if isinstance(scripts, dict) else None)
