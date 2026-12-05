"""Test-wide guard: the always-on LLM trace must not write into the real ``server/data``."""

from __future__ import annotations

import pytest

from server.openrouter_client import metering


@pytest.fixture(autouse=True, scope="session")
def _llm_trace_in_tmp(tmp_path_factory):
    trace_dir = tmp_path_factory.mktemp("llm-trace")
    original = metering._data_dir
    metering._data_dir = lambda: trace_dir
    try:
        yield trace_dir
    finally:
        metering._data_dir = original
