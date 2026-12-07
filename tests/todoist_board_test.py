#!/usr/bin/env python3
"""Unit & integration tests for bin/todoist-board and bin/gpt-door --task.

Uses --dry-run and a mock `claude` / `codex` binary in a temporary directory
so no live Todoist board or running workers are touched.

Run:
    /usr/bin/python3 /tmp/fleet-repo/tests/todoist_board_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(ROOT, "bin")
TODOIST_BOARD = os.path.join(BIN_DIR, "todoist-board")
GPT_DOOR = os.path.join(BIN_DIR, "gpt-door")


FAKE_CLAUDE_SCRIPT = r"""#!/usr/bin/env python3
import json, os, sys

log_path = __LOG_PATH__
mode_path = __MODE_PATH__
mode = open(mode_path, encoding="utf-8").read().strip() if os.path.exists(mode_path) else "ok"
prompt = sys.stdin.read()
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "prompt": prompt}) + "\n")

if mode == "no_connector":
    print("CLERK_FAIL No such tool available: mcp__claude_ai_Todoist__add-tasks")
    sys.exit(0)

if "read-only Todoist query clerk" in prompt:
    if "find-projects" in prompt:
        payload = {
            "projects": [
                {"id": "P_DOT", "name": "Operator + Coordinator"},
                {"id": "P_TRD", "name": "Trading Play Lab"},
            ],
            "sections_by_project": {
                "P_DOT": [
                    {"id": "S_WORK", "name": "Waiting on CC"},
                    {"id": "S_REV", "name": "Answered · needs review"},
                ],
                "P_TRD": [
                    {"id": "S_NEXT", "name": "Next"},
                ],
            },
        }
    elif '"ids"' in prompt:
        payload = {
            "description": (
                "Done when:  Smoke passes on phone\n"
                "Approved:   Operator 2026-12-02\n"
                "Owner:      dot\n"
                "Now:        Old status line\n"
                "Try it:     (none yet)"
            )
        }
    else:
        payload = {
            "tasks": [
                {
                    "id": "B1",
                    "content": "Build · Unclaimed ship task",
                    "projectId": "P_TRD",
                    "sectionId": "S_NEXT",
                    "parentId": "G1",
                    "labels": [],
                    "due": {"string": "Dec 3 2026 at 10:00"},
                    "checked": False,
                },
                {
                    "id": "B2",
                    "content": "Build · Already claude working",
                    "projectId": "P_TRD",
                    "sectionId": "S_NEXT",
                    "labels": ["claude_working"],
                    "due": {"string": "Dec 3 2026 at 10:00"},
                    "checked": False,
                },
                {
                    "id": "B3",
                    "content": "Build · Already dot working",
                    "projectId": "P_TRD",
                    "sectionId": "S_NEXT",
                    "labels": ["dot_working"],
                    "due": {"string": "Dec 3 2026 at 10:00"},
                    "checked": False,
                },
                {
                    "id": "B4",
                    "content": "Build · Already done",
                    "projectId": "P_TRD",
                    "sectionId": "S_NEXT",
                    "labels": [],
                    "checked": True,
                },
                {
                    "id": "G1",
                    "content": "Goal · Parent goal",
                    "projectId": "P_TRD",
                    "sectionId": "S_NEXT",
                    "labels": [],
                    "checked": False,
                },
            ]
        }
    print("CLERK_JSON_BEGIN")
    print(json.dumps(payload))
    print("CLERK_JSON_END")
    sys.exit(0)

if "TASK_ID=" in prompt:
    print("CLERK_OK TASK_ID=T_NEW_777")
else:
    print("CLERK_OK")
"""


FAKE_CODEX_SCRIPT = r"""#!/usr/bin/env python3
import os, sys

argv = sys.argv[1:]
_ = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
mode_path = __CODEX_MODE_PATH__
mode = open(mode_path, encoding="utf-8").read().strip() if os.path.exists(mode_path) else "ok"
print("session id: 01a23999-aaaa-bbbb-cccc-111122223333")
if mode == "fail":
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("Partial failure before completion.\n")
    sys.exit(2)
with open(out_path, "w", encoding="utf-8") as f:
    f.write("Built & verified feature X. All 12 tests pass.\n")
sys.exit(0)
"""


def make_exec(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)


class TodoistBoardAndGptDoorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="todoist-board-test.")
        self.claude_log = os.path.join(self.tmp, "claude_calls.jsonl")
        self.claude_mode_file = os.path.join(self.tmp, "claude_mode")
        self.codex_mode_file = os.path.join(self.tmp, "codex_mode")
        self.fake_claude = os.path.join(self.tmp, "fake_claude")
        self.fake_codex = os.path.join(self.tmp, "fake_codex")
        make_exec(
            self.fake_claude,
            FAKE_CLAUDE_SCRIPT.replace("__LOG_PATH__", repr(self.claude_log)).replace(
                "__MODE_PATH__", repr(self.claude_mode_file)
            ),
        )
        make_exec(
            self.fake_codex,
            FAKE_CODEX_SCRIPT.replace("__CODEX_MODE_PATH__", repr(self.codex_mode_file)),
        )

        self.cfg_path = os.path.join(self.tmp, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "board": "test",
                    "boards": {
                        "test": {
                            "project": "P_DOT",
                            "working": "S_WORK",
                            "review": "S_REV",
                            "human": "S_HUMAN",
                            "blocked": "S_BLK",
                        }
                    },
                    "clerk_model": "haiku",
                },
                f,
            )

        self.env = os.environ.copy()
        self.env["TODOIST_BOARD_CLAUDE"] = self.fake_claude
        self.env["INBOX_CC_CONFIG"] = self.cfg_path

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tb(self, *args: str, env_override: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(self.env)
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, TODOIST_BOARD, *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def read_claude_calls(self) -> list[dict]:
        if not os.path.isfile(self.claude_log):
            return []
        with open(self.claude_log, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_dry_run_all_subcommands(self) -> None:
        cases = [
            ["projects", "--dry-run"],
            ["pull", "--dry-run"],
            [
                "add-goal",
                "--title", "Ship Feature",
                "--done-when", "Works on phone",
                "--owner", "dot",
                "--now", "Queued for build",
                "--due", "Dec 3 2026 at 10:00",
                "--dry-run",
            ],
            [
                "add-build",
                "--title", "Wire endpoint",
                "--where", "/tmp/fleet-repo",
                "--parent", "G1",
                "--due", "Dec 3 2026 at 10:00",
                "--dry-run",
            ],
            ["claim", "T1", "--by", "agy", "--dry-run"],
            ["update", "T1", "--now", "Updated", "--try-it", "https://example.com", "--dry-run"],
            ["complete", "T1", "--comment", "Verified", "--dry-run"],
        ]
        for args in cases:
            p = self.run_tb(*args)
            self.assertEqual(p.returncode, 0, f"{args} failed: {p.stderr}")
            data = json.loads(p.stdout)
            self.assertTrue(data["dry_run"])
        self.assertEqual(self.read_claude_calls(), [])

    def test_template_validation_and_secret_redaction(self) -> None:
        # Over-600-char description must be rejected
        p_long = self.run_tb(
            "add-goal",
            "--title", "Too long",
            "--done-when", "x" * 580,
            "--owner", "dot",
            "--now", "now",
            "--due", "Dec 3 2026 at 10:00",
            "--dry-run",
        )
        self.assertNotEqual(p_long.returncode, 0)
        self.assertIn("600", p_long.stderr)

        # Invalid label must be rejected
        p_lbl = self.run_tb(
            "add-build",
            "--title", "Bad label",
            "--where", "repo",
            "--due", "Dec 3 2026 at 10:00",
            "--label", "bogus_label",
            "--dry-run",
        )
        self.assertNotEqual(p_lbl.returncode, 0)

        # Secret tokens must be redacted before reaching clerk
        p_sec = self.run_tb(
            "add-build",
            "--title", "Redact check",
            "--where", "repo",
            "--spec", "never leak sk-1234567890abcdefghij",
            "--due", "Dec 3 2026 at 10:00",
            "--dry-run",
        )
        self.assertEqual(p_sec.returncode, 0, p_sec.stderr)
        self.assertNotIn("sk-1234567890", p_sec.stdout)
        self.assertIn("[hidden]", p_sec.stdout)

    def test_mock_clerk_projects_and_pull_filtering(self) -> None:
        p_proj = self.run_tb("projects", "--json")
        self.assertEqual(p_proj.returncode, 0, p_proj.stderr)
        proj_data = json.loads(p_proj.stdout)
        self.assertTrue(proj_data["ok"])
        self.assertEqual(len(proj_data["projects"]), 2)

        p_pull = self.run_tb("pull", "--json")
        self.assertEqual(p_pull.returncode, 0, p_pull.stderr)
        pull_data = json.loads(p_pull.stdout)
        self.assertEqual(pull_data["count"], 1)
        self.assertEqual(pull_data["tasks"][0]["id"], "B1")

        p_all = self.run_tb("pull", "--all", "--json")
        self.assertEqual(p_all.returncode, 0, p_all.stderr)
        all_ids = [t["id"] for t in json.loads(p_all.stdout)["tasks"]]
        self.assertEqual(all_ids, ["B1", "G1"])

    def test_mock_clerk_writes_claim_update_complete(self) -> None:
        p_goal = self.run_tb(
            "add-goal",
            "--title", "Clear OPRA friction",
            "--done-when", "Beats 1000 random draws",
            "--owner", "AGY",
            "--now", "Queued",
            "--due", "Dec 3 2026 at 12:00",
            "--json",
        )
        self.assertEqual(p_goal.returncode, 0, p_goal.stderr)
        self.assertEqual(json.loads(p_goal.stdout)["task_id"], "T_NEW_777")

        p_build = self.run_tb(
            "add-build",
            "--title", "Build · U1 spine",
            "--where", "/tmp/workspace-lab",
            "--parent", "T_NEW_777",
            "--due", "Dec 3 2026 at 11:00",
            "--json",
        )
        self.assertEqual(p_build.returncode, 0, p_build.stderr)
        self.assertEqual(json.loads(p_build.stdout)["task_id"], "T_NEW_777")

        p_claim_agy = self.run_tb("claim", "B1", "--by", "agy", "--json")
        self.assertEqual(p_claim_agy.returncode, 0, p_claim_agy.stderr)
        self.assertEqual(json.loads(p_claim_agy.stdout)["label"], "dot_working")

        p_claim_cc = self.run_tb("claim", "B1", "--by", "claude", "--json")
        self.assertEqual(p_claim_cc.returncode, 0, p_claim_cc.stderr)
        self.assertEqual(json.loads(p_claim_cc.stdout)["label"], "claude_working")

        p_upd = self.run_tb(
            "update",
            "G1",
            "--now", "Shipped live",
            "--try-it", "https://freetolearn.world",
            "--label", "ready_to_test",
            "--comment", "Phone link verified",
            "--json",
        )
        self.assertEqual(p_upd.returncode, 0, p_upd.stderr)
        calls = self.read_claude_calls()
        last_prompt = calls[-1]["prompt"]
        self.assertIn("Done when:  Smoke passes on phone", last_prompt)
        self.assertIn("Now:        Shipped live", last_prompt)
        self.assertIn("Try it:     https://freetolearn.world", last_prompt)
        self.assertNotIn("Old status line", last_prompt)

        p_comp = self.run_tb("complete", "B1", "--comment", "Merged and verified", "--json")
        self.assertEqual(p_comp.returncode, 0, p_comp.stderr)
        self.assertTrue(json.loads(p_comp.stdout)["completed"])

    def test_no_connector_fails_cleanly(self) -> None:
        with open(self.claude_mode_file, "w", encoding="utf-8") as f:
            f.write("no_connector")
        p = self.run_tb("projects", "--json")
        self.assertEqual(p.returncode, 1)
        data = json.loads(p.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("No such tool available", data["error"])

    def _run_gpt_door(self, *args: str, codex_mode: str = "ok") -> tuple[subprocess.CompletedProcess, str]:
        gd_root = os.path.join(self.tmp, f"gd-{codex_mode}-{len(args)}")
        os.makedirs(gd_root, exist_ok=True)
        with open(self.codex_mode_file, "w", encoding="utf-8") as f:
            f.write(codex_mode)
        env = dict(self.env)
        env["GPT_DOOR_ROOT"] = gd_root
        env["GPT_DOOR_CONFIG"] = self.cfg_path
        env["GPT_DOOR_CODEX_BIN"] = self.fake_codex
        env["GPT_DOOR_TODOIST_BOARD"] = TODOIST_BOARD
        p = subprocess.run(
            [sys.executable, GPT_DOOR, *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        return p, gd_root

    def test_gpt_door_with_task_success_and_failure_and_compat(self) -> None:
        # 1. Success path with --task
        p_ok, root_ok = self._run_gpt_door(
            "ask", "--from", "agy", "--where", self.tmp, "--task", "TASK_42", "--wait", "30",
            "Run verification task",
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        res_ok = json.loads(p_ok.stdout)
        self.assertEqual(res_ok["state"], "done")
        self.assertEqual(res_ok["codex_session_id"], "01a23999-aaaa-bbbb-cccc-111122223333")

        st_files = [f for f in os.listdir(os.path.join(root_ok, "gpt-state")) if f.endswith(".json")]
        self.assertEqual(len(st_files), 1)
        with open(os.path.join(root_ok, "gpt-state", st_files[0]), encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(st["task"], "TASK_42")
        self.assertTrue(st["board_pickup_ok"])
        self.assertTrue(st["board_finish_ok"])

        calls = self.read_claude_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn("dot_working", calls[0]["prompt"])
        self.assertIn("GPT/Codex worker started", calls[0]["prompt"])
        self.assertIn("S_REV", calls[1]["prompt"])
        self.assertIn("RESULT · gpt-door request", calls[1]["prompt"])
        self.assertIn("All 12 tests pass", calls[1]["prompt"])

        # 2. Failure path with --task
        open(self.claude_log, "w", encoding="utf-8").close()
        p_fail, root_fail = self._run_gpt_door(
            "ask", "--from", "dot", "--where", self.tmp, "--task", "TASK_99", "--wait", "30",
            "Failing task",
            codex_mode="fail",
        )
        self.assertEqual(p_fail.returncode, 3)
        calls_fail = self.read_claude_calls()
        self.assertEqual(len(calls_fail), 2)
        self.assertIn("S_BLK", calls_fail[1]["prompt"])
        self.assertIn("blocked", calls_fail[1]["prompt"])
        self.assertIn("BLOCKED · gpt-door request", calls_fail[1]["prompt"])

        # 3. Backward compatibility: no --task makes zero todoist calls
        open(self.claude_log, "w", encoding="utf-8").close()
        p_compat, root_compat = self._run_gpt_door(
            "ask", "--from", "agy", "--where", self.tmp, "--wait", "30",
            "No task attached",
        )
        self.assertEqual(p_compat.returncode, 0, p_compat.stderr)
        st_compat_files = [f for f in os.listdir(os.path.join(root_compat, "gpt-state")) if f.endswith(".json")]
        with open(os.path.join(root_compat, "gpt-state", st_compat_files[0]), encoding="utf-8") as f:
            st_compat = json.load(f)
        self.assertNotIn("task", st_compat)
        self.assertEqual(self.read_claude_calls(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
