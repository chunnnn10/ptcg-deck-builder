"""
牌組持久化 / 管理操作嘅純函式 helper（Phase 1，無 Flask / psycopg2 依賴，方便單元測試）。

- build_clear_imported_decks_sql：admin「清空匯入牌組」要執行嘅 SQL。預設**唔會**刪 id_mapping，
  因為 id_mapping（本地 card_id → ptcgtw variant_id）係 PTCG Live 匯出 (/api/tools/convert-live)
  同日本牌組解析嘅樞紐；只有明確 clear_id_mapping=True 先會清。
- build_public_deck_search_params：/api/decks/public?q= 嘅 LIKE 參數。新存嘅牌組 content 用
  ensure_ascii=False（直接存中文），舊資料可能仍係 \\uXXXX 轉義，所以同時比對兩種形態。
- parse_bool_flag：寬鬆解析 "true"/"1"/"yes"/True 等旗標。
"""
from __future__ import annotations

import json

_TRUE_VALUES = {"1", "true", "yes", "y", "on"}
_FALSE_VALUES = {"0", "false", "no", "n", "off", ""}


def parse_bool_flag(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return default


def build_clear_imported_decks_sql(clear_id_mapping: bool = False) -> list[str]:
    """回傳清空匯入牌組要執行嘅 SQL（依序）。id_mapping 預設保留。"""
    statements = [
        "DELETE FROM deck_search_index",
        "DELETE FROM deck_cards",
    ]
    if clear_id_mapping:
        statements.append("DELETE FROM id_mapping")
    statements.append("DELETE FROM imported_decks")
    return statements


def serialize_deck_content(content) -> str:
    """牌組 JSON 序列化：保留中文原字（ensure_ascii=False），令 LIKE '%中文%' 搜尋生效。"""
    return json.dumps(content if content is not None else [], ensure_ascii=False)


def _escape_like(text: str) -> str:
    """跳脫 LIKE 特殊字元（PostgreSQL 預設 ESCAPE '\\'）。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_public_deck_search_params(query: str) -> tuple[str, str, str]:
    """回傳 (name LIKE, content LIKE 原字, content LIKE \\uXXXX 舊格式) 三個參數。

    第 1、2 個參數維持舊行為（未跳脫 %/_，與原本 API 行為一致）；
    第 3 個參數用於匹配舊資料中以 ensure_ascii=True 存下嘅 \\uXXXX 轉義字串。
    """
    query = query or ""
    raw = f"%{query}%"
    escaped_json = json.dumps(query, ensure_ascii=True)[1:-1]
    if escaped_json == query:
        # 純 ASCII：舊格式同新格式一樣，第三個條件等同第二個
        legacy = raw
    else:
        legacy = f"%{_escape_like(escaped_json)}%"
    return raw, raw, legacy
