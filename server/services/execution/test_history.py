"""BM25 search over an agent's own log."""

from server.services.execution.history import search_entries

E = [
    ("agent_request", "t1", "Find the Q4 invoice from alice@acme.test"),
    ("tool_response", "t2", "gmail_search: msg id 18f3 subject Q4 invoice overdue"),
    ("agent_response", "t3", "Booked the dentist for Tuesday"),
]


def test_finds_old_detail():
    hits = search_entries(E, "invoice message id", k=2)
    assert hits[0][0] == 1 and len(hits) == 2


def test_no_match_and_empty():
    assert search_entries(E, "zebra") == []
    assert search_entries([], "invoice") == []
