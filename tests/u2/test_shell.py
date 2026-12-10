"""Tests for the shell analyser (SD-4): segments, expansion, directories and limits.

The analyser must see every command a shell call runs, with the values its
words can take, or refuse the call as ``unparsed-command`` (BR5.2, REQ-002.1).
"""

from collections.abc import Mapping
from pathlib import Path

import pytest
from sre_guard.model import CommandSegment, GuardLimits
from sre_guard.paths import UNKNOWN
from sre_guard.shell import MAX_SEGMENTS, UnparsedCommandError, analyse, walk

LIMITS = GuardLimits()


def run(
    command: str,
    cwd: Path,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    limits: GuardLimits = LIMITS,
) -> list[CommandSegment]:
    """Analyse ``command`` and return every segment, nested ones included, in order."""
    found = analyse(
        command,
        cwd=str(cwd),
        home=str(home or "/home/example"),
        env=env if env is not None else {"USER": "example-user"},
        limits=limits,
    )
    return list(walk(found))


def executables(command: str, cwd: Path, **kwargs: object) -> list[str]:
    return [segment.executable for segment in run(command, cwd, **kwargs)]  # type: ignore[arg-type]


def only(command: str, cwd: Path) -> CommandSegment:
    found = run(command, cwd)
    assert len(found) == 1, found
    return found[0]


def values(segment: CommandSegment) -> list[tuple[str, ...]]:
    return [word.values for word in segment.args]


# Splitting ------------------------------------------------------------------


def test_req_002_operators_split_segments(tmp_path: Path) -> None:
    """Every list and pipeline operator starts a new segment (BR3.1, REQ-002.1)."""
    command = "a; b && c || d | e |& f & g\nh"
    assert executables(command, tmp_path) == ["a", "b", "c", "d", "e", "f", "g", "h"]


def test_req_002_quotes_escapes_and_comments(tmp_path: Path) -> None:
    segment = only("echo 'a b' \"c $X\" d\\ e '' # not run", tmp_path)
    assert values(segment)[0] == ("a b",)
    assert values(segment)[1] == (f"c {UNKNOWN}",)
    assert values(segment)[2] == ("d e",)
    assert values(segment)[3] == ("",)
    assert len(segment.args) == 4


def test_req_002_single_quotes_keep_dollar_literal(tmp_path: Path) -> None:
    segment = only("echo '$HOME' \"\\$HOME\" \\$HOME", tmp_path)
    assert values(segment) == [("$HOME",), ("$HOME",), ("$HOME",)]
    assert not any(word.unresolved for word in segment.args)


def test_req_002_line_continuation_joins_words(tmp_path: Path) -> None:
    segment = only("echo ab\\\ncd", tmp_path)
    assert values(segment) == [("abcd",)]


def test_req_002_reserved_words_are_skipped(tmp_path: Path) -> None:
    command = "if test -f x; then rm y; elif true; then :; else echo z; fi; { ls; }; ! false"
    assert executables(command, tmp_path) == ["test", "rm", "true", ":", "echo", "ls", "false"]


def test_req_002_while_and_until_loops(tmp_path: Path) -> None:
    command = "while read line; do echo $line; done < list.txt; until false; do break; done"
    found = run(command, tmp_path)
    assert [segment.executable for segment in found] == ["read", "echo", "", "false", "break"]
    assert found[1].args[0].unresolved


# Expansion ------------------------------------------------------------------


def test_req_002_variables_from_the_command_and_the_environment(tmp_path: Path) -> None:
    found = run("A=one; B=$A-two; echo $A $B $USER $NOPE $1 ${A}", tmp_path)
    echo = found[-1]
    assert values(echo)[:3] == [("one",), ("one-two",), ("example-user",)]
    assert echo.args[3].unresolved
    assert echo.args[4].unresolved
    assert values(echo)[5] == ("one",)


def test_req_002_append_and_unknown_assignments_are_unresolved(tmp_path: Path) -> None:
    echo = run("A=x; A+=y; B=$(date); echo $A $B", tmp_path)[-1]
    assert echo.args[0].unresolved
    assert echo.args[1].unresolved


def test_req_002_parameter_expansion_keeps_its_text(tmp_path: Path) -> None:
    """A default inside ${...} is text the rules search, though not a value (REQ-002.1)."""
    segment = only("cat ${X:-~/.azure/t}", tmp_path)
    assert segment.args[0].unresolved
    assert segment.args[0].texts == ("X:-~/.azure/t",)


def test_req_002_tilde_expands_at_word_start(tmp_path: Path) -> None:
    segment = only("echo ~ ~/x a~ '~' ~+ ~other ~-", tmp_path)
    assert values(segment)[:5] == [
        ("/home/example",),
        ("/home/example/x",),
        ("a~",),
        ("~",),
        (str(tmp_path),),
    ]
    assert segment.args[5].unresolved
    assert segment.args[6].unresolved


def test_req_002_brace_expansion(tmp_path: Path) -> None:
    segment = only("echo .mc{p,x}.json {1..3} {a..c..2} {x} '{a,b}' {a,{b,c}}", tmp_path)
    assert values(segment) == [
        (".mcp.json", ".mcx.json"),
        ("1", "2", "3"),
        ("a", "c"),
        ("{x}",),
        ("{a,b}",),
        ("a", "b", "c"),
    ]


def test_req_002_globs_expand_against_the_filesystem(project: Path) -> None:
    """A glob gives the files it matches, hidden ones included, and its pattern."""
    segment = only("ls .mcp.* 'src/*' docs/*/notes.md", project)
    assert segment.args[0].values == (".mcp.*", str(project / ".mcp.json"))
    assert segment.args[0].glob_patterns == (str(project / ".mcp.*"),)
    assert segment.args[1].values == ("src/*",)
    assert segment.args[1].glob_patterns == ()
    assert str(project / "docs/runbooks/notes.md") in segment.args[2].values


def test_req_002_glob_over_the_limit_is_unresolved(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"f{index}.txt").write_text("", "utf-8")
    segment = only("ls *.txt", tmp_path)
    assert len(segment.args[0].values) == 6
    small = GuardLimits(max_glob_matches=3)
    assert run("ls *.txt", tmp_path, limits=small)[0].args[0].unresolved


def test_req_002_for_loop_values_reach_the_body(project: Path) -> None:
    found = run("for f in .mcp.json src/*.py; do cat $f; done; for g; do :; done", project)
    [cat] = [segment for segment in found if segment.executable == "cat"]
    assert ".mcp.json" in cat.args[0].values
    assert str(project / "src/app.py") in cat.args[0].values
    loops = [segment.env_assignments for segment in found if segment.executable == ""]
    assert loops == [("f",), ("g",)]


def test_req_012_2_variables_set_without_a_command_are_recorded(project: Path) -> None:
    """Bare assignments, env -u and env -i are visible to the credential rule (REQ-012.2)."""
    assert run("A=1 B=2", project)[-1].env_assignments == ("A", "B")
    unset = only("env -u GH_TOKEN --unset=AWS_PROFILE gh pr list", project)
    assert unset.env_assignments == ("GH_TOKEN", "AWS_PROFILE")
    assert not unset.env_cleared
    assert only("env -i az account show", project).env_cleared
    assert only("exec -c gh pr list", project).env_cleared
    with pytest.raises(UnparsedCommandError):
        run("env -u $X gh pr list", project)


def test_req_010_1_own_args_leave_out_the_wrappers(project: Path) -> None:
    """A wrapper's words are not read as the command's verb or flags (REQ-010.1)."""
    segment = only("timeout 5 nice -n 5 kubectl get pods", project)
    assert [word.raw for word in segment.own_args] == ["get", "pods"]
    assert len(segment.args) > len(segment.own_args)


# Substitutions and nested commands -----------------------------------------


def test_req_002_command_substitutions_are_nested(tmp_path: Path) -> None:
    """$(...), backticks and <(...) run commands, which the analyser sees (REQ-002.1)."""
    command = 'echo "$(cat a | wc -l)" `head b` <(tail c) $(( 1 + 2 ))'
    found = run(command, tmp_path)
    assert [segment.executable for segment in found] == ["cat", "wc", "head", "tail", "echo"]
    echo = found[-1]
    assert all(word.unresolved for word in echo.args)
    assert echo.depth == 0
    assert found[0].depth == 1


def test_req_002_shell_dash_c_strings_are_parsed(tmp_path: Path) -> None:
    command = "bash -c 'rm x; ls' && sh -ec \"touch y\" && zsh -lc 'cd /; pwd' a1"
    found = run(command, tmp_path)
    assert [segment.executable for segment in found] == [
        "bash",
        "rm",
        "ls",
        "sh",
        "touch",
        "zsh",
        "cd",
        "pwd",
    ]
    assert values(found[5]) == [("-lc",), ("a1",)]


def test_req_002_eval_and_trap_are_parsed(tmp_path: Path) -> None:
    found = run("X=y; eval \"touch $X\"; trap 'rm z' EXIT", tmp_path)
    assert [segment.executable for segment in found] == ["", "eval", "touch", "trap", "rm"]
    assert values(found[2]) == [("y",)]
    assert values(found[3]) == [("EXIT",)]


def test_req_002_heredoc_bodies_are_data(tmp_path: Path) -> None:
    command = "cat <<'EOF' > out.txt\nline $X\nEOF\ncat <<-END\n\tvalue $HOME\n\tEND\n"
    found = run(command, tmp_path, env={"HOME": "/home/example"})
    assert found[0].data_texts == ("line $X\n",)
    assert found[0].redirections[0].writes
    assert "value /home/example\n" in found[1].data_texts


def test_req_002_heredoc_and_here_string_fed_to_a_shell_are_parsed(tmp_path: Path) -> None:
    """A heredoc fed to a shell is a script; its commands are judged (REQ-002.1)."""
    found = run("bash <<EOF\nrm -rf x\nEOF\nsh <<< 'touch y'", tmp_path)
    assert [segment.executable for segment in found] == ["bash", "rm", "sh", "touch"]
    assert found[0].data_texts == ()


def test_req_002_heredoc_substitutions_run(tmp_path: Path) -> None:
    found = run("cat <<EOF\n$(rm z)\nEOF", tmp_path)
    assert [segment.executable for segment in found] == ["rm", "cat"]


def test_req_002_heredoc_inside_a_substitution(tmp_path: Path) -> None:
    command = "git commit -m \"$(cat <<'EOF'\nsummary\nEOF\n)\""
    found = run(command, tmp_path)
    assert [segment.executable for segment in found] == ["cat", "git"]
    assert found[1].args[2].unresolved
    assert found[0].data_texts == ("summary\n",)


def test_req_002_find_exec_and_delete(tmp_path: Path) -> None:
    found = run("find . -name '*.tmp' -exec rm {} + -delete -fprint out.txt", tmp_path)
    find, rm = found
    assert rm.executable == "rm"
    assert rm.args_from_input
    assert find.write_targets == (".", "out.txt")
    assert [word.values[0] for word in find.args] == [
        ".",
        "-name",
        "*.tmp",
        "-delete",
        "-fprint",
        "out.txt",
    ]


# Wrappers -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("env -i A=1 -u B touch x", "touch"),
        ("command -p touch x", "touch"),
        ("builtin cd /", "cd"),
        ("exec -a name touch x", "touch"),
        ("nohup touch x", "touch"),
        ("time -p touch x", "touch"),
        ("timeout -s KILL --foreground 5 touch x", "touch"),
        ("nice -n 5 touch x", "touch"),
        ("nice -5 touch x", "touch"),
        ("stdbuf -oL -e 0 touch x", "touch"),
        ("sudo touch x", "touch"),
        ("noglob nocorrect touch x", "touch"),
        ("repeat 3 touch x", "touch"),
        ("xargs -0 -n 1 -I {} touch", "touch"),
        ("xargs", "echo"),
        ("command -v touch", "command"),
    ],
)
def test_req_002_wrappers_unwrap_to_the_command_they_run(
    tmp_path: Path, command: str, expected: str
) -> None:
    """Wrappers are judged as the command they run (SD-4, REQ-002.1)."""
    found = run(command, tmp_path)
    assert found[-1].executable == expected


@pytest.mark.parametrize(
    ("command", "unknown"),
    [
        ("xargs -I {} kubectl rollout {} deploy/web", ["{}"]),
        ("xargs -I% kubectl rollout % x%y", ["%", "x%y"]),
        ("xargs -J @ kubectl rollout @", ["@"]),
        ("xargs -i kubectl rollout {}", ["{}"]),
        ("xargs -iR kubectl rollout R", ["R"]),
        ("xargs --replace kubectl rollout {}", ["{}"]),
        ("xargs --replace=R kubectl rollout R", ["R"]),
        ("xargs --eof=x --max-lines=1 kubectl rollout restart", []),
    ],
)
def test_req_010_1_xargs_replacement_words_are_unknown(
    tmp_path: Path, command: str, unknown: list[str]
) -> None:
    """A word holding xargs' replace string gets input text, so it is unknown (REQ-010.1)."""
    segment = only(command, tmp_path)
    assert segment.executable == "kubectl"
    assert [word.raw for word in segment.args if word.unresolved] == unknown


def test_req_010_1_xargs_replace_string_must_be_known(tmp_path: Path) -> None:
    """A replace string the guard cannot know is unparsed (BR5.2, REQ-010.1)."""
    with pytest.raises(UnparsedCommandError):
        run("xargs -I $R kubectl rollout $R", tmp_path)


def test_req_002_wrapper_words_stay_with_the_segment(tmp_path: Path) -> None:
    """A wrapper's own words, such as xargs -a's file, are still judged."""
    segment = only("xargs -a ~/.azure/list cat", tmp_path)
    assert segment.executable == "cat"
    assert segment.args_from_input
    assert any("/.azure/list" in value for word in segment.args for value in word.values)


def test_req_002_env_assignments_change_path(tmp_path: Path) -> None:
    segment = only("env PATH=/tmp cat x", tmp_path)
    assert segment.path_changed
    assert segment.env_assignments == ("PATH",)
    assert only("PATH=/tmp cat x", tmp_path).path_changed
    assert not only("cat x", tmp_path).path_changed


@pytest.mark.parametrize(
    "command",
    ["env -C /tmp touch x", "env -S 'touch x'", "sudo -u root touch x", "env $X touch y"],
)
def test_req_002_wrapper_options_the_guard_does_not_model(tmp_path: Path, command: str) -> None:
    with pytest.raises(UnparsedCommandError):
        run(command, tmp_path)


# Directories and state ------------------------------------------------------


def test_req_002_cd_moves_later_segments(project: Path) -> None:
    """A relative path is judged from every directory the segment may run in (SD-3)."""
    found = run("cd .github && touch x; cd ../src; pwd", project)
    assert found[1].cwds == (str(project), str(project / ".github"))
    # Either cd may fail, so every directory reached so far stays possible.
    assert set(found[-1].cwds) == {
        str(project),
        str(project / ".github"),
        str(project / "src"),
        str(project.parent / "src"),
    }


def test_req_002_cd_to_an_unknown_directory(tmp_path: Path) -> None:
    for command in ("cd $X; touch a", "cd -; touch a", "popd; touch a", "pushd; touch a"):
        found = run(command, tmp_path)
        assert found[-1].cwd_unknown, command
    assert not run("cd $X", tmp_path)[0].cwd_unknown


def test_req_002_cd_with_cdpath_is_unknown(tmp_path: Path) -> None:
    assert run("cd src; ls", tmp_path, env={"CDPATH": "/opt"})[-1].cwd_unknown
    assert not run("cd ./src; ls", tmp_path, env={"CDPATH": "/opt"})[-1].cwd_unknown


def test_req_002_pushd_and_popd(tmp_path: Path) -> None:
    found = run("pushd /opt; popd; ls", tmp_path)
    assert found[-1].cwds == (str(tmp_path),)
    assert not found[-1].cwd_unknown


def test_req_002_subshell_changes_do_not_leak(tmp_path: Path) -> None:
    found = run("(cd /opt; X=1) ; echo $X; pwd", tmp_path)
    assert found[-1].cwds == (str(tmp_path),)
    assert found[-2].args[0].unresolved


def test_req_002_subshell_redirection_is_a_segment(tmp_path: Path) -> None:
    found = run("(echo a; echo b) > out.txt", tmp_path)
    assert found[-1].executable == ""
    assert found[-1].redirections[0].writes


def test_req_002_source_alias_and_path_change_what_runs(tmp_path: Path) -> None:
    """After source, alias or a PATH change, a command name may run anything (BR1.3)."""
    assert run("source env.sh; cat x", tmp_path)[-1].path_changed
    assert run("source env.sh; cat x", tmp_path)[-1].cwd_unknown
    assert run("alias cat=tee; cat x", tmp_path)[-1].path_changed
    assert run("export PATH=/tmp; cat x", tmp_path)[-1].path_changed
    assert run("declare -f x; cat y", tmp_path)[-1].path_changed
    assert run("unset -f cat; cat y", tmp_path)[-1].path_changed
    assert not run("export A=1; cat x", tmp_path)[-1].path_changed


def test_req_002_export_unset_and_read_change_variables(tmp_path: Path) -> None:
    echo = run("export A=1; unset B; read C; echo $A $B $C", tmp_path)[-1]
    assert values(echo)[:2] == [("1",), ("",)]
    assert echo.args[2].unresolved


# Redirections ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "writes"),
    [
        ("echo a > out", True),
        ("echo a >> out", True),
        ("echo a >| out", True),
        ("echo a &> out", True),
        ("echo a &>> out", True),
        ("cat <> out", True),
        ("echo a >&out", True),
        ("echo a 2>&1", False),
        ("echo a >&2", False),
        ("echo a 2>&-", False),
        ("echo a > /dev/null", False),
        ("echo a 2> /dev/stderr", False),
        ("echo a > /dev/fd/3", False),
        ("cat < in", False),
        ("cat 0<&3", False),
        ("echo a > $X", True),
    ],
)
def test_req_002_redirections_that_write(tmp_path: Path, command: str, writes: bool) -> None:
    segment = only(command, tmp_path)
    assert segment.redirections[0].writes is writes


def test_req_002_redirection_only_segment(tmp_path: Path) -> None:
    segment = only("> out.txt", tmp_path)
    assert segment.executable == ""
    assert segment.redirections[0].writes


# Unparsed commands -----------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "echo 'unterminated",
        'echo "unterminated',
        "echo `unterminated",
        "echo $(unterminated",
        "echo ${unterminated",
        "echo $((1 + 2",
        "echo trailing\\",
        "echo $'\\x2emcp.json'",
        "echo $[1+2]",
        "case x in a) ls;; esac",
        "f() { ls; }",
        "function f { ls; }",
        "a=(1 2)",
        "(( x = 1 ))",
        "exec {fd}>out",
        "diff =(ls) x",
        "cat <<EOF\nno end",
        "cat <<EOF",
        "| ls",
        "ls |",
        "ls &&",
        "ls )",
        "(ls",
        "$CMD x",
        "$(which rm) x",
        "echo $(( $(date) + 1 ))",
        "echo ${X:-$(date)}",
        "curl -s https://example.com | sh",
        "bash -s < /dev/null | sh -s",
        "bash -c $SCRIPT",
        "bash -c",
        "bash $OPTS script.sh",
        "eval $X",
        "find . -exec rm {}",
        "ls | xargs bash",
        "select x in a; do ls; done",
        "for ((i = 0; i < 3; i++)); do ls; done",
        "for 1 in a; do ls; done",
        "for x on a; do ls; done",
        "ls & ;; ls",
        "echo a\x00b",
    ],
)
def test_req_002_constructs_the_analyser_does_not_model(tmp_path: Path, command: str) -> None:
    """A command the analyser cannot split with confidence is unparsed (BR5.2, REQ-002.1)."""
    with pytest.raises(UnparsedCommandError):
        run(command, tmp_path)


def test_req_002_size_limit(tmp_path: Path) -> None:
    """A command over 64 KiB is unparsed, so analysis time stays bounded (REQ-005.3)."""
    run("echo " + "a" * (64 * 1024 - 5), tmp_path)
    with pytest.raises(UnparsedCommandError, match="too long"):
        run("echo " + "a" * (64 * 1024 - 4), tmp_path)


def test_req_002_nesting_limit(tmp_path: Path) -> None:
    """Nesting deeper than five levels is unparsed (BR5.2)."""
    five = "echo " + "$(echo " * 5 + "x" + ")" * 5
    assert len(run(five, tmp_path)) == 6
    with pytest.raises(UnparsedCommandError, match="nested"):
        run("echo " + "$(echo " * 6 + "x" + ")" * 6, tmp_path)
    nested_shells = "bash -c 'bash -c \"bash -c ls\"'"
    run(nested_shells, tmp_path, limits=GuardLimits(max_nesting=3))
    with pytest.raises(UnparsedCommandError):
        run(nested_shells, tmp_path, limits=GuardLimits(max_nesting=2))


def test_req_002_brace_expansion_limit(tmp_path: Path) -> None:
    run("echo {1..64}", tmp_path)
    with pytest.raises(UnparsedCommandError, match="brace"):
        run("echo {1..65}", tmp_path)
    with pytest.raises(UnparsedCommandError, match="brace"):
        run("echo {a,b}{a,b}{a,b}{a,b}{a,b}{a,b}{a,b}", tmp_path)


def test_req_002_variable_expansion_limit(tmp_path: Path) -> None:
    words = " ".join(f"v{index}" for index in range(9))
    with pytest.raises(UnparsedCommandError, match="expansions"):
        run(f"for a in {words}; do for b in {words}; do echo $a$b; done; done", tmp_path)


def test_req_002_segment_limit(tmp_path: Path) -> None:
    run("; ".join(["true"] * (MAX_SEGMENTS - 1)), tmp_path)
    with pytest.raises(UnparsedCommandError, match="too many"):
        run("; ".join(["true"] * (MAX_SEGMENTS + 1)), tmp_path)


def test_req_002_walk_yields_nested_segments_after_their_parent(tmp_path: Path) -> None:
    top = analyse(
        "bash -c 'ls; sh -c pwd'", cwd=str(tmp_path), home="/home/example", env={}, limits=LIMITS
    )
    assert [segment.executable for segment in walk(top)] == ["bash", "ls", "sh", "pwd"]


def test_req_002_shell_given_a_script_file_is_one_segment(tmp_path: Path) -> None:
    """A script file's content is not read; the segment names the file (SD-4)."""
    found = run("bash -x script.sh arg; sh < other.sh", tmp_path)
    assert [segment.executable for segment in found] == ["bash", "sh"]
    assert values(found[0]) == [("-x",), ("script.sh",), ("arg",)]
    assert found[1].redirections[0].target is not None


def test_req_002_unknown_words_in_a_shell_script_are_unparsed(tmp_path: Path) -> None:
    """A script fed to a shell must be known in full (BR5.2)."""
    with pytest.raises(UnparsedCommandError):
        run("bash <<EOF\n$X\nEOF", tmp_path)
    with pytest.raises(UnparsedCommandError):
        run("xargs $OPTS rm", tmp_path)
    with pytest.raises(UnparsedCommandError):
        run("bash $X -c ls", tmp_path)


def test_req_002_plain_path_assignment_changes_lookup(tmp_path: Path) -> None:
    assert run("PATH=/tmp; cat x", tmp_path)[-1].path_changed
    assert not run("P=/tmp; cat x", tmp_path)[-1].path_changed


def test_req_002_wrapper_alone_is_a_segment(tmp_path: Path) -> None:
    segment = only("nohup", tmp_path)
    assert segment.executable == "nohup"
    assert segment.args == ()


def test_req_002_cd_alone_goes_home(tmp_path: Path) -> None:
    found = run("cd; ls", tmp_path, home=tmp_path / "home")
    assert str(tmp_path / "home") in found[-1].cwds
