"""Persistence: plan state and /try intake must survive a process restart."""
from typing import TypedDict

from langgraph.graph import StateGraph, START, END

from modules.services.state_store import IntakeStore, make_checkpointer, merge_details


def test_merge_keeps_earlier_values():
    first = {"purpose": "thoi noi", "budget": "20tr", "guests": None}
    second = {"purpose": None, "budget": None, "guests": "40 khach"}
    assert merge_details(first, second) == {"purpose": "thoi noi", "budget": "20tr", "guests": "40 khach"}


def test_merge_new_value_wins():
    assert merge_details({"budget": "20tr"}, {"budget": "25tr"})["budget"] == "25tr"
    assert merge_details({"budget": "20tr"}, {"budget": "  "})["budget"] == "20tr"


def test_intake_survives_reopen(tmp_path):
    db = str(tmp_path / "state.sqlite")
    IntakeStore(db).save("c1", {"budget": "20tr", "purpose": "thoi noi"})
    assert IntakeStore(db).load("c1") == {"budget": "20tr", "purpose": "thoi noi"}
    assert IntakeStore(db).load("unknown") == {}
    assert IntakeStore(db).load(None) == {}


class _State(TypedDict, total=False):
    value: str
    count: int


def _graph(checkpointer):
    g = StateGraph(_State)
    g.add_node("bump", lambda s: {"count": s.get("count", 0) + 1})
    g.add_edge(START, "bump")
    g.add_edge("bump", END)
    return g.compile(checkpointer=checkpointer)


def test_checkpointer_survives_reopen(tmp_path):
    db = str(tmp_path / "state.sqlite")
    config = {"configurable": {"thread_id": "plan-1"}}
    _graph(make_checkpointer(db)).invoke({"value": "15tr"}, config)
    # A new checkpointer on the same file stands in for a restarted server.
    restored = _graph(make_checkpointer(db)).get_state(config).values
    assert restored == {"value": "15tr", "count": 1}


def test_old_chat_history_gets_the_state_column(tmp_path):
    """A database made before chat state existed keeps its turns and gains the column."""
    import sqlite3
    from conftest import import_graph_module
    memory_mod = import_graph_module("modules.services.graphs.event_database.memory")
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE chat_turns (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,"
                " created_at TEXT NOT NULL, user_message TEXT NOT NULL, bot_response TEXT NOT NULL, query TEXT,"
                " question_type TEXT)")
    con.execute("INSERT INTO chat_turns (conversation_id, created_at, user_message, bot_response)"
                " VALUES ('c1', '2026-01-01', 'hi', 'hello')")
    con.commit()
    con.close()
    mem = memory_mod.ConversationMemory(str(path))
    assert mem.last_state("c1") == {} and mem.get_conversation_history("c1")[0]["user_message"] == "hi"
    mem.add_interaction("c1", "tasks?", "<p>2</p>", state={"spec": {"subject": "tasks"}, "lang": "en"})
    assert mem.last_state("c1")["spec"] == {"subject": "tasks"}
