"""Reading Terraform as text, for the wiring tests in this folder.

The wiring tests compare a few values written out literally in the Terraform
and the policy with the names the code uses. These helpers find a block and
the value assigned on one of its lines; ``terraform validate`` and the plan
check in CI judge everything else.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
AZURE = REPO_ROOT / "infra" / "azure"
PERMANENT = AZURE / "permanent"
LAB = AZURE / "lab"


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def without_comments(source: str) -> str:
    """Terraform without its ``#`` comment lines, so a comment cannot satisfy a check."""
    return "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))


def block(source: str, opening: str) -> str:
    """The body between the braces that follow ``opening``, nested braces included."""
    start = source.index("{", source.index(opening) + len(opening) - 1)
    depth = 0
    for position in range(start, len(source)):
        if source[position] == "{":
            depth += 1
        elif source[position] == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1 : position]
    raise AssertionError(f"no closing brace after {opening!r}")


def assigned(body: str, name: str) -> str:
    """The right-hand side assigned to ``name`` on one line of a block's body."""
    found = re.search(rf"^\s*{re.escape(name)}\s*=\s*(.+?)\s*$", body, re.MULTILINE)
    assert found is not None, f"{name} is not assigned"
    return found.group(1)


def quoted(body: str, name: str) -> str:
    """The string literal assigned to ``name``, without its quotes."""
    value = assigned(body, name)
    found = re.fullmatch(r'"([^"]*)"', value)
    assert found is not None, f"{name} is not a quoted literal"
    return found.group(1)
