"""The skills bundle (the Symbols rules and references) as files to list, read and search."""

import os
from pathlib import Path

from ..docs_search import DocsIndex

SKILLS_DIR = os.getenv("SYMBOLS_SKILLS_DIR", str(Path(__file__).resolve().parent.parent / "skills"))
_INDEX: DocsIndex | None = None


def skills_dir() -> Path:
    """The folder holding the skill Markdown files (SYMBOLS_SKILLS_DIR overrides it)."""
    return Path(SKILLS_DIR)


def list_docs() -> list[dict]:
    """Every skill file: {name ('SYNTAX'), file ('SYNTAX.md'), bytes}, sorted by name."""
    return [
        {"name": p.stem, "file": p.name, "bytes": p.stat().st_size}
        for p in sorted(skills_dir().glob("*.md"))
    ]


def read_doc(name: str) -> str:
    """The full text of one skill file. Case-insensitive, `.md` optional. FileNotFoundError when unknown."""
    wanted = name.strip().upper().removesuffix(".MD")
    for p in skills_dir().glob("*.md"):
        if p.stem.upper() == wanted:
            return p.read_text(encoding="utf-8")
    raise FileNotFoundError(f"no skill file named {name!r} in {skills_dir()}")


def search_docs(query: str, max_results: int = 3) -> list[dict]:
    """Ranked sections for `query`: each {file, section, line, score, snippet}, at most two per file."""
    global _INDEX
    if _INDEX is None:
        _INDEX = DocsIndex(skills_dir())
    return _INDEX.search(query, max_results)
