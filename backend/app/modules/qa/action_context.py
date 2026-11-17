"""Explicit edits to the latest unexecuted suggestion; never execution authorization."""

import hashlib
import json
import re
from copy import deepcopy

from app.core.errors import AppError
from app.modules.action.checker import param_valid, structured_params
from app.modules.action.condition_expr import Unavailable
from app.modules.qa.query_context import explicit_reset, history_turns, neutral_turn


ACTION_REVISION_GUIDE = (
    '\n仅在用户明确要求修改当前未执行动作建议的参数时，输出唯一顶层键为actionRevision的JSON对象。'
    'actionRevision的值是对象，精确包含字符串sourceTurnId、字符串sourceCardHash和非空对象changes。'
    '来源ID和hash必须原样取自提供的未执行建议，changes的每个键是参数API、值是严格JSON值；'
    'changes只含当前动作目录中的参数API，可一次修改1至32项；未修改参数沿用原建议。'
    '整数、数值、布尔、列表保持JSON类型，不得转成字符串。'
    '普通解释、询问定义、感谢或交流不能输出actionRevision，应按普通回答处理。'
    '动作类型或完整目标要变更时，使用完整的新action请求，不得借修订偷偷改变原目标或类型。'
    '没有可用的未执行建议、来源不明或参数歧义时应澄清；未知结果、已暂存、已执行或已被替代的建议不可修订。'
    '修订只生成新建议，仍须重读目标、重新dry-run与人工确认，不代表暂存或执行授权。\n'
)
_EXECUTION_KEYS = ("runId", "status", "execution", "executionResult", "result", "stagedAt", "supersededBy")


def card_hash(card):
    encoded = json.dumps(card, sort_keys=True, ensure_ascii=False, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def unexecuted(card):
    return (isinstance(card, dict) and card.get("mode") == "suggest" and card.get("stageVersion") == 1
            and not any(key in card for key in _EXECUTION_KEYS))


def previous_action(conversation, release, ontology_id, owner_id, *, runtime=None):
    if (runtime is None or release is None or release.ontology_id != ontology_id
            or conversation.ontology_id != ontology_id or conversation.owner_id != owner_id
            or not conversation.turns):
        return None
    pending = None
    for turn in history_turns(conversation, release, ontology_id, owner_id, runtime=runtime):
        if neutral_turn(turn):
            continue
        answer = (turn.snapshot or {}).get("answer") or {}
        trace = turn.sem_plan.get("actionContext")
        if (getattr(turn.kind, "value", turn.kind) == "answer" and answer.get("card") == "clarify" and not turn.sql_text
                and (answer.get("clarify") or {}).get("context") == "action"
                and isinstance(trace, dict) and trace.get("decision") == "clarification-required"
                and isinstance(trace.get("sourceTurnId"), str) and isinstance(trace.get("sourceCardHash"), str)):
            if pending and any(pending[key] != trace[key] for key in ("sourceTurnId", "sourceCardHash")):
                return None
            pending = trace
            continue
        if pending and turn.code != pending["sourceTurnId"]:
            return None
        card = answer.get("action")
        if (getattr(turn.kind, "value", turn.kind) != "answer" or turn.sql_text or answer.get("card") != "action"
                or not unexecuted(card) or not isinstance(card.get("typeVersion"), str) or not card["typeVersion"]
                or (card.get("intentTrace") or {}).get("decisionStatus") == "clarification_required"
                or (pending and card_hash(card) != pending["sourceCardHash"])):
            return None
        stage = card.get("stage") or {}
        if not stage.get("objId") or stage.get("typeId") != card.get("type"):
            return None
        try:
            params = structured_params(card.get("params"))
        except (AppError, Unavailable):
            return None
        return {
            "sourceTurnId": turn.code, "sourceCardHash": card_hash(card),
            "type": card["type"], "typeVersion": card["typeVersion"],
            "objKind": stage.get("objKind"), "objId": stage["objId"], "objLabel": stage.get("objLabel"),
            "params": params,
        }
    return None


async def current_target(session, user, proposal):
    """Re-read current row visibility before retaining any old suggestion parameters."""
    from app.modules.integration.action_edits import existing_row, object_binding
    from app.modules.qa.dynamic_ctx import _identity_access
    from app.modules.qa.explore_api import _bind
    from app.modules.qa.object_source import check_object_read
    from app.common.ontology import require_ontology_id

    check_object_read(user)
    if require_ontology_id(session) != getattr(user, "ontology_id", None):
        return False
    try:
        async with session.begin_nested():
            _, bound = await _bind(session, proposal["objKind"], allow_dm=True)
            if bound is None or bound.code != proposal["objKind"]:
                return False
            primary = [key for key in bound.out if bound.cols[key].compare(bound.id_col)]
            if not primary:
                return False
            await _identity_access(session, user, bound, filter_keys=primary)
            obj, governed = await object_binding(session, proposal["objKind"])
            await existing_row(session, user, obj, governed, proposal["objId"], lock=False)
    except AppError as exc:
        if exc.status_code in (401, 403):
            raise AppError("原建议目标当前不可读取，请重新选择有权限的目标。未暂存或执行。",
                           code=exc.code, status_code=exc.status_code) from None
        return False
    return True


def revision_plan(value, previous, catalog):
    """Validate an AI edit plan against the server-owned draft; never interpret user text."""
    error = "请提供原未执行建议的精确来源和当前参数API及类型正确的JSON值。未暂存或执行。"
    if (not isinstance(previous, dict)
            or any(key in previous for key in _EXECUTION_KEYS)
            or set(previous) - {"sourceTurnId", "sourceCardHash", "type", "typeVersion", "objKind", "objId", "objLabel", "params"}
            or any(not isinstance(previous.get(key), str) or not previous[key]
                   for key in ("sourceTurnId", "sourceCardHash", "type", "typeVersion", "objKind", "objId"))
            or len(previous["sourceCardHash"]) != 64
            or any(char not in "0123456789abcdef" for char in previous["sourceCardHash"])
            or not isinstance(previous.get("params"), dict)):
        return None, "没有可信的未执行动作建议可供修改，请重新给出完整请求。未暂存或执行。"
    if (not isinstance(value, dict)
            or set(value) != {"sourceTurnId", "sourceCardHash", "changes"}
            or value["sourceTurnId"] != previous["sourceTurnId"]
            or value["sourceCardHash"] != previous["sourceCardHash"]):
        return None, "修订来源与当前未执行建议不一致，请基于当前建议重新确认。未暂存或执行。"
    changes = value["changes"]
    if not isinstance(changes, dict) or not 1 <= len(changes) <= 32:
        return None, error
    if not isinstance(catalog, list):
        return None, "当前动作目录不可用，请重新发现动作能力。未暂存或执行。"
    actions = [item for item in catalog if isinstance(item, dict) and item.get("id") == previous["type"]]
    if (len(actions) != 1 or not actions[0].get("version")
            or actions[0]["version"] != previous["typeVersion"]
            or actions[0].get("targetKind") != previous["objKind"]):
        return None, "原建议动作定义或目标类型已变化，请重新提供完整请求。未暂存或执行。"
    action = actions[0]
    rows = action.get("params")
    if (not isinstance(action.get("name"), str) or not action["name"] or not isinstance(rows, list)
            or any(not isinstance(row, dict) or not isinstance(row.get("api"), str) or not row["api"]
                   or not isinstance(row.get("type"), str) for row in rows)):
        return None, error
    definitions = {row["api"]: row for row in rows}
    if len(definitions) != len(rows):
        return None, error
    try:
        structured_params(changes)
        params = structured_params({**previous["params"], **changes})
        if any(key not in definitions or not param_valid(definitions[key]["type"], val)
               for key, val in params.items()):
            return None, "参数API或值与当前动作定义的类型不符，请给出类型正确的值。未暂存或执行。"
    except (AppError, Unavailable):
        return None, error
    return {
        "type": action["id"], "typeVersion": action["version"], "name": action["name"],
        "objKind": previous["objKind"], "objId": previous["objId"], "objLabel": previous.get("objLabel"),
        "params": deepcopy(params), "reason": "按本轮明确要求修改未执行建议的参数；仍需重新确认",
        "context": {"sourceTurnId": previous["sourceTurnId"], "sourceCardHash": previous["sourceCardHash"],
                    "decision": "revised", "changes": deepcopy(changes)},
    }, None


def revision(question, previous, catalog):
    """Legacy text adapter; the live chain uses revision_plan instead."""
    if (not previous or explicit_reset(question) or re.search(r"另一个动作", question)
            or not re.search(r"改为|改成|修改为|调整为|设为|设置为|参数.*=", question)):
        return None
    error = "请明确要修改的唯一参数和值；动作类型或目标要变更时，请重新给出完整动作建议请求。未暂存或执行。"
    action = next((item for item in catalog if item["id"] == previous["type"]), None)
    if (not action or not action.get("version") or action["version"] != previous["typeVersion"]
            or action.get("targetKind") != previous.get("objKind")):
        return None, "原建议动作定义或目标类型已变化，请重新提供完整请求。未暂存或执行。"
    aliases = {}
    for param in action["params"]:
        for name in (param["api"], param["name"]):
            aliases.setdefault(name.casefold(), []).append(param)
    # shortcut: one literal edit per turn; use an explicit structured edit contract for compound updates.
    match = re.fullmatch(
        r"\s*(?:请)?\s*(?:把|将)?\s*(?P<name>.+?)\s*(?:改为|改成|修改为|调整为|设为|设置为)\s*(?P<value>.+?)"
        r"(?:[，,；;]\s*(?:(?:其他|其它|其余)(?:参数|条件|目标|动作)?(?:保持)?不变|"
        r"只(?:生成|给)(?:新的?|一个)?(?:动作)?(?:建议|确认卡)|不执行|不提交|仅建议))*[。.!！\s]*",
        question,
    )
    if not match:
        return None, error
    choices = {param["api"]: param for param in aliases.get(match["name"].casefold(), [])}
    if len(choices) != 1:
        return None, error
    param = next(iter(choices.values()))
    raw = match["value"].strip().rstrip("。.!！").strip()
    try:
        value = json.loads(raw)
    except ValueError:
        if (not re.fullmatch(r"[\w:/.-]{1,200}", raw)
                or re.search(r"改为|改成|设为|设置为|目标|对象|编号|动作", raw)):
            return None, error
        value = raw
    try:
        params = structured_params(previous["params"])
        definitions = {item["api"]: item for item in action["params"]}
        if (any(key not in definitions or not param_valid(definitions[key]["type"], val)
                for key, val in params.items()) or not param_valid(param["type"], value)):
            return None, "参数值与当前动作定义的类型不符，请给出明确且类型正确的值。未暂存或执行。"
        params = structured_params({**params, param["api"]: value})
    except (AppError, Unavailable):
        return None, error
    return {
        "type": action["id"], "typeVersion": action["version"], "name": action["name"],
        "objKind": previous["objKind"], "objId": previous["objId"], "objLabel": previous.get("objLabel"),
        "params": params, "reason": "按本轮明确要求修改未执行建议的参数；仍需重新确认",
        "context": {"sourceTurnId": previous["sourceTurnId"], "sourceCardHash": previous["sourceCardHash"],
                    "decision": "revised", "changes": {param["api"]: value}},
    }, None
