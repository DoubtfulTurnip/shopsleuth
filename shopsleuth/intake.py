"""Bounded owner-only question intake, sealed before independent research."""
import json
import time
from urllib.parse import urlsplit

from . import community, product_details
from .db import connection

QUESTION_FIELDS = ("product_name", "product_brand", "product_model", "product_barcode", "source", "notes")
# Existing queued jobs and legacy API clients remain compatible, but new
# optional questions never ask shoppers to identify products themselves.
NEW_QUESTION_FIELDS = ("source", "notes")
INTAKE_SECONDS = 90
IDENTIFIERS = ("product_name", "product_model", "product_barcode")


class IntakeClosed(ValueError):
    pass


def eligible(raw, url):
    original = urlsplit(raw)
    if original.query or original.fragment:
        return False
    try:
        product_details.validate_hint_url(url)
    except ValueError:
        return False
    return True


def public_state(db, job_id, status):
    row = db.execute("SELECT * FROM job_intake WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        return None
    completed = json.loads(row["completed"])
    remaining = [field for field in json.loads(row["questions"]) if field not in completed]
    # A standalone brand cannot identify a product. Present this question only
    # after another identifier is saved; skip it otherwise.
    identifier = any(completed.get(field) == "answer" for field in IDENTIFIERS)
    remaining = [field for field in remaining if field != "product_brand" or identifier]
    is_open = not row["closed"] and row["deadline"] > int(time.time()) and status in ("queued", "running")
    return {"open": bool(is_open and remaining), "question": remaining[0] if is_open and remaining else None,
            "completed": completed}


def _stored_answers(db, job_id, secret, url):
    values = {}
    hint = db.execute("SELECT payload FROM job_product_hint WHERE job_id=?", (job_id,)).fetchone()
    if hint:
        data = product_details.decode(secret, hint["payload"], url)
        if data is None:
            raise IntakeClosed("Saved product details cannot be read. Continue without further answers.")
        values.update({field: data[key] for field, key in product_details.FIELDS.items()})
    context = db.execute("SELECT payload FROM job_context WHERE job_id=?", (job_id,)).fetchone()
    if context:
        data = community.decode(secret, context["payload"])
        if data is None:
            raise IntakeClosed("Saved details cannot be read. Continue without further answers.")
        values.update(data)
    return values


def answer(path, owner, secret, job_id, body):
    if not isinstance(body, dict) or not set(body) <= {"field", "action", "value"}:
        raise ValueError("Choose an available question.")
    action, field, value = body.get("action"), body.get("field"), body.get("value", "")
    if action not in ("answer", "skip", "finish") or (action != "finish" and field not in QUESTION_FIELDS):
        raise ValueError("Choose an available question.")
    if not isinstance(value, str) or len(value) > 600:
        raise ValueError("Enter your answer as text.")
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT url,status FROM jobs WHERE id=? AND owner=?", (job_id, owner)).fetchone()
        if not job:
            return None
        state = public_state(db, job_id, job["status"])
        if state is None:
            raise IntakeClosed("This check does not accept optional answers.")
        if action == "finish":
            db.execute("UPDATE job_intake SET closed=1 WHERE job_id=?", (job_id,))
            return public_state(db, job_id, job["status"])
        completed = state["completed"]
        # A retried acknowledged submission is safe, even after the snapshot.
        if field in completed:
            if completed[field] == action == "skip":
                return state
            if completed[field] == action == "answer":
                values = _stored_answers(db, job_id, secret, job["url"])
                expected = " ".join(value.split()) if field in product_details.FIELDS else value.strip()
                if values.get(field) == expected:
                    return state
            raise IntakeClosed("This question was already completed. Your earlier choice was kept.")
        if not state["open"]:
            raise IntakeClosed("Questions have closed. This answer was not used.")
        if field != state["question"]:
            raise IntakeClosed("The question has changed. Your answer was not used.")
        if action == "answer":
            if not value.strip():
                raise ValueError("Enter an answer or choose Skip.")
            values = _stored_answers(db, job_id, secret, job["url"])
            values[field] = value
            if field in product_details.FIELDS:
                hint = product_details.prepare(secret, owner, job["url"], values)
                db.execute("INSERT OR REPLACE INTO job_product_hint VALUES (?,?,?)", (job_id, *hint))
            else:
                context = community.prepare(secret, owner, job["url"], values)
                if not context:
                    raise ValueError("Choose an answer or skip this question.")
                db.execute("INSERT OR REPLACE INTO job_context VALUES (?,?,?,0)", (job_id, context[0], context[1]))
            # Every answer makes the check private, even a source choice.
            # Never create these rows again, including after an opt-in change.
            db.execute("DELETE FROM community_eligibility WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM share_candidates WHERE job_id=?", (job_id,))
        completed[field] = action
        db.execute("UPDATE job_intake SET completed=? WHERE job_id=?", (json.dumps(completed), job_id))
        state = public_state(db, job_id, job["status"])
        if not state["question"]:
            db.execute("UPDATE job_intake SET closed=1 WHERE job_id=?", (job_id,))
        return state


def seal(path, owner, secret, job_id):
    """Atomically close intake and snapshot only research-safe identifiers.
    Private source/notes do not leave SQLite via this worker boundary.
    """
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("SELECT url,status FROM jobs WHERE id=? AND owner=?", (job_id, owner)).fetchone()
        if job is None or job["status"] != "running":
            raise IntakeClosed("Investigation is no longer running.")
        db.execute("UPDATE job_intake SET closed=1 WHERE job_id=?", (job_id,))
        row = db.execute("SELECT payload FROM job_product_hint WHERE job_id=?", (job_id,)).fetchone()
        private = row is not None or db.execute("SELECT 1 FROM job_context WHERE job_id=?", (job_id,)).fetchone() is not None
        community_allowed = db.execute("SELECT 1 FROM community_eligibility WHERE job_id=?", (job_id,)).fetchone() is not None
        return (product_details.decode(secret, row["payload"], job["url"]) if row else None, private, community_allowed)
