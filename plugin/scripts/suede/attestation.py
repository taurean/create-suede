"""One-use attestations: the guard's record that the session `suede dispatch` bound to a review or test task asked to
record exactly this verdict. `suede verdict` records nothing without one.

The guard runs as a hook outside the sandbox and writes these under the state directory, which no sandboxed command
can write; a session started inside a worker's sandbox runs its hooks sandboxed too, so it cannot issue one.
"""
import hashlib
import json
import os
import time
import uuid
from typing import List, Optional

from . import host, lib

FOLDER = "attestations"
FRESH_SECONDS = 60
RECORDING_ROLES = ("review", "test")


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def body_digest(path: str) -> str:
    with open(path, "rb") as handle:
        return digest(handle.read())


def issue(session: str, task_id: str, pr: host.Id, result: str, raised: bool, body_sha256: str) -> str:
    """Writes an attestation and returns its id; raises OSError when the state directory cannot take it."""
    ident = uuid.uuid4().hex
    record = {"id": ident, "ts": time.time(), "session": session, "task_id": task_id, "pr": pr, "result": result,
              "raised": raised, "body_sha256": body_sha256}
    path = lib.state_path(FOLDER, ident + ".json")
    with open(path + ".tmp", "x") as handle:
        json.dump(record, handle)
    os.rename(path + ".tmp", path)
    return ident


def issued(task_id: str) -> List[dict]:
    """The unused attestations of a task, newest first."""
    folder = os.path.join(lib.STATE_DIR, FOLDER)
    if not os.path.isdir(folder):
        return []
    found = []
    for name in os.listdir(folder):
        if not name.endswith(".json"):
            continue  # still being written by a guard
        try:
            with open(os.path.join(folder, name)) as handle:
                record = json.load(handle)
        except FileNotFoundError:
            continue  # another `suede verdict` used it up after the listing
        if record.get("task_id") == task_id:
            found.append(record)
    return sorted(found, key=lambda record: record["ts"], reverse=True)


def mismatches(record: dict, session: Optional[str], pr: host.Id, result: str, raised: bool, body_sha256: str,
               now: float) -> List[str]:
    wrong = []
    if record["session"] != session:
        wrong.append("it was issued to session %s, and the task is now bound to %s" % (record["session"], session))
    if record["pr"] != pr:
        wrong.append("it is for PR %s" % host.shown(record["pr"]))
    if record["result"] != result:
        wrong.append("it is for `%s`" % record["result"])
    if record["raised"] != raised:
        wrong.append("it was issued %s --raise" % ("with" if record["raised"] else "without"))
    if record["body_sha256"] != body_sha256:
        wrong.append("the body file changed since")
    if now - record["ts"] >= FRESH_SECONDS:
        wrong.append("it is %d seconds old, past the %d it is good for" % (now - record["ts"], FRESH_SECONDS))
    return wrong


def use(task_id: str, session: Optional[str], pr: host.Id, result: str, raised: bool, body_sha256: str) -> dict:
    """Uses up the fresh attestation the task's bound `session` got for exactly this verdict and returns it; raises
    LookupError saying why there is none."""
    now = time.time()
    records = issued(task_id)
    for record in records:
        if not mismatches(record, session, pr, result, raised, body_sha256, now):
            try:
                os.unlink(os.path.join(lib.STATE_DIR, FOLDER, record["id"] + ".json"))
            except FileNotFoundError:
                raise LookupError("the attestation for this verdict on task `%s` was just used by another "
                                  "`suede verdict`" % task_id)
            return record
    if not records:
        raise LookupError("the Suede guard issued no unused attestation for task `%s`" % task_id)
    raise LookupError("the newest unused attestation for task `%s` does not match: %s"
                      % (task_id, "; ".join(mismatches(records[0], session, pr, result, raised, body_sha256, now))))
