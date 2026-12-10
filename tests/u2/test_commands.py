"""Tests for what a shell segment runs and its verb words (BR3.1, BR3.2, REQ-010.1).

Every command rule reads a segment through :mod:`sre_guard.commands`, so a
script run by a shell counts as that script, flags never hide a verb word, and
a word the guard cannot know raises :class:`UnreadableError` wherever it could
change the decision (BR5.2).
"""

from pathlib import Path

import pytest
from sre_guard.commands import (
    Command,
    UnreadableError,
    command_of,
    flag_with_value,
    leading_words,
    program,
    readings,
    value,
    values,
)
from sre_guard.model import CommandSegment, ExpandedWord, GuardPolicy
from sre_guard.shell import UnparsedCommandError, analyse, walk

from tests.u2.support import UNKNOWN_WORD as UNKNOWN
from tests.u2.support import segment, word

HOME = "/home/example"


def commands(policy: GuardPolicy, text: str) -> list[Command]:
    env = {"HOME": HOME, "PATH": "/usr/bin:/bin", "KNOWN": "apply"}
    found = analyse(text, cwd="/work/project", home=HOME, env=env, limits=policy.limits)
    return [command_of(segment) for segment in walk(found)]


def one(policy: GuardPolicy, text: str) -> Command:
    found = commands(policy, text)
    assert len(found) == 1
    return found[0]


def words(command: Command) -> list[str]:
    return values(command.args)


@pytest.mark.parametrize(
    ("text", "name", "args"),
    [
        ("terraform apply", "terraform", ["apply"]),
        ("/usr/local/bin/Terraform Apply", "terraform", ["Apply"]),
        ("bash tools/tf.sh lab apply", "tf.sh", ["lab", "apply"]),
        ("sh -x -o pipefail tools/tf.sh lab plan", "tf.sh", ["lab", "plan"]),
        ("bash --norc +x -- tools/tf.sh lab", "tf.sh", ["lab"]),
        ("zsh -O extglob ./run.sh", "run.sh", []),
        ("source ./tools/env.sh lab", "env.sh", ["lab"]),
        (". tools/env.sh", "env.sh", []),
        ("bash", "bash", []),
        ("bash -", "bash", ["-"]),
        ("timeout 5 bash tools/tf.sh lab apply", "tf.sh", ["lab", "apply"]),
        ("env A=1 nice -n 5 terraform plan", "terraform", ["plan"]),
    ],
)
def test_req_010_1_command_of_reads_the_program_and_its_own_words(
    policy: GuardPolicy, text: str, name: str, args: list[str]
) -> None:
    """A shell running a script counts as the script; wrappers' words are dropped (REQ-010.1)."""
    command = one(policy, text)
    assert command.name == name
    assert words(command) == args


def test_req_010_1_a_shell_string_is_judged_as_nested_segments(policy: GuardPolicy) -> None:
    """bash -c keeps the shell; the string's own command is a nested segment (REQ-010.1)."""
    found = commands(policy, "bash -c 'terraform apply'")
    assert [command.name for command in found] == ["bash", "terraform"]


@pytest.mark.parametrize(
    "built",
    [
        segment("bash", UNKNOWN, word("lab", "lab")),
        segment("source", UNKNOWN),
        segment("bash", UNKNOWN, word("tools/tf.sh", "tools/tf.sh")),
        segment("bash", word("-x", "-x"), UNKNOWN),
        segment("bash", word("--", "--"), UNKNOWN),
    ],
    ids=["script", "sourced", "option", "after-option", "after-dashes"],
)
def test_req_010_1_unknown_script_or_option_is_unreadable(built: CommandSegment) -> None:
    """A script or shell option the guard cannot know raises (BR5.2, REQ-010.1)."""
    with pytest.raises(UnreadableError):
        command_of(built)


def test_req_010_1_the_analyser_refuses_unknown_shell_options(policy: GuardPolicy) -> None:
    """The analyser already refuses these before any rule reads them (BR5.2, REQ-010.1)."""
    for text in ('bash "$SCRIPT" lab', "bash $OPTIONS tools/tf.sh", "bash -s lab"):
        with pytest.raises(UnparsedCommandError):
            commands(policy, text)


def test_req_010_1_a_shell_reading_standard_input_stays_the_shell() -> None:
    """``-s`` reads commands from input: the segment stays the shell itself (REQ-010.1)."""
    built = segment("bash", word("-es", "-es"), word("lab", "lab"))
    assert command_of(built).name == "bash"


def test_req_010_1_program_value_and_values() -> None:
    """The helpers fold the program's name and refuse unknown words (REQ-010.1)."""
    assert program("/opt/homebrew/bin/KUBECTL") == "kubectl"
    assert value(word("x", "x")) == "x"
    assert value(word("$X", "a", "b")) is None
    assert value(word("$X", "\x00", unresolved=True)) is None
    assert values([word("a", "a"), word("b", "b")]) == ["a", "b"]
    with pytest.raises(UnreadableError):
        values([word("a", "a"), word("$X", unresolved=True)])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("--context=$CTX", True),
        ("-n=$NS", True),
        ("--weird name=$X", False),
        ("-=$X", False),
        ("$FLAG=x", False),
        ("--context", False),
    ],
)
def test_req_010_1_flag_with_value(raw: str, expected: bool) -> None:
    """Only a literal flag name before ``=`` makes a word one flag word (REQ-010.1)."""
    assert flag_with_value(word(raw, unresolved=True)) is expected


def _readings(args: list[ExpandedWord], **options: object) -> set[tuple[str, ...]]:
    settings: dict[str, object] = {
        "start": 0,
        "value_flags": frozenset({"-n"}),
        "max_words": 2,
        "relevant": lambda found: True,
    }
    settings.update(options)
    return {reading.words for reading in readings(args, **settings)}  # type: ignore[arg-type]


def test_req_010_1_readings_skip_flags_both_ways() -> None:
    """An unknown flag is read with and without a value; a known one takes its value."""
    args = [word(t, t) for t in ("-n", "demo", "--x", "y", "delete", "pod")]
    assert _readings(args) == {("y", "delete"), ("delete", "pod")}
    args = [word(t, t) for t in ("-a", "-b", "apply")]
    assert _readings(args) == {("apply",), ()}
    args = [word(t, t) for t in ("--chdir=x", "apply", "--", "destroy")]
    assert _readings(args, max_words=3) == {("apply",)}


def test_req_010_1_readings_stop_when_no_verb_can_matter() -> None:
    """Reading stops once no blocked entry could still match (REQ-010.1)."""
    args = [word(t, t) for t in ("plan", "$UNKNOWN")]
    found = _readings(args, relevant=lambda words: not words)
    assert found == {("plan",)}


def test_req_010_1_readings_refuse_unknown_words() -> None:
    """An unknown verb word raises; an unknown ``--flag=value`` is skipped (BR5.2)."""
    with pytest.raises(UnreadableError):
        _readings([word("$VERB", unresolved=True)])
    assert _readings([word("--context=$C", unresolved=True), word("apply", "apply")]) == {
        ("apply",)
    }


def test_req_010_1_readings_refuse_words_from_input() -> None:
    """xargs may add a verb word the guard cannot see (BR5.2, REQ-010.1)."""
    with pytest.raises(UnreadableError):
        _readings([word("rollout", "rollout")], more_args=True)
    assert _readings([word("get", "get")], more_args=True, relevant=lambda w: not w) == {("get",)}


def test_req_012_2_leading_words() -> None:
    """The leading words skip flags and their values, and refuse unknown words (REQ-012.2)."""
    args = [word(t, t) for t in ("--profile", "x", "-v", "Configure", "SET", "more")]
    assert leading_words(args, 2, frozenset({"--profile"})) == ["configure", "set"]
    assert leading_words([word("--a=b", "--a=b"), word("auth", "auth")], 1) == ["auth"]
    assert leading_words([word("--token=$T", unresolved=True), word("auth", "auth")], 1) == ["auth"]
    with pytest.raises(UnreadableError):
        leading_words([word("$SUB", unresolved=True)], 1)


def test_req_010_1_commands_read_a_real_tree(policy: GuardPolicy, tmp_path: Path) -> None:
    """A script named by a path relative to the project counts by its file name (REQ-010.1)."""
    command = one(policy, f"bash {tmp_path}/tools/TF.SH lab apply")
    assert command.name == "tf.sh"
