"""Collection hygiene for this directory.

request_usage_regression.py (imported by test_flint_live_turn) replaces
config, db, httpx, secrets_store, budget and psycopg2 in sys.modules with
stubs so it can replay recorded usage without a database, and leaves them
there. Every test module collected after it then imports the stubs instead of
the real modules and fails with "cannot import name ... from 'config'
(unknown location)". A stub has no file path; drop those before each module
is imported, so each test module starts from the real code.
"""
import sys
import types

import pytest

STUBBED = ("config", "db", "httpx", "secrets_store", "budget", "psycopg2", "psycopg2.extras")


def _drop_stubs():
    for name in STUBBED:
        mod = sys.modules.get(name)
        # A stub may carry a class named __file__ (the httpx stub does), so the
        # test is "no file path", not "no attribute".
        if isinstance(mod, types.ModuleType) and not isinstance(getattr(mod, "__file__", None), str):
            del sys.modules[name]


def pytest_collectstart(collector):
    if isinstance(collector, pytest.Module):
        _drop_stubs()


# The providers' addresses as the seed writes them (B02-sn-core-seed.sql):
# the gateway reads them from sn_config.providers and has none in code, so a
# test without a database is given the rows it would read.
SEEDED_ADDRESSES = {
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


@pytest.fixture(autouse=True)
def seeded_provider_addresses():
    import time
    import provider_address
    provider_address.forget()
    for slug, url in SEEDED_ADDRESSES.items():
        provider_address._CACHE[slug] = (url, time.monotonic() + 3600)
    yield SEEDED_ADDRESSES
    provider_address.forget()
