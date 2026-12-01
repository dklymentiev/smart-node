"""The rules of a request's form, in one place: which content blocks and answer fields a request may
carry, what an answer to it must look like, and the canonical text of an answer.

The caller (hitl.py) checks a request with them before it is sent and an answer after it is
opened. Anything else that builds a request or takes an answer without the encrypted service (a
host that shows the same form itself) imports this file instead of copying it, so a form means
the same thing everywhere. No cryptography here: the standard library only.
"""

from __future__ import annotations

import json
import re

MAX_INT = 2**53 - 1
FIELD_TYPES = ("text", "textarea", "number", "date", "select", "multiselect", "checkbox")
# How a select is shown: a dropdown (the default) or every option at once, one to tap ("list").
# A page that does not know "list" shows the dropdown, so the answer stays the same.
SELECT_DISPLAYS = ("list",)
BLOCK_TYPES = ("text", "quote", "html", "image", "pdf", "video", "audio", "file")
# Blocks whose content is an attachment of the request, named by ref.
FILE_BLOCKS = ("image", "pdf", "video", "audio", "file")


class NonCanonical(ValueError):
    """A value JCS cannot encode (a float, a set, ...)."""


def strict_eq(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def strict_in(v: object, items: list) -> bool:
    return any(strict_eq(v, x) for x in items)


def is_int(v: object) -> bool:
    return type(v) is int


def _jcs_string(s: str) -> str:
    return re.sub(r"[\ud800-\udfff]", lambda m: "\\u%04x" % ord(m.group()), json.dumps(s, ensure_ascii=False))


def jcs(v: object) -> str:
    """JSON Canonicalization Scheme (RFC 8785) for strings, integers, booleans, null, lists, objects."""
    if v is None or isinstance(v, bool):
        return json.dumps(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return _jcs_string(v)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(jcs(x) for x in v) + "]"
    if isinstance(v, dict):
        keys = sorted((str(k) for k in v), key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(_jcs_string(k) + ":" + jcs(v[k]) for k in keys) + "}"
    raise NonCanonical("non_canonical_value")


def _list(v: object) -> list:
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        return list(v.values())
    return []


def _values(items: object) -> list:
    return [x["value"] for x in _list(items) if isinstance(x, dict) and "value" in x]


def shape_answer(schema: dict, choice: object, fields: object, comment: object) -> dict:
    """The one form of an answer (the page's shapeAnswer): a choice when the schema has choices or
    the choice is cancel; fields, as an object, whenever the schema has fields and the choice is not
    cancel; a comment only when one was written."""
    answer: dict = {}
    if _list(schema.get("choices")) or choice == "cancel":
        answer["choice"] = choice
    if answer.get("choice") != "cancel" and _list(schema.get("fields")):
        answer["fields"] = fields if isinstance(fields, dict) else {}
    c = schema.get("comment")
    if isinstance(c, dict) and isinstance(comment, str) and comment.strip():
        answer["comment"] = comment.strip()[:c.get("max_length", 0)]
    return answer


def answer_problem(answer: object, schema: dict) -> str | None:
    """The answer must fit the caller's own schema exactly: a declared choice (or none when the
    schema has no choices), declared fields only with values of their declared type, and an
    optional comment. Anything else is refused."""
    if not isinstance(answer, dict):
        return "schema_mismatch"
    if any(k not in ("choice", "fields", "comment") for k in answer):
        return "schema_mismatch"
    choices = _values(schema.get("choices"))
    # A person can cancel any request, including one whose caller did not
    # declare that choice. The page signs this explicit answer.
    cancel = strict_eq(answer.get("choice"), "cancel")
    if not cancel and ((not strict_in(answer.get("choice"), choices)) if choices else ("choice" in answer)):
        return "schema_mismatch"
    if "comment" in answer:
        c = schema.get("comment")
        limit = c.get("max_length") if isinstance(c, dict) else None
        if not c or not isinstance(answer["comment"], str) or len(answer["comment"]) > (limit if is_int(limit) else 0):
            return "schema_mismatch"
    fields = _list(schema.get("fields"))
    if not fields or cancel:
        return "schema_mismatch" if "fields" in answer else None
    given = answer.get("fields")
    if not isinstance(given, dict):
        return "schema_mismatch"
    by_name = {f.get("name"): f for f in fields if isinstance(f, dict)}
    for name, value in given.items():
        if name not in by_name or field_problem(by_name[name], value):
            return "schema_mismatch"
    for f in fields:
        if isinstance(f, dict) and f.get("required") and f.get("name") not in given:
            return "schema_mismatch"
    return None


def field_problem(f: dict, v: object) -> bool:
    options = _values(f.get("options"))
    t = f.get("type") if f.get("type") is not None else "text"
    if t == "checkbox":
        return not isinstance(v, bool) or (bool(f.get("required")) and v is not True)
    if t == "number":
        return (not is_int(v) or (f.get("min") is not None and v < f["min"])
                or (f.get("max") is not None and v > f["max"]))
    if t == "date":
        return not isinstance(v, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v)
    if t == "select":
        return not strict_in(v, options)
    if t == "multiselect":
        if not isinstance(v, list) or not v or len({json.dumps(x, sort_keys=True) for x in v}) != len(v):
            return True
        return any(not strict_in(x, options) for x in v)
    limit = f.get("max_length") if f.get("max_length") is not None else 2000
    return not isinstance(v, str) or v == "" or len(v) > limit


def bad_number(v: object) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, float) or (isinstance(v, int) and abs(v) > MAX_INT):
        return True
    if isinstance(v, dict):
        return any(bad_number(x) for x in v.values())
    return isinstance(v, list) and any(bad_number(x) for x in v)


def schema_problem(schema: object) -> str | None:
    """A schema the page can render and the caller can check: fields with unique names, known types,
    options where needed; choices with unique values; whole numbers only."""
    if not isinstance(schema, dict) or not schema:
        return "answers must be an object"
    if bad_number(schema):
        # A fraction or a number past 2^53 - 1 has no canonical encoding here, so no answer could verify.
        return "every number must be a whole number of magnitude at most 2^53 - 1"
    if any(k not in ("choices", "fields", "comment") for k in schema):
        return "answers may hold choices, fields and comment"
    if "comment" in schema:
        c = schema["comment"]
        if not isinstance(c, dict) or set(c) != {"max_length"} or not is_int(c["max_length"]) or not 1 <= c["max_length"] <= 2000:
            return "comment must be {max_length: 1 to 2000}"
    values: list = []
    for c in _list(schema.get("choices")):
        if (not isinstance(c, dict) or not isinstance(c.get("value"), str) or not isinstance(c.get("label"), str)
                or c["value"] in values):
            return "each choice needs a unique string value and a label"
        values.append(c["value"])
    names: list = []
    for f in _list(schema.get("fields")):
        if not isinstance(f, dict):
            return "each field needs a unique name, a label and a known type"
        t = f.get("type") if f.get("type") is not None else "text"
        name = f.get("name")
        if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name) or name in names
                or not isinstance(f.get("label"), str) or t not in FIELD_TYPES):
            return "each field needs a unique name, a label and a known type"
        if t in ("select", "multiselect"):
            options = f.get("options")
            # The page reads an option back as the string in its control: only strings can be answered.
            if (not isinstance(options, list) or not options
                    or any(not isinstance(o, dict) or not isinstance(o.get("value"), str) or o["value"] == ""
                           or not isinstance(o.get("label"), str) for o in options)
                    or len({o["value"] for o in options}) != len(options)):
                return f"field {name} needs options with unique string values and labels"
            # a note is said under its option, small: what the option means, why it is offered
            if any("note" in o and (not isinstance(o["note"], str) or len(o["note"]) > 2000) for o in options):
                return f"field {name}: an option's note is text of at most 2000 characters"
        if "display" in f and (t != "select" or f["display"] not in SELECT_DISPLAYS):
            return f"field {name}: display \"list\" is for a select only"
        if t in ("text", "textarea") and "max_length" in f and (not is_int(f["max_length"]) or not 1 <= f["max_length"] <= 2000):
            return f"field {name}: max_length must be 1 to 2000"
        if t == "number" and any(k in f and not is_int(f[k]) for k in ("min", "max")):
            return f"field {name}: min and max must be whole numbers"
        names.append(name)
    if not _list(schema.get("choices")) and not _list(schema.get("fields")):
        return "answers need choices, fields, or both"
    return None


def blocks_problem(blocks: object, refs: object) -> str | None:
    """Content blocks the page can show. refs: the names of the request's attachments, or None
    where a request carries none (then a block that needs one is refused, said plainly)."""
    if not isinstance(blocks, list):
        return "blocks must be a list"
    for b in blocks:
        t = b.get("type") if isinstance(b, dict) else None
        if t not in BLOCK_TYPES:
            return f"unknown block type {t if isinstance(t, str) else '?'}"
        if t in ("text", "quote") and not isinstance(b.get("text"), str):
            return f"a {t} block needs its text"
        if t == "quote" and any(k in b and not isinstance(b[k], str) for k in ("cite", "url")):
            return "a quote's cite and url are text"
        if t == "quote" and "url" in b and not b["url"].startswith("https://"):
            return "a quote's url must be https"
        if b.get("ref") is not None or t in FILE_BLOCKS:
            if refs is None:
                return f"a {t} block needs an attachment, and requests here carry none yet"
            if b.get("ref") not in refs:
                return f"block refers to missing attachment {b.get('ref')}"
    return None
