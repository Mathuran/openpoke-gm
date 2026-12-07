"""The live routing suite, end to end on the stub profile (no network), plus its pure helpers."""

from benchmarks.suites import read_working_set

def test_read_working_set_parses_names_hints_and_new_agent_flag():
    block = ('<agent name="Invoice Alice Tokyo" last_active="2d ago" likely_match="true">card</agent>\n'
             '<agent name="Budget &amp; Co" last_active="1d ago" pinned="true"/>\n'
             '<agent name="Lease Bob Oslo" last_active="3d ago">x</agent>\n'
             '<likely_new_agent>None of these agents looks like the right one.</likely_new_agent>')
    ws = read_working_set(block)
    assert ws["shown"] == ["Invoice Alice Tokyo", "Lease Bob Oslo"] or "Budget & Co" in ws["shown"]
    assert ws["likely"] == ["Invoice Alice Tokyo"] and ws["likely_new"] is True
    assert read_working_set("None") == {"shown": [], "likely": [], "likely_new": False}
