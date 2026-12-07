"""Claude Code's own tokens, read from its transcripts (a reader, not a hook): rows shaped like the journal's.

    ~/.claude/projects/<folder>/<session>.jsonl and the subagents' transcripts below <session>/ hold one record per
    content block of each API response; the response's usage is on every one of them. Each response counts once.

The rows are never written to usage.jsonl: route.py's token estimates read that file, and Claude Code's own calls are
not the router's. Root: ASK_CLAUDE_PROJECTS, else $CLAUDE_CONFIG_DIR/projects, else ~/.claude/projects.
"""
import glob
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import route

PROVIDER = "claude-code"


def projects_root():
    root = os.environ.get("ASK_CLAUDE_PROJECTS")
    if root:
        return os.path.expanduser(root)
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    if config:
        return os.path.join(os.path.expanduser(config), "projects")
    return os.path.join(route.HOME, ".claude", "projects")


def transcript_files(root=None):
    """<root>/*/*.jsonl and every .jsonl below a session folder (<root>/*/<session>/**/*.jsonl, the subagents')."""
    root = root or projects_root()
    return sorted(set(glob.glob(os.path.join(glob.escape(root), "*", "**", "*.jsonl"), recursive=True)))


def _stamp(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _count(usage, key):
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _records(paths):
    """(key, ts, record) of every assistant record with usage; lines that do not parse are skipped."""
    for path in paths:
        try:
            handle = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for number, line in enumerate(handle):
                if '"usage"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("type") != "assistant":
                    continue
                msg = rec.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                    continue
                ts = _stamp(rec.get("timestamp"))
                if ts is None:
                    continue
                if msg.get("model") == "<synthetic>":
                    continue  # Claude Code's own notes (an error, an interruption), not an API response
                if msg.get("id"):  # one response, written as a record per content block, shares its message id
                    key = ("response", msg["id"])
                elif rec.get("uuid"):
                    key = ("uuid", rec["uuid"])
                else:
                    key = ("line", path, number)
                yield key, ts, rec


def rows(since=None, until=None, root=None, machine=None):
    """One journal-shaped row per API response with since <= its timestamp (<= until), oldest first:
    {"ts", "time", "provider": "claude-code", "model", "project", "tokens": {"in", "out", "cached_in", "cache_write"}}.
    A response written as several records counts once: the latest timestamp wins (a tie: the larger output_tokens).
    ask.py --claude's own calls (run in route.CACHE_DIR/claude-room) are skipped: the journal has them."""
    if machine is None:
        machine = route.load_machine()
    room = os.path.join(route.CACHE_DIR, "claude-room")
    best = {}
    for key, ts, rec in _records(transcript_files(root)):
        old = best.get(key)
        if old is not None:
            out_new = _count(rec["message"]["usage"], "output_tokens")
            out_old = _count(old[1]["message"]["usage"], "output_tokens")
            if (ts, out_new) < (old[0], out_old):
                continue
        best[key] = (ts, rec)
    tags, out = {}, []
    for ts, rec in sorted(best.values(), key=lambda pair: pair[0]):
        if (since is not None and ts < since) or (until is not None and ts > until):
            continue
        cwd = str(rec.get("cwd") or "")
        if cwd not in tags:
            in_room = route.longest_holding(cwd, {room: "room"}, lambda word: word) is not None
            # The record's own folder decides: no flag, no ASK_TAG; "" (no cwd) is untagged.
            tags[cwd] = None if in_room else route.resolve_project(cwd=cwd, env={}, machine=machine)["project"]
        if tags[cwd] is None:
            continue
        msg = rec["message"]
        usage = msg["usage"]
        out.append({"ts": round(ts, 3), "time": rec.get("timestamp"), "provider": PROVIDER, "model": msg.get("model"),
                    "project": tags[cwd],
                    "tokens": {"in": _count(usage, "input_tokens"), "out": _count(usage, "output_tokens"),
                               "cached_in": _count(usage, "cache_read_input_tokens"),
                               "cache_write": _count(usage, "cache_creation_input_tokens")}})
    return out
