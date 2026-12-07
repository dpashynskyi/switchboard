"""The week's limits of every pool as one small table.

    python ~/switchboard/skills/ask/limits.py # the table (markdown: it reads in a terminal too)
    python ~/switchboard/skills/ask/limits.py --claude-json FILE # first write the session's get_usage reply (a file, or - for
                                                                   # stdin) to ~/.cache/ask/claude_usage.json
    python ~/switchboard/skills/ask/limits.py --tokens [--tag work] [--since 2026-12-01] # tokens per provider and tag

The Claude subscription's limits only the session can read (its get_usage tool); the rest comes from the router's
cloud_state, the same numbers as --status and the dashboard.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import route

PROVIDER_ORDER = {"claude-subscription": 0, "codex": 1, "agy": 2}

# The words a person reads, in the language ASK_LANG names (uk, en); the limits band takes them from here too.
DEFAULT_LANG = "en"
WORDS = {
    "uk": {"preset_manual": "ручний", "preset_thrifty": "ощадливий", "preset_strong": "сильний", "preset_fast": "швидкий", "all_models": "усі моделі", "and": " і ", "d": "д", "h": "год", "min": "хв", "spent": "вичерпано",
           "skipped": "обходиться", "fast": "швидко", "calm": "спокійно", "resets_in": "скидання через {span}",
           "nested": "{name} входить у «усі моделі»: власний залишок {own}%, доступно {avail}% (менше з двох).",
           "title": "Тижневі ліміти, {stamp}", "head": "| Пул | Лишилось | Скидання через | Темп | Стан |",
           "burns_first": "Згорить першим: {name}, {pct}% за {span}.", "reservations": "Резерви: {n} ({models}).",
           "five_hour": "П'ятигодинні вікна: ", "over_half": "понад половину в кожному",
           "claude_stale": "Claude: цифр немає або вони старші за 6 год; сесія оновлює їх через get_usage (`--claude-json`).",
           "below_floor": "нижче порогу", "5h_below_floor": "5 год нижче порогу", "no_quotas": "квот немає",
           "sessions_working": ("сесія працює", "сесії працюють", "сесій працюють"),
           "sessions_idle": ("вільна", "вільні", "вільних"),
           "claude_missing": "⚠️ Claude: цифр немає", "claude_old": "⚠️ Claude: цифри {span} тому", "decimal": ",",
           "models_missing": "немає в живому списку: {what} (ask.py --models)",
           "models_new": "нові моделі: {what} (ask.py --models)",
           "tokens_none": "Жоден рядок журналу ще не має тегу проєкту: облік токенів почнеться з першого виклику з тегом.",
           "tokens_title": "Токени, тег {tag}: з {start} до {end}. Рядки: виклики з журналу з кількістю токенів і відповіді "
                            "Claude Code (без повторів); токени Claude Code взято з його транскриптів.",
           "tokens_head": "| Провайдер | Рядки | Нові на вході | Кеш на вході | Запис у кеш | На виході | Разом |",
           "tokens_total": "Разом", "tokens_empty": "Токени, тег {tag}: рядків з {start} немає."},
    "en": {"preset_manual": "manual", "preset_thrifty": "thrifty", "preset_strong": "strong", "preset_fast": "fast", "all_models": "all models", "and": " and ", "d": "d", "h": "h", "min": "min", "spent": "spent",
           "skipped": "skipped", "fast": "fast", "calm": "calm", "resets_in": "resets in {span}",
           "nested": "{name} sits inside \"all models\": its own {own}% left, {avail}% available (the smaller of the two).",
           "title": "Weekly limits, {stamp}", "head": "| Pool | Left | Resets in | Pace | State |",
           "burns_first": "Burns first: {name}, {pct}% in {span}.", "reservations": "Reservations: {n} ({models}).",
           "five_hour": "Five-hour windows: ", "over_half": "over half in each",
           "claude_stale": "Claude: no numbers, or older than 6 h; the session refreshes them with get_usage (`--claude-json`).",
           "below_floor": "below the floor", "5h_below_floor": "5 h below the floor", "no_quotas": "no quotas",
           "sessions_working": ("session working", "sessions working", "sessions working"),
           "sessions_idle": ("idle", "idle", "idle"),
           "claude_missing": "⚠️ Claude: no numbers", "claude_old": "⚠️ Claude: numbers {span} old", "decimal": ".",
           "models_missing": "not in the live list: {what} (ask.py --models)",
           "models_new": "new models: {what} (ask.py --models)",
           "tokens_none": "No journal row has a project tag yet: token accounting starts with the first tagged call.",
           "tokens_title": "Tokens, tag {tag}: {start} to {end}. Rows: journal calls with token counts and Claude Code "
                            "responses (each once); Claude Code tokens come from its transcripts.",
           "tokens_head": "| Provider | Rows | Fresh in | Cached in | Cache write | Out | Total |",
           "tokens_total": "Total", "tokens_empty": "Tokens, tag {tag}: no rows since {start}."},
}


def lang():
    # Blank is unset, in the band's TypeScript as here: the default, not English.
    value = (os.environ.get("ASK_LANG") or "").strip().lower() or DEFAULT_LANG
    return value if value in WORDS else "en"


def text(key, **fields):
    word = WORDS[lang()][key]
    return word.format(**fields) if fields and isinstance(word, str) else word


def pool_name(pool):
    label = str(pool.get("label") or pool.get("id") or "?")
    prov = pool.get("provider")
    if prov == "claude-subscription":
        part = label.split("·", 1)[1].strip() if "·" in label else label
        return "Claude, " + (text("all_models") if part.lower() == "all models" else part)
    if prov == "codex":
        return "ChatGPT (Codex)"
    if prov == "agy":
        short = label.replace(" Models", "").replace(" models", "").replace(" and ", text("and"))
        return "agy: " + short
    return label


def span(seconds):
    """4 d 23 h, 17 h 48 min, 25 min (in the reader's language)."""
    if seconds is None:
        return "?"
    m = max(0, int(seconds // 60))
    d, h, mins = m // 1440, (m // 60) % 24, m % 60
    if d:
        return f"{d} {text('d')} {h} {text('h')}"
    if h:
        return f"{h} {text('h')} {mins} {text('min')}"
    return f"{mins} {text('min')}"


def state_word(window, pool, rules):
    floor = float((rules.get("floors") or {}).get("weekly", 0.10))
    avail = route._available(window)
    pace = window.get("pace")
    if pool.get("quota_reached") or avail < floor:
        return text("spent")
    if pace is not None and float(pace) > float(rules.get("pace_skip", 2.0)):
        return text("skipped")
    if pace is not None and float(pace) > 1.5:
        return text("fast")
    return text("calm")


def write_claude_usage(raw, path=None):
    """Store get_usage's plan (the whole reply or its "plan") as the router reads it."""
    data = json.loads(raw)
    plan = data.get("plan") if isinstance(data.get("plan"), dict) else data
    windows = [{"label": w.get("label"), "percentUsed": w.get("percentUsed"), "resetsAt": w.get("resetsAt")}
               for w in plan.get("windows") or []]
    if not windows:
        raise ValueError("no windows in the get_usage reply")
    entry = {"read_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "plan": plan.get("plan"), "windows": windows, "source": "get_usage"}
    for container in (data, plan):
        extra = next((container[key] for key in ("extraUsage", "extra_usage")
                      if isinstance(container.get(key), dict)), None)
        if extra is not None:
            entry["extra_usage"] = extra
            break
    path = path or os.path.expanduser(os.environ.get("ASK_CLAUDE_USAGE_PATH") or route.CLAUDE_USAGE_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Atomic: the status line and the band read this file at any moment.
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(entry, handle, ensure_ascii=False)
    os.replace(tmp, path)
    return entry


def table(cs=None, rules=None, now=None):
    rules = rules or route.load_roles()
    cs = cs or route.cloud_state(rules=rules)
    rows, nested, short = [], [], []
    pools = sorted(cs.get("pools", []), key=lambda p: (PROVIDER_ORDER.get(p.get("provider"), 9), pool_name(p)))
    for p in pools:
        weekly = [w for w in p.get("windows") or [] if "week" in str(w.get("window", "")).lower()]
        for w in weekly[:1]:
            pace = w.get("pace")
            rows.append((pool_name(p), f"{route._available(w) * 100:.0f}%", span(w.get("resets_in_s")),
                         "?" if pace is None else f"×{float(pace):.1f}", state_word(w, p, rules)))
        for w in p.get("windows") or []:
            if "5h" in str(w.get("window", "")) and route._available(w) < 0.5:
                short.append(f"{pool_name(p)} {route._available(w) * 100:.0f}% ({text('resets_in', span=span(w.get('resets_in_s')))})")
        for w in p.get("windows") or []:
            if w.get("own_remaining_fraction") is not None and not p.get("stale"):
                nested.append(text("nested", name=pool_name(p), own=f"{float(w['own_remaining_fraction']) * 100:.0f}",
                                   avail=f"{route._available(w) * 100:.0f}"))
    burn = [(u, pool_name(p), w) for u, p, w in route.burning_pools(pools)]
    stamp = time.strftime("%H:%M", time.localtime(now)) if now else time.strftime("%H:%M")
    out = [text("title", stamp=stamp), "",
           text("head"),
           "|---|---:|---:|---:|---|"]
    out += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows]
    out.append("")
    if burn:
        _, name, w = max(burn, key=lambda t: t[0])
        out.append(text("burns_first", name=name, pct=f"{route._available(w) * 100:.0f}", span=span(w.get("resets_in_s"))))
    out += nested
    res = cs.get("reservations") or []
    if res:
        models = sorted({str(r.get("model") or r.get("name") or "?") for r in res})
        out.append(text("reservations", n=len(res), models=", ".join(models)))
    out.append(text("five_hour") + ("; ".join(short) if short else text("over_half")) + ".")
    sub = cs.get("claude_subscription") or {}
    if sub.get("status") in ("stale", "missing"):
        out.append(text("claude_stale"))
    return "\n".join(out)


def _row_ts(row):
    ts = row.get("ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    stamp = route._parse_iso_utc(row.get("time") or "")
    return stamp.timestamp() if stamp else None


def journal_rows(path=None):
    """The journal's call rows (no "type"), streamed; lines that do not parse are skipped."""
    try:
        handle = open(path or route.JOURNAL_PATH, encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and "type" not in row:
                yield row


def _int(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def token_parts(row):
    """(fresh in, cached in, cache write, out, total, counts) of one row, no part counted twice: Codex's in holds its
    cached part, so fresh is in - cached_in there; others' in is fresh. total is the sum of the parts; a row with only
    a total adds to total alone. counts: some token count is there (a row of the rows column)."""
    tok = row.get("tokens") if isinstance(row.get("tokens"), dict) else {}
    t_in, cached, write, out = (_int(tok.get(k)) for k in ("in", "cached_in", "cache_write", "out"))
    fresh = t_in
    if t_in is not None and row.get("provider") == "codex":
        fresh = max(0, t_in - (cached or 0))
    parts = [p for p in (fresh, cached, write, out) if p is not None]
    total = sum(parts) if parts else _int(tok.get("total"))
    return fresh or 0, cached or 0, write or 0, out or 0, total or 0, bool(parts) or total is not None


def _num(n):
    return f"{n:,}".replace(",", "\u202f")  # thin grouping: 1 234 567


def token_tables(tag=None, since=None, now=None, journal_path=None, claude_root=None, machine=None):
    """limits.py --tokens: per project tag, per provider, tokens since tagging began (the first journal row with a
    project) or since `since` (a timestamp)."""
    import claude_tokens
    now = float(now if now is not None else time.time())
    every = list(journal_rows(journal_path))
    tagged = [r for r in every if "project" in r]
    if since is None:
        stamps = [s for s in (_row_ts(r) for r in tagged) if s is not None]
        if not stamps:
            return text("tokens_none")
        since = min(stamps)
    else:
        tagged = every  # a given --since may reach before tagging: those rows count as untagged, like the transcripts
    rows = [r for r in tagged if (_row_ts(r) or 0) >= since and (_row_ts(r) or 0) <= now]
    rows += claude_tokens.rows(since=since, until=now, root=claude_root, machine=machine)
    want = route._tag_word(tag)
    sums = {}
    for r in rows:
        project = route._tag_word(r.get("project")) or route.UNTAGGED
        if want and project != want:
            continue
        fresh, cached, write, out, total, counts = token_parts(r)
        if not counts:
            continue
        slot = sums.setdefault(project, {}).setdefault(str(r.get("provider") or "?"), [0, 0, 0, 0, 0, 0])
        for i, v in enumerate((1, fresh, cached, write, out, total)):
            slot[i] += v
    start = time.strftime("%Y-%m-%d", time.localtime(since))
    end = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    if not sums:
        return text("tokens_empty", tag=want or "*", start=start)
    out = []
    for project in sorted(sums, key=lambda p: (p == route.UNTAGGED, p)):
        by_provider = sums[project]
        if out:
            out.append("")
        out += [text("tokens_title", tag=project, start=start, end=end), "",
                text("tokens_head"), "|---|---:|---:|---:|---:|---:|---:|"]
        totals = [0] * 6
        for provider in sorted(by_provider):
            s = by_provider[provider]
            totals = [a + b for a, b in zip(totals, s)]
            write = _num(s[3]) if s[3] or provider == claude_tokens.PROVIDER else ""
            out.append(f"| {provider} | {_num(s[0])} | {_num(s[1])} | {_num(s[2])} | {write} | {_num(s[4])} | {_num(s[5])} |")
        write = _num(totals[3]) if totals[3] or claude_tokens.PROVIDER in by_provider else ""
        out.append(f"| **{text('tokens_total')}** | {_num(totals[0])} | {_num(totals[1])} | {_num(totals[2])} | {write} "
                   f"| {_num(totals[4])} | {_num(totals[5])} |")
    return "\n".join(out)


def _since(value):
    """--since YYYY-MM-DD: local midnight of that day."""
    try:
        return time.mktime(time.strptime(value, "%Y-%m-%d"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not YYYY-MM-DD")


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--claude-json", help="get_usage's reply to store first: a file, or - for stdin")
    ap.add_argument("--tokens", action="store_true",
                    help="tokens per provider and project tag since tagging began (Claude Code's from its transcripts)")
    ap.add_argument("--tag", help="with --tokens: only this project tag")
    ap.add_argument("--since", type=_since, help="with --tokens: from this day (YYYY-MM-DD) instead")
    a = ap.parse_args(argv)
    if not a.tokens and (a.tag or a.since is not None):
        ap.error("--tag and --since go with --tokens")
    if a.claude_json:
        # The reply is UTF-8 whatever the console's code page: read as cp1251, "Weekly · all models" was stored
        # as "Weekly В· all models".
        raw = (sys.stdin.buffer.read().decode("utf-8-sig", errors="replace") if a.claude_json == "-"
               else open(a.claude_json, encoding="utf-8-sig").read())
        write_claude_usage(raw)
    print(token_tables(tag=a.tag, since=a.since) if a.tokens else table())
    return 0


if __name__ == "__main__":
    sys.exit(main())
