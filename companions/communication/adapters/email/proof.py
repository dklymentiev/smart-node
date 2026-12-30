"""Did the domain in From really send this letter?

Our mail servers do not all write Authentication-Results, and a header a letter
carries can be written by whoever sent it. So the node checks the DKIM signature
itself, on the bytes it fetched. "dkim" is returned only when a signature of the
From domain (or of its parent) verifies; anything else, a failed lookup included,
is no proof, and the letter is then trusted as little as a stranger's.
"""
import email
import email.utils
import logging

log = logging.getLogger("communication.email.proof")

MAX_SIGNATURES = 5
DNS_TIMEOUT = 5


def sender_address(msg):
    """The one address in From, or None when there is not exactly one. The letter is kept under
    this address and the proof is for it: a display name may look like an address too."""
    froms = msg.get_all("From") or []
    # A signature covers one From. With a second one put on top, the signed address
    # and the one the reader sees are different people.
    if len(froms) != 1:
        return None
    addresses = [a for _n, a in email.utils.getaddresses([str(froms[0])]) if "@" in a]
    return addresses[0].strip().lower() if len(addresses) == 1 else None


def sender_proof(raw_bytes, verifier=None):
    """'dkim' or None."""
    msg = email.message_from_bytes(raw_bytes)
    sender = sender_address(msg)
    if sender is None:
        return None
    domain = sender.rsplit("@", 1)[1]
    count = min(len(msg.get_all("DKIM-Signature") or []), MAX_SIGNATURES)
    for i in range(count):
        try:
            signer = (verifier or _verify)(raw_bytes, i)
        except Exception as e:
            log.info("signature %d of a letter from %s not verified: %s", i, domain, e)
            continue
        if signer and (domain == signer or domain.endswith("." + signer)):
            return "dkim"
    return None


def _verify(raw_bytes, index):
    """The signing domain when signature `index` holds for the whole letter, else None."""
    import dkim
    check = dkim.DKIM(raw_bytes, timeout=DNS_TIMEOUT)
    if not check.verify(idx=index):
        return None
    # l= signs only the first bytes of the body; what follows is anybody's.
    if b"l" in (check.signature_fields or {}):
        return None
    return check.domain.decode("ascii").strip().lower()
