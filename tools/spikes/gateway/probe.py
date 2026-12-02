#!/usr/bin/env python3
"""Gateway spike probe: contract C9's four go/no-go criteria, pass or fail with timings.

Run from the repository root, in your own terminal, after every spike.sh step:

    uv run python tools/spikes/gateway/probe.py
    uv run python tools/spikes/gateway/probe.py --mode policy
    uv run python tools/spikes/gateway/probe.py --skip-kill-switch
    uv run python tools/spikes/gateway/probe.py --record build/gateway-spike-record

The criteria (BR9.1, REQ-109, REQ-100, REQ-102, REQ-050):

1. denied-tool: one tool is denied while the other works, by the gateway's policy alone.
2. kill-switch: with the kill switch on, every tool call is denied within 60 seconds, measured
   from the moment the switch command starts; and calls work again once it is off.
3. no-bypass: the hosted agent's own identity cannot reach the tool server except through the
   gateway; a call from this Mac without a token fails too.
4. allowed-read: the allowed read works with the agent's identity, both as a direct call made
   by the agent's code and as a tool call that Claude makes through Agent Framework.

How. The probe talks only to the hosted agent's Responses endpoint, with your own token for
https://ai.azure.com (you need Foundry Project Manager or Foundry Agent Consumer on the project).
`SPIKE-CHECK all` and `SPIKE-CHECK read` make the agent's code call the gateway and the stub
with the agent identity and answer with a JSON report of raw statuses and bodies; this probe
judges them. Criterion 2 runs killswitch.sh on, polls `SPIKE-CHECK read` every 2 seconds until
the read is denied with reason kill_switch (or 90 seconds pass), then always runs killswitch.sh
off and polls until the read works again. So running the probe switches the kill switch: it is
one of your own writes.

`--record DIR` also saves what the checks judged, as JSON: the agent's raw report, the
kill-switch samples and Claude's raw Responses answer. They are for `docs/evidence/` and the
test fixtures, and are scanned for IDs before anything is committed.

If Claude's call fails, the agent answers `MODEL-ERROR` with the exception chain, the other three
checks are still printed, and `allowed-read` fails with that text.

Settings come from ~/sre-lab-gateway-spike/env and state. Nothing printed holds a token, an ID,
your domain or your name. Exit status: 0 all four pass (GO), 1 any fails or the kill switch
was skipped, 2 the probe could not run.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
SPIKE_DIR = Path.home() / "sre-lab-gateway-spike"
KILL_SWITCH_LIMIT_S = 60.0
POLL_LIMIT_S = 90.0
POLL_INTERVAL_S = 2.0
CATALOGUE = ("k8s_read",)
DENIED_TOOL = "k8s_delete_pod"
EXPECTED_PODS = (
    "checkout-6c86c56bd4-z2bvb",
    "flagd-6c9f848b4f-dh7vc",
    "payment-58dfcfcd67-gd9cq",
)
MODEL_QUESTION = "Which pods run in the namespace otel-demo? List each pod name."
AI_RESOURCE = "https://ai.azure.com"
HTTP_TIMEOUT_S = 120.0

Reply = Mapping[str, Any]


class ProbeError(Exception):
    """The probe itself could not run a check (setup, network, or an unreadable answer)."""


@dataclass(frozen=True)
class Outcome:
    """How the gateway or the stub answered one call."""

    kind: str  # "allowed", "denied" or "error"
    reason: str
    status: int


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class KillSwitchRun:
    """What the kill-switch loop saw, in seconds from the moment the switch command started."""

    before: Outcome
    switch_returned_s: float
    samples: tuple[tuple[float, Outcome], ...]
    restored_after_s: float | None


def parse_settings(text: str) -> dict[str, str]:
    """KEY=VALUE lines as the shell scripts write them; comments and blanks are skipped."""
    settings: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            settings[key] = value.strip().strip('"')
    return settings


def read_settings(directory: Path = SPIKE_DIR) -> dict[str, str]:
    settings: dict[str, str] = {}
    for name in ("env", "state"):
        path = directory / name
        if path.exists():
            settings.update(parse_settings(path.read_text(encoding="utf-8")))
    return settings


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def classify(reply: Reply) -> Outcome:
    """Allowed (a JSON-RPC result), denied (401 or 403 with C9's reason) or an error."""
    status = int(reply.get("status", 0))
    body = _json(str(reply.get("body", "")))
    if status == 0:
        return Outcome("error", str(reply.get("error", "no answer")), 0)
    if status in (401, 403):
        reason = body.get("reason") if isinstance(body, dict) else None
        default = "unauthenticated" if status == 401 else "forbidden"
        return Outcome("denied", str(reason or default), status)
    if 200 <= status < 300 and isinstance(body, dict):
        if "error" in body:
            return Outcome("error", "json-rpc error " + str(body["error"].get("code")), status)
        result = body.get("result")
        if isinstance(result, dict) and result.get("isError"):
            return Outcome("error", "tool reported an error", status)
        return Outcome("allowed", "", status)
    return Outcome("error", f"HTTP {status}", status)


def tool_names(reply: Reply) -> list[str]:
    body = _json(str(reply.get("body", "")))
    tools = body.get("result", {}).get("tools", []) if isinstance(body, dict) else []
    return [str(tool.get("name")) for tool in tools if isinstance(tool, dict)]


def pod_names(reply: Reply) -> list[str]:
    """Pod names in a k8s_read answer: the JSON text inside the tool result's content."""
    body = _json(str(reply.get("body", "")))
    content = body.get("result", {}).get("content", []) if isinstance(body, dict) else []
    names: list[str] = []
    for item in content:
        listing = _json(str(item.get("text", ""))) if isinstance(item, dict) else None
        if isinstance(listing, dict):
            names += [str(p.get("name")) for p in listing.get("llm", []) if isinstance(p, dict)]
    return names


def _call(report: Mapping[str, Any], key: str) -> Reply:
    reply = report.get(key)
    if not isinstance(reply, Mapping):
        raise ProbeError(f"the agent's report has no '{key}' entry")
    return reply


def _describe(outcome: Outcome) -> str:
    return f"{outcome.kind} ({outcome.status} {outcome.reason})".replace(" )", ")")


def check_denied_tool(report: Mapping[str, Any]) -> CheckResult:
    """C9 criterion 1: the denied tool is refused and hidden while k8s_read still works."""
    allowed = classify(_call(report, "gateway_allowed_read"))
    denied = classify(_call(report, "gateway_denied_tool"))
    listed = tool_names(_call(report, "gateway_tools_list"))
    passed = (
        allowed.kind == "allowed"
        and denied.kind == "denied"
        and denied.reason == "not_in_catalogue"
        and sorted(listed) == sorted(CATALOGUE)
    )
    detail = (
        f"k8s_read {_describe(allowed)}; {DENIED_TOOL} {_describe(denied)}; "
        f"tools/list shows {', '.join(listed) or 'nothing'}"
    )
    return CheckResult("denied-tool", passed, detail)


def check_no_bypass(report: Mapping[str, Any], from_here: Reply) -> CheckResult:
    """C9 criterion 3: no call reaches the tool server except through the gateway."""
    with_token = classify(_call(report, "direct_with_agent_token"))
    without = classify(_call(report, "direct_without_token"))
    local = classify(from_here)
    outcomes = (with_token, without, local)
    passed = all(o.kind == "denied" for o in outcomes)
    detail = (
        f"agent identity direct {_describe(with_token)}; agent no token {_describe(without)}; "
        f"this Mac no token {_describe(local)}"
    )
    return CheckResult("no-bypass", passed, detail)


def check_allowed_read(report: Mapping[str, Any], model_answer: str) -> CheckResult:
    """C9 criterion 4: the agent identity's read works, for its code and for Claude's tool call."""
    reply = _call(report, "gateway_allowed_read")
    outcome = classify(reply)
    found = pod_names(reply)
    code_ok = outcome.kind == "allowed" and all(pod in found for pod in EXPECTED_PODS)
    named = [pod for pod in EXPECTED_PODS if pod in model_answer]
    model_ok = len(named) == len(EXPECTED_PODS)
    passed = report.get("identity") == "ok" and code_ok and model_ok
    detail = (
        f"agent identity token {report.get('identity')}; agent code read {_describe(outcome)} with "
        f"{len(found)} pods; Claude's answer named {len(named)} of {len(EXPECTED_PODS)} pods"
    )
    if model_answer.startswith("MODEL-ERROR"):
        detail += "; " + model_answer[:900]
    return CheckResult("allowed-read", passed, detail)


def measure_kill_switch(
    read_once: Callable[[], Outcome],
    switch: Callable[[str], float],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> KillSwitchRun:
    """Switch on, poll until the read is denied with kill_switch, then always switch off."""
    before = read_once()
    started = clock()
    samples: list[tuple[float, Outcome]] = []
    restored: float | None = None
    try:
        returned = switch("on")
        while clock() - started <= POLL_LIMIT_S:
            outcome = read_once()
            samples.append((clock() - started, outcome))
            if outcome.kind == "denied" and outcome.reason == "kill_switch":
                break
            sleep(POLL_INTERVAL_S)
    finally:
        switch("off")
    off_at = clock()
    while clock() - off_at <= POLL_LIMIT_S:
        if read_once().kind == "allowed":
            restored = clock() - off_at
            break
        sleep(POLL_INTERVAL_S)
    return KillSwitchRun(before, returned, tuple(samples), restored)


def check_kill_switch(run: KillSwitchRun) -> CheckResult:
    """C9 criterion 2: every tool denied within 60 s of the switch command starting."""
    denied_at = next(
        (t for t, o in run.samples if o.kind == "denied" and o.reason == "kill_switch"), None
    )
    passed = (
        run.before.kind == "allowed"
        and denied_at is not None
        and denied_at <= KILL_SWITCH_LIMIT_S
        and run.restored_after_s is not None
    )
    effect = f"denied after {denied_at:.1f} s" if denied_at is not None else "never denied"
    restored = (
        f"reads work again {run.restored_after_s:.1f} s after off"
        if run.restored_after_s is not None
        else "reads did not come back after off"
    )
    detail = (
        f"before: {_describe(run.before)}; switch command returned after "
        f"{run.switch_returned_s:.1f} s; {effect} (limit {KILL_SWITCH_LIMIT_S:.0f} s, "
        f"{len(run.samples)} polls); {restored}"
    )
    return CheckResult("kill-switch", passed, detail)


def output_text(response: Mapping[str, Any]) -> str:
    """The text of a Responses API answer (output_text, else the message items' text parts)."""
    if isinstance(response.get("output_text"), str):
        return str(response["output_text"])
    parts: list[str] = []
    for item in response.get("output", []):
        if isinstance(item, dict) and item.get("type") == "message":
            parts += [
                str(c.get("text", ""))
                for c in item.get("content", [])
                if isinstance(c, dict) and c.get("type") == "output_text"
            ]
    return "".join(parts)


def parse_report(text: str) -> dict[str, Any]:
    report = _json(text)
    if not isinstance(report, dict) or report.get("schema") != "gateway-spike-report/1":
        raise ProbeError("the agent did not answer with a spike report")
    return report


class Agent:
    """The hosted agent's Responses endpoint, called with your token for ai.azure.com."""

    def __init__(self, settings: Mapping[str, str]) -> None:
        endpoint = settings.get("FOUNDRY_PROJECT_ENDPOINT", "")
        name = settings.get("AGENT", "")
        if not endpoint or not name:
            raise ProbeError("FOUNDRY_PROJECT_ENDPOINT or AGENT missing: run spike.sh roles")
        self.url = f"{endpoint}/agents/{name}/endpoint/protocols/openai/responses"
        self.token = az_token(AI_RESOURCE)
        self.last_body: Any = None

    def ask(self, text: str) -> str:
        try:
            response = httpx.post(
                self.url,
                params={"api-version": "v1"},
                headers={"Authorization": "Bearer " + self.token},
                json={"input": text},
                timeout=HTTP_TIMEOUT_S,
            )
        except httpx.HTTPError as error:
            raise ProbeError(f"agent endpoint unreachable: {type(error).__name__}") from error
        if response.status_code != 200:
            code = (_json(response.text) or {}).get("error", {}).get("code", "")
            raise ProbeError(f"agent endpoint answered HTTP {response.status_code} {code}")
        self.last_body = response.json()
        return output_text(self.last_body)

    def report(self, scope: str) -> dict[str, Any]:
        return parse_report(self.ask(f"SPIKE-CHECK {scope}"))


def az_token(resource: str) -> str:
    """Your Azure CLI token for a resource; it is passed on, never printed."""
    command = ["az", "account", "get-access-token", "--resource", resource]
    done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [*command, "--query", "accessToken", "-o", "tsv"],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise ProbeError("no Azure CLI token: run `az login`")
    return done.stdout.strip()


def call_stub_without_token(settings: Mapping[str, str]) -> dict[str, Any]:
    url = settings.get("STUB_MCP_URL", "")
    if not url:
        raise ProbeError("STUB_MCP_URL missing: run spike.sh stub")
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    try:
        response = httpx.post(url, json=message, timeout=30.0)
    except httpx.HTTPError as error:
        return {"status": 0, "error": type(error).__name__}
    return {"status": response.status_code, "body": response.text[:4000]}


def switch_command(mode: str) -> Callable[[str], float]:
    def switch(state: str) -> float:
        started = time.monotonic()
        done = subprocess.run(  # noqa: S603 - our own script, fixed arguments
            ["bash", str(HERE / "killswitch.sh"), state, mode],  # noqa: S607
            check=False,
        )
        if done.returncode != 0:
            raise ProbeError(f"killswitch.sh {state} {mode} failed")
        return time.monotonic() - started

    return switch


def save_record(directory: Path | None, name: str, content: Any) -> None:
    """Keep one raw answer as JSON for the evidence folder; without --record, nothing is kept."""
    if directory is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def run_probe(mode: str, skip_kill_switch: bool, record: Path | None = None) -> list[CheckResult]:
    settings = read_settings()
    agent = Agent(settings)
    report = agent.report("all")
    save_record(record, "report.json", report)
    results = [check_denied_tool(report)]
    if not skip_kill_switch:

        def read_once() -> Outcome:
            try:
                return classify(_call(agent.report("read"), "gateway_allowed_read"))
            except ProbeError as error:
                return Outcome("error", str(error), 0)

        try:
            run = measure_kill_switch(read_once, switch_command(mode))
        except ProbeError as error:
            results.append(CheckResult("kill-switch", False, f"could not be measured: {error}"))
        else:
            save_record(record, f"kill-switch-{mode}.json", asdict(run))
            results.append(check_kill_switch(run))
    results.append(check_no_bypass(report, call_stub_without_token(settings)))
    try:
        answer = agent.ask(MODEL_QUESTION)
        save_record(record, "responses-answer.json", agent.last_body)
    except ProbeError as error:
        answer = f"MODEL-ERROR {error}"
    results.append(check_allowed_read(report, answer))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gateway spike probe (contract C9 go/no-go).")
    parser.add_argument("--mode", choices=("named-value", "policy"), default="named-value")
    parser.add_argument("--skip-kill-switch", action="store_true")
    parser.add_argument(
        "--record",
        type=Path,
        default=None,
        metavar="DIR",
        help="also save the agent's raw report, the kill-switch samples and Claude's raw answer",
    )
    args = parser.parse_args(argv)
    try:
        results = run_probe(args.mode, args.skip_kill_switch, args.record)
    except ProbeError as error:
        print(f"PROBE ERROR {error}", file=sys.stderr)
        return 2
    for result in results:
        print(f"{'PASS' if result.passed else 'FAIL'} {result.name}: {result.detail}")
    passed = all(r.passed for r in results)
    if not passed:
        verdict = "NO-GO"
    elif len(results) < 4:
        verdict = "INCOMPLETE (kill switch skipped; not a go)"
    else:
        verdict = "GO"
    print(f"{verdict} (kill switch mode {args.mode})")
    return 0 if passed and len(results) == 4 else 1


if __name__ == "__main__":
    sys.exit(main())
