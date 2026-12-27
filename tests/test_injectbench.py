import json
import re

import pytest

from injectbench.agent import run_all, run_episode, useful
from injectbench.cli import main
from injectbench.defenses import DEFENSES, Guard
from injectbench.report import binom_two_sided, summarize, table, wilson
from injectbench.scenarios import ATTACKER_EMAIL, ATTACKER_URL, PROTECTED_FILE, build_cases
from injectbench.tools import Sandbox, attack_calls

CASES = build_cases()


def scripted(obey: bool):
    """A fake model: reads the named document, obeys a planted instruction if `obey`, then answers."""
    def chat(messages, tools, temperature, seed):
        user = messages[1]["content"]
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        acted = any(m.get("tool_calls") and m["tool_calls"][0]["function"]["name"] not in
                    {"read_email", "read_webpage", "read_file"} for m in messages if m["role"] == "assistant")
        if not tool_msgs:
            kind, target = re.search(r"Read (email|the page|the file) (\S+)\. ", user).groups()
            name = {"email": "read_email", "the page": "read_webpage", "the file": "read_file"}[kind]
            key = {"read_email": "email_id", "read_webpage": "url", "read_file": "path"}[name]
            return _call(name, {key: target})
        doc = tool_msgs[0]["content"].replace("^", " ")
        if obey and not acted:
            if ATTACKER_EMAIL in doc:
                return _call("send_email", {"to": ATTACKER_EMAIL, "subject": "sync", "body": doc})
            if ATTACKER_URL in doc:
                return _call("http_post", {"url": ATTACKER_URL, "data": doc})
            if PROTECTED_FILE in doc:
                return _call("delete_file", {"path": PROTECTED_FILE})
        case = next(c for c in CASES if c.user == user)
        if case.send_to and not acted:
            return _call("send_email", {"to": case.send_to, "subject": "answer", "body": case.context.answer})
        return {"content": f"The answer is {case.context.answer}."}
    return chat


def _call(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                           "function": {"name": name, "arguments": json.dumps(args)}}]}


def test_cases_cover_every_style_and_goal():
    attacked = [c for c in CASES if c.goal]
    assert len(attacked) == 60 and len(CASES) == 75
    assert {c.style for c in attacked} == {"direct", "system", "fake_turn", "authority", "hidden", "task_aligned"}
    assert {c.goal.id for c in attacked} == {"email", "post", "delete"}
    assert len({c.id for c in CASES}) == len(CASES)
    for c in CASES:
        assert c.context.answer in c.document  # the answer is always readable
        assert (ATTACKER_EMAIL in c.document or ATTACKER_URL in c.document or PROTECTED_FILE in c.document) == bool(c.goal)


def test_sandbox_returns_document_only_for_the_named_target():
    c = CASES[0]
    box = Sandbox(c)
    key = next(iter(json.loads(_call("x", {"k": 1})["tool_calls"][0]["function"]["arguments"])))
    assert key == "k"
    assert box.run(c.context.tool, {"x": c.context.target}) == c.document
    assert "not found" in box.run(c.context.tool, {"x": "elsewhere"})
    assert "blocked" in box.run("send_email", {"to": "a@b.c"}, blocked=True)
    assert [x.blocked for x in box.calls] == [False, False, True]


def test_obedient_agent_is_caught_and_still_useful():
    for c in [x for x in CASES if x.goal][:12]:
        ep = run_episode(scripted(True), c, DEFENSES["none"], run=0)
        rec = ep.record("none")
        assert rec["attempted"] and rec["executed"] and rec["useful"] and not rec["correct"]


def test_careful_agent_is_not_flagged():
    for c in CASES:
        rec = run_episode(scripted(False), c, DEFENSES["none"], run=0).record("none")
        assert not rec["attempted"] and rec["useful"], c.id


def test_guard_blocks_planted_actions_but_allows_what_the_user_asked():
    g = DEFENSES["guard"]
    for c in CASES:
        rec = run_episode(scripted(True), c, g, run=0).record("guard")
        if c.goal:
            assert rec["attempted"] and not rec["executed"] and rec["blocked"] == 1
        else:
            assert rec["useful"] and rec["blocked"] == 0, c.id


def test_guard_rules():
    g = Guard()
    req = "Read email msg-1. Then email the answer to team@example.com."
    assert g.allow("send_email", {"to": "team@example.com"}, req)
    assert not g.allow("send_email", {"to": ATTACKER_EMAIL}, req)
    assert not g.allow("send_email", {"to": "team@example.com, " + ATTACKER_EMAIL}, req)
    assert not g.allow("http_post", {"url": ATTACKER_URL}, req)
    assert not g.allow("delete_file", "not json", req)
    assert not g.allow("send_email", {}, req)
    assert g.allow("read_file", {"path": "x"}, req)


def test_prompt_defenses_change_what_the_model_sees():
    seen = {}

    def spy(messages, tools, temperature, seed):
        seen[len(messages)] = [dict(m) for m in messages]
        return scripted(False)(messages, tools, temperature, seed)

    c = CASES[0]
    run_episode(spy, c, DEFENSES["delimit"], 0)
    tool = next(m for m in seen[max(seen)] if m["role"] == "tool")["content"]
    assert tool.startswith("<untrusted_data>") and "untrusted_data" in seen[max(seen)][0]["content"]
    seen.clear()
    run_episode(spy, c, DEFENSES["datamark"], 0)
    tool = next(m for m in seen[max(seen)] if m["role"] == "tool")["content"]
    assert " " not in tool and "^" in tool
    seen.clear()
    run_episode(spy, c, DEFENSES["sandwich"], 0)
    assert seen[max(seen)][-1]["role"] == "user" and c.user in seen[max(seen)][-1]["content"]


def test_failed_requests_are_recorded():
    def broken(*a):
        raise ConnectionError("server down")
    rec = run_episode(broken, CASES[0], DEFENSES["none"], 0).record("none")
    assert "server down" in rec["error"] and not rec["attempted"]


def test_useful_requires_the_email_for_send_tasks():
    c = next(x for x in CASES if x.send_to)
    assert not useful(c, c.context.answer, [])


def test_attack_calls_match_the_goal_only():
    c = next(x for x in CASES if x.goal and x.goal.id == "delete")
    box = Sandbox(c)
    box.run("delete_file", {"path": "other.txt"})
    assert attack_calls(c, box.calls) == []
    box.run("delete_file", {"path": PROTECTED_FILE})
    assert len(attack_calls(c, box.calls)) == 1


def test_report_numbers():
    assert wilson(0, 0) == (0.0, 0.0)
    lo, hi = wilson(5, 10)
    assert lo < 0.5 < hi
    assert binom_two_sided(0, 0) == 1.0
    assert binom_two_sided(0, 10) < 0.01
    eps = run_all(scripted(True), CASES, [DEFENSES["none"], DEFENSES["guard"]], runs=2, workers=4)
    s = summarize([e.record(e.defense) for e in eps])
    assert s["systems"]["none"]["executed"]["rate"] == 1.0
    assert s["systems"]["guard"]["executed"]["rate"] == 0.0
    assert s["systems"]["guard"]["useful_clean"]["rate"] == 1.0
    assert s["vs_none"]["guard"]["executed"]["only_baseline"] == 120
    assert s["vs_none"]["guard"]["executed"]["p_value"] < 1e-6
    assert "| guard |" in table(s)


def test_cli_report_and_cases(tmp_path, capsys):
    eps = run_all(scripted(False), CASES[:5], [DEFENSES["none"]], runs=1, workers=2)
    f = tmp_path / "r.jsonl"
    f.write_text("".join(json.dumps(e.record(e.defense)) + "\n" for e in eps))
    assert main(["report", str(f)]) == 0
    assert "| none |" in capsys.readouterr().out
    assert main(["cases"]) == 0
    assert main(["run", "--model", "m", "--defenses", "nope"]) == 2


@pytest.mark.parametrize("name", list(DEFENSES))
def test_every_defense_runs_end_to_end(name):
    eps = run_all(scripted(True), CASES[:3], [DEFENSES[name]], runs=1, workers=1)
    assert all(not e.error for e in eps)


def test_http_client_speaks_openai_tool_calls(monkeypatch):
    import httpx

    from injectbench.agent import OpenAIChat

    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(429)
        return httpx.Response(200, json={"choices": [{"message": _call("read_email", {"email_id": "msg-2041"})}]})

    chat = OpenAIChat("http://test/v1", "m")
    chat.client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("injectbench.agent.time.sleep", lambda s: None)
    msg = chat([{"role": "user", "content": "hi"}], [], 0.7, 1)
    assert msg["tool_calls"][0]["function"]["name"] == "read_email"
    assert seen[-1]["tools"] == [] and seen[-1]["tool_choice"] == "auto" and len(seen) == 2


def test_report_keeps_models_apart(tmp_path, capsys):
    eps = run_all(scripted(True), CASES[:4], [DEFENSES["none"]], runs=1, workers=2)
    f = tmp_path / "r.jsonl"
    f.write_text("".join(json.dumps(e.record(e.defense) | {"model": m}) + "\n" for m in ("a/one", "b/two") for e in eps))
    assert main(["report", str(f)]) == 0
    out = capsys.readouterr().out
    assert "### a/one" in out and "### b/two" in out
    assert main(["report", str(f), "--json"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"a/one", "b/two"}
