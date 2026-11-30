"""Source-bound rolling notes and bounded original-message recall; no I/O or execution authority."""

import json
from copy import deepcopy

from app.core.errors import AppError
from app.modules.qa.query_context import history_turns

KIND = "qa-memory-v1"
NOTE_LIMIT = 12
NOTE_CHARS = 4000
INPUT_CHARS = 6000
TAIL_TURNS = 8


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _boundary(conversation, release, ontology_id, owner_id, runtime):
    return {"sessionId": conversation.id, "ontologyId": ontology_id, "ownerId": owner_id,
            "releaseId": release.id, "releaseVer": release.ver, "runtime": runtime,
            "scope": conversation.scope, "caliber": conversation.caliber}


def _current_turns(ctx):
    if not ctx:
        return {}
    args = ctx["_args"]
    if _boundary(*args) != ctx["_boundary"]:
        return {}
    conversation, release, ontology_id, owner_id, runtime = args
    return {turn.code: turn for turn in history_turns(conversation, release, ontology_id, owner_id,
            runtime=runtime, stop_at_reset=False) if isinstance(turn.code, str) and type(turn.seq) is int}


def _notes(value, turns, *, allowed=None, through_seq=None):
    if not isinstance(value, list) or len(value) > NOTE_LIMIT or len(_dump(value)) > NOTE_CHARS:
        raise ValueError("notes-budget")
    for note in value:
        if (not isinstance(note, dict) or set(note) != {"text", "sources"}
                or not isinstance(note["text"], str) or not note["text"].strip()
                or len(note["text"]) > 240 or "\x00" in note["text"]
                or not isinstance(note["sources"], list) or not 1 <= len(note["sources"]) <= 3):
            raise ValueError("notes-shape")
        seen = set()
        for source in note["sources"]:
            if (not isinstance(source, dict) or set(source) != {"turnId", "quote"}
                    or not isinstance(source["turnId"], str) or not isinstance(source["quote"], str)
                    or not source["quote"].strip() or len(source["quote"]) > 240 or "\x00" in source["quote"]):
                raise ValueError("source-shape")
            key = source["turnId"], source["quote"]
            turn = turns.get(source["turnId"])
            if (key in seen or turn is None or not isinstance(turn.question, str)
                    or source["quote"] not in turn.question
                    or allowed is not None and source["turnId"] not in allowed
                    or through_seq is not None and turn.seq > through_seq):
                raise ValueError("source-untrusted")
            seen.add(key)
    return deepcopy(value)


def _record(turn, *, chat_chars=2000):
    answer = (turn.snapshot or {}).get("answer") or {}
    card = answer.get("card")
    if turn.sql_text or card in ("table", "metric") and not isinstance(answer.get("definition"), dict):
        reply = {"kind": "query"}
    elif card in ("action", "rule"):
        reply = {"kind": card}
        action = answer.get("action")
        if card == "action" and isinstance(action, dict):
            for key in ("name", "type"):
                if isinstance(action.get(key), str) and 0 < len(action[key]) <= 200:
                    reply[key] = action[key]
    elif isinstance(answer.get("definition"), dict):
        ids = answer["definition"].get("ids")
        reply = {"kind": "definition", "ids": [item for item in ids[:5] if isinstance(item, str) and len(item) <= 200]} if isinstance(ids, list) else {"kind": "definition", "ids": []}
    elif card == "text":
        reply = {"kind": "chat", "text": str(answer.get("text") or "")[:chat_chars]}
    elif card == "clarify":
        reply = {"kind": "clarify"}
    else:
        reply = {"kind": str(getattr(turn.kind, "value", turn.kind))}
    if type(turn.sem_plan.get("contextReset")) is bool:
        reply["resetContext"] = turn.sem_plan["contextReset"]
    return {"turnId": turn.code, "seq": turn.seq, "question": turn.question or "", "reply": reply}


def prepare(conversation, release, ontology_id, owner_id, *, runtime):
    if (runtime is None or release is None or release.ontology_id != ontology_id
            or conversation.ontology_id != ontology_id or conversation.owner_id != owner_id):
        return None
    turns = {turn.code: turn for turn in history_turns(conversation, release, ontology_id, owner_id,
             runtime=runtime, stop_at_reset=False) if isinstance(turn.code, str) and type(turn.seq) is int}
    if not turns:
        return None
    ordered = sorted(turns.values(), key=lambda turn: turn.seq)
    boundary = _boundary(conversation, release, ontology_id, owner_id, runtime)
    notes, processed = [], 0
    for holder in reversed(ordered):
        checkpoint = holder.sem_plan.get("memory")
        if checkpoint is None:
            continue
        try:
            if (not isinstance(checkpoint, dict) or set(checkpoint) != {
                    "kind", "boundary", "processedThroughTurnId", "processedThroughSeq", "notes"}
                    or checkpoint["kind"] != KIND or checkpoint["boundary"] != boundary
                    or type(checkpoint["processedThroughSeq"]) is not int
                    or not isinstance(checkpoint["processedThroughTurnId"], str)):
                raise ValueError("checkpoint-shape")
            through = turns.get(checkpoint["processedThroughTurnId"])
            if through is None or through.seq != checkpoint["processedThroughSeq"] or through.seq >= holder.seq:
                raise ValueError("checkpoint-range")
            notes = _notes(checkpoint["notes"], turns, through_seq=through.seq)
            processed = through.seq
            break
        except (ValueError, TypeError, KeyError):
            continue
    pending = [turn for turn in ordered if turn.seq > processed]
    compaction = None
    if len(pending) > 16 or len(_dump([_record(turn) for turn in pending])) > INPUT_CHARS:
        batch = []
        for turn in pending[:-TAIL_TURNS][:12]:
            proposed = {"throughTurnId": turn.code, "throughSeq": turn.seq,
                        "turns": [*batch, _record(turn, chat_chars=240)], "previousNotes": notes}
            if len(_dump({key: value for key, value in proposed.items() if key != "previousNotes"})) > INPUT_CHARS:
                break
            batch = proposed["turns"]
            compaction = proposed
    return {"notes": notes, "compaction": compaction, "_turns": turns, "_boundary": boundary,
            "_args": (conversation, release, ontology_id, owner_id, runtime)}


def prompt_context(ctx):
    if not ctx:
        return None
    # previousNotes is already the notes field; never serialize ORM objects or duplicate it in the prompt.
    public = {"kind": KIND, "available": True, "eligibleCount": len(ctx["_turns"]), "notes": ctx["notes"]}
    if ctx["compaction"]:
        public["compaction"] = {key: value for key, value in ctx["compaction"].items() if key != "previousNotes"}
    return public


def prompt_lines(ctx):
    public = prompt_context(ctx)
    return [_dump(public)] if public else []


_INVALID_CONSTANT = object()


class _Object(dict):
    def __init__(self, pairs):
        super().__init__()
        self.duplicates = set()
        for key, item in pairs:
            if key in self:
                self.duplicates.add(key)
            self[key] = item


def _invalid_json(value):
    if value is _INVALID_CONSTANT:
        return True
    if isinstance(value, dict):
        return bool(getattr(value, "duplicates", None)) or any(_invalid_json(item) for item in value.values())
    return isinstance(value, list) and any(_invalid_json(item) for item in value)


def _load(raw):
    text = raw.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if lines[0].strip() in ("```", "```json"):
            text = "\n".join(lines[1:-1])
    return json.loads(text, object_pairs_hook=_Object, parse_constant=lambda _value: _INVALID_CONSTANT)


def unwrap(reply_text, ctx):
    requested = bool(ctx and ctx.get("compaction"))
    trace = {"kind": KIND, "decision": "deferred" if requested else "not-requested"}
    inner = reply_text
    try:
        value = _load(reply_text)
    except (ValueError, TypeError, AttributeError):
        if requested:
            trace["reason"] = "envelope-required"
        return inner, None, trace
    if not isinstance(value, dict) or "reply" not in value:
        if requested:
            trace["reason"] = "envelope-required"
        return inner, None, trace
    if "reply" in getattr(value, "duplicates", ()) or _invalid_json(value["reply"]):
        trace.update(decision="deferred", reason="reply-shape")
        return inner, None, trace
    if isinstance(value["reply"], dict):
        inner = _dump(value["reply"])
    elif isinstance(value["reply"], str):
        inner = value["reply"]
    else:
        trace.update(decision="deferred", reason="reply-shape")
        return inner, None, trace
    if not requested:
        trace.update(decision="deferred", reason="unexpected-memory")
        return inner, None, trace
    try:
        if (_invalid_json(value) or set(value) != {"reply", "memory"} or not isinstance(value["reply"], dict)
                or not isinstance(value["memory"], dict) or set(value["memory"]) != {"notes"}):
            raise ValueError("envelope-shape")
        turns = _current_turns(ctx)
        compaction = ctx["compaction"]
        batch = compaction["turns"]
        if any(item["turnId"] not in turns or turns[item["turnId"]].seq != item["seq"]
               or (turns[item["turnId"]].question or "") != item["question"] for item in batch):
            raise ValueError("batch-untrusted")
        old_notes = _notes(ctx["notes"], turns)
        allowed = {item["turnId"] for item in batch} | {
            source["turnId"] for note in old_notes for source in note["sources"]}
        notes = _notes(value["memory"]["notes"], turns, allowed=allowed, through_seq=compaction["throughSeq"])
        checkpoint = {"kind": KIND, "boundary": deepcopy(ctx["_boundary"]),
            "processedThroughTurnId": compaction["throughTurnId"], "processedThroughSeq": compaction["throughSeq"],
            "notes": notes}
    except (ValueError, TypeError, KeyError) as exc:
        reason = str(exc) if str(exc) in {"envelope-shape", "batch-untrusted", "notes-budget", "notes-shape", "source-shape", "source-untrusted"} else "invalid-memory"
        trace.update(decision="deferred", reason=reason)
        return inner, None, trace
    trace.update(decision="updated", throughTurnId=checkpoint["processedThroughTurnId"],
                 throughSeq=checkpoint["processedThroughSeq"], noteCount=len(notes))
    return inner, checkpoint, trace


def lookup(ctx, value):
    def invalid():
        raise AppError("历史检索请求格式不正确，请明确需要回顾的内容", code="QA_HISTORY_LOOKUP_INVALID", status_code=422)

    if not isinstance(value, dict) or set(value) != {"turnIds", "terms", "order"} or value["order"] not in ("oldest", "newest"):
        invalid()
    ids, terms = value["turnIds"], value["terms"]
    for items, limit, chars in ((ids, 6, 128), (terms, 5, 120)):
        if (not isinstance(items, list) or len(items) > limit
                or any(not isinstance(item, str) or not item.strip() or len(item) > chars or "\x00" in item for item in items)
                or len(items) != len(set(items))):
            invalid()
    if bool(ids) == bool(terms):
        invalid()
    turns = _current_turns(ctx)
    matches = [turn for turn in turns.values() if turn.code in ids] if ids else [
        turn for turn in turns.values() if isinstance(turn.question, str)
        and any(term.casefold() in turn.question.casefold() for term in terms)]
    matches.sort(key=lambda turn: turn.seq, reverse=value["order"] == "newest")
    records = []
    for turn in matches[:6]:
        candidate = [*records, _record(turn)]
        if len(_dump(candidate)) > INPUT_CHARS:
            break
        records = candidate
    return {"records": records, "truncated": len(records) < len(matches)}
