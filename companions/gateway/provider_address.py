"""Where the gateway sends a provider's API calls: sn_config.providers.api_base_url.

The address is the node's configuration, never code. The seed writes the
vendor's address once, the owner changes it in the AI Gateway settings (a
router, a proxy, a local server), and an update never overwrites it. There is
no address in code to fall back on: a provider without one fails with an error
that says where to set it.

Cached a minute per provider, like the relays' routes, so a changed address
applies without a restart and a call does not cost a database read.
"""
import time

import db

TTL = 60.0
_CACHE: dict = {}       # slug -> (address, monotonic expiry)


def base_url(slug: str) -> str:
    """The provider's API address, without a trailing slash."""
    now = time.monotonic()
    hit = _CACHE.get(slug)
    if hit and hit[1] > now:
        return hit[0]
    rows = db.query("SELECT api_base_url FROM sn_config.providers WHERE slug = %s",
                    (slug,), fetch=True, as_dict=True)
    url = ((rows[0].get("api_base_url") if rows else None) or "").strip().rstrip("/")
    if not url:
        raise RuntimeError("provider %s has no API address (sn_config.providers.api_base_url); "
                           "set it in the AI Gateway settings" % slug)
    _CACHE[slug] = (url, now + TTL)
    return url


def forget() -> None:
    """Drop the cache (tests, and after an address changes)."""
    _CACHE.clear()
