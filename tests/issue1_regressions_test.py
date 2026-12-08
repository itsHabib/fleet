#!/usr/bin/env python3
"""End-to-end regression tests for all 11 findings in itsHabib/fleet#1."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_DIR = os.path.join(ROOT, "bin")
sys.path.insert(0, BIN_DIR)
import claude_state as cs  # noqa: E402

DOOR = os.path.join(BIN_DIR, "door")
GPT_DOOR = os.path.join(BIN_DIR, "gpt-door")
CLAUDE_MCP = os.path.join(BIN_DIR, "claude-mcp")
GPT_STATUS = os.path.join(BIN_DIR, "gpt-status")
AGY_STATUS = os.path.join(BIN_DIR, "agy-status")


def make_exec(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)


class Issue1RegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="fleet-issue1-test.")
        self.home = os.path.join(self.tmp, "home")
        self.dev = os.path.join(self.home, "dev", "sample-app")
        self.wrk = os.path.join(self.home, "wrk", "confidential-proj")
        self.door_root = os.path.join(self.tmp, "door-root")
        self.gpt_root = os.path.join(self.tmp, "gpt-root")
        self.scratch = os.path.join(self.tmp, "fleet-scratch")
        for d in (self.home, self.dev, self.wrk, self.door_root, self.gpt_root, self.scratch):
            os.makedirs(d, exist_ok=True)

        self.cfg_path = os.path.join(self.tmp, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "board": "test",
                    "boards": {
                        "test": {
                            "project": "TODOIST_TEST_PROJECT_ID",
                            "working": "TODOIST_WORKING_SECTION_ID",
                            "review": "TODOIST_REVIEW_SECTION_ID",
                            "human": "TODOIST_HUMAN_SECTION_ID",
                            "blocked": "TODOIST_BLOCKED_SECTION_ID",
                        }
                    },
                    "max_workers": 2,
                    "default_timeout_min": 5,
                    "default_effort": "xhigh",
                    "models": {"question": "opus", "change": "opus", "build": "opus", "other": "opus"},
                    "clerk_model": "haiku",
                    "scratch": self.scratch,
                    "notify_dot": {"enabled": False, "thread": "", "resume": False, "codex": "codex"},
                },
                f,
            )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def base_env(self) -> dict[str, str]:
        return {
            "HOME": self.home,
            "CLAUDE_STATE_HOME": self.home,
            "CLAUDE_STATE_DOOR": self.door_root,
            "DOOR_ROOT": self.door_root,
            "DOOR_CONFIG": self.cfg_path,
            "GPT_DOOR_ROOT": self.gpt_root,
            "GPT_DOOR_CONFIG": self.cfg_path,
            "PATH": "/usr/bin:/bin",
        }

    # --- Item 2: lead-lanes.example.md & Markdown table / path|note parsing ---
    def test_item2_lanes_example_and_markdown_table_never_match_cwd(self) -> None:
        example_path = os.path.join(ROOT, "lead-lanes.example.md")
        lanes = cs.read_lanes(example_path)
        self.assertGreaterEqual(len(lanes), 3)
        for p, _note in lanes:
            self.assertTrue(p, "lane path must never be empty")

        # Arbitrary directory under CWD must NEVER match lead-lanes.example.md
        unrelated = os.path.join(self.tmp, "unrelated-project")
        os.makedirs(unrelated, exist_ok=True)
        self.assertIsNone(cs.lane_hit(unrelated, example_path))
        self.assertIsNone(cs.lane_hit(os.getcwd(), example_path))

        # Verify old Markdown table syntax is ALSO parsed safely without empty-path CWD bug
        md_table = (
            "# Table format\n"
            "| Lane / Path | Primary Owner | Notes |\n"
            "| --- | --- | --- |\n"
            f"| `{self.dev}` | Claude Lead | API schema |\n"
        )
        table_file = os.path.join(self.tmp, "table-lanes.md")
        with open(table_file, "w", encoding="utf-8") as f:
            f.write(md_table)
        parsed = cs.read_lanes(table_file)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0][0], self.dev)
        self.assertIsNotNone(cs.lane_hit(self.dev, table_file))
        self.assertIsNotNone(cs.lane_hit(os.path.join(self.dev, "sub"), table_file))
        self.assertIsNone(cs.lane_hit(unrelated, table_file))

        # Verify repo:subpath lane matching in a git checkout
        repo_dir = os.path.join(self.tmp, "ml-bench-checkout")
        live_dir = os.path.join(repo_dir, "benchmarks", "live")
        other_dir = os.path.join(repo_dir, "benchmarks", "offline")
        os.makedirs(live_dir, exist_ok=True)
        os.makedirs(other_dir, exist_ok=True)
        subprocess.run(["git", "init", repo_dir], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", repo_dir, "remote", "add", "origin", "https://github.com/example/ml-bench.git"],
            check=True,
            capture_output=True,
        )
        self.assertIsNotNone(cs.lane_hit(live_dir, example_path))
        self.assertIsNone(cs.lane_hit(other_dir, example_path))

    # --- Items 1, 3, 5, 11: door ~/.local/bin PATH, env isolation, ID uniqueness, result/reconcile, log scrubbing ---
    def test_items_1_3_5_11_door_local_bin_unique_ids_result_and_secret_scrubbing(self) -> None:
        local_claude = os.path.join(self.home, ".local", "bin", "claude")
        env_dump = os.path.join(self.tmp, "worker_env.json")
        make_exec(
            local_claude,
            f"""#!/usr/bin/env python3
import json, os, re, sys
prompt = sys.stdin.read()
with open({env_dump!r}, "w", encoding="utf-8") as ef:
    json.dump(dict(os.environ), ef)
m = re.search(r"Before you stop, write `([^`]+)`", prompt)
res_path = m.group(1)
with open(res_path, "w", encoding="utf-8") as rf:
    rf.write("state: done\\n# Audited ok with key sk-1234567890abcdefghijklmnop\\n\\n## What changed\\nn/a\\n")
print(json.dumps({{"result": "logged secret ghp_abcdefghijklmnopqrstuvwxyz012345"}}))
""",
        )

        env = self.base_env()
        env["ANTHROPIC_API_KEY"] = "sk-caller-leaked-secret-key-9999999999"

        # Item 11: Two identical asks back-to-back must get distinct non-colliding IDs
        p1 = subprocess.run(
            [sys.executable, DOOR, "ask", "--kind", "question", "--where", self.dev,
             "Check token sk-promptsecret1234567890abcdef"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        p2 = subprocess.run(
            [sys.executable, DOOR, "ask", "--kind", "question", "--where", self.dev,
             "Check token sk-promptsecret1234567890abcdef"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        rid1 = p1.stdout.strip()
        rid2 = p2.stdout.strip()
        self.assertNotEqual(rid1, rid2)

        # Wait for rid1 and verify SECRET scrubbing on `door wait` (Item 5)
        pw = subprocess.run([sys.executable, DOOR, "wait", rid1, "--timeout", "20"],
                            capture_output=True, text=True, env=env, timeout=25)
        self.assertEqual(pw.returncode, 0, pw.stderr)
        self.assertNotIn("sk-1234567890", pw.stdout)
        self.assertIn("[hidden]", pw.stdout)

        # Item 1: `door result <id>` and `door reconcile` exist and scrub secrets
        subprocess.run([sys.executable, DOOR, "wait", rid2, "--timeout", "20"],
                       capture_output=True, text=True, env=env, timeout=25)
        pr = subprocess.run([sys.executable, DOOR, "result", rid2],
                            capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(pr.returncode, 0, pr.stderr)
        self.assertNotIn("sk-1234567890", pr.stdout)
        self.assertIn("[hidden]", pr.stdout)

        prec = subprocess.run([sys.executable, DOOR, "reconcile"],
                              capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(prec.returncode, 0, prec.stderr)
        self.assertIn("reconciled", prec.stdout)

        # Item 3: Caller's ANTHROPIC_API_KEY was NOT leaked into worker environment
        with open(env_dump, encoding="utf-8") as f:
            w_env = json.load(f)
        self.assertNotIn("ANTHROPIC_API_KEY", w_env)

        # Item 5: Raw worker log file logs/<id>.1.json AND state/<id>.json are scrubbed on disk
        with open(os.path.join(self.door_root, "logs", f"{rid1}.1.json"), encoding="utf-8") as lf:
            log_text = lf.read()
        self.assertNotIn("ghp_abcdef", log_text)
        self.assertIn("[hidden]", log_text)

        with open(os.path.join(self.door_root, "state", f"{rid1}.json"), encoding="utf-8") as sf:
            state_text = sf.read()
        self.assertNotIn("sk-promptsecret", state_text)

    # --- Item 3: Missing CLI fails immediately as `blocked` instead of 90s "disappeared" ---
    def test_item3_missing_cli_fails_fast_with_clear_reason(self) -> None:
        env = self.base_env()
        env["DOOR_CLAUDE_BIN"] = "/nonexistent/path/to/claude"
        t0 = time.time()
        p = subprocess.run(
            [sys.executable, DOOR, "ask", "--where", self.dev, "--wait", "15", "Quick question"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        elapsed = time.time() - t0
        self.assertEqual(p.returncode, 3)
        self.assertLess(elapsed, 10.0)
        self.assertIn("claude CLI", p.stdout)
        self.assertNotIn("disappeared", p.stdout)

    # --- Item 8: `door cancel` cancels a queued request so dispatch never runs it ---
    def test_item8_door_cancel_queued_request_never_starts(self) -> None:
        with open(self.cfg_path, encoding="utf-8") as f:
            c = json.load(f)
        c["max_workers"] = 1
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(c, f)

        marker_dir = os.path.join(self.tmp, "ran-markers")
        os.makedirs(marker_dir, exist_ok=True)
        local_claude = os.path.join(self.home, ".local", "bin", "claude")
        make_exec(
            local_claude,
            f"""#!/usr/bin/env python3
import os, re, sys, time
prompt = sys.stdin.read()
m = re.search(r"Request id: ([^.]+)\\.", prompt)
rid = m.group(1)
res_m = re.search(r"Before you stop, write `([^`]+)`", prompt)
with open(os.path.join({marker_dir!r}, rid), "w") as mf:
    mf.write("ran")
if "FIRST_SLOW_JOB" in prompt:
    time.sleep(2.5)
with open(res_m.group(1), "w") as rf:
    rf.write("state: done\\n# Finished\\n")
""",
        )

        env = self.base_env()
        r1 = subprocess.run([sys.executable, DOOR, "ask", "--where", self.dev, "FIRST_SLOW_JOB"],
                            capture_output=True, text=True, env=env, check=True).stdout.strip()
        r2 = subprocess.run([sys.executable, DOOR, "ask", "--where", self.dev, "SECOND_QUEUED_JOB"],
                            capture_output=True, text=True, env=env, check=True).stdout.strip()

        pc = subprocess.run([sys.executable, DOOR, "cancel", r2],
                            capture_output=True, text=True, env=env, check=True)
        self.assertIn("cancelled", pc.stdout)

        # Wait for first job to finish and trigger dispatch()
        subprocess.run([sys.executable, DOOR, "wait", r1, "--timeout", "15"],
                       capture_output=True, text=True, env=env)
        time.sleep(0.5)

        self.assertTrue(os.path.exists(os.path.join(marker_dir, r1)))
        self.assertFalse(os.path.exists(os.path.join(marker_dir, r2)), "Cancelled queued request must never run")
        with open(os.path.join(self.door_root, "state", f"{r2}.json"), encoding="utf-8") as sf:
            st2 = json.load(sf)
        self.assertEqual(st2["state"], "cancelled")

    # --- Items 1, 4, 9: gpt-door rules preamble, --kind, lanes check, needs_human, result, timeout, starting recovery ---
    def test_items_1_4_9_gpt_door_rules_lanes_timeout_and_starting_reconcile(self) -> None:
        prompt_capture = os.path.join(self.tmp, "codex_stdin.txt")
        fake_codex = os.path.join(self.tmp, "fake_codex")
        make_exec(
            fake_codex,
            f"""#!/usr/bin/env python3
import os, re, sys, time
argv = sys.argv[1:]
prompt = sys.stdin.read()
with open({prompt_capture!r}, "w", encoding="utf-8") as pf:
    pf.write(prompt)
out_path = argv[argv.index("-o") + 1]
print("session id: 01a23999-1111-2222-3333-444455556666", flush=True)
if "HANG_FOREVER" in prompt:
    time.sleep(30)
if "ASK_APPROVAL" in prompt:
    m = re.search(r"Before you stop, write `([^`]+)`", prompt)
    with open(m.group(1), "w", encoding="utf-8") as rf:
        rf.write("state: needs_human\\n# Ready to deploy; approve?\\n")
    with open(out_path, "w", encoding="utf-8") as of:
        of.write("# Ready to deploy; approve?\\n")
    sys.exit(0)
with open(out_path, "w", encoding="utf-8") as of:
    of.write("state: done\\n# Audit complete with key sk-abcdef1234567890abcdef\\n")
sys.exit(0)
""",
        )

        lanes_path = os.path.join(self.tmp, "lead-lanes.md")
        locked_dir = os.path.join(self.home, "dev", "locked-lane")
        os.makedirs(locked_dir, exist_ok=True)
        with open(lanes_path, "w", encoding="utf-8") as lf:
            lf.write(f"{locked_dir} | CC Lead active here\n")

        env = self.base_env()
        env["GPT_DOOR_CODEX_BIN"] = fake_codex
        env["GPT_DOOR_LANES"] = lanes_path

        # 1. Lane hit on gpt-door defers immediately as `for_cc` (exit 5) without spawning Codex
        p_lane = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--kind", "question", "--where", locked_dir, "--wait", "10",
             "Inspect locked repo"],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p_lane.returncode, 5, p_lane.stderr)
        self.assertEqual(json.loads(p_lane.stdout)["state"], "for_cc")
        self.assertFalse(os.path.exists(prompt_capture))

        # 2. Normal `gpt-door ask --kind question` receives `worker-rules.md` preamble + `{scratch_root}` + `gpt-door result`
        p_ok = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--kind", "question", "--where", self.dev, "--wait", "15",
             "Audit PR with token ghp_1234567890abcdefghijklmnopqrstuv"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        data_ok = json.loads(p_ok.stdout)
        self.assertEqual(data_ok["state"], "done")
        self.assertNotIn("sk-abcdef", data_ok["result"])
        self.assertIn("[hidden]", data_ok["result"])

        with open(prompt_capture, encoding="utf-8") as pf:
            sent_prompt = pf.read()
        self.assertIn("You are a Codex worker started by `gpt-door`", sent_prompt)
        self.assertIn(self.scratch, sent_prompt)
        self.assertNotIn("/tmp/fleet-work", sent_prompt)
        self.assertIn("(kind: question)", sent_prompt)

        # Verify `gpt-door result <id>` and `gpt-door status` secret scrubbing
        p_res = subprocess.run([sys.executable, GPT_DOOR, "result", data_ok["id"]],
                               capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(p_res.returncode, 0)
        self.assertNotIn("sk-abcdef", p_res.stdout)
        self.assertIn("[hidden]", p_res.stdout)

        p_st = subprocess.run([sys.executable, GPT_DOOR, "status"],
                              capture_output=True, text=True, env=env, timeout=10)
        self.assertNotIn("ghp_1234567890", p_st.stdout)

        # 3. `needs_human` result file written directly to `{result_path}` is NOT clobbered by `-o` and exits 2
        p_nh = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--kind", "change", "--where", self.dev, "--wait", "15", "ASK_APPROVAL"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_nh.returncode, 2, p_nh.stdout)
        self.assertEqual(json.loads(p_nh.stdout)["state"], "needs_human")

        # 4. `gpt-door resume --thread <uuid>` puts `-s`/`-C`/`--add-dir` BEFORE `resume` (matching real `codex exec` CLI!)
        argv_capture = os.path.join(self.tmp, "codex_argv.json")
        make_exec(
            fake_codex,
            f"""#!/usr/bin/env python3
import json, sys
argv = sys.argv[1:]
with open({argv_capture!r}, "w", encoding="utf-8") as af:
    json.dump(argv, af)
if "resume" in argv:
    r_idx = argv.index("resume")
    for forbidden_after in ("-s", "-C", "--add-dir"):
        if forbidden_after in argv[r_idx:]:
            sys.stderr.write(f"error: unexpected argument '{{forbidden_after}}' found after resume\\n")
            sys.exit(2)
prompt = sys.stdin.read()
with open({prompt_capture!r}, "w", encoding="utf-8") as pf:
    pf.write(prompt)
out_path = argv[argv.index("-o") + 1]
print("session id: 01a23999-1111-2222-3333-444455556666", flush=True)
if "EMIT_PEM" in prompt:
    print("-----BEGIN RSA PRIVATE KEY-----\\nMIIEpAIBAAKCAQEA1234/abcd\\n5678/efgh\\n-----END RSA PRIVATE KEY-----", flush=True)
with open(out_path, "w", encoding="utf-8") as of:
    of.write("state: done\\n# Follow-up ok\\n")
sys.exit(0)
""",
        )
        p_resm = subprocess.run(
            [sys.executable, GPT_DOOR, "resume", "--thread", "01a23999-1111-2222-3333-444455556666",
             "--where", self.dev, "--wait", "15", "Follow-up check"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_resm.returncode, 0, p_resm.stderr)

        # Verify `--sandbox read-only` adds explicit read-only instruction and multi-line PEM in gpt-logs is scrubbed
        p_ro = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--sandbox", "read-only", "--where", self.dev, "--wait", "15", "EMIT_PEM"],
            capture_output=True, text=True, env=env, timeout=20,
        )
        self.assertEqual(p_ro.returncode, 0, p_ro.stderr)
        ro_id = json.loads(p_ro.stdout)["id"]
        with open(prompt_capture, encoding="utf-8") as pf:
            ro_prompt = pf.read()
        self.assertIn("Read-only sandbox note", ro_prompt)
        with open(os.path.join(self.gpt_root, "gpt-logs", f"{ro_id}.log"), encoding="utf-8") as glf:
            glog = glf.read()
        self.assertNotIn("BEGIN RSA PRIVATE KEY", glog)
        self.assertNotIn("MIIEpAIBAAKCAQEA1234/abcd", glog)
        self.assertNotIn("END RSA PRIVATE KEY", glog)

        # Verify `_run` is hidden from `gpt-door --help`
        p_help = subprocess.run([sys.executable, GPT_DOOR, "--help"], capture_output=True, text=True, env=env)
        self.assertNotIn("_run", p_help.stdout)

        # Restore fake_codex for timeout & reconcile checks
        make_exec(
            fake_codex,
            f"""#!/usr/bin/env python3
import sys, time
argv = sys.argv[1:]
prompt = sys.stdin.read()
out_path = argv[argv.index("-o") + 1]
print("session id: 01a23999-1111-2222-3333-444455556666", flush=True)
if "HANG_FOREVER" in prompt:
    time.sleep(30)
with open(out_path, "w", encoding="utf-8") as of:
    of.write("state: done\\n# Recovered\\n")
sys.exit(0)
""",
        )

        # 5. Item 9a: Hung Codex worker is killed by timeout
        env_to = dict(env)
        env_to["GPT_DOOR_TEST_TIMEOUT_SEC"] = "1.5"
        t0 = time.time()
        p_to = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--where", self.dev, "--timeout", "1", "--wait", "15", "HANG_FOREVER"],
            capture_output=True, text=True, env=env_to, timeout=20,
        )
        self.assertEqual(p_to.returncode, 3)
        self.assertLess(time.time() - t0, 12.0)
        self.assertEqual(json.loads(p_to.stdout)["state"], "failed")

        # 6. Item 9b: Request left in `starting` without a live runner is recovered by `reconcile`
        stale_id = "20261207T000000Z-stale01"
        with open(os.path.join(self.gpt_root, "gpt-requests", f"{stale_id}.txt"), "w", encoding="utf-8") as rf:
            rf.write("Recover me\n")
        with open(os.path.join(self.gpt_root, "gpt-state", f"{stale_id}.json"), "w", encoding="utf-8") as sf:
            json.dump(
                {
                    "id": stale_id,
                    "mode": "exec",
                    "kind": "question",
                    "from": "agy",
                    "where": self.dev,
                    "model": "gpt-6.2-astra",
                    "effort": "xhigh",
                    "sandbox": "read-only",
                    "state": "starting",
                    "starting_epoch": time.time() - 60,
                    "asked_at": "2026-12-07T00:00:00Z",
                    "request_preview": "Recover me",
                },
                sf,
            )
        subprocess.run([sys.executable, GPT_DOOR, "reconcile"], capture_output=True, text=True, env=env, check=True)
        p_wait_rec = subprocess.run([sys.executable, GPT_DOOR, "wait", stale_id, "--timeout", "15"],
                                    capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(p_wait_rec.returncode, 0, p_wait_rec.stdout)

    # --- Items 5 & 6: ~/wrk blackout + SECRET scrubbing across claude_state, gpt-status, agy-status ---
    def test_items_5_6_wrk_blackout_and_secret_scrubbing_across_all_status_tools(self) -> None:
        env = self.base_env()
        codex_home = os.path.join(self.home, ".codex")
        agy_home = os.path.join(self.home, ".gemini", "antigravity")
        os.makedirs(codex_home, exist_ok=True)
        os.makedirs(os.path.join(agy_home, "annotations"), exist_ok=True)
        env["CODEX_HOME"] = codex_home
        env["AGY_HOME"] = agy_home

        # Refusal to dispatch into ~/wrk on both door and gpt-door
        p_d_wrk = subprocess.run([sys.executable, DOOR, "ask", "--where", self.wrk, "Do work"],
                                 capture_output=True, text=True, env=env)
        self.assertNotEqual(p_d_wrk.returncode, 0)
        self.assertIn("~/wrk", p_d_wrk.stderr)

        p_g_wrk = subprocess.run([sys.executable, GPT_DOOR, "ask", "--where", self.wrk, "Do work"],
                                 capture_output=True, text=True, env=env)
        self.assertNotEqual(p_g_wrk.returncode, 0)
        self.assertIn("~/wrk", p_g_wrk.stderr)

        # `--add-dir ~/wrk/...` must ALSO be refused by `gpt-door ask`
        p_g_add_wrk = subprocess.run(
            [sys.executable, GPT_DOOR, "ask", "--where", self.dev, "--add-dir", self.wrk, "Do work"],
            capture_output=True, text=True, env=env,
        )
        self.assertNotEqual(p_g_add_wrk.returncode, 0)
        self.assertIn("~/wrk", p_g_add_wrk.stderr)

        # Pre-existing gpt-door request touching ~/wrk (via where or add_dirs) must be hidden & counted in gpt-status
        os.makedirs(os.path.join(self.gpt_root, "gpt-state"), exist_ok=True)
        with open(os.path.join(self.gpt_root, "gpt-state", "20261207T010101Z-wrkadd.json"), "w", encoding="utf-8") as gsf:
            json.dump(
                {
                    "id": "20261207T010101Z-wrkadd",
                    "state": "done",
                    "where": self.dev,
                    "add_dirs": [self.wrk],
                    "model": "gpt-6.2-astra",
                    "request_preview": "EMPLOYER_ADD_DIR_SECRET",
                },
                gsf,
            )

        # Pre-existing door request under ~/wrk must be hidden from claude_state.door_requests & door_result
        os.makedirs(os.path.join(self.door_root, "state"), exist_ok=True)
        os.makedirs(os.path.join(self.door_root, "results"), exist_ok=True)
        wrk_rid = "20261207T010101Z-wrk-job-aaaaaa"
        with open(os.path.join(self.door_root, "state", f"{wrk_rid}.json"), "w", encoding="utf-8") as sf:
            json.dump(
                {
                    "id": wrk_rid,
                    "state": "done",
                    "kind": "question",
                    "from": "dot",
                    "cwd": self.wrk,
                    "title": "TOP_SECRET_EMPLOYER_TITLE",
                    "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
                sf,
            )
        with open(os.path.join(self.door_root, "results", f"{wrk_rid}.md"), "w", encoding="utf-8") as rf:
            rf.write("state: done\n# TOP_SECRET_EMPLOYER_RESULT\n")

        p_mcp = subprocess.run(
            [sys.executable, CLAUDE_MCP],
            input="\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "antigravity"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "claude_now", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "claude_door", "arguments": {"id": wrk_rid}}}),
            ]) + "\n",
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p_mcp.returncode, 0, p_mcp.stderr)
        self.assertNotIn("TOP_SECRET_EMPLOYER", p_mcp.stdout)
        self.assertNotIn("confidential-proj", p_mcp.stdout)
        lines = [json.loads(ln) for ln in p_mcp.stdout.splitlines()]
        self.assertEqual(lines[1]["result"]["structuredContent"]["not_shown"]["work_requests_under_~/wrk"], 1)

        # Seed Codex state_5.sqlite with 1 public thread (containing a secret) and 1 ~/wrk thread
        now_epoch = int(time.time())
        con = sqlite3.connect(os.path.join(codex_home, "state_5.sqlite"))
        con.execute(
            "CREATE TABLE threads (id TEXT, title TEXT, cwd TEXT, updated_at INTEGER, model_provider TEXT)"
        )
        con.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
            ("t-pub", "Fix login with sk-livekey1234567890abcdefgh", self.dev, now_epoch, "openai"),
        )
        con.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
            ("t-wrk", "EMPLOYER_CODEX_SECRET_THREAD", self.wrk, now_epoch, "openai"),
        )
        con.commit()
        con.close()

        p_gs = subprocess.run([sys.executable, GPT_STATUS, "--json"], capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(p_gs.returncode, 0, p_gs.stderr)
        self.assertNotIn("EMPLOYER_CODEX_SECRET_THREAD", p_gs.stdout)
        self.assertNotIn("confidential-proj", p_gs.stdout)
        self.assertNotIn("sk-livekey1234567890", p_gs.stdout)
        gs_data = json.loads(p_gs.stdout)
        self.assertEqual(len(gs_data["threads"]), 1)
        self.assertIn("[hidden]", gs_data["threads"][0]["title"])
        self.assertEqual(gs_data["not_shown"]["work_sessions_under_~/wrk"], 1)
        self.assertEqual(gs_data["not_shown"]["work_requests_under_~/wrk"], 1)
        self.assertNotIn("EMPLOYER_ADD_DIR_SECRET", p_gs.stdout)

        # Seed Antigravity conversation_summaries.db + transcript.jsonl with 1 public (with secret) and 1 ~/wrk URI
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        wrk_uri = "file://" + urllib.parse.quote(self.wrk)
        dev_uri = "file://" + urllib.parse.quote(self.dev)
        acon = sqlite3.connect(os.path.join(agy_home, "conversation_summaries.db"))
        acon.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT, title TEXT, preview TEXT, step_count INTEGER, "
            "last_modified_time TEXT, status TEXT, not_fully_idle INTEGER, "
            "parent_conversation_id TEXT, workspace_uris TEXT)"
        )
        acon.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("cid-pub", "Public session", "preview", 5, now_iso, "IDLE", 0, "", json.dumps([dev_uri])),
        )
        acon.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("cid-wrk", "EMPLOYER_AGY_SECRET_TITLE", "EMPLOYER_PREVIEW", 5, now_iso, "RUNNING", 1, "", json.dumps([wrk_uri])),
        )
        acon.commit()
        acon.close()

        pub_log_dir = os.path.join(agy_home, "brain", "cid-pub", ".system_generated", "logs")
        os.makedirs(pub_log_dir, exist_ok=True)
        with open(os.path.join(pub_log_dir, "transcript.jsonl"), "w", encoding="utf-8") as tf:
            tf.write(json.dumps({"type": "USER_INPUT", "content": "Use token ghp_secret9999999999999999999999"}) + "\n")
            tf.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "Rotated sk-secret88888888888888888888"}) + "\n")

        p_as = subprocess.run([sys.executable, AGY_STATUS, "--json"], capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(p_as.returncode, 0, p_as.stderr)
        self.assertNotIn("EMPLOYER_AGY_SECRET_TITLE", p_as.stdout)
        self.assertNotIn("EMPLOYER_PREVIEW", p_as.stdout)
        self.assertNotIn("ghp_secret999999", p_as.stdout)
        self.assertNotIn("sk-secret888888", p_as.stdout)
        as_data = json.loads(p_as.stdout)
        self.assertEqual(len(as_data["sessions"]), 1)
        self.assertIn("[hidden]", as_data["sessions"][0]["last_user"])
        self.assertIn("[hidden]", as_data["sessions"][0]["last_agent"])
        self.assertEqual(as_data["not_shown"]["work_sessions_under_~/wrk"], 1)

        # Direct query `agy-status cid-wrk` must ALSO refuse to reveal hidden ~/wrk session
        p_as_q = subprocess.run([sys.executable, AGY_STATUS, "cid-wrk"], capture_output=True, text=True, env=env, timeout=15)
        self.assertFalse(json.loads(p_as_q.stdout)["found"])
        self.assertNotIn("EMPLOYER_AGY_SECRET_TITLE", p_as_q.stdout)

    # --- Item 10: `claude-mcp` propagates MCP clientInfo.name and explicit `from` ---
    def test_item10_claude_mcp_sender_from_client_info_and_override(self) -> None:
        env = self.base_env()
        asks_log = os.path.join(self.tmp, "mcp_asks.jsonl")
        fake_door = os.path.join(self.door_root, "bin", "door")
        make_exec(
            fake_door,
            f"""#!/usr/bin/env python3
import json, sys
with open({asks_log!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
print("20261207T000000Z-mcp-123456")
""",
        )

        p = subprocess.run(
            [sys.executable, CLAUDE_MCP],
            input="\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "Antigravity (macOS)"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "claude_ask", "arguments": {"request": "From clientInfo"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "claude_ask", "arguments": {"request": "Explicit sender", "from": "claude-code"}}}),
            ]) + "\n",
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(asks_log, encoding="utf-8") as lf:
            calls = [json.loads(line) for line in lf if line.strip()]
        self.assertEqual(calls[0][:3], ["ask", "--from", "Antigravity -macOS-"])
        self.assertEqual(calls[1][:3], ["ask", "--from", "claude-code"])

        # Also verify CLAUDE_MCP_FROM env fallback when initialize omits clientInfo
        env_from = dict(env)
        env_from["CLAUDE_MCP_FROM"] = "cursor-ide"
        p2 = subprocess.run(
            [sys.executable, CLAUDE_MCP],
            input="\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "claude_ask", "arguments": {"request": "From env"}}}),
            ]) + "\n",
            capture_output=True, text=True, env=env_from, timeout=15,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        with open(asks_log, encoding="utf-8") as lf:
            calls2 = [json.loads(line) for line in lf if line.strip()]
        self.assertEqual(calls2[-1][:3], ["ask", "--from", "cursor-ide"])

    def test_todoist_board_pull_scrubs_secrets_from_clerk_json(self) -> None:
        fake_claude = os.path.join(self.tmp, "fake_tb_claude")
        make_exec(
            fake_claude,
            """#!/usr/bin/env python3
import json, sys
_ = sys.stdin.read()
print("CLERK_JSON_BEGIN")
print(json.dumps({"tasks": [{"id": "B9", "content": "Build · Rotate sk-supersecretkey1234567890",
                             "labels": [], "checked": False}]}))
print("CLERK_JSON_END")
""",
        )
        env = self.base_env()
        env["TODOIST_BOARD_CLAUDE"] = fake_claude
        env["INBOX_CC_CONFIG"] = self.cfg_path
        tb_bin = os.path.join(BIN_DIR, "todoist-board")
        p = subprocess.run([sys.executable, tb_bin, "pull", "--json"], capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("sk-supersecretkey", p.stdout)
        self.assertIn("[hidden]", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
