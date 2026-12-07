"""Tests for bin/claude_state.py and bin/claude-mcp against a made-up home folder.

    /usr/bin/python3 tests/state_test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="claude-state-test.")
HOME = os.path.join(TMP, "home")
DOOR = os.path.join(TMP, "door")
os.environ["CLAUDE_STATE_HOME"] = HOME
os.environ["CLAUDE_STATE_DOOR"] = DOOR
sys.path.insert(0, os.path.join(ROOT, "bin"))
import claude_state as cs  # noqa: E402

APP = os.path.join(HOME, "Library", "Application Support", "Claude", "claude-code-sessions", "org", "acct")
PROJ = os.path.join(HOME, ".claude", "projects", "-work")
NOW = time.time()


def iso(ago_sec):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - ago_sec))


def assistant(ago, text=None, tools=(), stop="end_turn", error=None):
    content = ([{"type": "text", "text": text}] if text else []) + \
        [{"type": "tool_use", "id": "t%s%d" % (name, i), "name": name, "input": inp} for i, (name, inp) in enumerate(tools)]
    rec = {"type": "assistant", "timestamp": iso(ago), "cwd": "/work", "uuid": "u%d" % ago,
           "message": {"role": "assistant", "content": content, "stop_reason": "tool_use" if tools else stop}}
    if error:
        rec.update(isApiErrorMessage=True, apiError=error, apiErrorStatus=429)
        rec["message"]["model"] = "<synthetic>"
    return rec


def human(ago, text, reminder=True):
    blocks = ([{"type": "text", "text": "<system-reminder>note</system-reminder>"}] if reminder else []) + \
        [{"type": "text", "text": text}]
    return {"type": "user", "timestamp": iso(ago), "message": {"role": "user", "content": blocks}}


def result(ago, tool_id):
    return {"type": "user", "timestamp": iso(ago),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}


def api(ago):
    return {"type": "api-request", "timestamp": iso(ago)}


def ended(ago):
    return {"type": "system", "subtype": "stop_hook_summary", "timestamp": iso(ago)}


def make(name, records, last_activity_ago=60, **rec_fields):
    """One app session record plus its transcript."""
    cli = "cli-" + name
    rec = {"sessionId": "local_" + name, "cliSessionId": cli, "title": name, "cwd": rec_fields.pop("cwd", "/work"),
           "lastActivityAt": int((NOW - last_activity_ago) * 1000), "isArchived": False}
    rec.update(rec_fields)
    with open(os.path.join(APP, "local_%s.json" % name), "w") as f:
        json.dump(rec, f)
    with open(os.path.join(PROJ, cli + ".jsonl"), "w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")
    return cli


def by_title(snap):
    return {v["title"]: v for v in snap["sessions"]}


FAKE_DOOR = r'''#!/usr/bin/python3
import json, os, sys
args = sys.argv[1:]
body = sys.stdin.read() if args and args[-1] == "-" else ""
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(root, "asks.log"), "a") as f:
    f.write(json.dumps({"args": args, "body": body}) + "\n")
if "--where" in args and args[args.index("--where") + 1].startswith("/refuse"):
    sys.stderr.write("door: /refuse belongs to Codex; Claude workers do not work there.\n")
    sys.exit(2)
rid = "20261112T999999Z-fake"
with open(os.path.join(root, "state", rid + ".json"), "w") as f:
    json.dump({"id": rid, "state": "done", "task": "T9", "title": body[:90]}, f)
with open(os.path.join(root, "results", rid + ".md"), "w") as f:
    f.write("state: done\n# Fake answer\n")
print(rid)
'''


def setUpModule():
    build_fixture()


def build_fixture():
    if True:
        for d in (APP, PROJ, os.path.join(DOOR, "state"), os.path.join(DOOR, "results")):
            os.makedirs(d, exist_ok=True)
        wrap = ("mcp__ccd_turn__wrap_up", {"recap": "Built the thing.", "ask": "Merge it?", "blocked": True})
        make("working", [human(30, "go"), api(10)])
        make("asking", [human(400, "do it"), assistant(300, None, [wrap]), result(299, "tmcp__ccd_turn__wrap_up0"),
                        assistant(298, "Done, waiting."), ended(297)])
        make("answered", [assistant(600, None, [wrap]), result(599, "tmcp__ccd_turn__wrap_up0"),
                          assistant(598, "Done."), ended(597), human(100, "yes merge"), assistant(90, "Merged."),
                          ended(89)])
        make("broke", [assistant(900, "Working on it."), human(120, "status?"), api(119),
                       assistant(118, "You're out of usage credits.", error="model_requires_usage_credits")])
        make("retrying", [assistant(900, "Working on it."), api(200),
                          assistant(199, "You're out of usage credits.", error="model_requires_usage_credits"),
                          result(6, "x"), api(5)])
        make("fixed", [api(300), assistant(299, "Out of usage.", error="model_requires_usage_credits"),
                       human(100, "switched model"), api(99), assistant(60, "Back at it."), ended(59)])
        make("frozen", [human(2000, "run the build"), assistant(1900, None, [("Bash", {"command": "make"})])])
        make("finished", [assistant(100, "All done."), ended(99)], lastAssistantUuid="u100",
             postTurnSummary={"status_category": "completed", "status_detail": "shipped v2", "needs_action": ""},
             postTurnSummaryFor="u100")
        make("stale-summary", [assistant(100, "Newer words."), ended(99)], lastAssistantUuid="u100",
             postTurnSummary={"status_category": "blocked", "status_detail": "old", "needs_action": "old ask"},
             postTurnSummaryFor="u-older")
        make("secret", [assistant(100, "Key is sk-abcdefghijklmnopqrstuvwxyz123456 and commit "
                                       "0123456789abcdef0123456789abcdef01234567."), ended(99)])
        make("work-thing", [api(5)], cwd=os.path.join(HOME, "wrk", "client"))
        make("archived", [api(5)], isArchived=True)
        make("old", [assistant(4 * 86400, "Long ago."), ended(4 * 86400)], last_activity_ago=4 * 86400)
        make("old-question", [assistant(3 * 86400, "Which one?"), ended(3 * 86400)], last_activity_ago=3 * 86400,
             lastAssistantUuid="u259200", postTurnSummaryFor="u259200",
             postTurnSummary={"status_category": "blocked", "status_detail": "needs a pick", "needs_action": "pick A or B"})
        cli = make("with-agents", [assistant(1200, "Started two agents."), ended(1199)])
        sub = os.path.join(PROJ, cli, "subagents")
        os.makedirs(sub)
        with open(os.path.join(sub, "agent-a1.jsonl"), "w") as f:
            f.write(json.dumps(api(3)) + "\n")
        with open(os.path.join(sub, "agent-a1.meta.json"), "w") as f:
            json.dump({"description": "Build the release", "model": "opus"}, f)
        # bookkeeping lines appended to an idle transcript must not make it look busy
        p = os.path.join(PROJ, make("bookkeeping", [assistant(3000, "Old answer."), ended(2999)]) + ".jsonl")
        with open(p, "a") as f:
            f.write(json.dumps({"type": "last-prompt", "timestamp": iso(1)}) + "\n")
        # a terminal run with no app record
        with open(os.path.join(PROJ, "headless-1.jsonl"), "w") as f:
            for r in (human(50, "summarise the logs", reminder=False), assistant(40, "Logs are clean."), ended(39)):
                f.write(json.dumps(r) + "\n")
        # door request files
        st = {"id": "20261112T000000Z-q", "state": "done", "kind": "question", "from": "dot", "cwd": "/work",
              "title": "Is it merged?", "task": "T1", "created": iso(600), "session_id": "door-sess"}
        with open(os.path.join(DOOR, "state", st["id"] + ".json"), "w") as f:
            json.dump(st, f)
        with open(os.path.join(DOOR, "results", st["id"] + ".md"), "w") as f:
            f.write("state: done\n# Yes, merged at abc123\n\n## Evidence\ntoken ghp_abcdefghijklmnopqrstuvwxyz0123\n")
        # a stand-in for bin/door, so claude_ask can be tested without starting real workers
        os.makedirs(os.path.join(DOOR, "bin"), exist_ok=True)
        with open(os.path.join(DOOR, "bin", "door"), "w") as f:
            f.write(FAKE_DOOR)


class StateRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = cs.snapshot(24)
        cls.s = by_title(cls.snap)

    def test_turn_under_way_is_working(self):
        self.assertEqual(self.s["working"]["state"], "working")

    def test_question_at_end_of_turn_waits_on_human(self):
        v = self.s["asking"]
        self.assertEqual(v["state"], "waiting_on_human")
        self.assertEqual(v["needs_from_human"], "Merge it?")
        self.assertEqual(v["summary"], "Built the thing.")

    def test_question_answered_since_is_not_waiting(self):
        self.assertEqual(self.s["answered"]["state"], "idle")
        self.assertEqual(self.s["answered"]["needs_from_human"], "")

    def test_out_of_usage_is_stopped(self):
        v = self.s["broke"]
        self.assertEqual(v["state"], "stopped")
        self.assertTrue(v["out_of_usage"])
        self.assertIn("out of usage", v["error"])
        self.assertEqual(v["summary"], "Working on it.")  # the error is not passed off as the summary

    def test_fresh_attempt_after_error_still_stopped(self):
        self.assertEqual(self.s["retrying"]["state"], "stopped")

    def test_real_reply_after_error_recovers(self):
        v = self.s["fixed"]
        self.assertNotEqual(v["state"], "stopped")
        self.assertEqual(v["error"], "")

    def test_silent_mid_turn_is_stuck(self):
        v = self.s["frozen"]
        self.assertEqual(v["state"], "stuck")
        self.assertIn("Bash", v["stuck_on"])

    def test_fresh_app_summary_used(self):
        self.assertEqual(self.s["finished"]["state"], "done")
        self.assertEqual(self.s["finished"]["summary"], "shipped v2")

    def test_stale_app_summary_ignored(self):
        v = self.s["stale-summary"]
        self.assertEqual(v["state"], "idle")
        self.assertEqual(v["needs_from_human"], "")
        self.assertEqual(v["summary"], "Newer words.")

    def test_more_secret_shapes_hidden(self):
        for text in ("RESEND_API_KEY=re_abc123def456ghi789jkl012", "sk_live_abcdefghijklmnop",
                     "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijkl123",
                     "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU\n-----END OPENSSH PRIVATE KEY-----"):
            self.assertEqual(cs.clean(text), "[hidden]", text)
        for text in ("the key: the door is open", "door id 20261112T041514Z-build-the-current-wodforge-prototype"):
            self.assertEqual(cs.clean(text), text)

    def test_secrets_hidden_commits_kept(self):
        text = self.s["secret"]["summary"]
        self.assertNotIn("sk-abcdef", text)
        self.assertIn("[hidden]", text)
        self.assertIn("0123456789abcdef0123456789abcdef01234567", text)

    def test_work_folder_never_described(self):
        self.assertNotIn("work-thing", self.s)
        self.assertEqual(self.snap["not_shown"]["work_sessions_under_~/wrk"], 1)
        self.assertNotIn("work-thing", json.dumps(self.snap))

    def test_archived_and_old_left_out(self):
        self.assertNotIn("archived", self.s)
        self.assertNotIn("old", self.s)

    def test_old_open_question_still_shown(self):
        self.assertEqual(self.s["old-question"]["state"], "waiting_on_human")
        self.assertEqual(self.s["old-question"]["needs_from_human"], "pick A or B")

    def test_agents_at_work_count_as_working(self):
        v = self.s["with-agents"]
        self.assertEqual(v["state"], "working")
        self.assertEqual(v["agents_working"][0]["doing"], "Build the release")

    def test_bookkeeping_lines_do_not_count(self):
        self.assertEqual(self.s["bookkeeping"]["state"], "idle")

    def test_terminal_runs_listed(self):
        runs = self.snap["terminal_and_headless_runs"]
        self.assertEqual([r["last_ask"] for r in runs], ["summarise the logs"])

    def test_door_requests_and_result(self):
        d = self.snap["door_requests"]
        self.assertEqual(d[0]["result"], "Yes, merged at abc123")
        text = cs.door_result("20261112T000000Z-q")
        self.assertIn("[hidden]", text)
        self.assertNotIn("ghp_abc", text)
        self.assertIn("No request", cs.door_result("../../etc/passwd"))

    def test_find_session_detail(self):
        v = cs.find_session("asking")
        self.assertEqual(v["id"], "local_asking")
        self.assertEqual(v["last_from_human"], "do it")
        self.assertTrue(v["last_messages"])
        self.assertIsNone(cs.find_session("no such session"))
        self.assertIsNone(cs.find_session("work-thing"))

    def test_order_puts_attention_first(self):
        states = [v["state"] for v in self.snap["sessions"]]
        self.assertEqual(states, sorted(states, key=cs.ORDER.index))


class McpProtocol(unittest.TestCase):
    def talk(self, *messages):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "claude-mcp")],
                           input="".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages),
                           capture_output=True, text=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin", "CLAUDE_STATE_HOME": HOME, "CLAUDE_STATE_DOOR": DOOR})
        self.assertEqual(p.returncode, 0, p.stderr)
        return [json.loads(l) for l in p.stdout.splitlines()]

    def test_full_exchange(self):
        out = self.talk(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "claude_now", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "claude_session", "arguments": {"query": "asking"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "claude_door", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "claude_door", "arguments": {"id": "20261112T000000Z-q"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "ping"})
        ids = [m.get("id") for m in out]
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6, 7])  # nothing answered for the notification
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        tools = {t["name"]: t for t in out[1]["result"]["tools"]}
        self.assertEqual(set(tools), {"claude_now", "claude_session", "claude_door", "claude_ask"})
        self.assertTrue(all(tools[n]["annotations"]["readOnlyHint"] for n in ("claude_now", "claude_session", "claude_door")))
        self.assertFalse(tools["claude_ask"]["annotations"]["readOnlyHint"])
        now = out[2]["result"]
        self.assertFalse(now["isError"])
        self.assertEqual(now["structuredContent"]["counts"]["stopped"], 2)
        self.assertEqual(json.loads(now["content"][0]["text"])["counts"], now["structuredContent"]["counts"])
        self.assertEqual(out[3]["result"]["structuredContent"]["needs_from_human"], "Merge it?")
        self.assertEqual(out[4]["result"]["structuredContent"]["requests"][0]["board_task"], "T1")
        self.assertIn("Yes, merged", out[5]["result"]["structuredContent"]["result"])
        self.assertEqual(out[6]["result"], {})

    def test_errors_are_answers_not_crashes(self):
        out = self.talk(
            "this is not json",
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rm_rf", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "claude_now", "arguments": {"hours": "lots"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "claude_session", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 5, "method": "no/such"},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
        self.assertEqual(out[0]["error"]["code"], -32700)
        self.assertEqual(out[1]["result"]["protocolVersion"], "2025-06-18")  # unknown version: offer ours
        self.assertEqual(out[2]["error"]["code"], -32602)
        self.assertTrue(out[3]["result"]["isError"])
        self.assertTrue(out[4]["result"]["isError"])
        self.assertEqual(out[5]["error"]["code"], -32601)
        self.assertIn("tools", out[6]["result"])  # still serving after all of that

    def test_claude_ask_goes_through_the_door(self):
        out = self.talk(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "claude_ask", "arguments": {
                "request": "Is core-api #314 merged?", "kind": "question", "where": "/work", "wait_seconds": 2}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "claude_ask", "arguments": {
                "request": "edit dot", "where": "/refuse/x"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "claude_ask", "arguments": {
                "request": "x", "kind": "deploy"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "claude_ask", "arguments": {
                "request": "x", "task": "1; rm -rf /"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "claude_ask", "arguments": {}}})
        ok = out[1]["result"]
        self.assertFalse(ok["isError"])
        self.assertEqual(ok["structuredContent"]["id"], "20261112T999999Z-fake")
        self.assertEqual(ok["structuredContent"]["state"], "done")
        self.assertIn("Fake answer", ok["structuredContent"]["result"])
        with open(os.path.join(DOOR, "asks.log")) as f:
            first = json.loads(f.readline())
        self.assertEqual(first["body"], "Is core-api #314 merged?")       # the request travels on stdin, untouched
        self.assertEqual(first["args"][:5], ["ask", "--from", "dot", "--kind", "question"])
        self.assertIn("--where", first["args"])
        self.assertTrue(out[2]["result"]["isError"])                    # the door's refusal comes back as an answer
        self.assertIn("belongs to Codex", out[2]["result"]["content"][0]["text"])
        for m in out[3:]:
            self.assertTrue(m["result"]["isError"])                     # bad kind, bad task id, no request

    def test_reads_only(self):
        before = {os.path.join(d, f): os.path.getmtime(os.path.join(d, f))
                  for d, _, fs in os.walk(TMP) for f in fs}
        self.talk({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                  {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "claude_now", "arguments": {}}})
        after = {os.path.join(d, f): os.path.getmtime(os.path.join(d, f))
                 for d, _, fs in os.walk(TMP) for f in fs}
        self.assertEqual(before, after)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
