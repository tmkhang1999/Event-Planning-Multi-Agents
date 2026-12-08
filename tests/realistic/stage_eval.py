"""Score one stage of the chat flow at a time, so a change is measured where it acts and not through a
full paid run. Run from the repo root; REAL_DATA picks the event (dev, dev2, heldout), as in e2e_real.py.

    stage_eval.py try-spec specs.jsonl        run query specs, compare each with the reference rows (no API)
    stage_eval.py build                       the same for every gold spec of this event (no API)
    stage_eval.py find                        is the task behind the reference answer among the items found?
                                              (embeddings of the event are cached on disk; a first run costs
                                              well under 0.01 USD)
    stage_eval.py route out.json              the action step alone on every message (paid: about 0.07 USD for
                                              dev, 0.05 for dev2 on gpt-6-luna; E2E_MODEL, E2E_PRICE and
                                              E2E_MAX_USD as in e2e_real.py). The model's answers are cached by
                                              prompt, so a run with an unchanged prompt costs nothing.
    stage_eval.py compare a.json b.json       two route runs, message by message: what was gained and lost
    stage_eval.py stability a.json b.json ... route runs of the SAME code made with STAGE_SAMPLE=2, 3, ...:
                                              how many messages get another action from the same prompt

Inputs: the event's refs.json (reference SQL and rows per message), behaviour_labels.json (what each message
asks for) and gold_specs.json (id -> the query spec that returns the reference rows, or null with the reason
when no spec can). The stages:

    build  the query builder alone: gold spec in, reference rows out. A miss here is a builder bug.
    find [route.json]  the search alone: message in (with a route output: also the action step's wording
           and the items shown before), the task holding the answer among the candidates.
    route  the action step alone: right kind of action for the leaf, "my rows" set when and only when the
           user means their own, and a spec that returns the reference rows. Earlier turns of a session are
           replayed from a logged full run (BASE), so every version is scored on the same conversations.
"""
import collections
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from real_db import make_real_db  # noqa: E402  (puts tests/ on the path)
from conftest import import_graph_module  # noqa: E402
from test_sql_gold import count_named, rows_match  # noqa: E402

# heldout: read for failures on 2026-12-07, so it is a tuning set like the other two from then on
REFS = {"dev": HERE / "data" / "refs.json", "dev2": HERE / "dev2" / "refs.json",
        "heldout": HERE / "heldout" / "refs.json"}
GOLD = HERE / "gold_specs.json"
LABELS = HERE / "behaviour_labels.json"
CACHE = HERE / ".cache"          # embeddings and cached model answers of the eval; safe to delete
BASE = {"dev": HERE / "results" / "final-gpt6luna-dev.json", "dev2": HERE / "results" / "dev2-gpt6luna-base-a.json",
        "heldout": HERE / "results" / "a2b-heldout-run1-gpt6luna.json"}
READ = {"lookup_field", "lookup_note", "check_yesno", "list", "count_sum", "group_rank", "compare_calc", "overview"}
LINK = "https://app.example/tasks/"


def event() -> str:
    name = os.getenv("REAL_DATA", "dev")
    if name not in REFS:
        raise SystemExit(f"REAL_DATA={name!r}: stage_eval knows {sorted(REFS)}")
    return name


def messages() -> list:
    return json.loads(REFS[event()].read_text(encoding="utf-8"))


def labels() -> dict:
    return json.loads(LABELS.read_text(encoding="utf-8"))["labels"]


def open_db():
    db, _ = make_real_db(Path(tempfile.mkdtemp()) / "r.sqlite")
    return db


def _rows(result: dict) -> list:
    return [list(r.values()) if isinstance(r, dict) else list(r) for r in (result.get("rows") or [])]


def run_specs(specs: dict, verbose: bool = True, db=None) -> dict:
    """specs: id -> spec dict. Returns id -> (ok, note). Prints one line per spec, with both row sets on a miss."""
    qb = import_graph_module("modules.services.graphs.event_database.query_builder")
    db = db or open_db()
    values = qb.project_values(db, 7)
    by_id = {m["id"]: m for m in messages()}
    out = {}
    for mid, spec in specs.items():
        m = by_id.get(mid)
        if m is None:
            out[mid] = (False, "id not in this event's refs (check REAL_DATA)")
        elif not (m.get("ref") or {}).get("rows") and (m.get("ref") or {}).get("rows") != []:
            out[mid] = (False, "the message has no reference rows")
        else:
            try:
                result = qb.run(qb.QuerySpec(**spec), db, values, project_id=7,
                                user_id=int(m["user_id"]) if m.get("user_id") else None, workspace_link=LINK)
            except Exception as e:  # a spec the schema rejects, or a builder bug: said, not raised
                out[mid] = (False, f"{type(e).__name__}: {e}"[:300])
            else:
                got, ref = _rows(result), m["ref"]["rows"]
                ok = (rows_match(ref, got)[0] or count_named(ref, got)
                      or bool(m["ref"].get("alt_rows") and rows_match(m["ref"]["alt_rows"], got)[0]))
                if not ok and result.get("total") == len(ref) and got:
                    # The builder lists 50 rows and counts the rest: right when the count is the reference's
                    # and every listed row is one of the reference rows.
                    cells = {str(c) for row in ref for c in row}
                    ok = all(str(row[0]) in cells for row in got)
                note = "" if ok else (result.get("note") or f"reference has {len(ref)} rows, the spec returned {len(got)}")
                if not ok and verbose:
                    note += f"\n      reference: {json.dumps(ref[:6], ensure_ascii=False, default=str)[:700]}"
                    note += f"\n      returned:  {json.dumps(got[:6], ensure_ascii=False, default=str)[:700]}"
                out[mid] = (ok, note)
        if verbose:
            print(f"{'ok  ' if out[mid][0] else 'MISS'} {mid} {out[mid][1]}", flush=True)
    return out


def try_spec(path: str) -> None:
    """A jsonl of {"id": ..., "spec": {...}}: lines with a null spec are skipped."""
    specs = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.get("spec"):
                specs[row["id"]] = row["spec"]
    res = run_specs(specs)
    print(f"{sum(ok for ok, _ in res.values())} of {len(res)} specs return the reference rows")


def build() -> None:
    gold = json.loads(GOLD.read_text(encoding="utf-8"))["specs"]
    ids = {m["id"] for m in messages()}
    mine = {i: g for i, g in gold.items() if i in ids}
    res = run_specs({i: g["spec"] for i, g in mine.items() if g.get("spec")}, verbose=False)
    lab = labels()
    by_leaf = {}
    for i, g in mine.items():
        leaf = by_leaf.setdefault(lab.get(i, {}).get("intent", "?"), {"can": 0, "ok": 0, "cannot": 0})
        if g.get("spec"):
            leaf["can"] += 1
            leaf["ok"] += res[i][0]
        else:
            leaf["cannot"] += 1
    print(f"{event()}: builder stage, gold spec in, reference rows out")
    for leaf, c in sorted(by_leaf.items()):
        print(f"  {leaf:<14} spec returns the rows {c['ok']:>3} of {c['can']:<3} | no spec can express it: {c['cannot']}")
    for i, (ok, note) in res.items():
        if not ok:
            print(f"  MISS {i}: {note[:160]}")


def find(route_path: str | None = None) -> None:
    """For questions about one task: is the task behind the reference answer among the candidates of
    grounding.search_items()? With a route output, the search runs as the chat runs it: the user's words, the
    action step's naming of the thing (find, question) and the items the earlier turn showed (from BASE)."""
    import hashlib
    import datetime as dt
    import numpy as np
    grounding = import_graph_module("modules.services.graphs.event_database.grounding")
    semantic = import_graph_module("modules.services.graphs.event_database.semantic")
    db = open_db()
    index = grounding.build_index(db, 7)
    tasks = [r for r in index.rows if r.kind in ("task", "deleted_task")]
    pos = {}
    for i, r in enumerate(tasks):
        pos.setdefault(r.title, i)
    msgs, lab = messages(), labels()
    routed = {o["id"]: o for o in json.loads(Path(route_path).read_text(encoding="utf-8"))} if route_path else {}
    logged = {o["id"]: o for o in json.loads(BASE[event()].read_text(encoding="utf-8"))} if route_path else {}

    def embed(texts: list):
        from langchain_openai import OpenAIEmbeddings
        model = os.getenv("PLANZ_EMBED_MODEL") or "text-embedding-3-large"
        v = np.asarray(OpenAIEmbeddings(model=model).embed_documents(texts), dtype="float32")
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)

    def vectors(tag: str, texts: list):
        CACHE.mkdir(exist_ok=True)
        f = CACHE / f"{event()}_{tag}.npy"
        if f.is_file() and len(np.load(f)) == len(texts):
            return np.load(f)
        v = embed(texts)
        np.save(f, v)
        return v

    tv = vectors("tasks", [semantic.row_text(r) for r in tasks])
    qv = vectors("messages", [m["text"] for m in msgs])
    every = [r for r in index.rows if r.title]
    ev = vectors("rows", [semantic.row_text(r) for r in every])
    at = {(r.kind, r.id): i for i, r in enumerate(every)}
    # Vectors of any text the search is asked with, kept by the text itself (the action step's wording changes).
    key = lambda t: hashlib.sha1(t.encode("utf-8")).hexdigest()  # noqa: E731
    store = CACHE / f"{event()}_texts.npz"
    known = dict(np.load(store)) if store.is_file() else {}
    for k, m in enumerate(msgs):
        known.setdefault(key(m["text"]), qv[k])
    extra = sorted({t for o in routed.values() for t in (o.get("find"), o.get("question")) if t and key(t) not in known})
    if extra:
        for t, v in zip(extra, embed(extra)):
            known[key(t)] = v
        np.savez(store, **known)

    def by_meaning(rows, text, n):   # semantic.MeaningIndex.rank on cached vectors
        sims = ev[[at[(r.kind, r.id)] for r in rows]] @ known[key(text)]
        return [(rows[i], float(sims[i])) for i in np.argsort(-sims)[:n]]

    today = dt.date(2026, 12, 3)
    score, shown = {}, {}
    for k, m in enumerate(msgs):
        l = lab.get(m["id"])
        rows = (m.get("ref") or {}).get("rows") or []
        want = {c for row in rows for c in row if isinstance(c, str) and c in pos}
        before = shown.get(m["session"])
        o = logged.get(m["id"]) or {}
        if _trace(o).get("path") in ("builder", "sql", "lookup"):
            shown[m["session"]] = [str(x[0]) for x in (o.get("rows") or [])[:15] if isinstance(x, list) and x and x[0]]
        if not l or l["entity"] != "tasks" or l["intent"] not in ("lookup_note", "lookup_field", "check_yesno") \
                or not want or len(rows) > 2:
            continue
        order = list(np.argsort(-(tv @ qv[k])))
        place = min(order.index(pos[t]) for t in want)
        g = grounding.ground(m["text"], index, today, None, "")
        words = bool(want & {h.row.title for h in g.items})
        s = score.setdefault(l["intent"], {"n": 0, "words": 0, "top3": 0, "top10": 0, "either": 0, "search": 0,
                                           "lookup": 0})
        s["n"] += 1
        r = routed.get(m["id"]) or {}
        texts = [m["text"]] + [t for t in (r.get("find"), r.get("question")) if t]
        found = grounding.search_items(texts, index, by_meaning, shown=before if routed else None)
        hit = bool(want & {x.title for x in found if x.kind in ("task", "deleted_task")})
        s["search"] += hit
        s["lookup"] += r.get("action") == "lookup"
        if os.getenv("STAGE_VERBOSE") and not hit:
            print(f"  miss {m['id']} [{l['turn_role']}] {m['text'][:80]!r} find={r.get('find')!r} "
                  f"want={sorted(want)[:2]} place={place} got={[x.title[:28] for x in found[:6]]}")
        s["words"] += words
        s["top3"] += place < 3
        s["top10"] += place < 10
        s["either"] += words or place < 10
    print(f"{event()}: search stage, the task behind the reference answer is found"
          + (" (with the action step's wording and the items shown before)" if routed else " (message alone)"))
    for leaf, s in sorted(score.items()):
        print(f"  {leaf:<13} n={s['n']:<3} by words {s['words']:>3} | by meaning top 3 {s['top3']:>3}, top 10 "
              f"{s['top10']:>3} | words or top 10 {s['either']:>3} | search_items {s['search']:>3} "
              f"({100 * s['search'] // max(s['n'], 1)}%)" + (f" | sent to lookup {s['lookup']}" if routed else ""))


def _trace(o: dict) -> dict:
    t = o.get("trace") or {}
    if isinstance(t, str):   # older result files keep the trace as its repr
        import ast
        try:
            t = ast.literal_eval(t)
        except (ValueError, SyntaxError):
            t = {}
    return t


def route(out_path: str) -> None:
    import hashlib
    import logging
    from langchain_community.callbacks import get_openai_callback
    from e2e_real import GROUP_OF, accepted
    logging.disable(logging.CRITICAL)
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    memory = import_graph_module("modules.services.graphs.event_database.memory")
    ca = import_graph_module("modules.services.graphs.event_database.chat_action")
    qb = import_graph_module("modules.services.graphs.event_database.query_builder")
    from utils.vn_parsing import normalize_text
    db = open_db()
    model = os.getenv("E2E_MODEL", "gpt-6-luna")
    bot = mod.EventChatbot(model, db, memory=memory.ConversationMemory(str(Path(tempfile.mkdtemp()) / "m.sqlite")))
    cap = float(os.getenv("E2E_MAX_USD", "0.3"))
    p_in, p_out = (float(x) for x in os.getenv("E2E_PRICE", "0.10,0.50").split(","))
    base_model = model
    if bot.act_llm is not None:
        # The action step runs with reasoning (PLANZ_CHAT_ACT_EFFORT, default low): cached apart from "none".
        model = f"{model}@{(os.getenv('PLANZ_CHAT_ACT_EFFORT') or 'low').strip().lower()}"
    CACHE.mkdir(exist_ok=True)
    cache_file = CACHE / "route_cache.json"
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
    spent, calls, hits = 0.0, 0, 0

    def save_cache():
        """Events are scored side by side: keep what another process saved meanwhile, and replace the file in
        one step so a reader never sees half of it."""
        try:
            kept = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.is_file() else {}
        except ValueError:
            kept = {}
        kept.update(cache)
        part = cache_file.with_name(f"{cache_file.name}.{os.getpid()}.part")
        part.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(part, cache_file)
    real_act = bot._act
    # The answer's schema is part of what the model is asked: a new field must not be served from the cache.
    shape = hashlib.sha1(json.dumps(ca.ChatAction.model_json_schema(), sort_keys=True).encode("utf-8")).hexdigest()[:12]
    # STAGE_SAMPLE=2, 3, ...: a fresh answer for the same prompt, cached apart, to see how often the action
    # step decides differently on the same message (the `stability` command compares the files).
    shape += os.getenv("STAGE_SAMPLE") or ""

    def cached_act(system, human, conversation_id, extra=None):
        nonlocal spent, calls, hits
        key = hashlib.sha1("\x1f".join([model, shape, system, human, extra or ""]).encode("utf-8")).hexdigest()
        if key in cache:
            hits += 1
            return ca.ChatAction(**cache[key])
        if spent >= cap:
            raise RuntimeError(f"spend cap {cap} USD reached")
        with get_openai_callback() as cb:
            action = real_act(system, human, conversation_id, extra)
        spent += (cb.prompt_tokens * p_in + cb.completion_tokens * p_out) / 1e6
        calls += 1
        cache[key] = action.model_dump()
        return action
    bot._act = cached_act
    real_whose = bot._whose_rows

    def cached_whose(question, conversation_id, asker, asked):
        """The small "whose rows" question, cached and counted like the action step."""
        nonlocal spent, calls, hits
        if "scope" in asked:
            return asked["scope"]
        turns = bot.memory.get_conversation_history(conversation_id, 1)
        previous = turns[-1]["user_message"] if turns else ""
        key = hashlib.sha1("\x1f".join([base_model, "whose:json_schema:part" + (os.getenv("STAGE_SAMPLE") or ""),
                                         ca.WHOSE_PROMPT, asker or "", previous, question])
                           .encode("utf-8")).hexdigest()
        if key in cache:
            hits += 1
            asked["scope"], asked["part"] = cache[key]
            return asked["scope"]
        if spent >= cap:
            raise RuntimeError(f"spend cap {cap} USD reached")
        with get_openai_callback() as cb:
            scope = real_whose(question, conversation_id, asker, asked)
        spent += (cb.prompt_tokens * p_in + cb.completion_tokens * p_out) / 1e6
        calls += 1
        if scope is not None:   # a failed call is not an answer to keep
            cache[key] = [scope, asked.get("part")]
        return scope
    bot._whose_rows = cached_whose

    logged = {o["id"]: o for o in json.loads(BASE[event()].read_text(encoding="utf-8"))}
    lab = labels()
    gold = json.loads(GOLD.read_text(encoding="utf-8"))["specs"] if GOLD.is_file() else {}
    out, shown = [], {}
    only = os.getenv("STAGE_SESSIONS")   # a JSON list of session ids: score those alone (a cheap partial run)
    only = set(json.loads(Path(only).read_text(encoding="utf-8"))) if only else None
    for m in messages():
        if only is not None and m["session"] not in only:
            continue
        conv = f"route-{m['session']}"
        row = {"id": m["id"], "intent": (lab.get(m["id"]) or {}).get("intent"), "error": None}
        try:
            r = bot.first_action(conv, m["text"], 7, m.get("user_id") or 99)
            a = r["action"]
            spec = a.spec.model_dump(exclude_defaults=True) if a.spec is not None else None
            person = normalize_text((spec or {}).get("person") or "")
            me = bool(person) and (person in {normalize_text(v) for v in qb.SELF_VALUES}
                                   or person == normalize_text(r["asker"] or "\x00"))
            # The "me" filter settled as the chat settles it: one small question, only when the spec has one.
            asked = {}
            done, how = bot._settle_self(a.model_copy(deep=True), m["text"], r["previous_asked_self"], r["asker"],
                                         conv, asked)
            # as the chat routes it: a spec marked unsupported is text-to-SQL whatever the label
            row["label"] = a.action
            if ca.needs_sql(a):
                a.action = "sql"
            row["spec2"] = a.spec2.model_dump(exclude_defaults=True) if a.spec2 is not None else None
            row.update(action=a.action, spec=spec, me=me, find=a.find or "", question=a.question or "",
                       self_how=how, me_kept=how in ("own", "continued", "unchecked", "added"),
                       whose=asked.get("scope"), part=(done.spec.person_part if done.spec is not None else None))
        except Exception as e:   # one failed call must not lose the run; it is counted as an error
            row["error"] = f"{type(e).__name__}: {e}"[:200]
            if "spend cap" in row["error"]:
                print("STOP:", row["error"], flush=True)
                break
        out.append(row)
        # The next turn of the session sees this turn as the logged full run answered it.
        o = logged.get(m["id"]) or {}
        t = _trace(o)
        if t.get("path") in ("builder", "sql", "lookup"):
            shown[conv] = [str(x[0]) for x in (o.get("rows") or [])[:15] if isinstance(x, list) and x and x[0]]
        bot.memory.add_interaction(conv, m["text"], str(o.get("answer") or ""), query=o.get("query") or None,
                                   question_type=o.get("qtype"),
                                   # as the chat saves it: a "me" filter the small question kept
                                   state={"asked_self": bool(row.get("me_kept")), "question": m["text"],
                                          "action": t.get("final_action") or "reply", "spec": t.get("spec"),
                                          "shown": shown.get(conv)})
        if len(out) % 40 == 0:
            save_cache()
            print(f"  {len(out)} messages, {calls} calls, {hits} from cache, ${spent:.3f}", flush=True)
    save_cache()

    # --- scores
    by_id = {m["id"]: m for m in messages()}
    can_run = {o["id"] for o in out}
    group = {"lookup": "answer", "query": "answer", "overview": "answer", "sql": "answer", "clarify": "ask",
             "reply": "reply"}
    can = {i: g["spec"] for i, g in gold.items() if g.get("spec") and i in can_run}
    mine = {o["id"]: o["spec"] for o in out if o.get("action") == "query" and o.get("spec") and o["id"] in can}
    rows_ok = run_specs(mine, verbose=False, db=db)
    # A reference written with other columns or another tie rule misses even for the gold spec (stage "build"),
    # so a spec that returns exactly what the gold spec returns is right too.
    values = qb.project_values(db, 7)

    def rows_of(mid, spec):
        m = by_id[mid]
        try:
            r = qb.run(qb.QuerySpec(**spec), db, values, project_id=7,
                       user_id=int(m["user_id"]) if m.get("user_id") else None, workspace_link=LINK)
            return json.dumps(_rows(r), default=str, sort_keys=True), r.get("total")
        except Exception as e:
            return f"error: {type(e).__name__}", None
    for mid, spec in mine.items():
        if not rows_ok[mid][0] and rows_of(mid, spec) == rows_of(mid, can[mid]):
            rows_ok[mid] = (True, "same rows as the gold spec")
    for o in out:
        m, l = by_id[o["id"]], lab.get(o["id"]) or {}
        o["kind_ok"] = None if o["error"] else group.get(o["action"]) in {GROUP_OF[a] for a in accepted(m)}
        o["self_truth"] = l.get("scope") == "self" and l.get("intent") in READ and l.get("ambiguity") == "none"
        o["has_gold"] = o["id"] in can
        o["spec_rows_ok"] = (rows_ok[o["id"]][0] if o["id"] in rows_ok else False) if o["has_gold"] else None
        if o["has_gold"] and o.get("spec"):
            want, got = qb.QuerySpec(**can[o["id"]]), qb.QuerySpec(**o["spec"])
            o["fields_off"] = sorted(f for f in type(want).model_fields if f not in ("unsupported", "person_words")
                                     and normalize_text(str(getattr(want, f))) != normalize_text(str(getattr(got, f)))
                                     and not (f == "person" and o["me"] and normalize_text(str(want.person)) in ("me",)))
        if o["has_gold"] and o.get("me_kept") and normalize_text(str(can[o["id"]].get("person") or "")) == "me":
            # the part the asker plays, as settled by the small question, against the gold spec
            o["part_ok"] = (o.get("part") or "any") == (can[o["id"]].get("person_part") or "any")
    Path(out_path).write_text(json.dumps(out, ensure_ascii=True, indent=0), encoding="utf-8")
    print(f"{event()}: action step on {len(out)} messages; {calls} model calls (${spent:.3f}), {hits} from cache")
    _route_summary(out)


def _route_summary(out: list) -> None:
    def rate(rows, key):
        rows = [o for o in rows if o.get(key) is not None]
        return f"{sum(bool(o[key]) for o in rows):>3} of {len(rows):<3}" if rows else "  - "
    print("  right kind of action, by leaf:")
    for leaf in sorted({o["intent"] or "?" for o in out}):
        rows = [o for o in out if (o["intent"] or "?") == leaf]
        print(f"    {leaf:<15} {rate(rows, 'kind_ok')} | spec returns the reference rows {rate(rows, 'spec_rows_ok')}")
    print(f"    {'all':<15} {rate(out, 'kind_ok')} | spec returns the reference rows {rate(out, 'spec_rows_ok')}")
    print("  lookup chosen, by leaf: " + ", ".join(
        f"{leaf} {sum(o.get('action') == 'lookup' for o in out if (o['intent'] or '?') == leaf)}"
        f"/{sum((o['intent'] or '?') == leaf for o in out)}" for leaf in sorted({o["intent"] or "?" for o in out})))
    q = [o for o in out if o.get("action") == "query"]
    for name, key in (("as the model wrote it", "me"), ("after the check in code", "me_kept")):
        tp = sum(1 for o in q if o["self_truth"] and o.get(key))
        fn = sum(1 for o in q if o["self_truth"] and not o.get(key))
        fp = sum(1 for o in q if not o["self_truth"] and o.get(key))
        print(f"  'my rows' {name}: kept {tp}, lost {fn}, added where not asked {fp}")
    parts = [o for o in out if o.get("part_ok") is not None]
    print(f"  'my rows' kept with the part of the gold spec: {sum(o['part_ok'] for o in parts)} of {len(parts)}")
    off = {}
    for o in out:
        for f in o.get("fields_off") or []:
            off[f] = off.get(f, 0) + 1
    print("  spec fields that differ from the gold spec:", ", ".join(f"{f} {n}" for f, n in sorted(off.items(), key=lambda x: -x[1])) or "none")
    errors = [o for o in out if o.get("error")]
    if errors:
        print(f"  {len(errors)} errors, first: {errors[0]['error']}")


def compare(a_path: str, b_path: str) -> None:
    a = {o["id"]: o for o in json.loads(Path(a_path).read_text(encoding="utf-8"))}
    b = {o["id"]: o for o in json.loads(Path(b_path).read_text(encoding="utf-8"))}
    both = [i for i in a if i in b]
    print(f"{len(both)} messages in both runs")
    for key, label in (("kind_ok", "right kind of action"), ("spec_rows_ok", "spec returns the reference rows")):
        ids = [i for i in both if a[i].get(key) is not None and b[i].get(key) is not None]
        gained = [i for i in ids if not a[i][key] and b[i][key]]
        lost = [i for i in ids if a[i][key] and not b[i][key]]
        n = len(gained) + len(lost)
        # Sign test on the messages that changed: with few changes a difference is not evidence.
        verdict = "no change"
        if n:
            from math import comb
            k = min(len(gained), len(lost))
            p = min(1.0, 2 * sum(comb(n, j) for j in range(k + 1)) / 2 ** n)
            verdict = f"sign test p = {p:.2f}" + (" (not evidence)" if p > 0.1 else "")
        print(f"  {label}: {sum(bool(a[i][key]) for i in ids)} -> {sum(bool(b[i][key]) for i in ids)} of {len(ids)};"
              f" gained {len(gained)}, lost {len(lost)}; {verdict}")
        if lost:
            print(f"    lost: {' '.join(lost[:20])}")


def stability(paths: list) -> None:
    """The same messages through the action step several times (route files made with STAGE_SAMPLE): how
    many messages get another action, another group (data / lookup / ask / reply), or lose the right kind."""
    runs = [{o["id"]: o for o in json.loads(Path(p).read_text(encoding="utf-8"))} for p in paths]
    ids = [i for i in runs[0] if all(i in r and not r[i].get("error") for r in runs)]
    group = {"query": "data", "sql": "data", "lookup": "lookup", "overview": "overview", "clarify": "ask", "reply": "reply"}
    acts = {i: [r[i].get("action") for r in runs] for i in ids}
    moved = [i for i in ids if len(set(acts[i])) > 1]
    regroup = [i for i in ids if len({group.get(a, a) for a in acts[i]}) > 1]
    kind = [i for i in ids if len({bool(r[i].get("kind_ok")) for r in runs}) > 1]
    spec = [i for i in ids if i not in moved and len({json.dumps(r[i].get("spec"), sort_keys=True) for r in runs}) > 1]
    n = len(ids)
    print(f"{len(runs)} runs of the action step on {n} messages ({len(runs[0]) - n} left out: missing or failed in a run)")
    print(f"  right kind per run: {[sum(bool(r[i].get('kind_ok')) for i in ids) for r in runs]}")
    print(f"  another action in some run: {len(moved)} ({len(moved) / n:.0%}); another group: {len(regroup)} "
          f"({len(regroup) / n:.0%}); right kind in one run and not in another: {len(kind)} ({len(kind) / n:.0%})")
    print(f"  same action but another spec: {len(spec)} ({len(spec) / n:.0%})")
    pairs = collections.Counter(" / ".join(sorted(set(map(str, acts[i])))) for i in moved)
    print("  actions that swap: " + (", ".join(f"{k} {v}" for k, v in pairs.most_common()) or "none"))
    lab = labels()
    leaves = collections.Counter((lab.get(i) or {}).get("intent") or "?" for i in moved)
    print("  by leaf: " + (", ".join(f"{k} {v}" for k, v in leaves.most_common()) or "none"))
    if os.getenv("STAGE_VERBOSE"):
        for i in moved:
            print(f"    {i}: {acts[i]}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "try-spec" and len(sys.argv) > 2:
        try_spec(sys.argv[2])
    elif cmd == "build":
        build()
    elif cmd == "find":
        find(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "route" and len(sys.argv) > 2:
        route(sys.argv[2])
    elif cmd == "stability" and len(sys.argv) > 3:
        stability(sys.argv[2:])
    elif cmd == "compare" and len(sys.argv) > 3:
        compare(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit(__doc__)
