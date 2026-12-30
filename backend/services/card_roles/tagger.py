"""效果角色標籤（card role tags）：LLM 提取 + 程式碼驗證 + 人工審核。

Wave 4.3 (P1-08):
- 以卡片內容 hash + 模型版本 + 規則版本驅動增量，排除 replaced 卡。
- 區分 'labeled' / 'no_roles' / 'all_rejected' / 'empty_text' / 'retryable_error'。
- INSERT ... ON CONFLICT DO NOTHING RETURNING id 確認實際新增筆數，不為 DO NOTHING 虛報計數。
- 釋放 DB 讀連線後才執行 LLM 推理；每個 worker 在無 DB 連線狀態下推理，再以短交易提交。
- 收齊 worker Future 結果並如實回報異常（失敗時絕不報 100% 完成）。
- clear 支援重排待標記進度並保留人工已批准標籤。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import re
import threading
import time
from typing import Any

import config
import database
from services.card_identity import _db
from services.ai_assistant.client import chat_completion

AUTO_APPROVE_CONFIDENCE = float(getattr(config, "CARD_ROLE_AUTO_APPROVE_CONFIDENCE", 0.9))
MAX_RETRIES = int(getattr(config, "CARD_ROLE_MAX_RETRIES", 3))
DEFAULT_BATCH_SIZE = int(getattr(config, "CARD_ROLE_BATCH_SIZE", 200))
LOW_CONFIDENCE = 0.6
RULES_VERSION = "v2"

ROLE_SCHEMAS: dict[str, dict[str, Any]] = {
    "draw": {
        "description": "抽牌（從牌庫抽牌）",
        "params": {
            "count": "張數（數字）",
            "source": "牌庫來源（deck/trash）",
            "old_hand": "抽牌前舊手牌的處理（keep=保留 / discard=丟棄 / shuffle_to_deck=洗回牌庫）",
            "reshuffle": "是否重洗牌庫（true/false）",
            "condition": "觸發條件（文字）",
        },
    },
    "discard": {
        "description": "丟棄（棄牌）",
        "params": {
            "target": "丟棄來源（hand=手牌 / deck=牌庫 / bench=備戰區）",
            "count": "張數（數字，全部丟棄用 all）",
            "self_chosen": "是否由自己選擇要丟棄的卡（true/false）",
        },
    },
    "search": {
        "description": "檢索（從牌庫/棄牌區找特定卡）",
        "params": {
            "target_type": "目標卡類型（basic_pokemon/pokemon/evolution_pokemon/trainer/energy/basic_energy/card）",
            "count": "張數（數字）",
            "max_count": "最多張數（數字，卡文寫「最多N張」時用）",
            "destination": "放入位置（hand=手牌 / bench=備戰區）",
            "from": "搜尋來源（deck/trash）",
            "condition": "搜尋條件（文字，如 HP 限制、進化形態限制）",
            "reveal_to_opponent": "是否需給對手看（true/false）",
        },
    },
    "ramp": {
        "description": "能量加速（從牌庫/棄牌區把能量附到寶可夢身上）",
        "params": {
            "from": "能量來源（deck/trash/hand/energy_zone）",
            "to": "附著對象（active/bench/any）",
            "count": "張數（數字）",
            "condition": "觸發條件（文字）",
        },
    },
    "evolve_accel": {
        "description": "進化加速（直接從牌庫/棄牌區把進化卡放到寶可夢身上）",
        "params": {
            "from": "來源（deck/trash/hand）",
            "condition": "觸發條件（文字）",
        },
    },
    "heal": {
        "description": "回復（移除傷害指示物、回復 HP）",
        "params": {
            "target": "對象（active/bench/this/any）",
            "amount": "回復量（數字，以傷害指示物或 HP 數值表示）",
            "condition": "觸發條件（文字）",
        },
    },
    "switch": {
        "description": "換位（交換戰鬥寶可夢與備戰寶可夢）",
        "params": {
            "target": "對象（active/bench）",
            "condition": "觸發條件（文字）",
        },
    },
    "damage": {
        "description": "招式傷害（僅限有條件/有附加機制的傷害；純粹無條件普通攻擊不標）",
        "params": {
            "amount": "傷害量（數字）",
            "target": "對象（active/bench/any）",
            "condition": "條件或附加機制（文字）",
        },
    },
    "condition": {
        "description": "狀態/限制效果（麻痺、睡眠、中毒、灼傷、混亂、無法撤退、特殊規則限制等）",
        "params": {
            "type": "狀態類型（麻痺/睡眠/中毒/灼傷/混亂/限制）",
            "duration": "持續時間（回合數或文字）",
            "condition": "觸發條件（文字）",
        },
    },
    "stall": {
        "description": "拖節奏/防禦（傷害減免、撤退費用變化、自己或對手場上的限制）",
        "params": {
            "mechanism": "機制說明（文字）",
            "condition": "觸發條件（文字）",
        },
    },
}

ROLE_NAMES = list(ROLE_SCHEMAS)

FILTERABLE_PARAM_KEYS = {
    "source", "old_hand", "reshuffle", "target", "count", "max_count",
    "destination", "from", "to", "target_type", "type", "condition",
}

UPDATE_STATE = {
    "running": False,
    "status": "idle",
    "progress": 0,
    "message": "就緒",
    "logs": [],
    "total": 0,
    "processed": 0,
    "labeled": 0,
    "auto_approved": 0,
    "pending_added": 0,
    "no_roles": 0,
    "all_rejected": 0,
    "rejected_roles": 0,
    "failed": 0,
    "worker_errors": [],
    "started_at": "",
    "finished_at": "",
}

state_lock = threading.Lock()


def current_model_version() -> str:
    try:
        from services.ai_assistant.client import get_ai_config
        cfg = get_ai_config("chat") or {}
        if cfg.get("model"):
            return str(cfg["model"])
    except Exception:
        pass
    return str(getattr(config, "AI_MODEL", "") or "default")


def _has_role_009(conn) -> bool:
    return (
        conn is not None
        and "card_text_hash" in _db.columns(conn, "card_role_label_progress")
        and "outcome" in _db.columns(conn, "card_role_label_progress")
    )


def _log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    with state_lock:
        UPDATE_STATE["message"] = msg
        UPDATE_STATE["logs"].insert(0, f"[{ts}] {msg}")
        if len(UPDATE_STATE["logs"]) > 200:
            UPDATE_STATE["logs"].pop()


def get_status() -> dict[str, Any]:
    with state_lock:
        state = dict(UPDATE_STATE)
        state["logs"] = list(UPDATE_STATE["logs"])
        state["worker_errors"] = list(UPDATE_STATE["worker_errors"])
        return state


def build_tw_card_text(row: dict[str, Any]) -> str:
    parts: list[str] = []
    description = (row.get("description") or "").strip()
    if description:
        parts.append(description)
    for text in _skill_effect_texts(row.get("skills_json")):
        if text and text not in parts:
            parts.append(text)
    return _normalize_text(" ".join(parts))


def card_text_hash(row: dict[str, Any]) -> str:
    if row.get("content_hash"):
        return str(row["content_hash"])
    return hashlib.sha256(build_tw_card_text(row).encode("utf-8")).hexdigest()


def _skill_effect_texts(skills_json: Any):
    if not skills_json:
        return []
    skills = skills_json
    if isinstance(skills_json, str):
        try:
            skills = json.loads(skills_json)
        except json.JSONDecodeError:
            return []
    if not isinstance(skills, list):
        return []

    texts: list[str] = []
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        value = (skill.get("effect") or skill.get("text") or "").strip()
        if value and value not in texts:
            texts.append(value)
    return texts


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _role_schema_lines() -> str:
    lines = []
    for role, schema in ROLE_SCHEMAS.items():
        lines.append(f"- {role}: {schema['description']}")
        if schema.get("params"):
            lines.append("  params: " + "；".join(f"{k}({v})" for k, v in schema["params"].items()))
    return "\n".join(lines)


def build_label_prompt(card: dict[str, Any]) -> tuple[str, str]:
    system_prompt = f"""你是一個寶可夢卡牌（PTCG）卡片效果的「功能角色」提取器。你的任務是從卡片效果文字中提取這張卡在牌組構築中的功能角色。

可用的角色清單（只能從此清單選擇，一個角色最多標一次）：

{_role_schema_lines()}

嚴格規則（違反即失敗）：
1. 只能從上面的角色清單選擇；不要自創角色。
2. params 只能使用該角色定義的鍵；不要自創鍵；數值用數字型態（如 count:5），不要用字串。
3. evidence 必須是卡文原文中「逐字」存在的片段（包含標點符號），作為該角色的證據。如果卡文中找不到逐字證據，就不要標這個角色。
4. 同一個效果只標最貼切的一個角色（例如「丟棄手牌後抽牌」就是 draw 並在 old_hand 描述手牌處理，不要另外標 discard）。
5. 純粹造成傷害、沒有條件/附加機制的招式，不要標 damage。
6. 卡上沒有的效果絕對不能標。
7. confidence 為 0~1 的數字，表示你對整張卡標註結果的信心。

輸出必須是單一合法 JSON 物件（不要輸出其他文字），格式：
{{"roles": [{{"role": "draw", "params": {{"count": 5, "source": "deck"}}, "evidence": "從牌庫抽出5張卡"}}], "confidence": 0.95}}"""

    parts = [f"卡片名稱：{card.get('name') or ''}"]
    card_type = card.get("card_type") or ""
    sub_type = card.get("sub_type") or ""
    if card_type or sub_type:
        parts.append(f"卡片類型：{' / '.join(x for x in (card_type, sub_type) if x)}")
    description = (card.get("description") or "").strip()
    if description:
        parts.append(f"卡片效果：{description}")
    for skill in _skill_list(card.get("skills_json")):
        parts.append(f"招式「{skill.get('name') or '未命名'}」（{skill.get('type') or 'unknown'}）：{skill.get('effect') or ''}")
    user_prompt = "\n".join(parts)
    return system_prompt, user_prompt


def _skill_list(skills_json: Any) -> list[dict[str, Any]]:
    if not skills_json:
        return []
    skills = skills_json
    if isinstance(skills_json, str):
        try:
            skills = json.loads(skills_json)
        except json.JSONDecodeError:
            return []
    if not isinstance(skills, list):
        return []
    result = []
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        result.append({
            "name": skill.get("name") or skill.get("ability_name") or "",
            "type": skill.get("type") or skill.get("category") or ("ability" if skill.get("isAbility") else "attack"),
            "effect": skill.get("effect") or skill.get("text") or skill.get("description") or "",
        })
    return result


def verify_evidence(card_text: str, evidence: Any) -> bool:
    if not isinstance(evidence, str) or not evidence.strip():
        return False
    return _normalize_text(evidence) in _normalize_text(card_text)


def validate_role(card_text: str, item: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    role = item.get("role")
    if not isinstance(role, str) or role not in ROLE_SCHEMAS:
        return ["unknown_role"]
    params = item.get("params")
    if not isinstance(params, dict):
        return ["params_not_object"]

    allowed_keys = set(ROLE_SCHEMAS[role]["params"])
    for key in params:
        if key not in allowed_keys:
            errors.append(f"unknown_param:{key}")

    evidence = item.get("evidence")
    if not verify_evidence(card_text, evidence):
        errors.append("evidence_not_found")
    elif len(str(evidence)) > 200:
        errors.append("evidence_too_long")
    return errors


def validate_payload(card_text: str, payload: Any) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(payload, dict):
        return [], ["payload_not_object"]
    raw_roles = payload.get("roles")
    if not isinstance(raw_roles, list):
        return [], ["roles_not_list"]
    if not raw_roles:
        return [], []

    confidence = payload.get("confidence")
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.0
    if not (0.0 <= confidence <= 1.0):
        confidence = 0.0

    valid: list[dict[str, Any]] = []
    errors: list[str] = []
    for item in raw_roles:
        if not isinstance(item, dict):
            errors.append("role_item_not_object")
            continue
        role_errors = validate_role(card_text, item)
        if role_errors:
            role = item.get("role")
            errors.append(f"role:{role} -> {'/'.join(role_errors)}")
            continue
        params = {k: v for k, v in item.get("params", {}).items() if v is not None}
        valid.append({
            "role": item["role"],
            "params": params,
            "evidence": str(item.get("evidence") or "").strip(),
            "confidence": confidence,
        })
    return valid, errors


def _fetch_pending_cards(conn: Any, limit: int, *, model_version: str | None = None, rules_version: str = RULES_VERSION) -> list[dict[str, Any]]:
    cursor = conn.cursor()
    model = model_version or current_model_version()
    if _has_role_009(conn):
        cursor.execute(
            """
            SELECT c.card_id, c.name, c.card_type, c.sub_type, c.description, c.skills_json, c.japanese_name,
                   md5(COALESCE(c.description, '') || '|' || COALESCE(c.skills_json::text, '')) AS content_hash
            FROM cards c
            LEFT JOIN card_role_label_progress p ON p.card_id = c.card_id
            WHERE c.replaced_by IS NULL
              AND COALESCE(c.source, 'official') <> 'replaced'
              AND (
                    COALESCE(c.description, '') <> ''
                    OR (
                        jsonb_typeof(c.skills_json) = 'array'
                        AND jsonb_array_length(c.skills_json) > 0
                    )
                  )
              AND (
                    p.card_id IS NULL
                    OR p.outcome = 'retryable_error'
                    OR COALESCE(p.card_text_hash, '') <> md5(COALESCE(c.description, '') || '|' || COALESCE(c.skills_json::text, ''))
                    OR COALESCE(p.model_version, '') <> %s
                    OR COALESCE(p.rules_version, '') <> %s
                  )
            ORDER BY c.card_id
            LIMIT %s
            """,
            (model, rules_version, limit),
        )
    else:
        cursor.execute(
            """
            SELECT c.card_id, c.name, c.card_type, c.sub_type, c.description, c.skills_json, c.japanese_name
            FROM cards c
            LEFT JOIN card_role_label_progress p ON p.card_id = c.card_id
            WHERE c.replaced_by IS NULL
              AND COALESCE(c.source, 'official') <> 'replaced'
              AND p.card_id IS NULL
              AND (
                    COALESCE(c.description, '') <> ''
                    OR (
                        jsonb_typeof(c.skills_json) = 'array'
                        AND jsonb_array_length(c.skills_json) > 0
                    )
                  )
            ORDER BY c.card_id
            LIMIT %s
            """,
            (limit,),
        )
    return [dict(row) for row in cursor.fetchall()]


def _upsert_progress(
    cursor: Any,
    card_id: str,
    *,
    content_hash: str,
    model_version: str,
    rules_version: str,
    outcome: str,
    last_error: str = "",
) -> None:
    if _has_role_009(cursor.connection):
        cursor.execute(
            """
            INSERT INTO card_role_label_progress
                (card_id, processed_at, attempt_count, card_text_hash, model_version, rules_version, outcome, last_error)
            VALUES (%s, CURRENT_TIMESTAMP, 1, %s, %s, %s, %s, %s)
            ON CONFLICT (card_id) DO UPDATE SET
                processed_at = CURRENT_TIMESTAMP,
                attempt_count = card_role_label_progress.attempt_count + 1,
                card_text_hash = EXCLUDED.card_text_hash,
                model_version = EXCLUDED.model_version,
                rules_version = EXCLUDED.rules_version,
                outcome = EXCLUDED.outcome,
                last_error = EXCLUDED.last_error
            """,
            (card_id, content_hash, model_version, rules_version, outcome, str(last_error or "")[:500]),
        )
    else:
        cursor.execute(
            """
            INSERT INTO card_role_label_progress (card_id, processed_at, attempt_count)
            VALUES (%s, CURRENT_TIMESTAMP, 1)
            ON CONFLICT (card_id) DO UPDATE SET
                processed_at = CURRENT_TIMESTAMP,
                attempt_count = card_role_label_progress.attempt_count + 1
            """,
            (card_id,),
        )


def _insert_tags(
    conn: Any,
    card_id: str,
    roles: list[dict[str, Any]],
    *,
    content_hash: str = "",
    model_version: str = "",
    rules_version: str = RULES_VERSION,
) -> dict[str, int]:
    """Write tags using RETURNING id so ON CONFLICT DO NOTHING is never double-counted."""
    auto_approved = 0
    pending_added = 0
    cursor = conn.cursor()
    has_009 = _has_role_009(conn)
    for role in roles:
        confidence = float(role.get("confidence") or 0.0)
        status = "approved" if confidence >= AUTO_APPROVE_CONFIDENCE else "pending"
        validation_errors: list[str] = []
        if confidence < LOW_CONFIDENCE:
            validation_errors.append(f"low_confidence:{confidence:.2f}")
        if has_009:
            cursor.execute(
                """
                INSERT INTO card_role_tags (
                    card_id, role, params, evidence_span, source, confidence, status,
                    validation_errors, card_text_hash, model_version, rules_version
                )
                VALUES (%s, %s, %s, %s, 'llm', %s, %s, %s, %s, %s, %s)
                ON CONFLICT (card_id, role, params) DO NOTHING
                RETURNING id
                """,
                (
                    card_id,
                    role["role"],
                    json.dumps(role["params"], ensure_ascii=False),
                    role["evidence"],
                    confidence,
                    status,
                    validation_errors,
                    content_hash,
                    model_version,
                    rules_version,
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO card_role_tags (card_id, role, params, evidence_span, source, confidence, status, validation_errors)
                VALUES (%s, %s, %s, %s, 'llm', %s, %s, %s)
                ON CONFLICT (card_id, role, params) DO NOTHING
                RETURNING id
                """,
                (
                    card_id,
                    role["role"],
                    json.dumps(role["params"], ensure_ascii=False),
                    role["evidence"],
                    confidence,
                    status,
                    validation_errors,
                ),
            )
        if cursor.fetchone():
            if status == "approved":
                auto_approved += 1
            else:
                pending_added += 1
    _upsert_progress(
        cursor,
        card_id,
        content_hash=content_hash,
        model_version=model_version,
        rules_version=rules_version,
        outcome="labeled",
    )
    conn.commit()
    return {
        "inserted": auto_approved + pending_added,
        "auto_approved": auto_approved,
        "pending_added": pending_added,
    }


def _label_one_card(card: dict[str, Any]) -> dict[str, Any]:
    card_text = build_tw_card_text(card)
    if not card_text:
        return {"skipped": True, "outcome": "empty_text", "roles": [], "errors": []}

    system_prompt, user_prompt = build_label_prompt(card)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    last_error: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            raw = chat_completion(messages, temperature=0.0, response_format={"type": "json_object"})
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"LLM 回傳非 JSON: {raw[:200]}") from exc
            valid_roles, errors = validate_payload(card_text, payload)
            if valid_roles:
                outcome = "labeled"
            elif errors:
                outcome = "all_rejected"
            else:
                outcome = "no_roles"
            return {"skipped": False, "outcome": outcome, "roles": valid_roles, "errors": errors}
        except Exception as exc:
            last_error = exc
            _log(f"[retry] {card.get('name')} 第 {attempt}/{MAX_RETRIES} 次失敗: {exc}")
            if attempt < MAX_RETRIES:
                time.sleep(min(2 * attempt, 4))
    raise last_error or RuntimeError("LLM 標註失敗")


def _mark_processed(
    conn: Any,
    card_id: str,
    *,
    content_hash: str = "",
    model_version: str = "",
    rules_version: str = RULES_VERSION,
    outcome: str = "no_roles",
    last_error: str = "",
) -> None:
    cursor = conn.cursor()
    _upsert_progress(
        cursor,
        card_id,
        content_hash=content_hash,
        model_version=model_version,
        rules_version=rules_version,
        outcome=outcome,
        last_error=last_error,
    )
    conn.commit()


def _advance_state(delta: dict[str, int]) -> None:
    with state_lock:
        for key, value in delta.items():
            UPDATE_STATE[key] += value
        UPDATE_STATE["progress"] = round(100.0 * UPDATE_STATE["processed"] / max(1, UPDATE_STATE["total"]))


def _persist_card_outcome(card: dict[str, Any], outcome_data: dict[str, Any], model_version: str) -> dict[str, int]:
    """Open a short write transaction ONLY after LLM inference has completed."""
    card_id = str(card.get("card_id") or "")
    chash = card_text_hash(card)
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable during tag write")
    try:
        outcome = outcome_data["outcome"]
        if outcome == "labeled":
            counts = _insert_tags(
                conn,
                card_id,
                outcome_data["roles"],
                content_hash=chash,
                model_version=model_version,
                rules_version=RULES_VERSION,
            )
            return {
                "labeled": counts["inserted"],
                "auto_approved": counts["auto_approved"],
                "pending_added": counts["pending_added"],
                "no_roles": 0,
                "all_rejected": 0,
            }
        _mark_processed(
            conn,
            card_id,
            content_hash=chash,
            model_version=model_version,
            rules_version=RULES_VERSION,
            outcome=outcome,
            last_error="; ".join(outcome_data.get("errors") or [])[:500],
        )
        return {
            "labeled": 0,
            "auto_approved": 0,
            "pending_added": 0,
            "no_roles": int(outcome == "no_roles"),
            "all_rejected": int(outcome == "all_rejected"),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _run_batch(cards: list[dict[str, Any]], worker_index: int, model_version: str) -> dict[str, Any]:
    """Infer with NO DB connection open, then persist each card in a short write transaction."""
    summary = {
        "processed": 0,
        "labeled": 0,
        "auto_approved": 0,
        "pending_added": 0,
        "no_roles": 0,
        "all_rejected": 0,
        "rejected_roles": 0,
        "failed": 0,
    }
    for card in cards:
        card_id = str(card.get("card_id") or "")
        chash = card_text_hash(card)
        try:
            result = _label_one_card(card)
        except Exception as exc:
            summary["failed"] += 1
            _log(f"[W{worker_index}] {card.get('name')} LLM 失敗（已標記 retryable_error）: {exc}")
            conn = database.get_db_connection()
            if conn:
                try:
                    _mark_processed(
                        conn,
                        card_id,
                        content_hash=chash,
                        model_version=model_version,
                        rules_version=RULES_VERSION,
                        outcome="retryable_error",
                        last_error=str(exc),
                    )
                except Exception:
                    conn.rollback()
                finally:
                    conn.close()
            _advance_state({"processed": 1, "failed": 1})
            continue

        rejected = len(result.get("errors") or [])
        if rejected:
            _log(f"[W{worker_index}] {card.get('name')} 角色被 verifier 拒絕: {'; '.join(result['errors'][:5])}")

        persisted = _persist_card_outcome(card, result, model_version)
        summary["processed"] += 1
        summary["labeled"] += persisted["labeled"]
        summary["auto_approved"] += persisted["auto_approved"]
        summary["pending_added"] += persisted["pending_added"]
        summary["no_roles"] += persisted["no_roles"]
        summary["all_rejected"] += persisted["all_rejected"]
        summary["rejected_roles"] += rejected
        _advance_state({
            "processed": 1,
            "labeled": persisted["labeled"],
            "auto_approved": persisted["auto_approved"],
            "pending_added": persisted["pending_added"],
            "no_roles": persisted["no_roles"],
            "all_rejected": persisted["all_rejected"],
            "rejected_roles": rejected,
        })
    return summary


def clear_queue(status: str, *, requeue: bool = True) -> dict[str, Any]:
    """Delete pending/rejected tags ONLY (preserving human-approved tags) and optionally requeue progress."""
    if status not in ("pending", "rejected"):
        raise ValueError("status 必須是 pending 或 rejected")
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM card_role_tags WHERE status = %s RETURNING card_id",
            (status,),
        )
        deleted_rows = cursor.fetchall() or []
        affected_ids = sorted({str(r["card_id"]) for r in deleted_rows if r.get("card_id")})
        requeued = 0
        if requeue and affected_ids:
            cursor.execute(
                "DELETE FROM card_role_label_progress WHERE card_id = ANY(%s)",
                (affected_ids,),
            )
            requeued = max(0, cursor.rowcount or 0)
        conn.commit()
        return {"deleted": len(deleted_rows), "requeued": requeued, "affected_cards": len(affected_ids)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_label_batch(limit: int | None = None, worker_count: int = 1, source: str = "cards") -> dict[str, Any]:
    """Synchronous batch runner collecting all worker Futures and reporting failures honestly."""
    if source not in ("cards",):
        raise ValueError("Invalid card role source")
    batch = max(1, min(int(limit or DEFAULT_BATCH_SIZE), 5000))
    workers = max(1, min(int(worker_count or 1), 4))
    model_version = current_model_version()

    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("資料庫連線失敗")
    try:
        cards = _fetch_pending_cards(conn, batch, model_version=model_version, rules_version=RULES_VERSION)
    finally:
        # Release DB read connection BEFORE any LLM inference begins!
        conn.close()

    with state_lock:
        UPDATE_STATE["total"] = len(cards)
    _log(f"本批取出 {len(cards)} 張待標註卡片，{workers} 個 worker (model={model_version}, rules={RULES_VERSION})")
    if not cards:
        return {"status": "no_change", "total": 0, "failed": 0, "worker_errors": [], "message": "沒有待標註的卡片"}

    chunks: list[list[dict[str, Any]]] = [[] for _ in range(workers)]
    for index, card in enumerate(cards):
        chunks[index % workers].append(card)
    active_chunks = [(idx, chunk) for idx, chunk in enumerate(chunks) if chunk]

    worker_errors: list[str] = []
    totals = {
        "processed": 0,
        "labeled": 0,
        "auto_approved": 0,
        "pending_added": 0,
        "no_roles": 0,
        "all_rejected": 0,
        "rejected_roles": 0,
        "failed": 0,
    }
    with ThreadPoolExecutor(max_workers=len(active_chunks)) as pool:
        future_map = {
            pool.submit(_run_batch, chunk, idx, model_version): (idx, len(chunk))
            for idx, chunk in active_chunks
        }
        for future in as_completed(future_map):
            idx, chunk_len = future_map[future]
            try:
                part = future.result()
                for key in totals:
                    totals[key] += part.get(key, 0)
            except Exception as exc:
                err_text = f"[W{idx}] worker 異常: {exc}"
                worker_errors.append(err_text)
                totals["failed"] += chunk_len
                _log(err_text)
                with state_lock:
                    UPDATE_STATE["worker_errors"].append(err_text)
                    UPDATE_STATE["failed"] += chunk_len

    if worker_errors or totals["failed"] > 0:
        status = "partial" if totals["processed"] > 0 and not (len(worker_errors) == len(active_chunks)) else "failed"
        message = f"標註異常：處理 {totals['processed']}，失敗 {totals['failed']}"
    else:
        status = "succeeded"
        message = "標註完成"
    return {"status": status, "total": len(cards), **totals, "worker_errors": worker_errors, "message": message}


def label_cards(limit: int | None = None, worker_count: int = 1, source: str = "cards") -> tuple[bool, str]:
    """背景執行緒分批標註 TW 卡（cards 表）。回傳 (啟動成功與否, 訊息)。"""
    with state_lock:
        if UPDATE_STATE["running"]:
            return False, "標註任務已在執行中"
        UPDATE_STATE.update({
            "running": True,
            "status": "running",
            "progress": 0,
            "message": "準備中...",
            "logs": [],
            "total": 0,
            "processed": 0,
            "labeled": 0,
            "auto_approved": 0,
            "pending_added": 0,
            "no_roles": 0,
            "all_rejected": 0,
            "rejected_roles": 0,
            "failed": 0,
            "worker_errors": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
        })

    def worker_main() -> None:
        outcome = {"status": "failed", "message": "標註任務失敗"}
        try:
            outcome = run_label_batch(limit=limit, worker_count=worker_count, source=source)
        except Exception as exc:
            _log(f"標註任務異常: {exc}")
            outcome = {"status": "failed", "message": f"標註失敗：{exc}"}
            with state_lock:
                UPDATE_STATE["worker_errors"].append(str(exc))
                UPDATE_STATE["failed"] = max(1, UPDATE_STATE["failed"])
        finally:
            with state_lock:
                UPDATE_STATE["running"] = False
                UPDATE_STATE["status"] = outcome["status"]
                if outcome["status"] in ("succeeded", "no_change"):
                    UPDATE_STATE["progress"] = 100
                UPDATE_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                UPDATE_STATE["message"] = outcome["message"]
            _log(outcome["message"])

    t = threading.Thread(target=worker_main, daemon=True)
    t.start()
    return True, "標註任務已啟動"
