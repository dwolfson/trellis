"""Where layout profiles come from: the shipped folder, and one folder of the user's own profiles.

The user's folder is named by the environment variable `TRELLIS_LAYOUT_USER_PROFILES`. Unset or blank, only the
shipped profiles exist. Everything that offers or runs a profile by id (Resource Explorer's chooser, the
`fs_layout_conformance` step) goes through this module, so the list a person chooses from and the profile a run
loads are the same thing.

Rules, each checked here and said by name when it fails:

- a user profile's file name is its id (`<id>.yaml`, the same rule `load_profile` holds);
- a user profile may not reuse a shipped profile's id. Reusing it would change what a saved choice means without
  anyone seeing it; a user profile that wants a shipped profile's rules `extends` it under its own id;
- a user profile must load and validate (roles declared, every profile it extends found, the overlay limits the
  loader enforces). One that does not is not offered, and the reason is returned with the list;
- a user profile may extend a shipped profile without holding a copy of it (`load_profile`'s J3b fallback).

A user profile is an overlay in the recognizer's sense: its configuration block marks it `shipped: false`, the run
is a NON-DEFAULT CONFIGURATION and its `config_sha256` differs from the shipped profile's.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from trellis_layout.recognizer.layout_profile import SHIPPED_DIR, ProfileError, load_profile

USER_DIR_ENV = "TRELLIS_LAYOUT_USER_PROFILES"
SHIPPED = "shipped"
USER = "user"


@dataclass(frozen=True)
class Problem:
    """A user profile file that is not offered, and why (one sentence)."""

    file: str
    reason: str


def user_profiles_dir() -> Path | None:
    """The user's profile folder as named by the environment, or None when it is unset or blank."""
    raw = (os.environ.get(USER_DIR_ENV) or "").strip()
    return Path(raw).expanduser() if raw else None


def shipped_ids() -> set[str]:
    return {p.stem for p in Path(SHIPPED_DIR).glob("*.yaml")}


def user_dir_state() -> dict:
    """What the user's folder setting is: `{"env", "dir", "state"}`, state one of `unset`, `missing`, `ok`."""
    d = user_profiles_dir()
    if d is None:
        return {"env": USER_DIR_ENV, "dir": "", "state": "unset"}
    return {"env": USER_DIR_ENV, "dir": str(d), "state": "ok" if d.is_dir() else "missing"}


def _user_files() -> list[Path]:
    d = user_profiles_dir()
    if d is None or not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix in (".yaml", ".yml") and not p.name.startswith("."))


def catalog() -> tuple[list[tuple[str, str, object]], list[Problem]]:
    """Every profile that loads: `[(origin, id, Profile)]`, shipped first then the user's, each sorted by id; and the
    user files that were not offered, with the reason. A shipped profile that does not load is skipped silently, as
    before (that is a packaging fault, caught by trellis-layout's own tests)."""
    out: list[tuple[str, str, object]] = []
    for path in sorted(Path(SHIPPED_DIR).glob("*.yaml")):
        try:
            out.append((SHIPPED, path.stem, load_profile(path.stem, SHIPPED_DIR)))
        except (ProfileError, OSError):
            continue
    problems: list[Problem] = []
    shipped = shipped_ids()
    d = user_profiles_dir()
    for path in _user_files():
        if path.suffix == ".yml":
            problems.append(Problem(path.name, "use the .yaml extension: the file name is how a profile is found by its id"))
            continue
        if path.stem in shipped:
            problems.append(Problem(path.name, f"'{path.stem}' is the id of a shipped profile; give yours its own id "
                                               f"and extend '{path.stem}' instead"))
            continue
        try:
            out.append((USER, path.stem, _load_user(path.stem, d)))
        except (ProfileError, OSError) as exc:
            problems.append(Problem(path.name, _short(exc)))
    return out, problems


def origin_of(profile_id: str) -> str | None:
    """`shipped`, `user`, or None when no profile of that id can be found (it is not checked for loading here)."""
    if profile_id in shipped_ids():
        return SHIPPED
    d = user_profiles_dir()
    if d is not None and (d / f"{profile_id}.yaml").is_file():
        return USER
    return None


def load(profile_id: str):
    """Load a profile by id: the shipped one, else the user's. Raises ProfileError naming why it cannot be loaded."""
    if not profile_id or "/" in profile_id or "\\" in profile_id or profile_id.startswith("."):
        raise ProfileError(f"{profile_id!r} is not a profile id")
    origin = origin_of(profile_id)
    if origin == SHIPPED:
        return load_profile(profile_id, SHIPPED_DIR)
    if origin == USER:
        return _load_user(profile_id, user_profiles_dir())
    state = user_dir_state()
    where = {"unset": f"no folder of your own profiles is set ({USER_DIR_ENV})",
             "missing": f"the folder of your own profiles ({state['dir']}) does not exist",
             "ok": f"it is not in {state['dir']}"}[state["state"]]
    raise ProfileError(f"no layout profile '{profile_id}': it is not shipped and {where}")


def _load_user(profile_id: str, d: Path):
    """A user profile, refused when anything in its chain was read from the user's folder under a shipped id (a copy
    there would quietly stand in for the shipped profile it names)."""
    prof = load_profile(profile_id, d)
    shipped = shipped_ids()
    for pid, was_shipped in getattr(prof, "chain_shipped", ()) or ():
        if pid in shipped and was_shipped is False:
            raise ProfileError(f"it extends '{pid}', and the copy of '{pid}' in your folder would stand in for the "
                               f"shipped one; remove that copy so the shipped profile is used")
    return prof


def _short(exc: Exception, limit: int = 240) -> str:
    text = str(exc)
    d = user_profiles_dir()
    if d is not None:
        text = text.replace(str(d) + os.sep, "")         # the folder is said once, by the caller, not in every reason
    return text if len(text) <= limit else text[: limit - 1] + "…"
