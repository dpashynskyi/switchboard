"""Tests of project tags in token accounting: resolve_project, the journal's project and cwd, Claude Code's transcripts,
limits.py --tokens and the stats push leaving cwd behind."""
import json
import os

# The tests read a frozen roles file, not the live roles.json.
os.environ["ASK_ROLES"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_roles.json")
os.environ["ASK_LANG"] = "uk"  # the tests read the Ukrainian words; test_limits checks the English ones too
import tempfile as _tempfile
# A machine's own machine.json, roles.json and journal never decide a test.
os.environ["ASK_CONFIG_DIR"] = _tempfile.mkdtemp(prefix="ask-test-config-")
os.environ["ASK_CACHE_DIR"] = _tempfile.mkdtemp(prefix="ask-test-cache-")
# Nor a tag or a transcript folder of the shell the tests run in.
for _name in ("ASK_TAG", "ASK_CLAUDE_PROJECTS", "CLAUDE_CONFIG_DIR"):
    os.environ.pop(_name, None)
import contextlib
import io
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import ask
import claude_tokens
import limits
import route
import stats_push

T0 = 1796119200.0  # 2026-12-01T10:00:00Z


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def assistant(cwd, ts, msg_id=None, request=None, uuid=None, model="claude-opus-5-5", inp=0, out=0, cached=0, write=0):
    rec = {"type": "assistant", "cwd": cwd, "timestamp": iso(ts),
           "message": {"model": model, "role": "assistant", "content": [{"type": "text", "text": "x"}],
                       "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": cached,
                                 "cache_creation_input_tokens": write}}}
    if msg_id:
        rec["message"]["id"] = msg_id
    if request:
        rec["requestId"] = request
    if uuid:
        rec["uuid"] = uuid
    return rec


def write_lines(path, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for item in items:
            handle.write((item if isinstance(item, str) else json.dumps(item)) + "\n")


class Room(unittest.TestCase):
    """A temp folder of its own per test: the work tree, the machine.json, the journal and the transcripts."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ask-test-tags-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.work = os.path.join(self.tmp, "work", "districtcyber")
        self.other = os.path.join(self.tmp, "elsewhere")
        for folder in (self.work, os.path.join(self.work, "sub"), self.other):
            os.makedirs(folder, exist_ok=True)
        self.machine = {"project_paths": {self.work: "work"}}
        self.machine_path = os.path.join(self.tmp, "machine.json")
        with open(self.machine_path, "w", encoding="utf-8") as handle:
            json.dump(self.machine, handle)
        self.journal_path = os.path.join(self.tmp, "usage.jsonl")
        self.root = os.path.join(self.tmp, "projects")
        os.makedirs(self.root, exist_ok=True)
        env = mock.patch.dict(os.environ, {"ASK_CLAUDE_PROJECTS": self.root})
        env.start()
        self.addCleanup(env.stop)
        for name in ("ASK_TAG", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)
        for patcher in (mock.patch.object(route, "MACHINE_PATH", self.machine_path),
                        mock.patch.object(route, "JOURNAL_PATH", self.journal_path)):
            patcher.start()
            self.addCleanup(patcher.stop)


class ResolveProjectTests(Room):
    def test_order_flag_env_longest_folder_untagged(self):
        inner = os.path.join(self.work, "sub")
        machine = {"project_paths": {self.work: "work", inner: " Inner ", self.other: ""}}
        env = {"ASK_TAG": "Env"}
        self.assertEqual(route.resolve_project("Flag", env, inner, machine), {"project": "flag", "source": "--tag"})
        self.assertEqual(route.resolve_project(None, env, inner, machine), {"project": "env", "source": "ASK_TAG"})
        self.assertEqual(route.resolve_project("  ", env, inner, machine)["project"], "env")  # an empty flag is no tag
        deep = os.path.join(inner, "a", "b")
        os.makedirs(deep)
        self.assertEqual(route.resolve_project(None, {}, deep, machine),
                         {"project": "inner", "source": "project_paths", "folder": inner})
        self.assertEqual(route.resolve_project(None, {}, self.work, machine)["project"], "work")
        # An empty word is no rule; a folder whose name only starts like a rule's is not under it.
        self.assertEqual(route.resolve_project(None, {}, self.other, machine), {"project": "untagged", "source": "default"})
        neighbour = self.work + "-old"
        os.makedirs(neighbour)
        self.assertEqual(route.resolve_project(None, {}, neighbour, machine)["project"], "untagged")
        self.assertEqual(route.resolve_project(None, {}, os.path.join("~", "work"), {"project_paths": {"~": "home"}})["project"],
                         "home")

    def test_empty_folder_rule_never_matches(self):
        machine = {"project_paths": {"": "oops", self.work: "work"}}
        self.assertEqual(route.resolve_project(cwd=self.other, env={}, machine=machine)["project"], "untagged")

    def test_env_given_reads_machine_only_when_given(self):
        # machine.json holds the folder, but with env given and no machine the test stays isolated.
        self.assertEqual(route.resolve_project(None, {}, self.work)["project"], "untagged")
        self.assertEqual(route.resolve_project(cwd=self.work)["project"], "work")  # the real path reads machine.json

    def test_context_by_path_keeps_its_rules(self):
        machine = {"context_paths": {self.tmp: "personal", self.work: "Work", os.path.join(self.work, "sub"): "bogus"}}
        self.assertEqual(route.context_by_path(os.path.join(self.work, "sub"), machine),
                         {"context": "work", "folder": self.work})
        self.assertEqual(route.context_by_path(self.other, machine), {"context": "personal", "folder": self.tmp})
        self.assertIsNone(route.context_by_path("", machine))
        self.assertIsNone(route.context_by_path(self.other, {"context_paths": ["not", "a", "map"]}))
        self.assertIsNone(route.context_by_path(self.other, {"project_paths": {self.tmp: "work"}}))


class JournalTagTests(Room):
    def read(self):
        with open(self.journal_path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def test_row_carries_project_and_cwd(self):
        route.journal("ask.py", "review", "m", "codex", "m", tokens={"in": 5, "out": 2}, journal_path=self.journal_path,
                      cwd=os.path.join(self.work, "sub"))
        route.journal("ask.py", "review", "m", "codex", "m", journal_path=self.journal_path, cwd=self.other)
        with mock.patch("os.getcwd", return_value=self.work):
            route.journal("ask.py", None, "m", "agy", "m", status="refused", journal_path=self.journal_path)
        first, second, third = self.read()
        self.assertEqual((first["project"], first["cwd"]), ("work", os.path.join(self.work, "sub")))
        self.assertEqual(first["tokens"]["in"], 5)
        self.assertEqual(first["tokens"]["total"], 7)
        self.assertEqual((second["project"], second["cwd"]), ("untagged", self.other))
        self.assertEqual((third["project"], third["cwd"]), ("work", self.work))  # a tokenless refusal is tagged too

    def test_explicit_project_wins_then_ask_tag(self):
        route.journal("ask.py", None, "m", "agy", "m", project=" Personal", journal_path=self.journal_path, cwd=self.work)
        with mock.patch.dict(os.environ, {"ASK_TAG": "side"}):
            route.journal("ask.py", None, "m", "agy", "m", journal_path=self.journal_path, cwd=self.work)
            route.journal("ask.py", None, "m", "agy", "m", project="own", journal_path=self.journal_path, cwd=self.work)
        self.assertEqual([row["project"] for row in self.read()], ["personal", "side", "own"])

    def test_events_and_verdicts_carry_no_project(self):
        route.journal_event("handoff", journal_path=self.journal_path, id="x")
        self.assertNotIn("project", self.read()[0])

    def test_ask_passes_its_tag_to_every_journal_call(self):
        with mock.patch.object(route, "journal") as journal, mock.patch.object(ask, "TAG", "work"):
            ask._refused("ask.py", "review", {"model": "m", "provider": "agy"}, {"context": "work"})
        self.assertEqual(journal.call_args.kwargs["project"], "work")
        with mock.patch.object(route, "journal") as journal, mock.patch.object(ask, "TAG", None):
            ask._refused("ask.py", "review", {"model": "m", "provider": "agy"}, {"context": "work"})
        self.assertNotIn("project", journal.call_args.kwargs)  # the journal resolves ASK_TAG or the folder

    def test_ask_claude_tokens_reach_the_journal(self):
        reply = {"result": "hi", "session_id": "s", "usage": {"input_tokens": 12, "output_tokens": 3,
                                                               "cache_read_input_tokens": 400,
                                                               "cache_creation_input_tokens": 20}}
        done = subprocess.CompletedProcess([], 0, stdout=json.dumps(reply), stderr="")
        with mock.patch.object(ask.subprocess, "run", return_value=done), \
                mock.patch.dict(os.environ, {"ASK_CLAUDE_CMD": "claude"}):
            tokens = ask.ask_claude("claude-opus-5-5", "q", None, 10)[2]
        self.assertEqual(tokens, {"in": 12, "out": 3, "total": 15, "cached_in": 400, "cache_write": 20})
        row = route.journal("ask.py", None, "claude-opus-5-5", "claude-subscription", "claude-opus-5-5", tokens=tokens,
                            journal_path=self.journal_path, cwd=self.work)
        self.assertEqual((row["tokens"]["in"], row["tokens"]["out"], row["tokens"]["total"], row["tokens"]["cached_in"]),
                         (12, 3, 15, 400))
        self.assertEqual(row["tokens"]["cache_write"], 20)


class ClaudeTokensTests(Room):
    def fixture(self):
        work, sub = self.work, os.path.join(self.work, "sub")
        room = os.path.join(route.CACHE_DIR, "claude-room")
        session = os.path.join(self.root, "-work-districtcyber", "s1.jsonl")
        write_lines(session, [
            {"type": "user", "cwd": work, "timestamp": iso(T0), "message": {"role": "user", "content": "q"}},
            assistant(work, T0 + 10, "m1", "q1", inp=10, out=1, cached=100, write=5),
            assistant(work, T0 + 10, "m1", "q1", inp=10, out=7, cached=100, write=5),  # same response, final usage
            assistant(sub, T0 + 20, "m2", "q2", inp=3, out=4),
            "{not json",
            {"type": "assistant", "cwd": work, "timestamp": iso(T0 + 25), "message": {"id": "m9", "content": []}},
            assistant(work, T0 - 3600, "m0", "q0", inp=1000, out=1000),  # before the period
            assistant(work, T0 + 26, "m8", "q8", model="<synthetic>"),
        ])
        write_lines(os.path.join(self.root, "-work-districtcyber", "s1", "subagents", "agent-a.jsonl"), [
            assistant(work, T0 + 30, "m3", "q3", inp=1, out=2, cached=50, write=0),
            assistant(sub, T0 + 21, "m2", "q2", inp=3, out=9),  # a later record of m2 wins
        ])
        write_lines(os.path.join(self.root, "-room", "r.jsonl"), [assistant(room, T0 + 40, "m4", "q4", inp=99, out=99)])
        write_lines(os.path.join(self.root, "-elsewhere", "e.jsonl"), [
            assistant(self.other, T0 + 50, uuid="u1", inp=7, out=1),
            assistant(self.other, T0 + 51, uuid="u1", inp=7, out=2),
            assistant("", T0 + 52, uuid="u2", inp=1, out=1),
        ])

    def test_dedupe_subagents_room_tag_and_period(self):
        self.fixture()
        rows = claude_tokens.rows(since=T0, machine=self.machine)
        by_time = {round(r["ts"] - T0): r for r in rows}
        self.assertEqual(sorted(by_time), [10, 21, 30, 51, 52])
        self.assertEqual(by_time[10]["tokens"], {"in": 10, "out": 7, "cached_in": 100, "cache_write": 5})
        self.assertEqual(by_time[21]["tokens"]["out"], 9)
        self.assertEqual({k: by_time[k]["project"] for k in by_time},
                         {10: "work", 21: "work", 30: "work", 51: "untagged", 52: "untagged"})
        self.assertEqual(by_time[51]["tokens"]["out"], 2)
        self.assertTrue(all(r["provider"] == "claude-code" and r["model"] == "claude-opus-5-5" for r in rows))
        everything = claude_tokens.rows(machine=self.machine)
        self.assertEqual(len(everything), 6)  # with the record before the period
        self.assertEqual(len(claude_tokens.rows(since=T0, until=T0 + 25, machine=self.machine)), 2)

    def test_one_message_id_without_request_id_counts_once(self):
        write_lines(os.path.join(self.root, "-w", "s.jsonl"), [
            assistant(self.work, T0 + 1, "m1", uuid="u1", inp=5, out=1),
            assistant(self.work, T0 + 1, "m1", uuid="u2", inp=5, out=4),
        ])
        rows = claude_tokens.rows(since=T0, machine=self.machine)
        self.assertEqual([r["tokens"]["out"] for r in rows], [4])

    def test_root_from_env(self):
        self.assertEqual(claude_tokens.projects_root(), self.root)
        with mock.patch.dict(os.environ, {"ASK_CLAUDE_PROJECTS": "", "CLAUDE_CONFIG_DIR": self.tmp}):
            self.assertEqual(claude_tokens.projects_root(), os.path.join(self.tmp, "projects"))
        with mock.patch.dict(os.environ, {"ASK_CLAUDE_PROJECTS": "", "CLAUDE_CONFIG_DIR": ""}):
            self.assertEqual(claude_tokens.projects_root(), os.path.join(route.HOME, ".claude", "projects"))

    def test_never_writes_the_journal(self):
        self.fixture()
        claude_tokens.rows(since=T0, machine=self.machine)
        self.assertFalse(os.path.exists(self.journal_path))


class LimitsTokensTests(Room):
    def journal(self, project_rows=True):
        rows = [
            {"ts": T0 - 500, "provider": "codex", "tokens": {"in": 9999, "out": 9999, "total": 19998}},  # before tags
        ]
        if project_rows:
            rows += [
                {"ts": T0, "provider": "agy", "project": "work", "status": "refused",
                 "tokens": {"in": None, "out": None, "total": None}},
                {"ts": T0 + 1, "provider": "codex", "project": "work",
                 "tokens": {"in": 1000, "cached_in": 800, "out": 50, "total": 1050, "fresh": 200, "billed": 300}},
                {"ts": T0 + 2, "provider": "agy", "project": "work",
                 "tokens": {"in": 100, "cached_in": 30, "out": 20, "total": 150}},
                {"ts": T0 + 3, "provider": "agy", "project": "work", "tokens": {"in": None, "out": None, "total": 500}},
                {"ts": T0 + 4, "provider": "ollama", "project": "personal", "tokens": {"in": 5, "out": 5, "total": 10}},
                {"ts": T0 + 5, "type": "handoff", "project": "work", "tokens": {"in": 1, "out": 1}},
            ]
        write_lines(self.journal_path, rows + ["broken {"])
        write_lines(os.path.join(self.root, "-w", "s.jsonl"), [
            assistant(self.work, T0 + 6, "a", "b", inp=2, out=3, cached=40, write=10),
            assistant(self.work, T0 - 100, "c", "d", inp=1, out=1),
        ])

    def test_table_for_work_from_the_first_tagged_row(self):
        self.journal()
        with mock.patch.dict(os.environ, {"ASK_LANG": "en"}):
            text = limits.token_tables(tag="Work", now=T0 + 3600, machine=self.machine)
        lines = text.splitlines()
        start = time.strftime("%Y-%m-%d", time.localtime(T0))
        self.assertTrue(lines[0].startswith(f"Tokens, tag work: {start} to "), lines[0])
        self.assertIn("Claude Code tokens come from its transcripts", lines[0])
        self.assertEqual(lines[2:], [
            "| Provider | Rows | Fresh in | Cached in | Cache write | Out | Total |",
            "|---|---:|---:|---:|---:|---:|---:|",
            "| agy | 2 | 100 | 30 |  | 20 | 650 |",
            "| claude-code | 1 | 2 | 40 | 10 | 3 | 55 |",
            "| codex | 1 | 200 | 800 |  | 50 | 1\u202f050 |",
            "| **Total** | 4 | 302 | 870 | 10 | 73 | 1\u202f755 |",
        ])

    def test_every_tag_untagged_last_and_since(self):
        self.journal()
        write_lines(os.path.join(self.root, "-e", "e.jsonl"), [assistant(self.other, T0 + 7, "e", "f", inp=1, out=1)])
        text = limits.token_tables(now=T0 + 3600, machine=self.machine)
        titles = [line for line in text.splitlines() if line.startswith("Токени")]
        self.assertEqual([t.split(":")[0] for t in titles], ["Токени, тег personal", "Токени, тег work", "Токени, тег untagged"])
        earlier = limits.token_tables(tag="work", since=T0 - 1000, now=T0 + 3600, machine=self.machine)
        self.assertIn("| claude-code | 2 | 3 | 40 | 10 | 4 | 57 |", earlier)
        before = limits.token_tables(since=T0 - 1000, now=T0 + 3600, machine=self.machine)
        self.assertIn("| codex | 1 | 9\u202f999 | 0 |  | 9\u202f999 | 19\u202f998 |", before)  # an untagged row before tagging
        self.assertIn("Токени, тег nobody: рядків з", limits.token_tables(tag="nobody", now=T0 + 3600, machine=self.machine))

    def test_no_tagged_rows_is_one_line(self):
        self.journal(project_rows=False)
        with mock.patch.dict(os.environ, {"ASK_LANG": "en"}):
            text = limits.token_tables(now=T0 + 3600, machine=self.machine)
        self.assertEqual(text, "No journal row has a project tag yet: token accounting starts with the first tagged call.")

    def test_main_tokens_and_plain_limits_unchanged(self):
        self.journal()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict(os.environ, {"ASK_LANG": "en"}):
            self.assertEqual(limits.main(["--tokens", "--tag", "work"]), 0)
        self.assertIn("| codex | 1 | 200 | 800 |  | 50 | 1\u202f050 |", out.getvalue())
        with mock.patch.object(limits, "table", return_value="limits") as table, \
                contextlib.redirect_stdout(io.StringIO()) as plain:
            self.assertEqual(limits.main([]), 0)
        table.assert_called_once_with()
        self.assertEqual(plain.getvalue(), "limits\n")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            limits.main(["--tag", "work"])


class StatsPushTests(unittest.TestCase):
    def test_cwd_and_log_stay_local_project_goes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage.jsonl")
            write_lines(path, [{"ts": 1, "provider": "agy", "log": "/x/raw.log", "cwd": "/Users/x/work", "project": "work"}])
            batches = list(stats_push.journal_batches(path, {}, "mac"))
        self.assertEqual(batches[0][0], [{"ts": 1, "provider": "agy", "project": "work"}])


if __name__ == "__main__":
    unittest.main()
