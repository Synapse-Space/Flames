"""Resolve a spoken folder name to a real directory.

Only folders listed in config.toml's [places] can ever be returned: aliases,
plus direct children of the roots. Spoken text is never treated as a path.
"""
import difflib
import re
from pathlib import Path

from commands import CommandError

_FILLER_RE = re.compile(
    r"^(?:the|my)\s+|\s+(?:folder|directory|dir|project|repo|repository)$", re.I)
CUTOFF = 0.78   # below this, two names are treated as unrelated
MARGIN = 0.06   # best match must beat the runner-up by this, or we ask


def squash(name):
    """"Ride Stories, backend API" and "RideStories-backend-api" compare equal."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def known_places(cfg):
    """{display name: Path}. Aliases win over discovered folders."""
    places = {}
    for root in cfg.places.roots:
        root = Path(root).expanduser()
        if root.is_dir():
            for child in sorted(root.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    places[child.name] = child
    for name, path in vars(cfg.places.aliases).items():
        path = Path(path).expanduser()
        if path.is_dir():
            places[name] = path
    return places


def resolve(spoken, cfg):
    """Path for a spoken name. Raises CommandError if unknown or ambiguous."""
    name = spoken.strip()
    places = known_places(cfg)
    for candidate in (name, _FILLER_RE.sub("", _FILLER_RE.sub("", name))):
        want = squash(candidate)
        for known, path in reversed(places.items()):
            if want and squash(known) == want:
                return path
    if not want:
        raise CommandError("Which folder?")
    scored = sorted(
        ((difflib.SequenceMatcher(None, want, squash(k)).ratio(), k) for k in places),
        reverse=True)
    if not scored or scored[0][0] < CUTOFF:
        raise CommandError(f"I don't know a folder called {name}.")
    if (len(scored) > 1 and scored[0][0] - scored[1][0] < MARGIN
            and places[scored[0][1]] != places[scored[1][1]]):
        raise CommandError(f"Did you mean {scored[0][1]} or {scored[1][1]}?")
    return places[scored[0][1]]
