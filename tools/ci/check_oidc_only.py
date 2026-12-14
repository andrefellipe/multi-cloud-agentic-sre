"""The ``oidc-only`` check: CI reaches Azure through GitHub OIDC alone, each job as itself.

REQ-152.1, BR6.9 and SD-12. The job runs the pull request's own copy of this script, with
no secret and no cloud access::

    uv run python tools/ci/check_oidc_only.py

It reads every workflow in ``.github/workflows/`` as YAML and runs nothing from them. It
guards against mistakes. A deliberate change to a workflow needs the owner's
``guardrail-change`` label instead.

Rules:

1. **No secret cloud credential.** Three things break this rule:

   - a secret that is not in ``ALLOWED_SECRETS``, which holds identifiers and GitHub's own
     token for the job. ``secrets`` read in any way that does not name one, such as
     ``toJSON(secrets)`` or ``secrets[inputs.name]``, breaks it too;
   - the name of such a credential, in a key, a value or a script: a client secret, a
     storage key, a SAS token, a static AWS key, and the ``creds`` input of ``azure/login``;
   - what looks like such a credential itself, anywhere in the file. This one reads the
     comments as well, because the repository is public. The other rules read what GitHub
     reads, so a step that is commented out breaks none of them.

2. **Three environments, each for one job** (``ENVIRONMENTS``). A job is known by its file
   and its key, never by its display name. The job must use its environment, and no other
   job may. Any other environment, and one given as an expression, breaks the rule.
3. **Azure sign-ins** (``azure/login``, or ``az login`` in a script) only in a job that uses
   one of the three.
4. **Nothing out of sight.** A job that calls another workflow or hands secrets to one, and
   a step that runs a local action, are refused: the scan would have to follow them.

A finding names the file, the line, the job and the rule, and never a value from the file.

Exit status: 0 pass, 1 a rule is broken, 2 the check could not be made: no workflow was
found, or one cannot be read, is not YAML, gives a key twice, or uses an anchor, a merge key
or a tag, which can hide a key. The job fails on 1 and 2. It needs PyYAML, from the locked
environment.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml  # type: ignore[import-untyped]  # PyYAML ships no types
from gate_github import CheckOutcome, GateError, run_check

ROOT: Final = Path(__file__).resolve().parents[2]
"""The checkout this script is in. In CI that is the pull request merged into ``main``."""

CHECK: Final = "oidc-only"
WORKFLOWS: Final = ".github/workflows"

ENVIRONMENTS: Final = {
    "terraform-plan": ("terraform.yml", "plan-azure"),
    "guardrail-checks": ("guardrail-gate.yml", "read-only-role"),
    "claude-review": ("claude-review.yml", "claude-review"),
}
"""The one job, by its file and its key, that may use each environment, and must."""
ENVIRONMENT_OF: Final = {job: environment for environment, job in ENVIRONMENTS.items()}

ALLOWED_SECRETS: Final = frozenset(
    {
        "AZURE_CLIENT_ID",
        "AZURE_TENANT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "TFSTATE_STORAGE_ACCOUNT",
        "ANTHROPIC_FOUNDRY_RESOURCE",
        "GITHUB_TOKEN",
    }
)
"""Identifiers, kept as secrets so that GitHub masks them, and the job's own token."""

CREDENTIAL_NAMES: Final = (
    "azure credentials",
    "azure creds",
    "client secret",
    "client certificate",
    "access key",  # ARM_ACCESS_KEY, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY
    "account key",
    "storage key",
    "storage connection string",
    "sas token",
    "shared access signature",
    "foundry api key",
    "aws session token",
    "aws bearer token",
)
CREDENTIAL_NAME: Final = re.compile(
    "|".join(name.replace(" ", "[_-]?") for name in CREDENTIAL_NAMES), re.IGNORECASE
)
"""Finds each name inside a longer one, with ``_``, ``-`` or nothing between its words."""
LOGIN_SECRET_INPUT: Final = "creds"  # noqa: S105 - the input's name, not a secret

CREDENTIAL: Final = re.compile(
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"  # an AWS access key's ID
    r"|[?&]sig=[A-Za-z0-9%+/=]{20,}"  # a SAS token's signature
    r"|(?<![A-Za-z0-9+/-])[A-Za-z0-9+/]{86}=="  # a storage account's key
    r"|[A-Za-z0-9_~.-]{3}[0-9]Q~[A-Za-z0-9_~.-]{31,34}"  # an Entra application's secret
)
"""The credentials whose own text tells what they are."""

EXPRESSION: Final = re.compile(r"\$\{\{((?:'[^']*'|[^}]|\}(?!\}))*)(?:\}\}|\Z)")
"""One ``${{ }}`` and what is in it. A ``}}`` inside a quoted string does not end it."""
SECRETS: Final = re.compile(
    r"(?<![\w.-])secrets\b(?:\s*\.\s*([\w-]+)|\s*\[\s*'([^']*)'\s*\])?", re.IGNORECASE
)
"""Each use of the ``secrets`` context, with the name it reads if it gives one."""

AZURE_LOGIN: Final = re.compile(r"\s*azure/login(?![\w.-])", re.IGNORECASE)
AZ_LOGIN: Final = re.compile(r"\baz\s+login\b")

FILE_NAME: Final = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
JOB_KEY: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
"""What GitHub accepts as a job's key."""

SECRET_RULE: Final = "reads a secret other than the allowed identifiers"  # noqa: S105
NAME_RULE: Final = "names a secret cloud credential"
CREDENTIAL_RULE: Final = "holds what looks like a cloud credential"
SIGN_IN_RULE: Final = "signs in to Azure without one of the three environments"
OTHER_ENVIRONMENT_RULE: Final = "uses an environment that is not one of the three"
UNKNOWN_ENVIRONMENT_RULE: Final = "uses an environment that is not given as a plain name"
OTHER_WORKFLOW_RULE: Final = "calls another workflow or hands it secrets, out of the scan's sight"
LOCAL_ACTION_RULE: Final = "runs an action that is local or an expression, out of the scan's sight"

OUTSIDE: Final = "outside the jobs"


class Text(str):
    """A key or a value of a workflow as written, with the line it starts on."""

    line: int

    @classmethod
    def at(cls, line: int, value: str) -> "Text":
        text = cls(value)
        text.line = line
        return text


type Value = Text | list[Value] | dict[Text, Value]
type Hit = tuple[int, str]
"""The line where a rule is broken, and the rule."""


@dataclass(frozen=True, slots=True, order=True)
class Finding:
    """One broken rule: where, in names that are safe to print, and which."""

    file: str
    line: int
    place: str
    rule: str

    def __str__(self) -> str:
        return f"{WORKFLOWS}/{self.file}:{self.line}: {self.place}: {self.rule}"


# --- Reading a workflow ------------------------------------------------------------


def parse(source: str, file: str) -> Value:
    """Return the YAML in ``source``, or raise GateError when a key could be hidden in it.

    An error names the line only: PyYAML's own message quotes the file.
    """
    try:
        for event in yaml.parse(source, Loader=yaml.SafeLoader):
            if getattr(event, "anchor", None) or getattr(event, "tag", None):
                raise _unreadable(file, event, "an anchor, an alias or a tag")
        root = yaml.compose(source, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        line = f":{mark.line + 1}" if mark is not None else ""
        raise GateError(f"{WORKFLOWS}/{file}{line} is not one YAML document") from None
    if root is None:
        raise GateError(f"{WORKFLOWS}/{file} is empty")
    return _value(root, file)


def _value(node: Any, file: str) -> Value:
    """Return a YAML node as plain values, with every scalar as the text in the file."""
    if isinstance(node, yaml.ScalarNode):
        return Text.at(node.start_mark.line + 1, node.value)
    if isinstance(node, yaml.SequenceNode):
        return [_value(each, file) for each in node.value]
    found: dict[Text, Value] = {}
    names = set()
    for key_node, value_node in node.value:
        key = _value(key_node, file)
        if not isinstance(key, Text):
            raise _unreadable(file, key_node, "a key that is not a name")
        if key == "<<":
            raise _unreadable(file, key_node, "a merge key")
        if key.casefold() in names:
            raise _unreadable(file, key_node, "a key given twice")
        names.add(key.casefold())
        found[key] = _value(value_node, file)
    return found


def _unreadable(file: str, at: Any, what: str) -> GateError:
    return GateError(f"{WORKFLOWS}/{file}:{at.start_mark.line + 1} has {what}")


def field(value: Value, name: str) -> tuple[int, Value | None]:
    """Return the line and the value of the key ``name``, in any letter case, or (0, None)."""
    if isinstance(value, dict):
        for key, each in value.items():
            if key.casefold() == name:
                return key.line, each
    return 0, None


# --- The rules ---------------------------------------------------------------------


def credential_hits(value: Value, key: str = "") -> Iterator[Hit]:
    """Yield each secret read and each credential named in ``value``, which is under ``key``."""
    if isinstance(value, dict):
        for name, each in value.items():
            if name.casefold() == LOGIN_SECRET_INPUT:
                yield name.line, NAME_RULE
            yield from credential_hits(name)
            yield from credential_hits(each, name.casefold())
    elif isinstance(value, list):
        for each in value:
            yield from credential_hits(each, key)
    else:
        if CREDENTIAL_NAME.search(value):
            yield value.line, NAME_RULE
        # An `if` is an expression as a whole, with or without its `${{ }}`.
        expressions = [value] if key == "if" else EXPRESSION.findall(value)
        if any(reads_other_secret(each) for each in expressions):
            yield value.line, SECRET_RULE


def reads_other_secret(expression: str) -> bool:
    """Say whether ``expression`` uses ``secrets`` for anything but an allowed name."""
    return any(
        (dotted or indexed).upper() not in ALLOWED_SECRETS
        for dotted, indexed in SECRETS.findall(expression)
    )


def environment_name(value: Value) -> str | None:
    """Return the environment's name, or None when the file does not give it plainly.

    GitHub ignores the letter case of these names, so it is dropped here.
    """
    name = field(value, "name")[1] if isinstance(value, dict) else value
    if not isinstance(name, Text) or not name or "${{" in name:
        return None
    return name.casefold()


def environment_hits(file: str, key: Text, job: Value) -> Iterator[Hit]:
    """Yield what is wrong with the environment of the job ``key`` in ``file``, if anything."""
    expected = ENVIRONMENT_OF.get((file, key))
    line, given = field(job, "environment")
    if given is None:
        if expected is not None:
            yield key.line, f"does not use its environment, {expected}"
        return
    name = environment_name(given)
    if name is None:
        yield line, UNKNOWN_ENVIRONMENT_RULE
    elif name not in ENVIRONMENTS:
        yield line, OTHER_ENVIRONMENT_RULE
    elif name != expected:
        owner_file, owner = ENVIRONMENTS[name]
        yield line, f"uses {name}, which only {owner} in {owner_file} may use"


def action_hits(file: str, key: Text, job: Value) -> Iterator[Hit]:
    """Yield each Azure sign-in out of place, and each call that the scan cannot follow."""
    for name in ("uses", "secrets"):
        line, given = field(job, name)
        if given is not None:
            yield line, OTHER_WORKFLOW_RULE
            return
    given = field(job, "environment")[1]
    may_sign_in = given is not None and environment_name(given) in ENVIRONMENTS
    steps = field(job, "steps")[1]
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        raise GateError(f"{WORKFLOWS}/{file}:{key.line} has a job with no list of steps")
    for step in steps:
        line, action = field(step, "uses")
        script_line, script = field(step, "run")
        if action is not None:
            if not isinstance(action, Text) or "${{" in action or action.strip().startswith("."):
                yield line, LOCAL_ACTION_RULE
            elif AZURE_LOGIN.match(action) and not may_sign_in:
                yield line, SIGN_IN_RULE
        if isinstance(script, Text) and AZ_LOGIN.search(script) and not may_sign_in:
            yield script_line, SIGN_IN_RULE


# --- The check ---------------------------------------------------------------------


def workflow_findings(file: str, source: str) -> Iterator[Finding]:
    """Yield every broken rule in the workflow ``file``, whose text is ``source``."""
    workflow = parse(source, file)
    jobs = field(workflow, "jobs")[1]
    if not isinstance(workflow, dict) or not isinstance(jobs, dict) or not jobs:
        raise GateError(f"{WORKFLOWS}/{file} has no jobs")
    places = {}
    for key, value in workflow.items():
        places[key.line] = OUTSIDE
        if value is not jobs:
            for line, rule in credential_hits({key: value}):
                yield Finding(file, line, OUTSIDE, rule)
    for key, job in jobs.items():
        if not printable(key, JOB_KEY):
            raise GateError(f"{WORKFLOWS}/{file}:{key.line} has a job's key that is not a name")
        places[key.line] = f"job {key}"
        hits = (credential_hits(job), environment_hits(file, key, job), action_hits(file, key, job))
        for line, rule in (hit for each in hits for hit in each):
            yield Finding(file, line, f"job {key}", rule)
    for line, text in enumerate(source.split("\n"), start=1):
        if CREDENTIAL.search(text):
            start = max((each for each in places if each <= line), default=0)
            yield Finding(file, line, places.get(start, OUTSIDE), CREDENTIAL_RULE)


def printable(name: str, shape: re.Pattern[str]) -> bool:
    """Say whether a name from the pull request may be printed: plain, and no credential."""
    return shape.fullmatch(name) is not None and CREDENTIAL.search(name) is None


def judge(root: Path) -> CheckOutcome:
    """Scan every workflow of the checkout in ``root``. GitHub runs .yml and .yaml files only."""
    findings: set[Finding] = set()
    try:
        entries = sorted((root / WORKFLOWS).iterdir())
    except OSError:
        raise GateError(f"{WORKFLOWS} cannot be read") from None
    files = [path for path in entries if path.suffix.casefold() in (".yml", ".yaml")]
    if not files:
        raise GateError(f"{WORKFLOWS} holds no workflow")
    for path in files:
        if not printable(path.name, FILE_NAME):
            raise GateError(f"{WORKFLOWS} has a file whose name is not plain")
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise GateError(f"{WORKFLOWS}/{path.name} cannot be read") from None
        findings.update(workflow_findings(path.name, source))
    note = f"{len(files)} workflows hold no secret cloud credential and keep to their environments"
    return CheckOutcome(CHECK, tuple(str(each) for each in sorted(findings)), note=note)


def main() -> int:
    return run_check(CHECK, lambda: judge(ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
