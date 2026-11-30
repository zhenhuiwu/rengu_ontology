"""RuoYi Simulation Tactical Sandbox & Live Ontology Action Executor.

Standalone local dev simulator (zero edits to ruoyi-simulation or rengu_ontology core):
- Connects directly to local Dameng DM8 (HYHJ_TY_DT_JC) for scenarios, forces, model instances & equipment params.
- Runs 1Hz physics & sensor simulation loop per active room, recording strict ES 8.19 archive frames (sim-{roomId}).
- Exposes all 17 RuoYi ontology external action endpoints + GET reconcile + 4 read-only endpoints + ES 8.19 search endpoints.
- Serves a Navy-Blue interactive tactical sandbox UI at http://127.0.0.1:8088/.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import os
import queue
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import dmPython
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

UI_HTML_PATH = Path(__file__).with_name("ruoyi_sim_sandbox_ui.html")

DM_HOST = os.environ.get("RUOYI_DM_HOST", "127.0.0.1")
DM_PORT = int(os.environ.get("RUOYI_DM_PORT", "5236"))
DM_USER = os.environ.get("RUOYI_DM_USER", "SYSDBA")
DM_SCHEMA = os.environ.get("RUOYI_DM_SCHEMA", "HYHJ_TY_DT_JC")
DM_PASSWORD = os.environ.get("RUOYI_DM_PASSWORD", "")

INBOUND_TOKEN = os.environ.get("RENGU_ONTOLOGY_INBOUND_TOKEN", "").strip()
SIGNING_SECRET = os.environ.get("RENGU_ONTOLOGY_SIGNING_SECRET", "").strip()

ONTOLOGY_BASE_URL = os.environ.get("RUOYI_ONTOLOGY_BASE_URL", "").strip().rstrip("/")
ONTOLOGY_ID = os.environ.get("RUOYI_ONTOLOGY_ID", "45").strip() or "45"
EVENT_INGEST_TOKEN = os.environ.get("RUOYI_EVENT_INGEST_TOKEN", "").strip()
if not EVENT_INGEST_TOKEN:
    _tok_file = os.environ.get("RUOYI_EVENT_INGEST_TOKEN_FILE", "").strip()
    if _tok_file and Path(_tok_file).is_file():
        EVENT_INGEST_TOKEN = Path(_tok_file).read_text(encoding="utf-8", errors="ignore").strip()

app = FastAPI(title="RuoYi 仿真推演沙盘与本体联调服务")


def _now_iso() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _dm_conn():
    if not DM_PASSWORD:
        raise RuntimeError("RUOYI_DM_PASSWORD 未设置")
    return dmPython.connect(
        user=DM_USER,
        password=DM_PASSWORD,
        server=DM_HOST,
        port=DM_PORT,
        local_code=dmPython.PG_UTF8,
    )


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _step_geo(lon: float, lat: float, bearing_deg: float, speed_kn: float, dt_s: float) -> tuple[float, float]:
    dist_km = speed_kn * 1.852 * (dt_s / 3600.0)
    if dist_km <= 0:
        return lon, lat
    rad = math.radians(bearing_deg)
    d_lat = (dist_km * math.cos(rad)) / 111.32
    cos_lat = max(0.15, math.cos(math.radians(lat)))
    d_lon = (dist_km * math.sin(rad)) / (111.32 * cos_lat)
    return round(lon + d_lon, 6), round(lat + d_lat, 6)


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    s = str(raw).strip()
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


def _as_float(v: Any, default: float | None = None) -> float | None:
    if v is None or v == "":
        return default
    f = float(v)
    if not math.isfinite(f):
        raise ValueError(f"非法数值：{v}")
    return f


def _as_int(v: Any, default: int | None = None) -> int | None:
    if v is None or v == "":
        return default
    return int(round(float(v)))


class SimSandboxState:
    """In-memory real-time physics engine + ES archive + Dameng sync."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.equipments: dict[str, dict[str, Any]] = {}
        self.instances: dict[str, dict[str, Any]] = {}
        self.model_types: dict[str, dict[str, Any]] = {}
        self.field_defs: list[dict[str, Any]] = []
        self.bt_templates: dict[str, dict[str, Any]] = {}
        self.exercises: dict[str, dict[str, Any]] = {}
        self.plans: dict[str, dict[str, Any]] = {}
        self.plan_forces: dict[str, list[dict[str, Any]]] = {}
        self.rooms: dict[int, dict[str, Any]] = {}
        self.replays: dict[str, dict[str, Any]] = {}
        self.replay_sessions: dict[int, dict[str, Any]] = {}
        self.receipts: dict[str, dict[str, Any]] = {}
        self.action_logs: deque[dict[str, Any]] = deque(maxlen=200)
        self.last_db_sync: str = ""
        self.db_ok: bool = False
        self.db_error: str = ""
        self._event_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        self.events_forwarded: int = 0
        self.events_failed: int = 0
        self.last_event_error: str = ""
        self.last_event_forwarded_at: str = ""
        self._event_worker = threading.Thread(target=self._event_dispatch_loop, daemon=True)
        self._event_worker.start()

    def _event_push_enabled(self) -> bool:
        return bool(ONTOLOGY_BASE_URL and EVENT_INGEST_TOKEN)

    def _post_ontology_event(self, envelope: dict[str, Any]) -> tuple[bool, int, dict[str, Any] | str]:
        if not self._event_push_enabled():
            return False, 0, "未配置 RUOYI_ONTOLOGY_BASE_URL 或事件入站凭据"
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{ONTOLOGY_BASE_URL}/internal/v1/events",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Ontology-Id": ONTOLOGY_ID,
                "Authorization": f"Bearer {EVENT_INGEST_TOKEN}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
                self.events_forwarded += 1
                self.last_event_forwarded_at = _now_iso()
                self.last_event_error = ""
                return True, int(resp.status), parsed
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            self.events_failed += 1
            self.last_event_error = f"HTTP {exc.code}: {detail}"
            return False, int(exc.code), detail
        except Exception as exc:
            self.events_failed += 1
            self.last_event_error = str(exc)[:300]
            return False, 0, str(exc)[:300]

    def _event_dispatch_loop(self) -> None:
        while True:
            envelope = self._event_queue.get()
            try:
                self._post_ontology_event(envelope)
            except Exception:
                pass
            finally:
                self._event_queue.task_done()

    def build_event_envelope(
        self,
        event_type: str,
        object_type: str,
        object_id: str,
        payload: dict[str, Any],
        *,
        dedup_key: str | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        env: dict[str, Any] = {
            "eventId": event_id or f"EVT-{uuid.uuid4().hex[:16].upper()}",
            "eventType": event_type,
            "occurredAt": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
            "source": "ruoyi-sim-sandbox",
            "objectType": object_type,
            "objectId": str(object_id),
            "payload": payload,
        }
        if dedup_key:
            env["dedupKey"] = str(dedup_key)
        return env

    def enqueue_ontology_event(
        self,
        event_type: str,
        object_type: str,
        object_id: str,
        payload: dict[str, Any],
        *,
        dedup_key: str | None = None,
        event_id: str | None = None,
    ) -> None:
        if not self._event_push_enabled():
            return
        env = self.build_event_envelope(
            event_type, object_type, object_id, payload, dedup_key=dedup_key, event_id=event_id
        )
        try:
            self._event_queue.put_nowait(env)
        except queue.Full:
            pass

    def load_from_dm(self, *, keep_existing_rooms: bool = True) -> None:
        conn = _dm_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"SET SCHEMA {DM_SCHEMA}")

            cur.execute("SELECT ID, PARENT_ID, NAME, MARK FROM MC_MODEL_TYPE WHERE DELETED = 0")
            model_types = {r[0]: {"id": r[0], "parentId": r[1], "name": r[2], "mark": r[3]} for r in cur.fetchall()}

            cur.execute("SELECT ID, FIELD_DOMAIN, FIELD_KEY, LABEL, UNIT, MIN_VALUE, MAX_VALUE, REMARK FROM MC_FIELD_DEF WHERE DELETED = 0")
            field_defs = [
                {
                    "id": r[0], "domain": r[1], "key": r[2], "label": r[3],
                    "unit": r[4] or "", "min": float(r[5]) if r[5] is not None else None,
                    "max": float(r[6]) if r[6] is not None else None, "remark": r[7] or "",
                }
                for r in cur.fetchall()
            ]

            cur.execute("SELECT ID, NAME, CATEGORY, PARAMS, REMARK, REF_COUNT FROM MC_EQUIPMENT WHERE DELETED = 0")
            equipments = {
                r[0]: {
                    "id": r[0], "name": r[1], "category": r[2] or "",
                    "params": _parse_json(r[3], {}), "remark": r[4] or "", "refCount": r[5] or 0,
                }
                for r in cur.fetchall()
            }

            cur.execute("SELECT ID, TYPE_ID, SCHEMA_VERSION, ASSET_ID, NAME, CATEGORY, PROPS, BINDINGS, REMARK FROM MC_MODEL_INSTANCE WHERE DELETED = 0")
            instances = {
                r[0]: {
                    "id": r[0], "typeId": r[1], "schemaVersion": r[2], "assetId": r[3],
                    "name": r[4], "category": r[5] or "",
                    "props": _parse_json(r[6], {}), "bindings": _parse_json(r[7], []), "remark": r[8] or "",
                }
                for r in cur.fetchall()
            }

            cur.execute("SELECT ID, CODE, NAME, PLATFORM, TREE_JSON FROM BT_TREE_TEMPLATE WHERE DELETED = 0")
            bt_templates: dict[str, dict[str, Any]] = {}
            for r in cur.fetchall():
                item = {"id": r[0], "code": r[1], "name": r[2], "platform": r[3], "treeJson": r[4] or "{}"}
                bt_templates[r[0]] = item
                bt_templates[r[1]] = item

            cur.execute("SELECT ID, NAME, EXERCISE_DESCRIBE, UNIT_NAME, MODEL_TYPE FROM SIMU_EXERCISE WHERE DELETED = 0 ORDER BY CREATE_TIME DESC")
            exercises = {
                r[0]: {"id": r[0], "name": r[1], "description": r[2] or "", "unitName": r[3] or "", "modelType": r[4] or "1"}
                for r in cur.fetchall()
            }

            cur.execute("SELECT ID, SCENARIO_NAME, PLAN_ID, SIMULATION_DURATION, ENV_MODEL_ID, DESCRIPTION, TYPE, BIZ_TYPE, COPY_SOURCE_ID, REPLAY_START_OFFSET, CLASS_ID, GROUP_ID FROM SIMU_PLAN WHERE DELETED = 0 ORDER BY CREATE_TIME DESC")
            plans = {
                r[0]: {
                    "id": r[0], "scenarioName": r[1], "exerciseId": r[2], "simulationDuration": r[3] or 3600,
                    "envModelId": r[4] or 101, "description": r[5] or "", "type": r[6] or 1,
                    "bizType": r[7] or "system", "copySourceId": r[8], "replayStartOffset": r[9],
                    "classId": r[10], "groupId": r[11],
                }
                for r in cur.fetchall()
            }

            cur.execute(
                "SELECT ID, PLAN_ID, ENTITY_ID, NAME, CAMP, INIT_X, INIT_Y, INIT_Z, INIT_ANGLE, INIT_SPEED, "
                "MONAD, PLATFORM_ID, TYPE, MARK, VALID, EQUIPMENT_ID, MODEL_INIT, CARRY_INFO, TERRACE, CONFIG_TREE_ID, CONFIG_TREE_NAME "
                "FROM SIMU_PLAN_MODEL WHERE DELETED = 0 ORDER BY ENTITY_ID"
            )
            plan_forces: dict[str, list[dict[str, Any]]] = {}
            for r in cur.fetchall():
                f = {
                    "id": r[0], "planId": r[1], "entityId": str(r[2]), "name": r[3],
                    "camp": int(r[4] or 1), "lon": float(r[5] or 114.5), "lat": float(r[6] or 16.4),
                    "alt": float(r[7] or 0.0), "angle": float(r[8] or 0.0), "speed": float(r[9] or 12.0),
                    "monad": r[10] or "knots", "platformId": r[11] or 0, "type": int(r[12] or 2),
                    "mark": r[13] or "", "valid": int(r[14] if r[14] is not None else 1),
                    "equipmentId": r[15] or "", "modelInit": r[16] or "",
                    "carryInfo": _parse_json(r[17], {}), "terrace": _parse_json(r[18], []),
                    "configTreeId": r[19] or "", "configTreeName": r[20] or "",
                }
                plan_forces.setdefault(f["planId"], []).append(f)

            cur.execute("SELECT ID, ROOM_ID, HISTORY_ID, PLAN_HISTORY_ID, SCENARIO_NAME, SIMU_TYPE, STATUS, LATEST_STEP FROM SIMU_ROOM_RUNTIME WHERE DELETED = 0 ORDER BY ROOM_ID")
            dm_rooms = cur.fetchall()

            cur.execute("SELECT ID, SIMU_ROOM_ID, SCENARIO_NAME, SIM_FINISH_TIME, REPLAY_DATA_COUNT, SOURCE_TYPE FROM SIMU_REPLAY_INFO WHERE DELETED = 0")
            replays = {
                r[0]: {
                    "id": r[0], "roomId": r[1], "scenarioName": r[2],
                    "simFinishTime": float(r[3] or 0), "replayDataCount": int(r[4] or 0), "sourceType": r[5] or "engine",
                }
                for r in cur.fetchall()
            }

            with self.lock:
                self.model_types = model_types
                self.field_defs = field_defs
                self.equipments = equipments
                self.instances = instances
                self.bt_templates = bt_templates
                self.exercises = exercises
                self.plans = plans
                self.plan_forces = plan_forces
                self.replays = replays
                self.db_ok = True
                self.db_error = ""
                self.last_db_sync = _now_iso()

                for r in dm_rooms:
                    room_rec_id, room_id, plan_id, hist_id, name, simu_type, status, latest_step = r
                    rid = int(room_id)
                    if keep_existing_rooms and rid in self.rooms:
                        continue
                    if status == 1 or rid in (88001, 88002):
                        self._init_room_locked(
                            room_id=rid,
                            room_record_id=room_rec_id,
                            plan_id=plan_id,
                            plan_history_id=hist_id,
                            scenario_name=name or f"房间 {rid}",
                            running=(status == 1),
                            initial_step_ms=int(latest_step or 0),
                        )
        except Exception as exc:
            with self.lock:
                self.db_ok = False
                self.db_error = str(exc)
            raise
        finally:
            cur.close()
            conn.close()

    def _compute_sensor_range_km(self, force: dict[str, Any]) -> float:
        eq_ids = [x.strip() for x in (force.get("equipmentId") or "").split(",") if x.strip()]
        best = 0.0
        for eq_id in eq_ids:
            eq = self.equipments.get(eq_id)
            if not eq:
                continue
            cat = (eq.get("category") or "").lower()
            params = eq.get("params") or {}
            rng = float(params.get("maxRangeKm") or 0.0)
            if cat == "sonar":
                best = max(best, rng)
            elif cat == "radar" and best == 0.0:
                best = max(best, min(rng, 60.0))
        if best <= 0.0:
            best = 12.0 if force.get("camp") == 2 else 22.0
        return best

    def _init_room_locked(
        self,
        *,
        room_id: int,
        room_record_id: str,
        plan_id: str,
        plan_history_id: str,
        scenario_name: str,
        running: bool = True,
        initial_step_ms: int = 0,
    ) -> dict[str, Any]:
        raw_forces = self.plan_forces.get(plan_id, [])
        entities: dict[str, dict[str, Any]] = {}
        for f in raw_forces:
            if f.get("valid") == 0:
                continue
            eid = str(f["entityId"])
            ent = {
                "entityId": eid,
                "name": f["name"],
                "camp": f["camp"],
                "type": f["type"],
                "lon": float(f["lon"]),
                "lat": float(f["lat"]),
                "alt": float(f["alt"]),
                "angle": float(f["angle"]),
                "speed": float(f["speed"]),
                "isDel": False,
                "modelId": f.get("modelInit") or f.get("configTreeId") or "",
                "equipmentId": f.get("equipmentId") or "",
                "sensorRangeKm": self._compute_sensor_range_km(f),
                "kind": self._infer_kind(f["type"], f["name"]),
                "targetEntityId": None,
                "trail": [[float(f["lon"]), float(f["lat"])]],
                "pulseUntil": 0.0,
                "lastCmd": "",
            }
            entities[eid] = ent

        room = {
            "roomId": room_id,
            "roomRecordId": room_record_id,
            "planId": plan_id,
            "planHistoryId": plan_history_id,
            "scenarioName": scenario_name,
            "status": 1 if running else 2,
            "running": running,
            "paused": False,
            "timeScale": 2.0,
            "simTimeMs": initial_step_ms,
            "seq": 0,
            "entities": entities,
            "detections": [],
            "esFrames": deque(maxlen=2000),
            "knownContacts": set(),
            "nextPayloadSeq": 9001,
        }
        self.rooms[room_id] = room
        self._emit_es_frame_locked(room, "platform_info", None, self._build_platform_payload(room))
        return room

    @staticmethod
    def _infer_kind(ftype: int, name: str) -> str:
        n = name or ""
        if "鱼雷" in n:
            return "torpedo"
        if "浮标" in n:
            return "buoy"
        if "无人" in n:
            return "uav"
        if "直升" in n or "直-" in n or ftype == 3:
            return "aircraft"
        if "潜艇" in n or "艇" in n or ftype == 1:
            return "submarine"
        return "ship"

    def _build_platform_payload(self, room: dict[str, Any]) -> dict[str, Any]:
        ents = []
        for e in room["entities"].values():
            ents.append({
                "entityId": e["entityId"],
                "name": e["name"],
                "camp": e["camp"],
                "lon": e["lon"],
                "lat": e["lat"],
                "alt": e["alt"],
                "angle": round(e["angle"], 1),
                "speed": round(e["speed"], 2),
                "isDel": e["isDel"],
                "modelId": e["modelId"],
                "kind": e["kind"],
                "sensorRangeKm": e["sensorRangeKm"],
            })
        return {
            "simuRoomId": room["roomId"],
            "simuSeq": 0,
            "step": room["simTimeMs"],
            "listEntity": ents,
        }

    def _emit_es_frame_locked(
        self,
        room: dict[str, Any],
        frame_type: str,
        entity_id: str | None,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        room["seq"] += 1
        doc = {
            "_id": f"{room['roomId']}-{room['seq']}",
            "_index": f"sim-{room['roomId']}",
            "run_id": str(room["roomId"]),
            "entity_id": entity_id,
            "sim_time": int(room["simTimeMs"]),
            "seq": int(room["seq"]),
            "type": frame_type,
            "payload": payload,
        }
        room["esFrames"].append(doc)
        return doc

    def tick_all(self, dt_real_s: float = 1.0) -> None:
        with self.lock:
            for room in self.rooms.values():
                if not room["running"] or room["paused"] or room["status"] != 1:
                    continue
                dt_sim_s = dt_real_s * float(room["timeScale"])
                room["simTimeMs"] += int(round(dt_sim_s * 1000))
                self._step_room_locked(room, dt_sim_s)

    def _step_room_locked(self, room: dict[str, Any], dt_s: float) -> None:
        ents = room["entities"]
        # 1. Integrate entity positions & torpedo homing
        for e in list(ents.values()):
            if e["isDel"]:
                continue
            if e["kind"] == "torpedo" and e.get("targetEntityId"):
                tgt = ents.get(str(e["targetEntityId"]))
                if tgt and not tgt["isDel"]:
                    e["angle"] = _bearing_deg(e["lat"], e["lon"], tgt["lat"], tgt["lon"])
                    dist = _haversine_km(e["lat"], e["lon"], tgt["lat"], tgt["lon"])
                    if dist <= 0.8:
                        tgt["isDel"] = True
                        e["isDel"] = True
                        self._emit_es_frame_locked(
                            room,
                            "event_info",
                            e["entityId"],
                            {
                                "simuRoomId": room["roomId"],
                                "step": room["simTimeMs"],
                                "classify": 5,
                                "eventType": 201,
                                "entityId": e["entityId"],
                                "targetEntityId": tgt["entityId"],
                                "desc": f"{e['name']} 命中目标 {tgt['name']}（距离 {dist:.2f} km）",
                            },
                        )
                        tk = f"{room['roomId']}:{room['simTimeMs']}:201:{e['entityId']}"
                        self.enqueue_ontology_event(
                            "SimuTacticalEvent",
                            "SimuRoomRuntime",
                            room["roomRecordId"],
                            {
                                "tactical_event_key": tk,
                                "room_id": int(room["roomId"]),
                                "classify": 5,
                                "event_type": 201,
                                "entity_id": str(e["entityId"]),
                                "target_entity_id": str(tgt["entityId"]),
                                "step_ms": int(room["simTimeMs"]),
                                "log_level": 3,
                                "description": f"{e['name']} 命中目标 {tgt['name']}（距离 {dist:.2f} km）",
                            },
                            dedup_key=tk,
                        )
                        continue
            new_lon, new_lat = _step_geo(e["lon"], e["lat"], e["angle"], e["speed"], dt_s)
            # Soft patrol boundary wrap-turn so ships stay inside South China Sea theater
            if new_lon < 112.5 or new_lon > 122.5 or new_lat < 14.0 or new_lat > 23.0:
                e["angle"] = (e["angle"] + 180.0) % 360.0
                new_lon, new_lat = _step_geo(e["lon"], e["lat"], e["angle"], e["speed"], dt_s)
            e["lon"], e["lat"] = new_lon, new_lat
            trail = e["trail"]
            if not trail or _haversine_km(trail[-1][1], trail[-1][0], new_lat, new_lon) >= 0.08:
                trail.append([new_lon, new_lat])
                if len(trail) > 120:
                    del trail[0]

        # 2. Sensor detection calculation (opposite camps)
        detections: list[dict[str, Any]] = []
        active_list = [e for e in ents.values() if not e["isDel"]]
        for src in active_list:
            if src["kind"] == "torpedo":
                continue
            rng = float(src.get("sensorRangeKm") or 0.0)
            if rng <= 0:
                continue
            for tgt in active_list:
                if tgt["camp"] == src["camp"] or tgt["kind"] in ("buoy", "torpedo"):
                    continue
                dist = _haversine_km(src["lat"], src["lon"], tgt["lat"], tgt["lon"])
                if dist <= rng:
                    side = "red" if src["camp"] == 1 else "blue"
                    detections.append({
                        "srcEntityId": src["entityId"],
                        "srcName": src["name"],
                        "targetEntityId": tgt["entityId"],
                        "targetName": tgt["name"],
                        "side": side,
                        "distanceKm": round(dist, 2),
                        "bearingDeg": round(_bearing_deg(src["lat"], src["lon"], tgt["lat"], tgt["lon"]), 1),
                    })
                    ckey = (src["entityId"], tgt["entityId"])
                    if ckey not in room["knownContacts"]:
                        room["knownContacts"].add(ckey)
                        self._emit_es_frame_locked(
                            room,
                            "event_info",
                            src["entityId"],
                            {
                                "simuRoomId": room["roomId"],
                                "step": room["simTimeMs"],
                                "classify": 4,
                                "eventType": 205,
                                "entityId": src["entityId"],
                                "targetEntityId": tgt["entityId"],
                                "desc": f"{src['name']} 探测发现 {tgt['name']}（方位 {round(_bearing_deg(src['lat'], src['lon'], tgt['lat'], tgt['lon']), 1)}°，距离 {dist:.1f} km）",
                            },
                        )
                        bucket = int(room["simTimeMs"] // 60000)
                        dk = f"{room['roomId']}:{side}:{tgt['entityId']}:{bucket}"
                        self.enqueue_ontology_event(
                            "SimuTrackDetected",
                            "SimuRoomRuntime",
                            room["roomRecordId"],
                            {
                                "track_dedup_key": dk,
                                "room_id": int(room["roomId"]),
                                "platform_side": side,
                                "entity_id": str(tgt["entityId"]),
                                "sim_time_ms": int(room["simTimeMs"]),
                                "lon": float(tgt["lon"]),
                                "lat": float(tgt["lat"]),
                            },
                            dedup_key=dk,
                        )
                    # Emit platform_track every 5 ticks when in contact
                    if room["seq"] % 5 == 0:
                        self._emit_es_frame_locked(
                            room,
                            "platform_track",
                            tgt["entityId"],
                            {
                                "simuRoomId": room["roomId"],
                                "simTime": round(room["simTimeMs"] / 1000.0, 2),
                                "platfromSide": side,
                                "entityId": tgt["entityId"],
                                "targetName": tgt["name"],
                                "detectedBy": src["entityId"],
                                "distanceKm": round(dist, 2),
                                "lon": tgt["lon"],
                                "lat": tgt["lat"],
                                "alt": tgt["alt"],
                            },
                        )
        room["detections"] = detections

        # 3. Emit platform_info frame to ES store
        self._emit_es_frame_locked(room, "platform_info", None, self._build_platform_payload(room))

    # =========================================================================
    # Action Implementations (mirroring ruoyi-ontology contract 100%)
    # =========================================================================

    def _require_room(self, room_id: int) -> dict[str, Any]:
        room = self.rooms.get(int(room_id))
        if room is None:
            raise ValueError(f"推演房间 {room_id} 不存在或未在沙盘运行中（可用房间：{sorted(self.rooms.keys())}）")
        return room

    def _require_entity(self, room: dict[str, Any], entity_id: str) -> dict[str, Any]:
        ent = room["entities"].get(str(entity_id).strip())
        if ent is None or ent["isDel"]:
            raise ValueError(f"房间 {room['roomId']} 中未找到有效兵力批号 {entity_id}")
        return ent

    def do_maneuver(self, req: dict[str, Any]) -> str:
        rid = _as_int(req.get("roomId"))
        eid = str(req.get("entityId") or "").strip()
        if not rid or not eid:
            raise ValueError("roomId 与 entityId 不能为空")
        direction = _as_float(req.get("direction"))
        speed = _as_float(req.get("speed"))
        deep = _as_float(req.get("deep") if req.get("deep") is not None else req.get("alt"))
        if direction is None and speed is None and deep is None:
            raise ValueError("direction / speed / deep 至少提供一项")
        with self.lock:
            room = self._require_room(rid)
            ent = self._require_entity(room, eid)
            parts = []
            if direction is not None:
                ent["angle"] = direction % 360.0
                parts.append(f"航向={ent['angle']:.1f}°")
            if speed is not None:
                ent["speed"] = max(0.0, speed)
                parts.append(f"航速={ent['speed']:.1f}节")
            if deep is not None:
                ent["alt"] = deep
                parts.append(f"高深={ent['alt']:.1f}m")
            ent["pulseUntil"] = time.time() + 5.0
            ent["lastCmd"] = "机动：" + " ".join(parts)
            self._emit_es_frame_locked(
                room,
                "event_info",
                eid,
                {
                    "simuRoomId": rid, "step": room["simTimeMs"], "classify": 2, "eventType": 120,
                    "entityId": eid, "desc": f"{ent['name']} 执行机动（{', '.join(parts)}）",
                },
            )
        return f"机动指令已生效：{ent['name']}（{', '.join(parts)}）"

    def do_turn(self, req: dict[str, Any]) -> str:
        ignored = [k for k in ("speed", "deep", "alt") if req.get(k) not in (None, "")]
        if ignored:
            raise ValueError(
                f"转向动作 turn 仅修改航向 direction，不支持同时设置 {'/'.join(ignored)}；"
                "如需同时转向与变速/变深，请改用 action='maneuver'（或拆分为 turn 与 speed 两条指令）"
            )
        direction = _as_float(req.get("direction"))
        if direction is None:
            raise ValueError("转向动作 direction 必填")
        return self.do_maneuver({"roomId": req.get("roomId"), "entityId": req.get("entityId"), "direction": direction})

    def do_speed(self, req: dict[str, Any]) -> str:
        ignored = [k for k in ("direction", "deep", "alt") if req.get(k) not in (None, "")]
        if ignored:
            raise ValueError(
                f"变速动作 speed 仅修改航速 speed，不支持同时设置 {'/'.join(ignored)}；"
                "如需同时转向与变速/变深，请改用 action='maneuver'"
            )
        speed = _as_float(req.get("speed"))
        if speed is None:
            raise ValueError("变速动作 speed 必填")
        return self.do_maneuver({"roomId": req.get("roomId"), "entityId": req.get("entityId"), "speed": speed})

    def do_launch(self, req: dict[str, Any], default_model_id: int | None, label: str) -> str:
        rid = _as_int(req.get("roomId"))
        eid = str(req.get("entityId") or "").strip()
        if not rid or not eid:
            raise ValueError("roomId 与 entityId 不能为空")
        model_id = _as_int(req.get("modelId"), default_model_id)
        if not model_id or model_id <= 0:
            raise ValueError("modelId 必须为正整数")
        dst_id = _as_int(req.get("dstEntityId"), 0) or 0
        with self.lock:
            room = self._require_room(rid)
            src = self._require_entity(room, eid)
            new_eid = str(room["nextPayloadSeq"])
            room["nextPayloadSeq"] += 1
            if model_id == 53:
                kind, name, spd, alt, rng = "buoy", f"通信浮标-{new_eid}", 0.0, 0.0, 15.0
            elif model_id == 3006:
                kind, name, spd, alt, rng = "uav", f"磁探无人机-{new_eid}", 85.0, 150.0, 10.0
            else:
                kind, name, spd, alt, rng = "torpedo", f"反潜鱼雷-{new_eid}", 43.0, -40.0, 0.0
            room["entities"][new_eid] = {
                "entityId": new_eid,
                "name": name,
                "camp": src["camp"],
                "type": 3 if kind == "uav" else 2,
                "lon": src["lon"],
                "lat": src["lat"],
                "alt": alt,
                "angle": src["angle"],
                "speed": spd,
                "isDel": False,
                "modelId": str(model_id),
                "equipmentId": "",
                "sensorRangeKm": rng,
                "kind": kind,
                "targetEntityId": str(dst_id) if dst_id > 0 else None,
                "trail": [[src["lon"], src["lat"]]],
                "pulseUntil": time.time() + 6.0,
                "lastCmd": f"由 {src['name']} 释放",
            }
            src["pulseUntil"] = time.time() + 5.0
            src["lastCmd"] = f"释放{label}({new_eid})"
            self._emit_es_frame_locked(
                room,
                "event_info",
                eid,
                {
                    "simuRoomId": rid, "step": room["simTimeMs"], "classify": 1,
                    "eventType": 200 if kind == "torpedo" else 130,
                    "entityId": eid, "targetEntityId": str(dst_id) if dst_id > 0 else None,
                    "desc": f"{src['name']} 释放 {name}（modelId={model_id}, dstEntityId={dst_id}）",
                },
            )
            ev_code = 200 if kind == "torpedo" else 130
            tk = f"{rid}:{room['simTimeMs']}:{ev_code}:{eid}:{new_eid}"
            self.enqueue_ontology_event(
                "SimuTacticalEvent",
                "SimuRoomRuntime",
                room["roomRecordId"],
                {
                    "tactical_event_key": tk,
                    "room_id": int(rid),
                    "classify": 1,
                    "event_type": ev_code,
                    "entity_id": str(eid),
                    "target_entity_id": str(dst_id) if dst_id > 0 else "",
                    "step_ms": int(room["simTimeMs"]),
                    "log_level": 3 if kind == "torpedo" else 2,
                    "description": f"{src['name']} 释放 {name}（modelId={model_id}, dstEntityId={dst_id}）",
                },
                dedup_key=tk,
            )
        return f"{label}指令已生效：生成实体 {name}（批号 {new_eid}，modelId={model_id}）"

    def do_batch_control(self, req: dict[str, Any]) -> dict[str, Any]:
        rid = _as_int(req.get("roomId"))
        if not rid or rid <= 0:
            raise ValueError("roomId 必须为正整数")
        cmds = _parse_json(req.get("commandsJson"), None)
        if not isinstance(cmds, list) or not cmds:
            raise ValueError("commandsJson 必须为非空 JSON 数组")
        items = []
        succeeded = 0
        failed = 0
        for idx, c in enumerate(cmds[:32]):
            rec: dict[str, Any] = {"index": idx, "entityId": (c or {}).get("entityId"), "action": (c or {}).get("action")}
            try:
                if not isinstance(c, dict):
                    raise ValueError("指令条目格式错误")
                act = str(c.get("action") or "").strip().lower()
                sub = {**c, "roomId": rid}
                if act in ("maneuver", "platform_maneuver"):
                    msg = self.do_maneuver(sub)
                elif act in ("turn", "platform_turn"):
                    msg = self.do_turn(sub)
                elif act in ("speed", "platform_speed"):
                    msg = self.do_speed(sub)
                elif act in ("launch_weapon", "platform_launch_weapon"):
                    msg = self.do_launch(sub, None, "武器载荷")
                else:
                    raise ValueError(f"不支持的动作：{act}")
                succeeded += 1
                rec["status"] = "succeeded"
                rec["message"] = msg
            except Exception as exc:
                failed += 1
                rec["status"] = "failed"
                rec["message"] = str(exc)
            items.append(rec)
        if succeeded == 0:
            raise ValueError(f"批量协同操控全部失败：{items[0]['message']}")
        return {
            "roomId": rid, "total": len(cmds), "succeeded": succeeded, "failed": failed,
            "items": items, "summary": f"多兵力协同操控已生效：成功 {succeeded} 条，失败 {failed} 条（房间 {rid}）",
        }

    def do_simu_control(self, req: dict[str, Any]) -> str:
        rid = _as_int(req.get("roomId"))
        order = _as_int(req.get("orderType"))
        if not rid or order not in (1, 2, 3, 5, 6, 7, 8, 9):
            raise ValueError("roomId 必填且 orderType 仅允许 1/2/3/5/6/7/8/9")
        with self.lock:
            room = self._require_room(rid)
            if order == 2:
                room["running"], room["paused"], room["status"] = True, False, 1
            elif order == 3:
                room["paused"] = True
            elif order == 5:
                room["timeScale"] = max(0.5, room["timeScale"] / 2.0)
            elif order == 6:
                spd = _as_float(req.get("speed"))
                room["timeScale"] = min(10.0, spd if spd and spd > 0 else room["timeScale"] * 2.0)
            elif order == 7:
                room["running"], room["paused"], room["status"] = False, False, 2
                fk = f"{rid}:0:{room['simTimeMs']}"
                self.enqueue_ontology_event(
                    "SimuRunFinished",
                    "SimuRoomRuntime",
                    room["roomRecordId"],
                    {
                        "run_finish_key": fk,
                        "room_id": int(rid),
                        "end_type": 1,
                        "step_count": int(room["simTimeMs"]),
                        "simu_seq": 0,
                        "req_uuid": str(room.get("planHistoryId") or ""),
                        "entity_index_count": len(room["entities"]),
                    },
                    dedup_key=fk,
                )
            elif order == 8:
                self._init_room_locked(
                    room_id=rid,
                    room_record_id=room["roomRecordId"],
                    plan_id=room["planId"],
                    plan_history_id=room["planHistoryId"],
                    scenario_name=room["scenarioName"],
                    running=True,
                    initial_step_ms=0,
                )
        return f"推演控制已生效（roomId={rid}, orderType={order}）"

    def do_route_analysis(self, req: dict[str, Any]) -> dict[str, Any]:
        end_lon = _as_float(req.get("endLon"))
        end_lat = _as_float(req.get("endLat"))
        if end_lon is None or end_lat is None:
            raise ValueError("endLon 与 endLat 必填")
        start_lon = _as_float(req.get("startLon"))
        start_lat = _as_float(req.get("startLat"))
        source = "请求指定"
        rid = _as_int(req.get("roomId"))
        eid = str(req.get("entityId") or "").strip()
        if rid and eid:
            with self.lock:
                room = self.rooms.get(rid)
                ent = room["entities"].get(eid) if room else None
                if ent and not ent["isDel"]:
                    start_lon, start_lat, source = ent["lon"], ent["lat"], "实时态势"
        if start_lon is None or start_lat is None:
            raise ValueError("无法确定起点：请提供有效 roomId+entityId 或 startLon+startLat")
        dist_km = _haversine_km(start_lat, start_lon, end_lat, end_lon)
        bearing = _bearing_deg(start_lat, start_lon, end_lat, end_lon)
        spd = _as_float(req.get("speed"), 12.0) or 12.0
        eta_min = int(round((dist_km / 1.852) / max(0.5, spd) * 60.0))
        return {
            "startLon": round(start_lon, 6), "startLat": round(start_lat, 6), "startSource": source,
            "endLon": round(end_lon, 6), "endLat": round(end_lat, 6),
            "distanceKm": round(dist_km, 2), "distanceNm": round(dist_km / 1.852, 2),
            "initialBearingDeg": round(bearing, 1), "speedKn": spd, "etaMinutes": eta_min,
            "analysis": f"航线全长 {dist_km:.2f} km（{dist_km/1.852:.2f} 海里），初始航向 {bearing:.1f}°，按 {spd} 节预计 {eta_min} 分钟。",
        }

    def do_launch_plan(self, req: dict[str, Any]) -> dict[str, Any]:
        scenario_id = str(req.get("scenarioId") or "").strip()
        name = str(req.get("name") or "").strip()
        if not scenario_id or not name:
            raise ValueError("scenarioId 与 name 不能为空")
        with self.lock:
            plan = self.plans.get(scenario_id)
            if not plan:
                raise ValueError(f"想定方案不存在：{scenario_id}")
            new_room_id = max([88010, *self.rooms.keys()]) + 1
            hist_id = f"PH-{uuid.uuid4().hex[:10].upper()}"
            room_rec_id = f"RM-{new_room_id}"
            now = datetime.now()
            conn = _dm_conn()
            cur = conn.cursor()
            try:
                cur.execute(f"SET SCHEMA {DM_SCHEMA}")
                cur.execute(
                    "INSERT INTO SIMU_PLAN_HISTORY (ID, HISTORY_ID, PLAN_ID, SCENARIO_NAME, SIMULATION_DURATION, TYPE, STATUS, ROOM_ID, BIZ_TYPE, START_TIME, DELETED) "
                    "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, 0)",
                    (hist_id, scenario_id, plan["exerciseId"], name, plan["simulationDuration"], plan["type"], new_room_id, plan["bizType"], now),
                )
                cur.execute(
                    "INSERT INTO SIMU_ROOM_RUNTIME (ID, ROOM_ID, HISTORY_ID, PLAN_HISTORY_ID, SCENARIO_NAME, SIMU_TYPE, STATUS, START_TIME, LATEST_STEP, LATEST_REPORT_MS, DELETED) "
                    "VALUES (?, ?, ?, ?, ?, 'real', 1, ?, 0, ?, 0)",
                    (room_rec_id, new_room_id, scenario_id, hist_id, name, now, int(time.time() * 1000)),
                )
                conn.commit()
            finally:
                cur.close()
                conn.close()
            self._init_room_locked(
                room_id=new_room_id,
                room_record_id=room_rec_id,
                plan_id=scenario_id,
                plan_history_id=hist_id,
                scenario_name=name,
                running=True,
                initial_step_ms=0,
            )
            return {
                "planHistoryId": hist_id,
                "roomRecordId": room_rec_id,
                "roomId": new_room_id,
                "scenarioId": scenario_id,
                "scenarioName": name,
                "summary": f"已启动想定推演：房间 {new_room_id}（{name}）",
            }

    def do_compose_plan(self, req: dict[str, Any]) -> dict[str, Any]:
        scenario_name = str(req.get("scenarioName") or "").strip()
        if not scenario_name:
            raise ValueError("scenarioName 不能为空")
        raw_forces = _parse_json(req.get("forcesJson"), None)
        if not isinstance(raw_forces, list) or not raw_forces:
            raise ValueError("forcesJson 必须为非空 JSON 数组")
        if len(raw_forces) > 64:
            raise ValueError("单次最多支持 64 支兵力")

        with self.lock:
            # Validate all references first
            for idx, item in enumerate(raw_forces, 1):
                if not isinstance(item, dict):
                    raise ValueError(f"第 {idx} 条兵力格式无效")
                camp = _as_int(item.get("camp"))
                if camp not in (1, 2):
                    raise ValueError(f"第 {idx} 条兵力 camp 必须为 1(红) 或 2(蓝)")
                inst_id = str(item.get("modelInstanceId") or "").strip()
                if inst_id and inst_id not in self.instances:
                    raise ValueError(f"模型中心实例不存在：{inst_id}（可用：{sorted(self.instances.keys())}）")
                eqs = item.get("equipmentIds") or []
                if isinstance(eqs, str):
                    eqs = [x.strip() for x in eqs.split(",") if x.strip()]
                for eq_id in eqs:
                    if eq_id not in self.equipments:
                        raise ValueError(f"装备库记录不存在：{eq_id}（可用：{sorted(self.equipments.keys())}）")
                lon = _as_float(item.get("lon") if item.get("lon") is not None else item.get("initX"))
                lat = _as_float(item.get("lat") if item.get("lat") is not None else item.get("initY"))
                if lon is None or lat is None:
                    raise ValueError(f"第 {idx} 条兵力缺少经纬度 lon/lat")

            ex_id = str(req.get("exerciseId") or "").strip()
            ex_name = str(req.get("exerciseName") or "").strip()
            create_ex = False
            if ex_id:
                if ex_id not in self.exercises:
                    raise ValueError(f"演习任务不存在：{ex_id}")
            elif ex_name:
                ex_id = f"EX-{uuid.uuid4().hex[:10].upper()}"
                create_ex = True
            elif self.exercises:
                ex_id = next(iter(self.exercises.keys()))
            else:
                ex_id = f"EX-{uuid.uuid4().hex[:10].upper()}"
                ex_name = f"{scenario_name}-演习"
                create_ex = True

            plan_id = f"PL-{uuid.uuid4().hex[:10].upper()}"
            duration = _as_int(req.get("simulationDuration"), 3600) or 3600
            simu_type = _as_int(req.get("type"), 1) or 1
            env_id = _as_int(req.get("envModelId"), 101) or 101
            desc = str(req.get("description") or req.get("reason") or "").strip()
            now = datetime.now()
            end_dt = now + timedelta(seconds=duration)

            next_red, next_blue = 1001, 2001
            used_eids: set[str] = set()
            prepared_forces: list[dict[str, Any]] = []
            for item in raw_forces:
                camp = _as_int(item.get("camp"), 1) or 1
                eid = str(item.get("entityId") or "").strip()
                if not eid:
                    while True:
                        cand = str(next_red if camp == 1 else next_blue)
                        if camp == 1:
                            next_red += 1
                        else:
                            next_blue += 1
                        if cand not in used_eids:
                            eid = cand
                            break
                used_eids.add(eid)
                inst_id = str(item.get("modelInstanceId") or "").strip()
                inst = self.instances.get(inst_id) if inst_id else None
                fname = str(item.get("name") or (inst["name"] if inst else f"{'红方' if camp == 1 else '蓝方'}-{eid}")).strip()
                lon = _as_float(item.get("lon") if item.get("lon") is not None else item.get("initX"), 114.5) or 114.5
                lat = _as_float(item.get("lat") if item.get("lat") is not None else item.get("initY"), 16.4) or 16.4
                alt = _as_float(item.get("alt") if item.get("alt") is not None else item.get("initZ"), 0.0) or 0.0
                angle = _as_float(item.get("angle") if item.get("angle") is not None else item.get("initAngle"), 0.0) or 0.0
                speed = _as_float(item.get("speed") if item.get("speed") is not None else item.get("initSpeed"), 14.0) or 14.0

                eq_ids: list[str] = []
                if inst:
                    for b in inst.get("bindings") or []:
                        if isinstance(b, dict) and b.get("equipmentId") and b["equipmentId"] not in eq_ids:
                            eq_ids.append(str(b["equipmentId"]))
                extra_eqs = item.get("equipmentIds") or []
                if isinstance(extra_eqs, str):
                    extra_eqs = [x.strip() for x in extra_eqs.split(",") if x.strip()]
                for eq_id in extra_eqs:
                    if eq_id not in eq_ids:
                        eq_ids.append(eq_id)
                terrace = [
                    {
                        "id": eq_id,
                        "name": self.equipments[eq_id]["name"],
                        "modelType": self.equipments[eq_id]["category"],
                        "number": 1,
                        "params": self.equipments[eq_id]["params"],
                    }
                    for eq_id in eq_ids
                    if eq_id in self.equipments
                ]
                type_id = inst["typeId"] if inst else ""
                type_name = self.model_types.get(type_id, {}).get("name", "") if type_id else ""
                ftype = 2
                if inst:
                    cat = (inst.get("category") or "").lower()
                    if "sub" in cat:
                        ftype = 1
                    elif "air" in cat or "uav" in cat:
                        ftype = 3
                bt_ref = str(item.get("btTemplateId") or "").strip()
                bt_tpl = self.bt_templates.get(bt_ref) if bt_ref else None
                prepared_forces.append({
                    "id": f"F-{uuid.uuid4().hex[:10].upper()}",
                    "planId": plan_id,
                    "entityId": eid,
                    "name": fname,
                    "camp": camp,
                    "lon": lon, "lat": lat, "alt": alt, "angle": angle, "speed": speed,
                    "monad": "knots", "type": ftype,
                    "mark": str(item.get("mark") or ("红方兵力" if camp == 1 else "蓝方兵力")),
                    "equipmentId": ",".join(eq_ids),
                    "modelInit": inst_id,
                    "carryInfo": json.dumps(inst["props"], ensure_ascii=False) if inst else None,
                    "terrace": json.dumps(terrace, ensure_ascii=False) if terrace else None,
                    "behaviorJson": json.dumps([bt_tpl["treeJson"]], ensure_ascii=False) if bt_tpl else None,
                    "behaviorStatus": 1 if bt_tpl else 0,
                    "configTreeId": type_id or None,
                    "configTreeName": type_name or None,
                })

            # Write atomically into local Dameng DM8
            conn = _dm_conn()
            cur = conn.cursor()
            try:
                cur.execute(f"SET SCHEMA {DM_SCHEMA}")
                if create_ex:
                    cur.execute(
                        "INSERT INTO SIMU_EXERCISE (ID, NAME, EXERCISE_DESCRIBE, START_TIME, END_TIME, MODEL_TYPE, BIZ_TYPE, DELETED) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'system', 0)",
                        (ex_id, ex_name, desc or "由本体智能助手文案生成创建", now, end_dt, str(simu_type)),
                    )
                cur.execute(
                    "INSERT INTO SIMU_PLAN (ID, SCENARIO_NAME, PLAN_ID, SIMULATION_DURATION, ENV_MODEL_ID, DESCRIPTION, TYPE, START_TIME, END_TIME, SIMULATION_COUNT, RECORD_COUNT, BIZ_TYPE, CLASS_ID, GROUP_ID, DESIGN_STATUS, DELETED) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 'system', ?, ?, 0, 0)",
                    (plan_id, scenario_name, ex_id, duration, env_id, desc, simu_type, now, end_dt, _as_int(req.get("classId")), _as_int(req.get("groupId"))),
                )
                for pf in prepared_forces:
                    cur.execute(
                        "INSERT INTO SIMU_PLAN_MODEL (ID, PLAN_ID, ENTITY_ID, NAME, CAMP, INIT_ANGLE, INIT_SPEED, MONAD, INIT_X, INIT_Y, INIT_Z, TYPE, MARK, VALID, RUN_TIME, EQUIPMENT_ID, MODEL_INIT, CARRY_INFO, TERRACE, BEHAVIOR_JSON, BEHAVIOR_STATUS, CONFIG_TREE_ID, CONFIG_TREE_NAME, BIZ_TYPE, IS_SHADOW, DELETED) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?, ?, ?, ?, ?, 'system', 0, 0)",
                        (
                            pf["id"], pf["planId"], pf["entityId"], pf["name"], pf["camp"],
                            pf["angle"], pf["speed"], pf["monad"], pf["lon"], pf["lat"], pf["alt"],
                            pf["type"], pf["mark"], pf["equipmentId"], pf["modelInit"] or None,
                            pf["carryInfo"], pf["terrace"], pf["behaviorJson"], pf["behaviorStatus"],
                            pf["configTreeId"], pf["configTreeName"],
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
                conn.close()

        self.load_from_dm(keep_existing_rooms=True)
        out: dict[str, Any] = {
            "exerciseId": ex_id,
            "planId": plan_id,
            "scenarioName": scenario_name,
            "forceCount": len(prepared_forces),
            "entityIds": [f["entityId"] for f in prepared_forces],
            "autoLaunch": bool(req.get("autoLaunch")),
        }
        if req.get("autoLaunch"):
            launched = self.do_launch_plan({"scenarioId": plan_id, "name": scenario_name})
            out["planHistoryId"] = launched["planHistoryId"]
            out["roomId"] = launched["roomId"]
            out["summary"] = f"已创建想定 {plan_id}（{len(prepared_forces)} 支兵力）并启动房间 {launched['roomId']}"
        else:
            out["summary"] = f"已创建想定 {plan_id}（{scenario_name}，共 {len(prepared_forces)} 支兵力）并写入达梦"
        return out


STATE = SimSandboxState()


def _verify_auth(request: Request, raw_body: bytes | None = None) -> str | None:
    if INBOUND_TOKEN:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), INBOUND_TOKEN):
            return "Bearer Token 校验失败"
    if SIGNING_SECRET and raw_body is not None:
        ts = request.headers.get("x-signature-timestamp", "").strip()
        sig = request.headers.get("x-signature-256", "").strip()
        if not ts or not sig.startswith("sha256="):
            return "缺少 HMAC 签名头"
        expected = hmac.new(SIGNING_SECRET.encode("utf-8"), (ts + "\n").encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig[7:].strip(), expected):
            return "HMAC-SHA256 签名不匹配"
    return None


async def _handle_action(
    request: Request,
    idem_header: str | None,
    action_code: str,
    label: str,
    fn,
    summary_key: str | None = None,
) -> JSONResponse:
    raw = await request.body()
    err = _verify_auth(request, raw)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except Exception as exc:
        return JSONResponse({"code": "500", "msg": f"JSON 解析失败：{exc}"})
    idem_key = (idem_header or str(payload.get("idempotencyKey") or "")).strip() or str(int(time.time() * 1000))

    with STATE.lock:
        existing = STATE.receipts.get(idem_key)
        if existing and existing["extStatus"] == "查到·成功":
            return JSONResponse(existing["response"])

    try:
        res = fn(payload)
        if summary_key and isinstance(res, dict):
            body = {"code": "200", "msg": str(res.get(summary_key) or f"{label}执行成功"), "data": idem_key, "result": res}
        else:
            body = {"code": "200", "msg": str(res), "data": idem_key}
        with STATE.lock:
            STATE.receipts[idem_key] = {"extStatus": "查到·成功", "extRef": idem_key, "response": body}
            STATE.action_logs.appendleft({
                "time": _now_iso(), "actionCode": action_code, "label": label,
                "idemKey": idem_key, "status": "succeeded", "msg": body["msg"],
                "roomId": payload.get("roomId") or (res.get("roomId") if isinstance(res, dict) else None),
                "params": payload, "result": res if isinstance(res, dict) else None,
            })
        return JSONResponse(body)
    except Exception as exc:
        err_body = {"code": "500", "msg": str(exc)}
        with STATE.lock:
            STATE.receipts[idem_key] = {"extStatus": "查到·未执行", "extRef": None, "response": err_body}
            STATE.action_logs.appendleft({
                "time": _now_iso(), "actionCode": action_code, "label": label,
                "idemKey": idem_key, "status": "failed", "msg": str(exc),
                "roomId": payload.get("roomId"), "params": payload, "result": None,
            })
        return JSONResponse(err_body)


def _reconcile(request: Request, idem_key: str) -> JSONResponse:
    err = _verify_auth(request, None)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    with STATE.lock:
        rec = STATE.receipts.get(idem_key)
    if not rec:
        return JSONResponse({"extStatus": "查无"})
    if rec["extStatus"] == "查到·成功":
        return JSONResponse({"extStatus": "查到·成功", "extRef": rec["extRef"]})
    return JSONResponse({"extStatus": "查到·未执行"})


# =============================================================================
# 1. Visual Tactical Sandbox UI & Internal UI APIs
# =============================================================================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    # Support native Elasticsearch 8.19 root probe when Accept is JSON or User-Agent is httpx
    accept = (request.headers.get("accept") or "").lower()
    if "text/html" not in accept and ("application/json" in accept or "httpx" in (request.headers.get("user-agent") or "").lower()):
        return JSONResponse({
            "name": "ruoyi-sim-es-sandbox",
            "cluster_name": "ruoyi-sim-es",
            "version": {"number": "8.19.0", "build_flavor": "default", "lucene_version": "9.12.0"},
            "tagline": "You Know, for Search",
        })
    return HTMLResponse(UI_HTML_PATH.read_text(encoding="utf-8"))


@app.get("/sim/api/state")
async def ui_state(roomId: int | None = None):
    with STATE.lock:
        room_list = [
            {
                "roomId": r["roomId"], "scenarioName": r["scenarioName"], "planId": r["planId"],
                "status": r["status"], "running": r["running"], "paused": r["paused"],
                "simTimeMs": r["simTimeMs"], "frameCount": len(r["esFrames"]),
                "entityCount": sum(1 for e in r["entities"].values() if not e["isDel"]),
            }
            for r in sorted(STATE.rooms.values(), key=lambda x: x["roomId"])
        ]
        active = STATE.rooms.get(roomId) if roomId else (STATE.rooms.get(88001) or next(iter(STATE.rooms.values()), None))
        active_payload = None
        if active:
            active_payload = {
                "roomId": active["roomId"],
                "roomRecordId": active["roomRecordId"],
                "planId": active["planId"],
                "scenarioName": active["scenarioName"],
                "status": active["status"],
                "running": active["running"],
                "paused": active["paused"],
                "timeScale": active["timeScale"],
                "simTimeMs": active["simTimeMs"],
                "frameCount": len(active["esFrames"]),
                "entities": list(active["entities"].values()),
                "detections": active["detections"],
                "now": time.time(),
            }
        return {
            "dbOk": STATE.db_ok,
            "dbError": STATE.db_error,
            "lastDbSync": STATE.last_db_sync,
            "rooms": room_list,
            "activeRoom": active_payload,
            "plans": list(STATE.plans.values()),
            "instances": list(STATE.instances.values()),
            "equipments": list(STATE.equipments.values()),
            "fieldDefs": STATE.field_defs,
            "actionLogs": list(STATE.action_logs)[:50],
        }


@app.get("/sim/api/es-frames")
async def ui_es_frames(roomId: int, type: str | None = None, limit: int = 40):
    with STATE.lock:
        room = STATE.rooms.get(roomId)
        if not room:
            return {"roomId": roomId, "total": 0, "frames": []}
        frames = [f for f in room["esFrames"] if not type or f["type"] == type]
        return {"roomId": roomId, "total": len(frames), "frames": list(reversed(frames[-max(1, min(limit, 200)):]))}


@app.post("/sim/api/room-control")
async def ui_room_control(body: dict[str, Any]):
    try:
        msg = STATE.do_simu_control(body)
        return {"ok": True, "msg": msg}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/sim/api/launch-plan")
async def ui_launch_plan(body: dict[str, Any]):
    try:
        return {"ok": True, **STATE.do_launch_plan(body)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/sim/api/reload-db")
async def ui_reload_db():
    STATE.load_from_dm(keep_existing_rooms=True)
    return {"ok": True, "lastDbSync": STATE.last_db_sync, "planCount": len(STATE.plans)}


# =============================================================================
# 2. RuoYi Ontology External Read-Only & Health Endpoints (/ontology/external)
# =============================================================================

@app.get("/ontology/external/health")
async def ext_health(request: Request):
    err = _verify_auth(request, None)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    with STATE.lock:
        return {
            "status": "UP",
            "service": "ruoyi-sim-sandbox",
            "dmConnected": STATE.db_ok,
            "activeRooms": sorted(STATE.rooms.keys()),
            "eventPushEnabled": STATE._event_push_enabled(),
            "eventsForwarded": STATE.events_forwarded,
            "eventsFailed": STATE.events_failed,
            "lastEventForwardedAt": STATE.last_event_forwarded_at,
            "lastEventError": STATE.last_event_error,
            "time": _now_iso(),
        }


@app.post("/ontology/external/sandbox/emit-event")
async def ext_sandbox_emit_event(request: Request):
    """Trigger a real published event push from sandbox to ontology /internal/v1/events (for live demos/tests)."""
    body = await request.json()
    room_id = _as_int(body.get("roomId"), 88001) or 88001
    event_type = str(body.get("eventType") or "SimuTrackDetected").strip()
    with STATE.lock:
        room = STATE.rooms.get(room_id)
        room_rec_id = room["roomRecordId"] if room else f"RM-{room_id}"
        sim_ms = int(room["simTimeMs"]) if room else int(time.time() * 1000) % 10000000
    object_type = str(body.get("objectType") or "SimuRoomRuntime").strip()
    object_id = str(body.get("objectId") or room_rec_id).strip()
    nonce = uuid.uuid4().hex[:8]
    if isinstance(body.get("payload"), dict):
        payload = dict(body["payload"])
        dedup_key = str(body.get("dedupKey") or f"{room_id}:{nonce}")
    elif event_type == "SimuTrackDetected":
        entity_id = str(body.get("entityId") or "2001")
        side = str(body.get("platformSide") or "red")
        dedup_key = f"{room_id}:{side}:{entity_id}:{nonce}"
        payload = {
            "track_dedup_key": dedup_key,
            "room_id": int(room_id),
            "platform_side": side,
            "entity_id": entity_id,
            "sim_time_ms": sim_ms,
            "lon": float(body.get("lon", 117.68)),
            "lat": float(body.get("lat", 16.52)),
        }
    elif event_type == "SimuTacticalEvent":
        entity_id = str(body.get("entityId") or "1001")
        target_id = str(body.get("targetEntityId") or "2001")
        ev_code = int(body.get("eventCode", 204))
        classify = int(body.get("classify", 1))
        dedup_key = f"{room_id}:{sim_ms}:{ev_code}:{entity_id}:{nonce}"
        payload = {
            "tactical_event_key": dedup_key,
            "room_id": int(room_id),
            "classify": classify,
            "event_type": ev_code,
            "entity_id": entity_id,
            "target_entity_id": target_id,
            "step_ms": sim_ms,
            "log_level": int(body.get("logLevel", 3)),
            "description": str(body.get("description") or f"房间 {room_id} 突发高危战术事件（{entity_id} -> {target_id}）"),
        }
    else:
        raise HTTPException(status_code=400, detail=f"未预置事件类型 {event_type}，请显式传入 payload")
    envelope = STATE.build_event_envelope(
        event_type, object_type, object_id, payload, dedup_key=dedup_key
    )
    ok, status_code, resp = STATE._post_ontology_event(envelope)
    return {
        "ok": ok,
        "forwarded": ok,
        "statusCode": status_code,
        "eventId": envelope["eventId"],
        "eventType": event_type,
        "objectId": object_id,
        "response": resp,
    }


@app.get("/ontology/external/room/live-state")
async def ext_room_live_state(request: Request, roomId: int = Query(...), entityId: str | None = Query(None)):
    err = _verify_auth(request, None)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    with STATE.lock:
        room = STATE.rooms.get(roomId)
        if not room:
            return JSONResponse({"code": "400", "msg": f"推演房间 {roomId} 未运行"}, status_code=400)
        ents = [
            {
                "entityId": e["entityId"], "name": e["name"], "camp": e["camp"],
                "kind": e["kind"], "lon": e["lon"], "lat": e["lat"], "alt": e["alt"],
                "angle": round(e["angle"], 1), "speed": round(e["speed"], 2),
                "sensorRangeKm": e["sensorRangeKm"], "equipmentId": e["equipmentId"],
                "isDel": e["isDel"],
            }
            for e in room["entities"].values()
            if not e["isDel"] and (not entityId or e["entityId"] == entityId)
        ]
        return {
            "code": "200", "msg": "ok",
            "data": {
                "roomId": roomId, "scenarioName": room["scenarioName"], "planId": room["planId"],
                "status": room["status"], "simTimeMs": room["simTimeMs"],
                "entityCount": len(ents), "entities": ents, "detections": room["detections"],
            },
        }


@app.get("/ontology/external/es/frames")
async def ext_es_frames(
    request: Request,
    roomId: int = Query(...),
    type: str | None = Query(None),
    fromMs: int | None = Query(None, alias="from"),
    toMs: int | None = Query(None, alias="to"),
    pageNum: int = Query(1, ge=1),
    pageSize: int = Query(50, ge=1, le=500),
):
    err = _verify_auth(request, None)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    with STATE.lock:
        room = STATE.rooms.get(roomId)
        if not room:
            return {"code": "200", "msg": "ok", "data": {"roomId": roomId, "total": 0, "rows": []}}
        rows = [
            {
                "type": f["type"], "simTime": f["sim_time"], "seq": f["seq"],
                "entityId": f["entity_id"], "payload": f["payload"],
            }
            for f in room["esFrames"]
            if (not type or f["type"] == type)
            and (fromMs is None or f["sim_time"] >= fromMs)
            and (toMs is None or f["sim_time"] <= toMs)
        ]
        start = (pageNum - 1) * pageSize
        return {
            "code": "200", "msg": "ok",
            "data": {"roomId": roomId, "type": type, "total": len(rows), "rows": rows[start : start + pageSize]},
        }


@app.get("/ontology/external/es/trajectory")
async def ext_es_trajectory(
    request: Request,
    roomId: int = Query(...),
    fromTime: float = Query(0.0),
    toTime: float = Query(999999.0),
    observerCamp: int | None = Query(None),
):
    err = _verify_auth(request, None)
    if err:
        return JSONResponse({"code": "401", "msg": err}, status_code=401)
    with STATE.lock:
        room = STATE.rooms.get(roomId)
        if not room:
            return {"code": "200", "msg": "ok", "data": {"roomId": roomId, "trajectories": []}}
        trajs = [
            {
                "entityId": e["entityId"], "name": e["name"], "camp": e["camp"],
                "points": e["trail"][-60:], "latest": {"lon": e["lon"], "lat": e["lat"], "alt": e["alt"], "angle": e["angle"], "speed": e["speed"]},
            }
            for e in room["entities"].values()
            if observerCamp is None or e["camp"] == observerCamp
        ]
        return {"code": "200", "msg": "ok", "data": {"roomId": roomId, "fromTime": fromTime, "toTime": toTime, "trajectories": trajs}}


# =============================================================================
# 3. All 17 External Action POST Endpoints + GET Reconcile
# =============================================================================

@app.post("/ontology/external/platform/maneuver")
async def act_maneuver(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "platform_maneuver", "兵力综合机动", STATE.do_maneuver)

@app.post("/ontology/external/platform/turn")
async def act_turn(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "platform_turn", "兵力转向", STATE.do_turn)

@app.post("/ontology/external/platform/speed")
async def act_speed(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "platform_speed", "兵力变速", STATE.do_speed)

@app.post("/ontology/external/platform/launch-weapon")
async def act_weapon(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "platform_launch_weapon", "武器载荷发控", lambda r: STATE.do_launch(r, None, "武器载荷"))

@app.post("/ontology/external/platform/batch-control")
async def act_batch(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "platform_batch_control", "多兵力批量操控", STATE.do_batch_control, "summary")

@app.post("/ontology/external/simulation/terminate-task")
async def act_terminate(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "simulation_terminate_task", "终止推演任务", lambda r: STATE.do_simu_control({**r, "orderType": 7}))

@app.post("/ontology/external/simulation/control")
async def act_simu_control(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "simulation_control", "推演运行控制", STATE.do_simu_control)

@app.post("/ontology/external/route/analysis")
async def act_route(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "route_analysis", "实时航线分析", STATE.do_route_analysis, "analysis")

@app.post("/ontology/external/plan/launch")
async def act_plan_launch(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "plan_launch", "实例化启动想定", STATE.do_launch_plan, "summary")

@app.post("/ontology/external/plan/compose")
async def act_plan_compose(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    return await _handle_action(request, idempotency_key, "plan_compose_create", "组合创建想定", STATE.do_compose_plan, "summary")

@app.post("/ontology/external/plan/copy")
async def act_plan_copy(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    def _copy(r: dict[str, Any]) -> dict[str, Any]:
        src_id = str(r.get("planId") or "").strip()
        with STATE.lock:
            src = STATE.plans.get(src_id)
            if not src:
                raise ValueError(f"源想定不存在：{src_id}")
            forces = STATE.plan_forces.get(src_id, [])
        return STATE.do_compose_plan({
            "exerciseId": src["exerciseId"],
            "scenarioName": str(r.get("name") or f"{src['scenarioName']}-副本"),
            "description": src["description"],
            "simulationDuration": src["simulationDuration"],
            "forcesJson": json.dumps([
                {
                    "entityId": f["entityId"], "name": f["name"], "camp": f["camp"],
                    "modelInstanceId": f.get("modelInit") or None,
                    "equipmentIds": [x for x in (f.get("equipmentId") or "").split(",") if x],
                    "lon": f["lon"], "lat": f["lat"], "alt": f["alt"], "angle": f["angle"], "speed": f["speed"],
                }
                for f in forces
            ], ensure_ascii=False),
        })
    return await _handle_action(request, idempotency_key, "plan_copy", "复制想定方案", _copy, "summary")

@app.post("/ontology/external/replay/start")
async def act_replay_start(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    def _start(r: dict[str, Any]) -> dict[str, Any]:
        rid = str(r.get("replayId") or "").strip()
        if rid not in STATE.replays:
            raise ValueError(f"回放记录不存在：{rid}")
        room_id = _as_int(r.get("roomId"), STATE.replays[rid]["roomId"]) or 88003
        STATE.replay_sessions[room_id] = {"replayId": rid, "state": "playing", "speed": _as_float(r.get("speed"), 1.0)}
        return {"replayId": rid, "roomId": room_id, "summary": f"ES 回放已启动（replayId={rid}, roomId={room_id}）"}
    return await _handle_action(request, idempotency_key, "replay_start", "启动ES回放", _start, "summary")

@app.post("/ontology/external/replay/control")
async def act_replay_control(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    def _ctrl(r: dict[str, Any]) -> str:
        rid = _as_int(r.get("roomId"))
        cmd = str(r.get("cmd") or "").strip()
        if not rid or not cmd:
            raise ValueError("roomId 与 cmd 必填")
        STATE.replay_sessions.setdefault(rid, {"state": "playing"})["state"] = cmd
        return f"回放控制已执行（roomId={rid}, cmd={cmd}）"
    return await _handle_action(request, idempotency_key, "replay_control", "控制ES回放", _ctrl)

@app.post("/ontology/external/teaching/group/state")
async def act_teach_group(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    def _chg(r: dict[str, Any]) -> dict[str, Any]:
        gid = _as_int(r.get("groupId"))
        st = str(r.get("state") or "").strip().lower()
        if not gid or st not in ("running", "waiting"):
            raise ValueError("groupId 必填且 state 须为 running/waiting")
        val = 1 if st == "running" else 0
        conn = _dm_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"SET SCHEMA {DM_SCHEMA}")
            cur.execute("UPDATE TEACH_GROUP SET STATUS = ? WHERE ID = ?", (val, gid))
            conn.commit()
        finally:
            cur.close()
            conn.close()
        return {"groupId": gid, "state": st, "summary": f"教学分组 {gid} 已切换为 {st}"}
    return await _handle_action(request, idempotency_key, "teaching_group_state", "切换教学分组状态", _chg, "summary")

@app.post("/ontology/external/teaching/force/bind")
async def act_teach_bind(request: Request, idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    def _bind(r: dict[str, Any]) -> dict[str, Any]:
        op = str(r.get("operation") or "").strip().lower()
        if op not in ("bind", "unbind"):
            raise ValueError("operation 须为 bind/unbind")
        return {"operation": op, "groupId": r.get("groupId"), "entityId": r.get("entityId"), "summary": f"教学兵力 {op} 已完成"}
    return await _handle_action(request, idempotency_key, "teaching_force_bind", "教学兵力绑定解绑", _bind, "summary")


@app.get("/ontology/external/action/query")
@app.get("/ontology/external/platform/maneuver")
@app.get("/ontology/external/platform/turn")
@app.get("/ontology/external/platform/speed")
@app.get("/ontology/external/platform/release-buoy")
@app.get("/ontology/external/platform/release-uav")
@app.get("/ontology/external/platform/launch-weapon")
@app.get("/ontology/external/platform/batch-control")
@app.get("/ontology/external/simulation/terminate-task")
@app.get("/ontology/external/simulation/control")
@app.get("/ontology/external/route/analysis")
@app.get("/ontology/external/plan/launch")
@app.get("/ontology/external/plan/copy")
@app.get("/ontology/external/plan/compose")
@app.get("/ontology/external/replay/start")
@app.get("/ontology/external/replay/control")
@app.get("/ontology/external/teaching/group/state")
@app.get("/ontology/external/teaching/force/bind")
async def act_reconcile(request: Request, idemKey: str = Query(...)):
    return _reconcile(request, idemKey)


# =============================================================================
# 4. Native Elasticsearch 8.19 Compatible Read Endpoints (for dynamic_es_index!)
# =============================================================================

ES_MAPPING_PROPS = {
    "run_id": {"type": "keyword"},
    "entity_id": {"type": "keyword"},
    "sim_time": {"type": "date", "format": "epoch_millis"},
    "seq": {"type": "long"},
    "type": {"type": "keyword"},
    "metric": {"type": "keyword"},
    "value": {"type": "double"},
    "payload": {"type": "object", "enabled": False},
}


def _match_es_docs(index_pattern: str, query_body: dict[str, Any]) -> dict[str, Any]:
    with STATE.lock:
        matched_rooms = []
        if index_pattern in ("*", "sim-*"):
            matched_rooms = list(STATE.rooms.values())
        elif index_pattern.startswith("sim-"):
            try:
                rid = int(index_pattern.split("-", 1)[1])
                if rid in STATE.rooms:
                    matched_rooms = [STATE.rooms[rid]]
            except ValueError:
                pass
        docs: list[dict[str, Any]] = []
        for r in matched_rooms:
            docs.extend(list(r["esFrames"]))

    # Basic ES bool/term/range filter evaluation
    def _matches(doc: dict[str, Any], q: dict[str, Any] | None) -> bool:
        if not q or "match_all" in q:
            return True
        if "term" in q:
            for k, v in q["term"].items():
                target_val = v.get("value") if isinstance(v, dict) else v
                if str(doc.get(k)) != str(target_val):
                    return False
            return True
        if "terms" in q:
            for k, vals in q["terms"].items():
                if str(doc.get(k)) not in {str(x) for x in vals}:
                    return False
            return True
        if "range" in q:
            for k, cond in q["range"].items():
                val = doc.get(k)
                if val is None:
                    return False
                if "gte" in cond and val < cond["gte"]:
                    return False
                if "gt" in cond and val <= cond["gt"]:
                    return False
                if "lte" in cond and val > cond["lte"]:
                    return False
                if "lt" in cond and val >= cond["lt"]:
                    return False
            return True
        if "bool" in q:
            b = q["bool"]
            for clause in (b.get("must") or []) + (b.get("filter") or []):
                if not _matches(doc, clause):
                    return False
            should = b.get("should") or []
            if should and not any(_matches(doc, clause) for clause in should):
                return False
            for clause in b.get("must_not") or []:
                if _matches(doc, clause):
                    return False
            return True
        return True

    filtered = [d for d in docs if _matches(d, query_body.get("query"))]
    # Sort newest first unless explicit asc
    sorts = query_body.get("sort") or [{"sim_time": "desc"}, {"seq": "desc"}]
    reverse = True
    if isinstance(sorts, list) and sorts:
        first = sorts[0]
        if isinstance(first, dict):
            spec = next(iter(first.values()))
            order = spec.get("order", "desc") if isinstance(spec, dict) else str(spec)
            reverse = order.lower() != "asc"
    filtered.sort(key=lambda d: (d["sim_time"], d["seq"]), reverse=reverse)
    size = int(query_body.get("size") or 20)
    offset = int(query_body.get("from") or 0)
    page = filtered[offset : offset + size]
    return {
        "took": 2,
        "timed_out": False,
        "hits": {
            "total": {"value": len(filtered), "relation": "eq"},
            "hits": [
                {
                    "_index": d["_index"],
                    "_id": d["_id"],
                    "_source": {k: v for k, v in d.items() if not k.startswith("_")},
                }
                for d in page
            ],
        },
    }


@app.get("/_cat/indices")
async def es_cat_indices():
    with STATE.lock:
        return [
            {
                "index": f"sim-{r['roomId']}",
                "docs.count": str(len(r["esFrames"])),
                "health": "green",
                "status": "open",
            }
            for r in STATE.rooms.values()
        ]


@app.get("/{index_name}/_mapping")
async def es_mapping(index_name: str):
    return {index_name: {"mappings": {"dynamic": "strict", "properties": ES_MAPPING_PROPS}}}


@app.post("/{index_name}/_search")
async def es_search(index_name: str, request: Request):
    raw = await request.body()
    body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    return _match_es_docs(index_name, body)


@app.post("/_msearch")
async def es_msearch(request: Request):
    lines = [ln.strip() for ln in (await request.body()).decode("utf-8").splitlines() if ln.strip()]
    responses = []
    for i in range(0, len(lines), 2):
        meta = json.loads(lines[i])
        qbody = json.loads(lines[i + 1]) if i + 1 < len(lines) else {}
        idx = str(meta.get("index") or "sim-*")
        responses.append(_match_es_docs(idx, qbody))
    return {"took": 3, "responses": responses}


async def _sim_loop() -> None:
    while True:
        await asyncio.sleep(1.0)
        try:
            STATE.tick_all(1.0)
        except Exception:
            pass


@app.on_event("startup")
async def on_startup() -> None:
    try:
        STATE.load_from_dm(keep_existing_rooms=False)
    except Exception as exc:
        print(f"[WARN] Initial Dameng load failed: {exc}", flush=True)
    asyncio.create_task(_sim_loop())


if __name__ == "__main__":
    port = int(os.environ.get("RUOYI_SANDBOX_PORT", "8088"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
