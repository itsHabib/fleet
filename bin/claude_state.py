"""What every Claude session on this Mac is doing, read from files on disk.

Read-only. No process is listed or signalled. Sources, and nothing else:
  - the Claude app's own session records:
    ~/Library/Application Support/Claude/claude-code-sessions/*/*/local_*.json
  - session transcripts: ~/.claude/projects/<folder>/<session>.jsonl, and their agents'
    transcripts in <session>/subagents/agent-*.jsonl (+ .meta.json)
  - the door's request files next to this script (state/, results/)

Sessions whose folder is under ~/wrk (employer work) are never described, only counted.
Text taken from transcripts is shortened and passed through a secret filter.
Used by bin/claude-mcp (the MCP server dot calls) and bin/claude-status (the same, on a terminal).
"""
import datetime
import glob
import json
import os
import re
import time

HOME = os.environ.get("CLAUDE_STATE_HOME") or os.path.expanduser("~")
APP = os.path.join(HOME, "Library", "Application Support", "Claude", "claude-code-sessions")
PROJECTS = os.path.join(HOME, ".claude", "projects")
DOOR = os.environ.get("CLAUDE_STATE_DOOR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HIDDEN = (os.path.realpath(os.path.join(HOME, "wrk")),)  # resolved, so a symlinked home still matches
WORKING_SEC = 300          # an agent transcript written this recently means that agent is working
STUCK_SEC = 900            # a turn silent this long mid-way means a prompt is waiting or the session died
WAITING_MAX_DAYS = 14      # how far back an open question to the operator is still shown
TAIL_BYTES = 2_000_000
USAGE = re.compile(r"out of (extra )?usage|usage limit|usage credits|rate.?limit|\b429\b", re.I)
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\b[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)[A-Z0-9_]*\s*[=:]\s*['\"]?[^\s'\"]{8,}"
    r"|sk-[A-Za-z0-9_\-]{16,}|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{12,}|re_[A-Za-z0-9_]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z_\-]{30,}"
    r"|AKIA[0-9A-Z]{16}|[Bb]earer\s+[A-Za-z0-9._\-]{16,}|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    r"|(?=[A-Za-z0-9+=_]*[A-Z])(?=[A-Za-z0-9+=_]*[a-z])(?=[A-Za-z0-9+=_]*[0-9])[A-Za-z0-9+=_]{40,}", re.S)
ORDER = ("working", "waiting_on_human", "stuck", "stopped", "ready_for_review", "done", "idle")
MEANING = {
    "working": "a turn is under way (model call or tool running, last write under 15 minutes ago), "
               "or its agents wrote in the last 5 minutes",
    "waiting_on_human": "its last turn ended with a question or a blocker for the operator, or it is asking one now",
    "stuck": "a turn started and nothing has been written for 15+ minutes: a permission prompt is waiting, "
             "or the session was closed mid-turn",
    "stopped": "its last attempt ended in an error and nothing has worked since (for example out of usage credits)",
    "ready_for_review": "its last turn says the work is ready for review",
    "done": "its last turn says the work is complete",
    "idle": "nothing running and nothing asked",
}


# ---------- small helpers ----------

def now():
    return time.time()


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        return None


def local(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%a %H:%M") if ts else None


def ago(ts):
    if not ts:
        return None
    m = int(max(0, now() - ts) / 60)
    if m < 120:
        return "%d min ago" % m
    return "%d h ago" % (m // 60) if m < 2880 else "%d days ago" % (m // 1440)


def clean(text, limit=300):
    if not text:
        return ""
    text = SECRET.sub("[hidden]", " ".join(str(text).split()))
    return text if len(text) <= limit else text[:limit - 1] + "…"


def is_hidden(cwd):
    real = os.path.realpath(cwd or "/nonexistent")
    return any(real == p or real.startswith(p + os.sep) for p in HIDDEN)


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ---------- transcripts ----------

def transcript_index():
    """{session id: path} for every top-level transcript under ~/.claude/projects."""
    out = {}
    try:
        folders = list(os.scandir(PROJECTS))
    except OSError:
        return out
    for d in folders:
        if not d.is_dir():
            continue
        try:
            for f in os.scandir(d.path):
                if f.name.endswith(".jsonl"):
                    out[f.name[:-6]] = f.path
        except OSError:
            pass
    return out


def tail_records(path, nbytes=TAIL_BYTES):
    out = []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > nbytes:
                f.seek(size - nbytes)
                f.readline()
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def human_text(rec):
    """Text a person typed (Operator, or someone through Remote Control), else None.
    System notes, task notifications and agent hand-backs are not human text."""
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isSidechain"):
        return None
    c = (rec.get("message") or {}).get("content")
    if isinstance(c, str):
        blocks = [c]
    elif isinstance(c, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
            return None
        blocks = [x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text"]
    else:
        return None
    kept = [b.strip() for b in blocks if b.strip() and not b.lstrip().startswith("<")]
    return " ".join(kept) or None


def read_transcript(path):
    """Where the session's last turn stands, from the tail of its transcript.

    turn: 'running' (model call in flight, tool running, or result just returned),
          'ended' (final answer written), 'failed' (the last attempt was an API error), or None."""
    info = {"turn": None, "last_main": None, "last_ok": None, "last_good": None, "error": None, "texts": [],
            "wrap": None, "ask": None, "pending": None, "last_human": None, "last_human_text": None,
            "cwd": None, "branch": None}
    pending = {}
    for r in tail_records(path):
        ts = parse_ts(r.get("timestamp"))
        kind = r.get("type")
        info["cwd"] = r.get("cwd") or info["cwd"]
        info["branch"] = r.get("gitBranch") or info["branch"]
        if kind not in ("assistant", "user", "api-request", "system") or not ts:
            continue  # bookkeeping lines the app appends to old transcripts say nothing about activity
        msg = r.get("message") or {}
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        if kind == "assistant" and r.get("isApiErrorMessage"):
            text = " ".join(x.get("text", "") for x in content if isinstance(x, dict)) or r.get("error") or "API error"
            info["error"] = (ts, text, r.get("apiError") or r.get("error"), r.get("apiErrorStatus"))
            info["turn"], info["last_main"] = "failed", ts
            continue
        info["last_main"] = info["last_ok"] = ts
        if kind == "system":
            if r.get("subtype") in ("stop_hook_summary", "turn_duration"):
                info["turn"] = "ended"
            continue
        if kind == "api-request":
            info["turn"] = "running"
            continue
        if kind == "user":
            for x in content:
                if isinstance(x, dict) and x.get("type") == "tool_result":
                    pending.pop(x.get("tool_use_id"), None)
            h = human_text(r)
            if h:
                info["last_human"], info["last_human_text"] = ts, h
            info["turn"] = "running"
            continue
        info["last_good"] = ts  # a real model reply
        uses = [x for x in content if isinstance(x, dict) and x.get("type") == "tool_use"]
        for x in content:
            if isinstance(x, dict) and x.get("type") == "text" and x.get("text", "").strip():
                info["texts"].append((ts, x["text"]))
        for x in uses:
            pending[x.get("id")] = (ts, x.get("name"))
            if x.get("name") == "mcp__ccd_turn__wrap_up":
                info["wrap"] = (ts, x.get("input") or {})
            elif x.get("name") == "AskUserQuestion":
                info["ask"] = (ts, x.get("input") or {})
        info["turn"] = "ended" if not uses and msg.get("stop_reason") in ("end_turn", "stop_sequence") \
            and any(isinstance(x, dict) and x.get("type") == "text" for x in content) else "running"
    if pending:
        info["pending"] = max(pending.values())
    info["texts"] = info["texts"][-6:]
    return info


def agents_working(path, sid):
    """Agents of this session whose transcripts were written in the last few minutes."""
    out = []
    d = os.path.join(os.path.dirname(path), sid, "subagents")
    try:
        entries = list(os.scandir(d))
    except OSError:
        return out
    for f in entries:
        if not f.name.endswith(".jsonl"):
            continue
        m = mtime(f.path)
        if not m or now() - m > WORKING_SEC:
            continue
        meta = read_json(f.path[:-6] + ".meta.json") or {}
        out.append({"doing": clean(meta.get("description") or f.name[:-6], 120),
                    "model": meta.get("model"), "last_write": ago(m)})
    return out


# ---------- one session ----------

def session_view(rec, path, detail=False):
    """State of one Claude app session, from its record and (if recent) its transcript."""
    ms = lambda k: (rec.get(k) or 0) / 1000 or None
    sid = rec.get("cliSessionId") or rec.get("lastAssistantCliSessionId")
    tr = read_transcript(path) if path else {}
    last_main = tr.get("last_main")
    agents = agents_working(path, sid) if path else []
    fresh = rec.get("postTurnSummary") if rec.get("postTurnSummaryFor") and \
        rec.get("postTurnSummaryFor") == rec.get("lastAssistantUuid") else None
    fresh = fresh or {}
    spoken_to = max(filter(None, [tr.get("last_human"), ms("latestUserFrameAt")]), default=0)
    wrap = tr.get("wrap")
    wrap_now = wrap if wrap and wrap[0] >= spoken_to else None
    pend = tr.get("pending")
    ask = tr.get("ask")
    ask_now = ask if ask and pend and pend[1] == "AskUserQuestion" and ask[0] >= spoken_to else None
    # An error counts while nothing has gone right since it: from the transcript, else the app's record.
    terr = tr.get("error")
    # After an error, a new event (a task result, a message) starts a fresh attempt that usually fails
    # again within seconds. Count the session as recovered only once a real reply came after the error,
    # or a fresh attempt has been in flight for over 30 seconds.
    recovered = bool(terr) and ((tr.get("last_good") or 0) > terr[0] or
                                (tr.get("turn") == "running" and now() - (last_main or 0) > 30))
    running = tr.get("turn") == "running"
    quiet = now() - (last_main or 0)
    if terr and not recovered:          # the transcript's latest outcome is an error
        err, err_now = terr[1], True
        usage = terr[2] == "model_requires_usage_credits" or terr[3] == 429 or bool(USAGE.search(terr[1]))
    elif terr:                          # it failed, then worked again
        err, err_now, usage = None, False, False
    else:                               # nothing in the transcript tail: the app's record may know
        err = rec.get("error") or (rec.get("lastTurnReport") if rec.get("lastTurnCutShort") else None)
        err_at = ms("errorAt") or ms("lastTurnEdgeAt") or 0
        err_now = bool(err) and (not last_main or err_at >= last_main - 60) and not (running and quiet < STUCK_SEC)
        usage = bool(err_now and USAGE.search(err or ""))
    needs = fresh.get("needs_action") or (wrap_now[1].get("ask") if wrap_now else "") or \
        (clean(json.dumps(ask_now[1].get("questions", "")), 300) if ask_now else "")
    blocked = fresh.get("status_category") == "blocked" or bool(wrap_now and wrap_now[1].get("blocked"))

    if err_now:
        state = "stopped"
    elif running and ask_now:
        state = "waiting_on_human"
    elif running and quiet < STUCK_SEC:
        state = "working"
    elif running:
        state = "stuck"
    elif agents:
        state = "working"
    elif needs or blocked:
        state = "waiting_on_human"
    elif fresh.get("status_category") == "review_ready":
        state = "ready_for_review"
    elif fresh.get("status_category") == "completed":
        state = "done"
    else:
        state = "idle"

    texts = tr.get("texts") or []
    summary = fresh.get("status_detail") or (wrap_now[1].get("recap") if wrap_now else "") or \
        (rec.get("turnWrapUp") or {}).get("description") or (texts[-1][1] if texts else "")
    parent = rec.get("spawnedFrom") or {}
    prs = [{"pr": "%s#%s" % (p.get("repo"), p.get("prNumber")), "state": p.get("state"), "url": p.get("url")}
           for p in (rec.get("prs") or [])[-3:] if isinstance(p, dict)]
    last = max(filter(None, [ms("lastActivityAt"), last_main]), default=None)
    view = {
        "id": rec.get("sessionId"),
        "title": clean(rec.get("title") or tr.get("last_human_text") or "(untitled)", 80),
        "folder": rec.get("cwd"),
        "branch": rec.get("branch") or tr.get("branch"),
        "state": state,
        "summary": clean(summary, 300),
        "needs_from_human": clean(needs, 300),
        "error": clean(err, 200) if err_now else "",
        "out_of_usage": bool(err_now and usage),
        "agents_working": agents,
        "started_by": ({"id": parent.get("sessionId"), "name": parent.get("name")} if parent else None),
        "last_activity": local(last), "last_activity_ago": ago(last),
        "last_message_from_human": ago(ms("latestUserFrameAt") or tr.get("last_human")),
        "pull_requests": prs,
        "model": rec.get("model"),
        "remote_control": bool(rec.get("remoteControlUserEnabled")),
        "_t": last or 0,
    }
    if state == "stuck":
        view["stuck_on"] = ("%s, called %s" % (pend[1], ago(pend[0]))) if pend else \
            "a model call or tool started %s and nothing since" % ago(last_main)
    if detail:
        view["last_messages"] = [{"at": local(t), "text": clean(x, 600)} for t, x in texts[-5:]]
        view["last_from_human"] = clean(tr.get("last_human_text"), 300)
        view["transcript"] = path
        view["turns"] = rec.get("completedTurns")
        view["permission_mode"] = rec.get("permissionMode")
    return view


# ---------- the door ----------

def door_requests(hours=24, open_only=False):
    out = []
    for f in sorted(glob.glob(os.path.join(DOOR, "state", "*.json"))):
        st = read_json(f)
        if not st:
            continue
        created = parse_ts(st.get("created"))
        is_open = st.get("state") in ("queued", "working")
        if (open_only and not is_open) or (not is_open and created and now() - created > hours * 3600):
            continue
        heading = ""
        try:
            with open(os.path.join(DOOR, "results", st["id"] + ".md")) as r:
                heading = next((l.lstrip("# ").strip() for l in r if l.startswith("#")), "")
        except OSError:
            pass
        hb = mtime(os.path.join(DOOR, "state", st["id"] + ".hb"))
        out.append({"id": st["id"], "state": st.get("state"), "kind": st.get("kind"), "from": st.get("from"),
                    "asked": ago(created), "folder": st.get("cwd"), "request": clean(st.get("title"), 120),
                    "result": clean(heading, 200), "board_task": st.get("task"),
                    "heartbeat": ago(hb) if is_open else None, "reason": st.get("reason")})
    return out


def door_result(rid):
    rid = os.path.basename(rid)
    try:
        with open(os.path.join(DOOR, "results", rid + ".md")) as f:
            return SECRET.sub("[hidden]", f.read()[:8000])
    except OSError:
        st = read_json(os.path.join(DOOR, "state", rid + ".json"))
        return ("No result yet; the request is %s." % st["state"]) if st else "No request with id %s." % rid


# ---------- everything ----------

def app_records():
    out = []
    for f in glob.glob(os.path.join(APP, "*", "*", "local_*.json")):
        rec = read_json(f)
        if rec and rec.get("sessionId"):
            out.append(rec)
    return out


def snapshot(hours=24):
    """Every Claude session active in the last `hours`, plus any still waiting on Operator."""
    t0 = now()
    index = transcript_index()
    known, sessions = set(), []
    hidden = archived = older = 0
    for rec in app_records():
        sid = rec.get("cliSessionId")
        known.update(filter(None, [sid, rec.get("lastAssistantCliSessionId")] + (rec.get("priorCliSessionIds") or [])))
        if rec.get("isArchived"):
            archived += 1
            continue
        if is_hidden(rec.get("cwd")):
            hidden += 1
            continue
        path = index.get(sid)
        # The app's own activity time; a transcript's file time is not used because the app appends
        # bookkeeping lines to old transcripts.
        age = t0 - (rec.get("lastActivityAt") or 0) / 1000
        if age > hours * 3600:
            # outside the window: shown only if its last turn left something for the operator
            fresh = rec.get("postTurnSummary") or {}
            current = rec.get("postTurnSummaryFor") == rec.get("lastAssistantUuid")
            if not (current and (fresh.get("needs_action") or fresh.get("status_category") == "blocked")) \
                    or age > WAITING_MAX_DAYS * 86400:
                older += 1
                continue
        sessions.append(session_view(rec, path))
    sessions.sort(key=lambda v: (ORDER.index(v["state"]), -v.pop("_t")))
    door = door_requests(hours)
    known.update(read_json(f).get("session_id", "") for f in glob.glob(os.path.join(DOOR, "state", "*.json"))
                 if read_json(f))
    others = []
    for sid, path in index.items():
        m = mtime(path)
        if sid in known or not m or t0 - m > hours * 3600:
            continue
        tr = read_transcript(path)
        last_main = tr.get("last_main")
        if not last_main or t0 - last_main > hours * 3600:
            continue
        if is_hidden(tr.get("cwd")):
            hidden += 1
            continue
        texts = tr.get("texts") or []
        others.append({"session": sid, "folder": tr.get("cwd"), "last_ask": clean(tr.get("last_human_text"), 120),
                       "working": tr.get("turn") == "running" and t0 - last_main < STUCK_SEC,
                       "last_activity_ago": ago(last_main), "_t": last_main,
                       "error": clean(tr["error"][1], 160) if tr.get("turn") == "failed" else "",
                       "last_said": clean(texts[-1][1] if texts else "", 200)})
    others.sort(key=lambda o: -o.pop("_t"))
    counts = {s: sum(1 for v in sessions if v["state"] == s) for s in ORDER}
    return {
        "as_of": datetime.datetime.now().strftime("%Y-%m-%d %H:%M %Z").strip() or datetime.datetime.now().isoformat(),
        "window_hours": hours,
        "counts": counts,
        "sessions": sessions,
        "door_requests": door,
        "terminal_and_headless_runs": others[:20],
        "not_shown": {"work_sessions_under_~/wrk": hidden, "archived": archived,
                      "inactive_for_longer_than_window": older, "more_headless_runs": max(0, len(others) - 20)},
        "states_mean": MEANING,
        "limits": ["Cloud sessions on claude.ai are not on this Mac and are not shown.",
                   "'working' means written to in the last 3 minutes; it cannot tell a long silent command from a "
                   "frozen one until 15 minutes pass.",
                   "Summaries are the Claude app's own end-of-turn summaries or the session's last words; "
                   "they are what the session said, not checked facts."],
        "took_seconds": round(now() - t0, 2),
    }


def find_session(query):
    """One session by id, id prefix, transcript id or title words."""
    q = (query or "").strip().lower()
    if not q:
        return None
    index = transcript_index()
    recs = [r for r in app_records() if not is_hidden(r.get("cwd"))]
    exact = [r for r in recs if q in (r.get("sessionId", "").lower(), (r.get("cliSessionId") or "").lower())]
    prefix = [r for r in recs if r.get("sessionId", "").lower().startswith(q) or
              r.get("sessionId", "").lower().startswith("local_" + q)]
    titled = [r for r in recs if q in (r.get("title") or "").lower()]
    pick = exact or prefix or sorted(titled, key=lambda r: -(r.get("lastActivityAt") or 0))
    if not pick:
        return None
    rec = pick[0]
    view = session_view(rec, index.get(rec.get("cliSessionId")), detail=True)
    view.pop("_t", None)
    return view
