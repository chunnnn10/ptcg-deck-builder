import json
import random
import threading
import time
from collections import OrderedDict
import math
import logging
import os
import re
import requests
import socket
import ipaddress
from urllib.parse import unquote, urlparse
import smtplib
from contextlib import closing
from functools import wraps  # [新增] 用於裝飾器
from email.mime.text import MIMEText
from bs4 import BeautifulSoup
from flask import Blueprint, render_template, request, jsonify, send_from_directory, url_for
import security
import ai_settings
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.utils import secure_filename
from datetime import datetime, timezone
import uuid

import config
import database
from services import deck_contract, publications, workspace, update_http, update_jobs as jobs
from services.card_identity import _db, export_contract_from_db, export_tw_deck_to_ptcgl, run_full_backfill
from services.card_identity.hooks import try_hub
from services.card_identity.keys import make_jp_pivot_key, parse_ptcgl_line
from services.crawler import crawler
from services.regulation import invalidate_standard_marks
from models import User
from services.tcgdex.bridge import find_chinese_card, find_japanese_card, get_bridge, record_tcgdex_card_to_hub
from services.tcgdex.client import API_BASE as TCGDEX_API_BASE, get_client as get_tcgdex_client
from services.deck_importer.card_resolver import resolve_variant, card_row_to_payload, prefetch_variants
from services.deck_persistence import (
    build_clear_imported_decks_sql,
    parse_bool_flag as _parse_bool_flag,
)
from services.ai_assistant.assistant import get_assistant_job, run_assistant, start_assistant_job
from services.logic_extractor.adapter import EXTRACTOR_VERSION as LOGIC_EXTRACTOR_VERSION
from services.logic_extractor.adapter import backfill_gap_a_threshold_only

main_bp = Blueprint('main', __name__)

# ── ptcgtw API 常數（用於 TCGDex fallback） ──
PTCGTW_CARD_API = "https://ptcgtw.shop/index_function/api/mysqli_api_2.php"
PTCGTW_API_PARAMS = "?type=%E5%96%AE%E5%8D%A1%E8%B3%87%E6%96%99&lan=0&format=json&variant_id="


def _tcgdex_to_local_card(card: dict, count: int = 1) -> list[dict]:
    """將 TCGDex 卡牌資料轉換為本地 cards 表相容格式。
    回傳 list[dict]（支援 count > 1 時複製多份）。
    """
    import time as _time, random as _random

    # 稀有度對照
    rarity_map = {
        "Common": "C", "Uncommon": "U", "Rare": "R",
        "Double Rare": "RR", "Ultra Rare": "SR",
        "Illustration Rare": "AR", "Special Illustration Rare": "SAR",
        "Hyper Rare": "HR", "Shiny Rare": "S", "Shiny Ultra Rare": "SSR",
        "ACE SPEC Rare": "ACE", "Promo": "PR",
    }

    # 技能轉換：TCGDex attacks → skills_json
    skills = []
    for atk in card.get("attacks", []):
        skills.append({
            "name": atk.get("name", ""),
            "cost": atk.get("cost", []),
            "damage": str(atk.get("damage", "")),
            "effect": atk.get("effect", ""),
            "type": atk.get("type", "attack"),
        })

    base = {
        "card_id": card.get("id", ""),
        "name": card.get("name", ""),
        "card_type": card.get("category", "Pokémon"),
        "sub_type": card.get("stage", ""),
        "hp": card.get("hp", 0),
        "element_type": card["types"][0] if card.get("types") else "",
        "rarity": rarity_map.get(card.get("rarity", ""), card.get("rarity", "")),
        "skills_json": json.dumps(skills, ensure_ascii=False),
        "skills": skills,
        "weakness_type": card["weaknesses"][0]["type"] if card.get("weaknesses") else "",
        "weakness_value": card["weaknesses"][0]["value"] if card.get("weaknesses") else "",
        "resistance_type": card["resistances"][0]["type"] if card.get("resistances") else "",
        "resistance_value": card["resistances"][0]["value"] if card.get("resistances") else "",
        "retreat_cost": card.get("retreat", 0),
        "regulation_mark": card.get("regulationMark", ""),
        "image_url": card.get("image", ""),
        "image_file": "",
        "set_code": card.get("set", {}).get("id", ""),
        "set_number": str(card.get("localId", "")),
        "processing_status": 0,
        "logic": None,
        "source": "tcgdex",
    }

    result = []
    for _ in range(count):
        card_copy = dict(base)
        card_copy["uniqueId"] = f"{int(_time.time() * 1000)}{_random.randint(100000, 999999)}"
        result.append(card_copy)
    return result


def _fetch_ptcgtw_set_info(variant_id: int) -> dict | None:
    """從 ptcgtw API 取得 variant 的 set_name + set_no。"""
    url = f"{PTCGTW_CARD_API}{PTCGTW_API_PARAMS}{variant_id}"
    try:
        resp = update_http.request(url, session=requests, timeout=10, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        if resp.status_code == 200:
            data = resp.json()
            if data.get("success") and data.get("data"):
                card = data["data"]
                return {
                    "set_name": (card.get("set_name") or "").strip(),
                    "set_no": (card.get("set_no") or "").strip(),
                }
    except Exception:
        pass
    return None


# Ephemeral search/variant roundtrips only. A GET never publishes an identity.
_dex_cache = OrderedDict()
_dex_lock = threading.Lock()


def _cache_dex(cards, locale):
    with _dex_lock:
        for card in cards:
            if card.get('id'):
                key = locale + ':' + str(card['id'])
                _dex_cache[key] = (time.monotonic()+300, card)
                _dex_cache.move_to_end(key)
        while len(_dex_cache) > 512:
            _dex_cache.popitem(last=False)


def _dex_hits(keys=None):
    with _dex_lock:
        return [v for k, (expiry, v) in reversed(_dex_cache.items())
                if expiry > time.monotonic() and (k in keys if keys is not None else k.startswith('ja:'))]


def _tcgdex_search_cross_lang(query: str, source_lang: str, target_lang: str,
                               limit: int = 10) -> list[dict]:
    """用 TCGDex 做跨語言卡牌搜尋。
    source_lang: 查詢詞的語言 ('ja', 'zh-tw')
    target_lang: 要取得卡牌資料的語言
    回傳本地格式的卡片列表。
    """
    bridge = get_bridge()
    try:
        tcgdex_cards = bridge.search_and_get_target_only(
            query, source_lang, target_lang, limit=limit
        )
        _cache_dex(tcgdex_cards, target_lang)
        results = []
        for tc in tcgdex_cards:
            converted = _tcgdex_to_local_card(tc, count=1)
            if target_lang == 'ja':
                converted[0]['card_id'] = 'jp' + converted[0]['card_id']
            results.extend(converted)
        return results
    except Exception:
        return []


# ==========================================
# [新增] 權限檢查裝飾器
# ==========================================
def admin_required(f):
    """
    裝飾器：檢查使用者是否為 Admin
    未登入或非 Admin 將返回 403 錯誤
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'success': False, 'error': '請先登入'}), 401
        if not current_user.is_admin:
            return jsonify({'success': False, 'error': '權限不足，僅限管理員使用'}), 403
        return f(*args, **kwargs)
    return decorated_function


def _job_errors(fn):
    @wraps(fn)
    def submit(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except jobs.Conflict as exc:
            holder = exc.holder
            if str(exc) == 'Duplicate run':
                return jsonify({'success': holder.get('status') in (*jobs.ACTIVE, *jobs.SUCCESS),
                                'duplicate': True, 'run_id': holder['run_id'], 'status': holder['status']})
            return jsonify({'success': False, 'status': 'error', 'msg': str(exc), 'message': str(exc),
                            'holder': holder, 'run_id': holder.get('run_id')}), 409
        except (ValueError, TypeError) as exc:
            return jsonify({'success': False, 'status': 'error', 'error': str(exc), 'msg': str(exc)}), 400
        except Exception:
            logging.exception('Update service unavailable')
            return jsonify({'success': False, 'error': '更新服務暫時無法使用'}), 503
    return submit


def _claim():
    key = getattr(request, 'headers', {}).get('Idempotency-Key')
    if not isinstance(key, str):
        key = None
    elif not key.strip() or len(key) > 200:
        raise ValueError('Invalid Idempotency-Key')
    return {'actor': str(getattr(current_user, 'id', '')), 'idempotency_key': key}


def _payload():
    data = request.get_json(silent=True)
    if data is None and not request.content_length:
        return {}
    if not isinstance(data, dict):
        raise ValueError('請提供 JSON 物件')
    return data


def _accepted(run_id, message='更新任務已啟動', *, crawler=False):
    status = 'success' if crawler else {'run_id': run_id, 'running': True, 'job_status': 'queued', 'message': message}
    return jsonify({'success': True, 'message': message, 'msg': message, 'run_id': run_id,
                    'status': status, 'job_status': 'queued'}), 202


def _codes(values):
    if not isinstance(values, list) or len(values) > 500 or any(
            not isinstance(v, str) or not v.strip() or len(v) > 64 for v in values):
        raise ValueError('Invalid expansion codes')
    return list(dict.fromkeys(values))


def _write_route(pipeline, scope):
    """Keep the response shape of synchronous legacy admin mutations."""
    def wrap(fn):
        @wraps(fn)
        @_job_errors
        def run(*args, **kwargs):
            response = []

            def work():
                value = fn(*args, **kwargs)
                response.append(value)
                body, status = value[:2] if isinstance(value, tuple) else (value, 200)
                data = body if isinstance(body, dict) else body.get_json()
                ok = status < 400 and data.get('success', True)
                return jobs.result(updated=int(ok), failed=int(not ok),
                                   message=data.get('message') or data.get('error', ''))

            result = jobs.run(pipeline, scope, work, params={'path': request.path,
                              'body': request.get_json(silent=True), 'query': dict(request.args),
                              'form': dict(request.form)}, **_claim())
            if not response or result['status'] == 'cancelled':
                return jsonify({'success': False, 'run_id': result['run_id']}), 500
            return response[0]
        return run
    return wrap


def ai_access_required(f):
    """
    裝飾器：檢查使用者是否有 AI 助手使用權
    所有已登入用戶預設可用（users.ai_enabled 預設 1）；
    僅被 admin 個別停用（ai_enabled=0）的非 admin 用戶回 403。
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'success': False, 'error': '請先登入以使用 AI 助手'}), 401
        if not current_user.is_admin and not getattr(current_user, 'ai_enabled', True):
            return jsonify({'success': False, 'error': 'AI 助手使用權已停用，請聯絡管理員。'}), 403
        return f(*args, **kwargs)
    return decorated_function


# 未登錄查詢配額：列入的端點每日最多 ANON_QUERY_DAILY_LIMIT 次（依 IP）
_ANON_QUOTA_ENDPOINTS = {
    'search_cards', 'get_cards_batch', 'search_jp_cards', 'get_jp_cards_batch',
    'get_card_variants', 'get_public_decks', 'get_deck', 'validate_editor_deck',
    'get_japanese_decks', 'get_japanese_deck_content',
    'get_limitless_tournaments', 'get_limitless_tournament_decks',
    'get_limitless_decks', 'get_limitless_deck', 'get_limitless_deck_cards',
    'limitless_jp_sets',
}


@main_bp.before_request
def enforce_anon_query_quota():
    """未登錄用戶查詢公開資料端點時計數，超過每日配額要求登入。"""
    if current_user.is_authenticated:
        return None
    # blueprint 路由的 endpoint 帶前綴（如 main.search_cards），取最後一段比對
    endpoint = (request.endpoint or '').rsplit('.', 1)[-1]
    if endpoint not in _ANON_QUOTA_ENDPOINTS:
        return None
    if security.check_anon_quota(security.client_ip()):
        resp = jsonify({
            'success': False,
            'error': '未登錄每日查詢次數已用完，請登入或註冊後繼續使用。',
            'need_login': True,
        })
        resp.status_code = 429
        resp.headers['X-Need-Login'] = '1'
        return resp
    return None


def _request_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() in ('true', '1', 'yes', 'on')

# ==========================================
# 郵件輔助函數
# ==========================================
def send_verification_email(user_email, token):
    """
    發送驗證信。
    支援 STARTTLS (587) 與 SSL (465)。
    回傳值: (是否成功, 驗證連結)
    - 如果發信成功，回傳 (True, None)
    - 如果發信失敗(開發模式或錯誤)，回傳 (False, 驗證連結)
    """
    try:
        verify_url = url_for('main.verify_email', token=token, _external=True)
        html_content = f"""
        <p>歡迎加入 Chun Deck Builder！</p>
        <p>請點擊以下連結驗證您的帳號：</p>
        <p><a href="{verify_url}">{verify_url}</a></p>
        <br>
        <p>如果連結無法點擊，請複製並貼上到瀏覽器。</p>
        """
        
        # 開發模式判斷：如果沒有設定 SMTP Server 或沒有密碼，視為開發環境
        is_dev_mode = False
        if not config.MAIL_SERVER or (config.MAIL_SERVER == 'smtp.gmail.com' and not config.MAIL_PASSWORD):
            is_dev_mode = True

        if is_dev_mode:
            print(f"============== DEV MODE (No SMTP Configured) ==============")
            print(f"Verify Link for {user_email}: {verify_url}")
            print(f"===========================================================")
            return False, verify_url

        msg = MIMEText(html_content, 'html')
        msg['Subject'] = "Chun Deck Builder - 帳號驗證"
        msg['From'] = config.MAIL_DEFAULT_SENDER
        msg['To'] = user_email

        # 智能判斷連接模式
        if config.MAIL_PORT == 465:
            # 使用 SSL 連線 (SMTP_SSL)
            with smtplib.SMTP_SSL(config.MAIL_SERVER, config.MAIL_PORT, timeout=10) as server:
                if config.MAIL_PASSWORD:
                    server.login(config.MAIL_USERNAME, config.MAIL_PASSWORD)
                server.send_message(msg)
        else:
            # 使用一般連線 + STARTTLS (SMTP)
            with smtplib.SMTP(config.MAIL_SERVER, config.MAIL_PORT, timeout=10) as server:
                if config.MAIL_USE_TLS:
                    server.starttls()
                if config.MAIL_PASSWORD:
                    server.login(config.MAIL_USERNAME, config.MAIL_PASSWORD)
                server.send_message(msg)
                
        print(f"Verification email sent to {user_email}")
        return True, None
        
    except Exception as e:
        print(f"Failed to send email: {e}")
        # 如果發信失敗，回傳連結供測試
        if 'verify_url' in locals():
            print(f"============== DEV MODE (Send Failed) ==============")
            print(f"Verify Link: {verify_url}")
            print(f"====================================================")
            return False, verify_url
        return False, None

# ==========================================
# 輔助函數
# ==========================================
# ── 爬蟲 URL 白名單（避免 SSRF）──
DEFAULT_CRAWLER_ALLOWED_HOSTS = ('asia.pokemon-card.com',)


def crawler_allowed_hosts():
    """允許的爬蟲主機清單，可用環境變數 PTCG_CRAWLER_ALLOWED_HOSTS 覆寫（逗號分隔）。"""
    raw = os.environ.get('PTCG_CRAWLER_ALLOWED_HOSTS', '')
    hosts = [h.strip().lower() for h in raw.split(',') if h.strip()]
    return tuple(hosts) if hosts else DEFAULT_CRAWLER_ALLOWED_HOSTS


def validate_crawler_url(url, allowed_hosts=None):
    """驗證使用者提供的爬蟲 URL。回傳 (ok, error_message)。

    規則：
      - 必須為 http/https
      - 不得包含帳密
      - 只允許標準埠（http 80 / https 443，或未指定）
      - 主機必須在白名單內
    """
    if not url or not str(url).strip():
        return False, 'URL 不可為空'
    try:
        parsed = urlparse(str(url).strip())
    except Exception:
        return False, 'URL 格式錯誤'

    if parsed.scheme not in ('http', 'https'):
        return False, '僅允許 http/https URL'
    if parsed.username or parsed.password:
        return False, 'URL 不可包含帳號或密碼'
    try:
        port = parsed.port
    except ValueError:
        return False, 'URL 埠號錯誤'
    if port is not None and port not in (80, 443):
        return False, '僅允許標準埠 (80/443)'

    host = (parsed.hostname or '').lower()
    if not host:
        return False, 'URL 缺少主機名稱'
    hosts = tuple(h.lower() for h in (allowed_hosts or crawler_allowed_hosts()))
    if host not in hosts:
        return False, f'不允許的主機：{host}'
    return True, None

def parse_skills(skills_data):
    if not skills_data:
        return []
    if isinstance(skills_data, list):
        return skills_data
    try:
        return json.loads(skills_data)
    except Exception:
        return []

def normalize_set_number(set_number):
    value = str(set_number or "").strip()
    if "/" in value:
        value = value.split("/", 1)[0].strip()
    return value

def set_number_candidates(set_number):
    value = normalize_set_number(set_number)
    if not value:
        return []
    candidates = [value]
    if value.isdigit():
        stripped = str(int(value))
        padded = value.zfill(3)
        for candidate in (stripped, padded):
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates

def official_tw_image_filename(card_id):
    raw = str(card_id or "").strip()
    if raw.isdigit():
        return f"tw{int(raw):08d}.png"
    return ""

def card_image_url_for(card_data, folder_prefix):
    image_file = str(card_data.get('image_file') or "").strip()
    if image_file:
        if image_file.startswith("http://") or image_file.startswith("https://"):
            return image_file
        if folder_prefix == 'images':
            local_name = config.local_image_name(image_file)
            if local_name:
                return f"/images/{local_name}"
            return f"https://asia.pokemon-card.com/tw/card-img/{image_file}"
        return f"/{folder_prefix}/{image_file}"

    if card_data.get('image_url'):
        return card_data['image_url']
    if folder_prefix == 'images':
        filename = official_tw_image_filename(card_data.get('card_id') or card_data.get('id'))
        if filename:
            local_name = config.local_image_name(filename)
            if local_name:
                return f"/images/{local_name}"
            return f"https://asia.pokemon-card.com/tw/card-img/{filename}"
    return ""

def card_payload_from_row(row, folder_prefix):
    card_data = dict(row)
    if 'skills_json' in card_data:
        card_data['skills'] = parse_skills(card_data['skills_json'])
    card_data['image_url'] = card_image_url_for(card_data, folder_prefix)
    return card_data


def slim_card_payload_from_row(row, folder_prefix, language='tw'):
    card_data = dict(row)
    payload = {
        'card_id': card_data.get('card_id'),
        'id': card_data.get('card_id'),
        'name': card_data.get('name'),
        'card_type': card_data.get('card_type'),
        'sub_type': card_data.get('sub_type'),
        'hp': card_data.get('hp'),
        'element_type': card_data.get('element_type'),
        'set_code': card_data.get('set_code'),
        'set_number': card_data.get('set_number'),
        'set_name': card_data.get('set_name'),
        'regulation_mark': card_data.get('regulation_mark'),
        'rarity': card_data.get('rarity'),
        'image_file': card_data.get('image_file'),
        'image_url': card_image_url_for(card_data, folder_prefix),
        'language': language,
    }
    if card_data.get('japanese_name'):
        payload['japanese_name'] = card_data.get('japanese_name')
    if card_data.get('chinese_name'):
        payload['chinese_name'] = card_data.get('chinese_name')
    return payload


def batch_logic_payloads(cursor, card_rows_or_ids):
    lookup_ids = []
    seen = set()
    for item in card_rows_or_ids:
        raw_id = item.get('card_id') if isinstance(item, dict) else item
        cid = str(raw_id or "").strip()
        if not cid:
            continue
        for candidate in (cid, cid.rsplit('.', 1)[0] if '.' in cid else ''):
            if candidate and candidate not in seen:
                seen.add(candidate)
                lookup_ids.append(candidate)
    if not lookup_ids:
        return {}
    cursor.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'processed_cards'
          AND column_name IN (
              'logic_json', 'predicates', 'extractor_version', 'source_language',
              'source_card_id', 'source_text_hash', 'validation_errors'
          )
        """
    )
    columns = {row['column_name'] for row in cursor.fetchall()}
    select_fields = [("logic_json", "pc.logic_json" if "logic_json" in columns else "NULL::text")]
    for column in (
        "predicates",
        "extractor_version",
        "source_language",
        "source_card_id",
        "source_text_hash",
        "validation_errors",
    ):
        if column in columns:
            select_fields.append((column, f"pc.{column}"))
        elif column in ("predicates", "validation_errors"):
            select_fields.append((column, "'[]'::jsonb"))
        else:
            select_fields.append((column, "NULL::text"))
    cte_select = ", ".join(f"{expr} AS {name}" for name, expr in select_fields)
    final_select = ", ".join(name for name, _ in select_fields)

    def sibling_logic(hub):
        placeholders = ','.join(['%s'] * len(lookup_ids))
        return list(_db.rows(hub.conn, f"""
            SELECT tw.legacy_card_id AS lookup_id, pc.card_id AS processed_card_id, {cte_select}
            FROM card_printings tw JOIN card_printings jp ON jp.logical_card_key=tw.logical_card_key
            JOIN processed_cards pc ON pc.card_id=jp.legacy_card_id
            WHERE tw.source_system='official_tw' AND jp.source_system='official_jp'
              AND tw.legacy_card_id IN ({placeholders})
            ORDER BY CASE WHEN tw.jp_pivot_key=jp.jp_pivot_key THEN 0 ELSE 1 END, jp.printing_id
        """, *lookup_ids))

    siblings = try_hub(getattr(cursor, 'connection', None), sibling_logic) or []
    cursor.execute(
        f"""
        WITH candidate_logic AS (
            SELECT pc.card_id AS lookup_id, pc.card_id AS processed_card_id, 0 AS priority, {cte_select}
            FROM processed_cards pc
            WHERE pc.card_id = ANY(%s)
            UNION ALL
            SELECT c.card_id AS lookup_id, pc.card_id AS processed_card_id, 1 AS priority, {cte_select}
            FROM cards c
            JOIN jp_cards j
              ON c.set_code = j.set_code
             AND split_part(c.set_number, '/', 1) ~ '^[0-9]+$'
             AND split_part(j.set_number, '/', 1) ~ '^[0-9]+$'
             AND split_part(c.set_number, '/', 1)::int = split_part(j.set_number, '/', 1)::int
            JOIN processed_cards pc ON pc.card_id = j.card_id AND j.source_system='official_jp'
            WHERE c.card_id = ANY(%s)
        )
        SELECT lookup_id, processed_card_id, priority, {final_select}
        FROM candidate_logic
        ORDER BY priority, lookup_id, processed_card_id
        """,
        (lookup_ids, lookup_ids),
    )
    logic_by_id = {}
    legacy = cursor.fetchall()
    # Direct rules win, then a verified logical sibling, then the old numeric pivot.
    for row in [r for r in legacy if not r.get('priority')] + siblings + [r for r in legacy if r.get('priority')]:
        lookup_id = str(row.get('lookup_id') or row.get('processed_card_id') or '')
        if not lookup_id or lookup_id in logic_by_id:
            continue
        predicates = row.get('predicates') or []
        if isinstance(predicates, str):
            try:
                predicates = json.loads(predicates)
            except Exception:
                predicates = []
        if predicates:
            logic_by_id[lookup_id] = {
                "version": row.get('extractor_version'),
                "scope": row.get('extractor_version'),
                "source_language": row.get('source_language'),
                "source_card_id": row.get('source_card_id') or row.get('processed_card_id'),
                "source_text_hash": row.get('source_text_hash'),
                "predicates": predicates,
                "validation_errors": row.get('validation_errors') or [],
            }
        elif row.get('logic_json'):
            try:
                logic_by_id[lookup_id] = json.loads(row['logic_json'])
            except Exception:
                pass
    return logic_by_id


def tcgdex_image_url(image_value):
    image_value = str(image_value or "").strip()
    if not image_value:
        return ""
    if image_value.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        return image_value
    return f"{image_value.rstrip('/')}/high.webp"

def tcgdex_card_to_jp_row(card):
    set_info = card.get('set') or {}
    skills = []
    for ability in card.get('abilities') or []:
        effect = ability.get('effect', '') or ''
        skills.append({
            'type': 'ability',
            'name': ability.get('name', '') or '',
            'effect': effect,
            'text': effect,
            'cost': [],
            'damage': '',
        })
    for attack in card.get('attacks') or []:
        effect = attack.get('effect', '') or ''
        damage = attack.get('damage', '')
        skills.append({
            'type': 'attack',
            'name': attack.get('name', '') or '',
            'effect': effect,
            'text': effect,
            'cost': attack.get('cost') or [],
            'damage': '' if damage is None else str(damage),
        })

    category = card.get('category') or 'Pokémon'
    if category == 'Pokemon':
        category = 'Pokémon'
    sub_type = card.get('trainerType') or card.get('energyType') or card.get('stage') or ''
    legal = card.get('legal') or {}
    regulation_flags = []
    if legal.get('standard'):
        regulation_flags.append('Standard')
    if legal.get('expanded'):
        regulation_flags.append('Expanded')

    weaknesses = card.get('weaknesses') or []
    resistances = card.get('resistances') or []
    types = card.get('types') or []
    dex_ids = card.get('dexId') or []
    description = card.get('description') or card.get('effect') or ''

    return {
        'card_id': f"jp{card.get('id', '')}",
        'image_file': tcgdex_image_url(card.get('image', '')),
        'card_type': category,
        'name': card.get('name', '') or '',
        'sub_type': sub_type,
        'hp': int(card.get('hp') or 0),
        'element_type': types[0] if types else '',
        'weakness_type': weaknesses[0].get('type', '') if weaknesses else '',
        'weakness_value': weaknesses[0].get('value', '') if weaknesses else '',
        'resistance_type': resistances[0].get('type', '') if resistances else '',
        'resistance_value': resistances[0].get('value', '') if resistances else '',
        'retreat_cost': int(card.get('retreat') or 0),
        'skills_json': json.dumps(skills, ensure_ascii=False),
        'skills': skills,
        'rarity': card.get('rarity', '') or '',
        'processing_status': 0,
        'chinese_name': None,
        'evolution_stage': sub_type,
        'evolves_from': card.get('evolveFrom', '') or '',
        'set_code': set_info.get('id', '') or '',
        'set_number': str(card.get('localId', '') or ''),
        'set_name': set_info.get('name', '') or '',
        'regulation_flags': ','.join(regulation_flags),
        'regulation_mark': card.get('regulationMark', '') or '',
        'description': description,
        'flavor_text': card.get('description', '') or '',
        'pokedex_number': str(dex_ids[0]) if dex_ids else '',
        'pokedex_category': '',
        'height': '',
        'weight': '',
    }


def _record_tcgdex_results(cards, locale, jp_row=None):
    """Keep TCGDex out of jp_cards, including on legacy databases."""
    if not cards:
        return
    conn = database.get_db_connection()
    if not conn:
        return
    try:
        if jp_row is not None:
            existing = _db.one(conn, 'SELECT * FROM jp_cards WHERE card_id=%s', jp_row['card_id'])
            if existing:
                jp_row['chinese_name'] = existing.get('chinese_name')

        def record(hub, card):
            identity = record_tcgdex_card_to_hub(conn, card, locale=locale)
            # Both locales use the same raw TCGDex ID. Cache them separately so
            # switchCardVariant can still hydrate a JP-only or TW-only fallback.
            hub.bind_alias('tcgdex', f"{locale}:{card['id']}", **identity, locale=locale,
                           display_name=card.get('name') or '', extra_json=card)

        for card in cards:
            try_hub(conn, record, card)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        print(f'TCGDex recording skipped: {exc}')
    finally:
        conn.close()


def _cached_tcgdex_rows(conn, ids, lang):
    """Read only known TCGDex payloads, never fetch user-supplied batch IDs."""
    if not ids:
        return []
    locale = 'ja' if lang == 'jp' else 'zh-tw'
    keys = [locale + ':' + (str(cid).removeprefix('jp') if lang == 'jp' else str(cid)) for cid in ids]

    def load(hub):
        rows = []
        placeholders = ','.join(['%s'] * len(keys))
        for alias in _db.rows(hub.conn, f"""SELECT extra_json FROM external_card_aliases
                WHERE source='tcgdex' AND external_key IN ({placeholders})""", *keys):
            card = json.loads(alias['extra_json'])
            if lang == 'jp':
                row = tcgdex_card_to_jp_row(card)
            else:
                row = _tcgdex_to_local_card(card)[0]
                row['image_file'] = tcgdex_image_url(card.get('image'))
            row['image_url'] = row['image_file']
            row['language'] = lang
            rows.append(row)
        return rows

    persisted = try_hub(conn, load) or []
    for card in _dex_hits(keys):
        row = tcgdex_card_to_jp_row(card) if lang == 'jp' else _tcgdex_to_local_card(card)[0]
        if row and not any(r['card_id'] == row['card_id'] for r in persisted):
            url = tcgdex_image_url(card.get('image'))
            persisted.append(dict(row, image_file=url, image_url=url, language=lang))
    return persisted


def save_tcgdex_jp_card(card):
    row = tcgdex_card_to_jp_row(card)
    if not card.get('id'):
        return None
    _record_tcgdex_results([card], 'ja', jp_row=row)
    return row


def fetch_tcgdex_card_by_set(lang, set_code, set_number):
    client = get_tcgdex_client()
    clean_set = str(set_code or "").strip()
    if not clean_set:
        return None
    for candidate in set_number_candidates(set_number):
        url = f"{TCGDEX_API_BASE}/{lang}/sets/{clean_set}/{candidate}"
        try:
            data = client._cached_get(url)
        except Exception:
            data = None
        if data:
            return data
    return None

def fetch_variant_by_set(cursor, table_name, set_code, set_number):
    if table_name not in ('cards', 'jp_cards'):
        return None
    candidates = set_number_candidates(set_number)
    if not set_code or not candidates:
        return None
    placeholders = ','.join(['%s'] * len(candidates))
    cursor.execute(
        f"""
        SELECT card_id, name, image_file, set_code, set_number
        FROM {table_name}
        WHERE set_code = %s
          AND (
              set_number = %s
              OR set_number IN ({placeholders})
              OR split_part(COALESCE(set_number, ''), '/', 1) IN ({placeholders})
          )
        ORDER BY CASE WHEN set_number = %s THEN 0 ELSE 1 END,
                 length(COALESCE(set_number, '')) DESC
        LIMIT 1
        """,
        [set_code, str(set_number or ""), *candidates, *candidates, candidates[0]]
    )
    return cursor.fetchone()

# ==========================================
# 靜態檔案與頁面路由
# ==========================================

@main_bp.route('/static/css/<path:filename>')
def serve_css(filename): return send_from_directory(config.CSS_DIR, filename)

@main_bp.route('/static/js/<path:filename>')
def serve_js(filename): return send_from_directory(config.JS_DIR, filename)

@main_bp.route('/static/fonts/<path:filename>')
def serve_fonts(filename): return send_from_directory(config.FONTS_DIR, filename)

@main_bp.route('/images/<path:filename>')
def serve_image(filename): return send_from_directory(config.IMAGE_FOLDER, filename)

@main_bp.route('/images_jp/<path:filename>')
def serve_jp_image(filename): return send_from_directory(config.JP_IMAGE_FOLDER, filename)

@main_bp.route('/favicon.ico')
def favicon(): return send_from_directory(config.PUBLIC_DIR, 'favicon.ico')

@main_bp.route('/')
def index(): return render_template('index.html')

@main_bp.route('/card/<deck_id>')
def view_deck(deck_id): return render_template('index.html')

# ==========================================
# Auth API 接口
# ==========================================

@main_bp.route('/api/auth/register', methods=['POST'])
def register():
    try:
        if not request.is_json:
            return jsonify({'success': False, 'error': 'Invalid Content-Type, expected application/json'}), 400

        data = request.json
        username = data.get('username')
        email = data.get('email')
        password = data.get('password')
        
        if not username or not email or not password:
            return jsonify({'success': False, 'error': '請填寫完整資訊 (帳號、Email、密碼)'}), 400

        ip = security.client_ip()
        if security.is_rate_limited('register', ip):
            return jsonify({'success': False, 'error': '註冊嘗試次數過多，請稍後再試。'}), 429

        # 嘗試建立使用者
        user = User.create(username, password, email)

        # User.create 回傳 None 表示使用者已存在或其他資料庫錯誤
        if not user:
            # 不揭露用戶名/Email 是否存在，避免用戶枚舉
            security.record_failure('register', ip)
            return jsonify({'success': False, 'error': '註冊失敗，請稍後再試。'}), 400
        
        # 發送驗證信
        token = user.get_verification_token()
        success, verify_link = send_verification_email(email, token)
        
        msg = '註冊成功！'
        response_data = {'success': True}

        if success:
            msg += ' 請至信箱收取驗證信以啟用帳號。'
        else:
            if verify_link:
                # 開發模式/發信失敗：驗證連結只寫入伺服器日誌，絕不回傳給呼叫方
                msg += ' (開發模式/發信失敗) 驗證信未發送，請聯繫管理員查看伺服器日誌。'
            else:
                msg += ' 驗證信發送失敗，請聯繫管理員。'

        response_data['message'] = msg
        return jsonify(response_data)
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

@main_bp.route('/verify/<token>')
def verify_email(token):
    try:
        email = User.verify_token(token)
        if not email:
            return "<h1>驗證連結無效或已過期</h1>", 400
        
        if User.verify_user(email):
            return "<h1>驗證成功！您現在可以關閉此頁面並登入了。</h1>"
        else:
            return "<h1>驗證失敗，請稍後再試。</h1>", 500
    except Exception as e:
        print(f"Verify Error: {e}")
        return "<h1>驗證過程發生錯誤</h1>", 500

@main_bp.route('/api/auth/login', methods=['POST'])
def login():
    try:
        data = request.json
        identifier = data.get('username') 
        password = data.get('password')
        
        if not identifier or not password:
            return jsonify({'success': False, 'error': '請輸入帳號/Email與密碼'}), 400

        ip = security.client_ip()
        if security.is_rate_limited('login', ip):
            return jsonify({'success': False, 'error': '登入嘗試次數過多，請稍後再試。'}), 429

        user = User.find_by_username_or_email(identifier)

        if user and user.verify_password(password):
            security.clear_failures('login', ip)
            if not user.is_verified:
                return jsonify({'success': False, 'error': '帳號尚未驗證，請檢查您的 Email。'}), 401

            login_user(user)
            return jsonify({
                'success': True,
                'user': {
                    'id': user.id,
                    'username': user.username,
                    'role': user.role,
                    'is_admin': user.is_admin,  # [新增] 回傳 is_admin
                    'ai_enabled': user.ai_enabled
                }
            })

        security.record_failure('login', ip)
        return jsonify({'success': False, 'error': '帳號或密碼錯誤'}), 401
    except Exception as e:
        print(f"Login Error: {e}")
        return jsonify({'success': False, 'error': '登入失敗，請稍後再試'}), 500

@main_bp.route('/api/auth/logout', methods=['POST'])
@login_required
def logout():
    logout_user()
    return jsonify({'success': True})

@main_bp.route('/api/auth/user')
def get_current_user():
    if current_user.is_authenticated:
        return jsonify({
            'is_authenticated': True,
            'user': {
                'id': current_user.id,
                'username': current_user.username,
                'email': getattr(current_user, 'email', ''),
                'role': current_user.role,
                'is_admin': current_user.is_admin
            }
        })
    return jsonify({'is_authenticated': False})

# ==========================================
# 忘記密碼 API
# ==========================================

@main_bp.route('/api/auth/forgot-password', methods=['POST'])
def forgot_password():
    """發送密碼重設郵件"""
    try:
        data = request.json
        email = data.get('email', '').strip()

        if not email:
            return jsonify({'success': False, 'error': '請輸入 Email'}), 400

        ip = security.client_ip()
        if security.is_rate_limited('forgot', ip):
            return jsonify({'success': False, 'error': '請求次數過多，請稍後再試。'}), 429

        user = User.find_by_email(email)
        if not user:
            # 不揭露用戶是否存在，統一回傳成功訊息
            security.record_failure('forgot', ip)
            return jsonify({'success': True, 'message': '如果此 Email 已註冊，您將會收到重設密碼的郵件。'})

        token = user.get_password_reset_token()
        success, verify_link = send_password_reset_email(email, token)

        if success:
            return jsonify({'success': True, 'message': '重設密碼郵件已發送，請檢查您的信箱。'})
        elif verify_link:
            return jsonify({
                'success': True,
                # 開發模式/發信失敗：重設連結只寫入伺服器日誌，絕不回傳給呼叫方
                'message': '(開發模式) 重設密碼郵件未發送，請聯繫管理員查看伺服器日誌。'
            })
        else:
            return jsonify({'success': False, 'error': '郵件發送失敗，請稍後再試。'}), 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


def send_password_reset_email(user_email, token):
    """發送密碼重設郵件 (與驗證信邏輯相同)"""
    try:
        reset_url = url_for('main.reset_password_page', token=token, _external=True)
        html_content = f"""
        <p>我們收到了您的密碼重設請求。</p>
        <p>請點擊以下連結重設密碼（30 分鐘內有效）：</p>
        <p><a href="{reset_url}">{reset_url}</a></p>
        <br>
        <p>如果這不是您本人的操作，請忽略此郵件。</p>
        """

        is_dev_mode = not config.MAIL_SERVER or (config.MAIL_SERVER == 'smtp.gmail.com' and not config.MAIL_PASSWORD)

        if is_dev_mode:
            print(f"============== DEV MODE (Password Reset) ==============")
            print(f"Reset Link for {user_email}: {reset_url}")
            print(f"========================================================")
            return False, reset_url

        msg = MIMEText(html_content, 'html')
        msg['Subject'] = "Chun Deck Builder - 密碼重設"
        msg['From'] = config.MAIL_DEFAULT_SENDER
        msg['To'] = user_email

        if config.MAIL_PORT == 465:
            with smtplib.SMTP_SSL(config.MAIL_SERVER, config.MAIL_PORT, timeout=10) as server:
                if config.MAIL_PASSWORD:
                    server.login(config.MAIL_USERNAME, config.MAIL_PASSWORD)
                server.send_message(msg)
        else:
            with smtplib.SMTP(config.MAIL_SERVER, config.MAIL_PORT, timeout=10) as server:
                if config.MAIL_USE_TLS:
                    server.starttls()
                if config.MAIL_PASSWORD:
                    server.login(config.MAIL_USERNAME, config.MAIL_PASSWORD)
                server.send_message(msg)

        print(f"Password reset email sent to {user_email}")
        return True, None

    except Exception as e:
        print(f"Failed to send password reset email: {e}")
        if 'reset_url' in locals():
            print(f"============== DEV MODE (Reset Send Failed) ==============")
            print(f"Reset Link: {reset_url}")
            print(f"==========================================================")
            return False, reset_url
        return False, None


@main_bp.route('/reset-password/<token>')
def reset_password_page(token):
    """密碼重設頁面"""
    email = User.verify_password_reset_token(token)
    if not email:
        return "<h1>重設連結無效或已過期（30 分鐘內有效）</h1>", 400
    # 回傳帶有 token 的頁面，前端會自動處理
    return render_template('index.html')


@main_bp.route('/api/auth/reset-password', methods=['POST'])
def reset_password():
    """執行密碼重設"""
    try:
        data = request.json
        token = data.get('token', '')
        new_password = data.get('password', '')

        if not token or not new_password:
            return jsonify({'success': False, 'error': '缺少 token 或新密碼'}), 400

        if len(new_password) < 6:
            return jsonify({'success': False, 'error': '密碼長度至少需要 6 個字元'}), 400

        email = User.verify_password_reset_token(token)
        if not email:
            return jsonify({'success': False, 'error': '重設連結無效或已過期'}), 400

        if User.reset_password(email, new_password):
            return jsonify({'success': True, 'message': '密碼重設成功！請使用新密碼登入。'})
        else:
            return jsonify({'success': False, 'error': '密碼重設失敗，請稍後再試。'}), 500

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

# ==========================================
# API 接口 (保持不變)
# ==========================================

@main_bp.route('/api/ai/chat', methods=['POST'])
@ai_access_required
def ai_chat():
    try:
        data = request.get_json(silent=True) or {}
        messages = data.get('messages') or []
        context = data.get('context') or {}
        if not isinstance(messages, list) or not messages:
            return jsonify({
                'success': False,
                'error': 'Missing messages',
                'answer': '',
                'cards': [],
                'meta_references': [],
                'deck_actions': [],
                'deck_diff': {},
                'tool_trace': [],
                'tool_results': [],
            }), 400
            return jsonify({'success': False, 'error': '缺少 messages', 'answer': '', 'tool_results': [], 'cards': []}), 400
        result = run_assistant(messages, context)
        status = 200 if result.get('success') else 400
        error = result.get('error') or ''
        if error.startswith('AI provider returned') or error.startswith('AI request failed'):
            status = 502
        return jsonify(result), status
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': '伺服器內部錯誤，請稍後再試',
            'answer': '',
            'cards': [],
            'meta_references': [],
            'deck_actions': [],
            'deck_diff': {},
            'tool_trace': [],
            'tool_results': [],
        }), 500
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試', 'answer': '', 'tool_results': [], 'cards': []}), 500


# ---------------------------------------------------------------------------
# AI job ownership helpers
#
# assistant.start_assistant_job / get_assistant_job gained an optional `user_id`
# so a job is only visible to the user that created it. Until that lands we must
# stay callable: inspect the signature and only pass `user_id` when it is
# actually accepted, instead of guessing or swallowing TypeErrors raised deep
# inside the job runner.
# ---------------------------------------------------------------------------
def _ai_call_accepts_kwarg(func, name: str) -> bool:
    try:
        import inspect
        return name in inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False


def _start_ai_job(messages, context, user_id):
    """Start an AI job, binding it to `user_id` when the backend supports it."""
    if _ai_call_accepts_kwarg(start_assistant_job, 'user_id'):
        return start_assistant_job(messages, context, user_id=str(user_id or ''))
    return start_assistant_job(messages, context)


def _get_ai_job(job_id, user_id):
    """Fetch an AI job scoped to `user_id` when the backend supports ownership."""
    if _ai_call_accepts_kwarg(get_assistant_job, 'user_id'):
        return get_assistant_job(job_id, user_id=str(user_id or ''))
    return get_assistant_job(job_id)


def _fallback_ai_health():
    """Equivalent aggregation used when assistant.assistant_health is absent.

    Performs NO provider call: it only reads local configuration.
    """
    degraded = []
    cfg = {}
    try:
        from services.ai_assistant import client as ai_client
        cfg = ai_client.get_ai_config('chat') or {}
    except Exception as exc:
        degraded.append('AI 設定讀取失敗: %s' % exc)
    configured = bool(cfg.get('api_key') and cfg.get('model'))
    if not configured:
        degraded.append('Chat AI 未設定：請在 AI 設定頁填 API Key 同模型')
    embeddings_configured = False
    try:
        from services.ai_assistant import embeddings as ai_embeddings
        ai_embeddings.get_embedding_config()
        embeddings_configured = True
    except Exception as exc:
        degraded.append(str(exc) or 'Embedding 未設定')
    return {
        'configured': configured,
        'provider': cfg.get('provider') or '',
        'model': cfg.get('model') or '',
        'embeddings': cfg.get('embedding_model') or '',
        'embeddings_configured': embeddings_configured,
        'degraded_reasons': degraded,
    }


@main_bp.route('/api/ai/chat/jobs', methods=['POST'])
@ai_access_required
def ai_chat_job_start():
    try:
        data = request.get_json(silent=True) or {}
        messages = data.get('messages') or []
        context = data.get('context') or {}
        if not isinstance(messages, list) or not messages:
            return jsonify({
                'success': False,
                'error': 'Missing messages',
                'job_id': None,
                'status': 'failed',
            }), 400
        result = _start_ai_job(messages, context if isinstance(context, dict) else {}, current_user.id)
        return jsonify(result), 202
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試', 'job_id': None, 'status': 'failed'}), 500


@main_bp.route('/api/ai/chat/jobs/<job_id>', methods=['GET'])
@ai_access_required
def ai_chat_job_status(job_id):
    result = _get_ai_job(job_id, current_user.id)
    status = 200 if result.get('success') else 404
    return jsonify(result), status


@main_bp.route('/api/ai/health', methods=['GET'])
@ai_access_required
def ai_health():
    """Aggregated AI configuration health. Never raises, never calls a provider."""
    try:
        from services.ai_assistant import assistant as ai_assistant
        health_fn = getattr(ai_assistant, 'assistant_health', None)
        payload = dict(health_fn() or {}) if callable(health_fn) else _fallback_ai_health()
        payload['success'] = True
        return jsonify(payload), 200
    except Exception:
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'configured': False,
            'provider': '',
            'model': '',
            'embeddings': '',
            'embeddings_configured': False,
            'degraded_reasons': ['AI health check failed'],
        }), 200


@main_bp.route('/api/ai/chat/stream', methods=['POST'])
@ai_access_required
def ai_chat_stream():
    """Optional Server-Sent Events chat endpoint.

    Thin wrapper over client.stream_chat_message. Providers without a compatible
    stream (e.g. anthropic) surface a clear `event: error` instead of breaking the
    existing job endpoints.
    """
    from flask import Response, stream_with_context

    def _sse(event: str, payload: dict) -> str:
        return 'event: %s\ndata: %s\n\n' % (event, json.dumps(payload, ensure_ascii=False))

    def _sse_response(event: str, payload: dict, status: int = 200):
        return Response(
            _sse(event, payload),
            status=status,
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    data = request.get_json(silent=True) or {}
    messages = data.get('messages') or []
    if not isinstance(messages, list) or not messages:
        return _sse_response('error', {'success': False, 'error': 'Missing messages'}, 400)

    try:
        from services.ai_assistant import client as ai_client
    except Exception:
        return _sse_response('error', {'success': False, 'error': 'AI client unavailable'}, 501)

    stream_fn = getattr(ai_client, 'stream_chat_message', None)
    if not callable(stream_fn):
        return _sse_response('error', {'success': False, 'error': 'Streaming is not supported by this provider'}, 501)

    def _generate():
        try:
            for delta in stream_fn(messages):
                if delta:
                    yield _sse('delta', {'content': str(delta)})
            yield _sse('done', {'success': True})
        except NotImplementedError as exc:
            yield _sse('error', {'success': False, 'error': str(exc) or 'Streaming is not supported by this provider'})
        except Exception as exc:
            # Controlled config/client errors are surfaced; anything else stays generic
            # so internal exception strings never leak.
            if type(exc).__name__ in ('AIConfigError', 'AIClientError'):
                yield _sse('error', {'success': False, 'error': str(exc)})
            else:
                import traceback
                traceback.print_exc()
                yield _sse('error', {'success': False, 'error': 'AI streaming failed'})

    return Response(
        stream_with_context(_generate()),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )

@main_bp.route('/api/ai/embeddings/status', methods=['GET'])
@admin_required
def ai_embeddings_status():
    from services.ai_assistant.indexer import embedding_status

    result = embedding_status()
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/ai/embeddings/rebuild', methods=['POST'])
@admin_required
def ai_embeddings_rebuild():
    from services.ai_assistant.indexer import start_rebuild_embeddings, validate_rebuild_options

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': '請提供 JSON 物件'}), 400
    try:
        source_type, batch_size, max_items = validate_rebuild_options(
            source_type=data.get('source_type'),
            batch_size=data.get('batch_size', 64),
            max_items=data.get('max_items'),
        )
    except (ValueError, TypeError) as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    success, status = start_rebuild_embeddings(
        source_type=source_type,
        batch_size=batch_size,
        max_items=max_items,
    )
    return jsonify({'success': success, 'status': status}), 202 if success else 409


def _cross_language_filter(conn, query, target):
    """Expand a localized name to same-rule legacy IDs, retaining old pivot SQL on misses."""
    to_tw = target == 'tw'
    source_table = 'jp_cards' if to_tw else 'cards'
    target_table = 'cards' if to_tw else 'jp_cards'
    pattern = '%' + query + '%'

    def siblings(hub):
        key = hub.resolve_to_logical(jp_name=query) if to_tw else hub.resolve_to_logical(tw_name=query)
        column = 'canonical_jp_name' if to_tw else 'canonical_tw_name'
        locale = 'ja' if to_tw else 'zh-tw'
        return [r['legacy_card_id'] for r in _db.rows(conn, f"""
            SELECT p.legacy_card_id FROM card_printings p
            JOIN {target_table} t ON t.card_id=p.legacy_card_id
            WHERE p.region=%s AND p.source_system IN ('official_tw','official_jp','limitless_jp')
              AND (p.logical_card_key=%s OR p.logical_card_key IN (
                  SELECT logical_card_key FROM logical_cards WHERE {column} LIKE %s
                  UNION SELECT logical_card_key FROM external_card_aliases WHERE LOWER(locale)=%s AND display_name LIKE %s
              ))
            ORDER BY p.printing_id LIMIT 50""", target, key, pattern, locale, pattern)]

    ids = try_hub(conn, siblings)
    if ids:
        return ' OR card_id IN (' + ','.join(['%s'] * len(ids)) + ')', ids, True

    clauses, params = [], []
    try:
        with _db.savepoint(conn):
            pairs = _db.rows(conn, f"""SELECT set_code, set_number FROM {source_table}
                WHERE name LIKE %s AND set_code IS NOT NULL AND set_number IS NOT NULL LIMIT 30""", pattern)
            for row in pairs:
                sn = row['set_number']
                candidates = set_number_candidates(sn)
                if candidates:
                    ph = ','.join(['%s'] * len(candidates))
                    clauses.append(f"(set_code = %s AND (set_number = %s OR set_number IN ({ph}) "
                                   f"OR split_part(COALESCE(set_number, ''), '/', 1) IN ({ph})))")
                    params.extend([row['set_code'], str(sn or ''), *candidates, *candidates])
    except Exception:
        return '', [], False
    return (' OR ' + ' OR '.join(clauses) if clauses else ''), params, False


def _matches_search_filters(card, filter_type, filter_element, filter_stage, filter_regulation, standard_marks):
    if filter_type:
        if filter_type in ('Item', 'Pokémon Tool', 'Supporter', 'Stadium'):
            if card.get('card_type') != 'Trainer' or card.get('sub_type') != filter_type:
                return False
        elif card.get('card_type') != filter_type:
            return False
    if filter_element and card.get('element_type') != filter_element:
        return False
    if filter_stage and filter_stage not in str(card.get('sub_type') or ''):
        return False
    if filter_regulation in ('standard', 'expanded'):
        if not standard_marks:
            return False
        mark = card.get('regulation_mark') or ''
        is_std = mark in standard_marks
        if (filter_regulation == 'standard') != is_std:
            return False
    return True


@main_bp.route('/api/search')
def search_cards():
    query_raw = request.args.get('q', '').strip()
    full_payload = request.args.get('full') in ('1', 'true', 'yes')
    # [新增] 過濾參數
    filter_type = request.args.get('type', '') # Pokémon, Trainer, Energy, Item, Tool, Supporter, Stadium
    filter_element = request.args.get('element', '') # Fire, Water...
    filter_stage = request.args.get('stage', '') # Basic, Stage 1, Stage 2
    filter_regulation = request.args.get('regulation', '').strip()

    # 如果沒有搜尋詞也沒有過濾條件，回傳空
    if not query_raw and not filter_type and not filter_element and not filter_stage and filter_regulation not in ('standard', 'expanded'):
        return jsonify([])

    conn = database.get_db_connection()
    if not conn: return jsonify([])
    cursor = conn.cursor()

    # 基礎 SQL。預設搜尋只回列表需要欄位，詳情由 batch/detail API 補取。
    # 排除進化鏈佔位假卡（card_id 以 'placeholder::' 開頭），避免污染搜尋結果。
    # 注意：SQL 以參數化執行，字面 % 必須寫成 %% 否則 psycopg2 會拋 IndexError。
    if full_payload:
        sql = "SELECT * FROM cards WHERE COALESCE(source, 'official') <> 'replaced' AND card_id NOT LIKE 'placeholder::%%'"
    else:
        sql = (
            "SELECT card_id, image_file, card_type, name, sub_type, hp, element_type, "
            "rarity, japanese_name, set_code, set_number, set_name, regulation_mark "
            "FROM cards WHERE COALESCE(source, 'official') <> 'replaced' AND card_id NOT LIKE 'placeholder::%%'"
        )
    params = []

    # 跨語言搜尋：含日文假名時也查 jp_cards，用 set_code+set_number 映射回 cards
    tw_extra_conditions = ""
    tw_extra_params = []
    has_kana = hub_match = False

    # 1. 關鍵字搜尋
    if query_raw:
        has_kana = any(('\u3040' <= ch <= '\u309f') or ('\u30a0' <= ch <= '\u30ff') for ch in query_raw)
        if has_kana:
            tw_extra_conditions, tw_extra_params, hub_match = _cross_language_filter(conn, query_raw, 'tw')

        sql += " AND (name LIKE %s OR REPLACE(REPLACE(name, '<', ''), '>', '') LIKE %s OR image_file LIKE %s OR card_id LIKE %s"
        search_param = '%' + query_raw + '%'
        params.extend([search_param, search_param, search_param, search_param])
        sql += tw_extra_conditions
        params.extend(tw_extra_params)
        sql += ")"

    # 2. 類型過濾 (處理 Trainer 的細分類)
    if filter_type:
        if filter_type in ['Item', 'Pokémon Tool', 'Supporter', 'Stadium']:
            sql += " AND card_type = 'Trainer' AND sub_type = %s"
            params.append(filter_type)
        else:
            # Pokémon, Trainer, Energy
            sql += " AND card_type = %s"
            params.append(filter_type)

    # 3. 屬性過濾
    if filter_element:
        sql += " AND element_type = %s"
        params.append(filter_element)

    # 4. 進化階段過濾
    if filter_stage:
        sql += " AND sub_type LIKE %s"
        params.append(f'%{filter_stage}%')

    # 5. 標準/開放賽季過濾
    standard_marks = []
    if filter_regulation in ('standard', 'expanded'):
        conn2 = database.get_db_connection()
        if conn2:
            try:
                c2 = conn2.cursor()
                c2.execute("SELECT mark FROM regulation_settings WHERE is_standard = TRUE")
                standard_marks = [r['mark'] for r in c2.fetchall()]
                conn2.close()
            except:
                conn2.close()
                standard_marks = ['F', 'G', 'H', 'I', 'J']

            if standard_marks:
                placeholders = ','.join(['%s'] * len(standard_marks))
                if filter_regulation == 'standard':
                    sql += f" AND regulation_mark IN ({placeholders})"
                else:  # expanded
                    sql += f" AND (regulation_mark NOT IN ({placeholders}) OR regulation_mark IS NULL OR regulation_mark = '')"
                params.extend(standard_marks)

    sql += " LIMIT 50"

    cursor.execute(sql, params)
    rows = cursor.fetchall()
    conn.close()

    results = []
    for row in rows:
        if full_payload:
            card_data = card_payload_from_row(row, 'images')
            card_data['language'] = 'tw'
        else:
            card_data = slim_card_payload_from_row(row, 'images', 'tw')
        results.append(card_data)

    # ── TCGDex fallback：本地搜尋結果太少，嘗試用 TCGDex 跨語言搜尋 ──
    if query_raw and len(results) < 3 and has_kana and not hub_match:
        tcgdex_cards = _tcgdex_search_cross_lang(query_raw, 'ja', 'zh-tw')
        # 合併結果（去重：以 card_id 判斷，並重套相同篩選條件）
        existing_ids = {c.get('card_id', '') for c in results}
        for tc in tcgdex_cards:
            if tc.get('card_id', '') not in existing_ids and _matches_search_filters(
                tc, filter_type, filter_element, filter_stage, filter_regulation, standard_marks
            ):
                results.append(tc)
                existing_ids.add(tc.get('card_id', ''))

    return jsonify(results)

@main_bp.route('/api/cards/batch', methods=['POST'])
def get_cards_batch():
    data = request.json
    if not data or 'ids' not in data: return jsonify({'error': 'No ids provided'}), 400
    conn = database.get_db_connection()
    if not conn: return jsonify({'error': 'DB Connection Failed'}), 500
    cursor = conn.cursor()
    results = []
    try:
        ids = data['ids']
        unique_ids = list(set(ids))
        if not unique_ids: return jsonify([])
        placeholders = ','.join(['%s'] * len(unique_ids))
        try:
            sql = f"SELECT * FROM cards WHERE card_id IN ({placeholders})"
            cursor.execute(sql, unique_ids)
            rows = cursor.fetchall()
        except: rows = []
        if not rows:
             try:
                sql = f"SELECT * FROM cards WHERE image_file IN ({placeholders})"
                cursor.execute(sql, unique_ids)
                rows = cursor.fetchall()
             except: pass
        logic_by_id = batch_logic_payloads(cursor, rows)
        for row in rows:
            card_data = card_payload_from_row(row, 'images')
            c_id = card_data.get('card_id') or card_data.get('id')
            c_id_str = str(c_id or "")
            card_data['logic'] = logic_by_id.get(c_id_str) or logic_by_id.get(c_id_str.rsplit('.', 1)[0] if '.' in c_id_str else '')
            results.append(card_data)
        missing = set(unique_ids) - {r['card_id'] for r in results}
        results.extend(_cached_tcgdex_rows(conn, missing, 'tw'))
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally: conn.close()
    return jsonify(results)

# ==========================================
# 日本卡牌 API
# ==========================================

@main_bp.route('/api/jp/search')
def search_jp_cards():
    """搜尋日本卡牌 (jp_cards 表)"""
    query_raw = request.args.get('q', '').strip()
    full_payload = request.args.get('full') in ('1', 'true', 'yes')
    filter_type = request.args.get('type', '')
    filter_element = request.args.get('element', '')
    filter_stage = request.args.get('stage', '')
    filter_regulation = request.args.get('regulation', '').strip()

    if not query_raw and not filter_type and not filter_element and not filter_stage and filter_regulation not in ('standard', 'expanded'):
        return jsonify([])

    conn = database.get_db_connection()
    if not conn: return jsonify([])
    cursor = conn.cursor()

    if full_payload:
        sql = "SELECT * FROM jp_cards WHERE 1=1"
    else:
        sql = (
            "SELECT card_id, image_file, card_type, name, sub_type, hp, element_type, "
            "rarity, chinese_name, set_code, set_number, set_name, regulation_mark "
            "FROM jp_cards WHERE 1=1"
        )
    params = []

    # 跨語言搜尋：含中文時也搜 cards 表，用 set_code+set_number 映射回 jp_cards
    jp_extra_conditions = ""
    jp_extra_params = []
    has_cjk = hub_match = False

    if query_raw:
        has_cjk = any('\u4e00' <= ch <= '\u9fff' or '\u3400' <= ch <= '\u4dbf' for ch in query_raw)
        if has_cjk:
            jp_extra_conditions, jp_extra_params, hub_match = _cross_language_filter(conn, query_raw, 'jp')

        sql += " AND (name LIKE %s OR image_file LIKE %s OR card_id LIKE %s"
        search_param = '%' + query_raw + '%'
        params.extend([search_param, search_param, search_param])
        sql += jp_extra_conditions
        params.extend(jp_extra_params)
        sql += ")"

    if filter_type:
        if filter_type in ['Item', 'Pokémon Tool', 'Supporter', 'Stadium']:
            sql += " AND card_type = 'Trainer' AND sub_type = %s"
            params.append(filter_type)
        else:
            sql += " AND card_type = %s"
            params.append(filter_type)

    if filter_element:
        sql += " AND element_type = %s"
        params.append(filter_element)

    if filter_stage:
        sql += " AND sub_type LIKE %s"
        params.append(f'%{filter_stage}%')

    standard_marks = []
    if filter_regulation in ('standard', 'expanded'):
        conn2 = database.get_db_connection()
        if conn2:
            try:
                c2 = conn2.cursor()
                c2.execute("SELECT mark FROM regulation_settings WHERE is_standard = TRUE")
                standard_marks = [r['mark'] for r in c2.fetchall()]
                conn2.close()
            except:
                conn2.close()
                standard_marks = ['F', 'G', 'H', 'I', 'J']

            if standard_marks:
                placeholders = ','.join(['%s'] * len(standard_marks))
                if filter_regulation == 'standard':
                    sql += f" AND regulation_mark IN ({placeholders})"
                else:
                    sql += f" AND (regulation_mark NOT IN ({placeholders}) OR regulation_mark IS NULL OR regulation_mark = '')"
                params.extend(standard_marks)

    sql += " LIMIT 50"

    cursor.execute(sql, params)
    rows = cursor.fetchall()
    conn.close()

    results = []
    for row in rows:
        if full_payload:
            card_data = card_payload_from_row(row, 'images_jp')
            card_data['language'] = 'jp'
        else:
            card_data = slim_card_payload_from_row(row, 'images_jp', 'jp')
        results.append(card_data)

    # ── TCGDex fallback：本地搜尋結果太少，嘗試用 TCGDex 跨語言搜尋 ──
    if query_raw and len(results) < 3 and has_cjk and not hub_match:
        tcgdex_cards = _tcgdex_search_cross_lang(query_raw, 'zh-tw', 'ja')
        existing_ids = {c.get('card_id', '') for c in results}
        for tc in tcgdex_cards:
            if tc.get('card_id', '') not in existing_ids and _matches_search_filters(
                tc, filter_type, filter_element, filter_stage, filter_regulation, standard_marks
            ):
                tc['language'] = 'jp'
                results.append(tc)
                existing_ids.add(tc.get('card_id', ''))

    return jsonify(results)


@main_bp.route('/api/jp/cards/batch', methods=['POST'])
def get_jp_cards_batch():
    """批次查詢日本卡牌"""
    data = request.json
    if not data or 'ids' not in data:
        return jsonify({'error': 'No ids provided'}), 400
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'error': 'DB Connection Failed'}), 500
    cursor = conn.cursor()
    results = []
    try:
        ids = data['ids']
        unique_ids = list(set(ids))
        if not unique_ids:
            return jsonify([])
        placeholders = ','.join(['%s'] * len(unique_ids))
        try:
            sql = f"SELECT * FROM jp_cards WHERE card_id IN ({placeholders})"
            cursor.execute(sql, unique_ids)
            rows = cursor.fetchall()
        except:
            rows = []
        if not rows:
            try:
                sql = f"SELECT * FROM jp_cards WHERE image_file IN ({placeholders})"
                cursor.execute(sql, unique_ids)
                rows = cursor.fetchall()
            except:
                pass
        for row in rows:
            card_data = card_payload_from_row(row, 'images_jp')
            card_data['language'] = 'jp'
            results.append(card_data)
        missing = set(unique_ids) - {r['card_id'] for r in results}
        results.extend(_cached_tcgdex_rows(conn, missing, 'jp'))
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()
    return jsonify(results)


def _hub_variant_row(conn, source_row, target):
    code, number = source_row['set_code'], source_row['set_number']
    pivot = make_jp_pivot_key(code, number)

    def lookup(hub):
        variants = hub.get_variants_for_card_id(source_row['card_id'])
        if not variants:
            key = hub.resolve_to_logical(set_code=code, set_number=number)
            if key:
                variants = hub.get_printings_for_logical(key, target)
        # Keep the requested art where possible, then prefer official siblings.
        variants.sort(key=lambda p: p['jp_pivot_key'] != pivot)
        ids = []
        if target == 'tw' and pivot:
            # A reviewed/merged-set binding may pin a different art to this JP slot.
            pinned = hub.resolve_to_tw_printing(jp_set_code=code, jp_set_number=number,
                                                 external_source='limitless_jp', external_key=pivot)
            if pinned:
                ids.append(pinned['card_id'])
        for printing in variants:
            cid = printing['legacy_card_id']
            if printing['region'] != target or not cid or cid.startswith('deck:'):
                continue
            if target == 'jp' and printing['source_system'] == 'tcgdex':
                cid = 'jp' + cid.removeprefix('jp')
            if cid not in ids:
                ids.append(cid)
        if not ids:
            return None
        table = 'cards' if target == 'tw' else 'jp_cards'
        ph = ','.join(['%s'] * len(ids))
        rows = {r['card_id']: r for r in _db.rows(conn, f'''SELECT card_id, name, image_file FROM {table}
                                                            WHERE card_id IN ({ph})''', *ids)}
        for cid in ids:
            if cid in rows:
                return rows[cid]
        cached = _cached_tcgdex_rows(conn, ids, target)
        return cached[0] if cached else None

    return try_hub(conn, lookup)


def _hub_all_variants(conn, source_row, src_lang):
    code, number = source_row.get('set_code'), source_row.get('set_number')
    pivot = make_jp_pivot_key(code, number)

    def lookup(hub):
        key = hub.resolve_to_logical(card_id=source_row['card_id'])
        if not key and code and number:
            key = hub.resolve_to_logical(set_code=code, set_number=number)
        if not key:
            return None, []
        printings = hub.get_printings_for_logical(key)
        printings.sort(key=lambda p: (p['region'] != src_lang, p['jp_pivot_key'] != pivot))
        tw_ids, jp_ids, ordered = [], [], []
        for p in printings:
            reg = p['region']
            cid = p['legacy_card_id']
            if reg not in ('tw', 'jp') or not cid or cid.startswith('deck:'):
                continue
            if reg == 'jp' and p['source_system'] == 'tcgdex':
                cid = 'jp' + cid.removeprefix('jp')
            pair = (reg, cid)
            if pair not in ordered:
                ordered.append(pair)
                (tw_ids if reg == 'tw' else jp_ids).append(cid)
        rows_by_key = {}
        cols = 'card_id, name, image_file, set_code, set_number, set_name, rarity, regulation_mark'
        if tw_ids:
            ph = ','.join(['%s'] * len(tw_ids))
            for r in _db.rows(conn, f"""SELECT {cols} FROM cards
                                        WHERE card_id IN ({ph})
                                          AND COALESCE(source, 'official') <> 'replaced'
                                          AND replaced_by IS NULL""", *tw_ids):
                rows_by_key[('tw', r['card_id'])] = r
        if jp_ids:
            ph = ','.join(['%s'] * len(jp_ids))
            for r in _db.rows(conn, f"SELECT {cols} FROM jp_cards WHERE card_id IN ({ph})", *jp_ids):
                rows_by_key[('jp', r['card_id'])] = r
        items = []
        for reg, cid in ordered:
            r = rows_by_key.get((reg, cid))
            if not r:
                cached = _cached_tcgdex_rows(conn, [cid], reg)
                r = cached[0] if cached else None
            if not r:
                continue
            prefix = 'images_jp' if reg == 'jp' else 'images'
            items.append({
                'card_id': r['card_id'],
                'printingId': r['card_id'],
                'language': reg,
                'name': r['name'],
                'image_url': card_image_url_for(r, prefix),
                'set_code': r.get('set_code') or '',
                'set_number': r.get('set_number') or '',
                'set_name': r.get('set_name') or '',
                'rarity': r.get('rarity') or '',
                'regulation_mark': r.get('regulation_mark') or '',
                'logical_card_key': key,
                'same_rules': True,
            })
        return key, items

    res = try_hub(conn, lookup)
    return res if res else (None, [])


@main_bp.route('/api/card/variants/<card_id>')
def get_card_variants(card_id):
    """
    查詢一張卡牌的同規則印刷與跨語言版本（唯讀）。
    支援 ?language=tw|jp 指定來源語言；回傳兼容 { tw, jp } 並於已建立規則身分時附完整 variants[]。
    """
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'error': 'DB Connection Failed'}), 500

    cursor = conn.cursor()
    req_lang = (request.args.get('language') or '').strip().lower()
    include_variants = bool(req_lang or request.args.get('include_variants') in ('1', 'true', 'yes'))
    result = {'tw': None, 'jp': None}
    if include_variants:
        result['logical_card_key'] = None

    try:
        if req_lang in ('tw', 'jp'):
            src_lang = req_lang
            source_table = 'jp_cards' if src_lang == 'jp' else 'cards'
        else:
            source_table = 'jp_cards' if card_id.startswith('jp') else 'cards'
            src_lang = 'jp' if source_table == 'jp_cards' else 'tw'

        cursor.execute(
            f"SELECT * FROM {source_table} WHERE card_id = %s",
            (card_id,)
        )
        source_row = cursor.fetchone()
        if not source_row:
            cached = _cached_tcgdex_rows(conn, [card_id], src_lang)
            source_row = cached[0] if cached else None
        if not source_row:
            conn.close()
            return jsonify(result)

        sc = source_row['set_code']
        sn = source_row['set_number']
        other_lang = 'tw' if src_lang == 'jp' else 'jp'
        other_img_prefix = 'images' if other_lang == 'tw' else 'images_jp'

        rejected_cross = False
        if src_lang == 'jp':
            from services.card_locale_bindings import get_binding, source_key
            decision = get_binding(cursor, source_key('jp', sc, sn))
            if decision and decision['status'] == 'rejected':
                rejected_cross = True

        logical_key, hub_variants = (None, [])
        if include_variants:
            logical_key, hub_variants = _hub_all_variants(conn, source_row, src_lang)
            if rejected_cross:
                hub_variants = [v for v in hub_variants if v['language'] != 'tw']
            result['logical_card_key'] = logical_key

        img_prefix = 'images_jp' if src_lang == 'jp' else 'images'
        result[src_lang] = {
            'card_id': source_row['card_id'],
            'name': source_row['name'],
            'image_url': card_image_url_for(source_row, img_prefix),
        }
        source_entry = {
            **result[src_lang],
            'printingId': source_row['card_id'],
            'language': src_lang,
            'set_code': sc or '',
            'set_number': sn or '',
            'set_name': source_row.get('set_name') or '',
            'rarity': source_row.get('rarity') or '',
            'regulation_mark': source_row.get('regulation_mark') or '',
            'logical_card_key': logical_key,
            'same_rules': True if logical_key else False,
        }

        if rejected_cross:
            if include_variants and logical_key:
                if not any(v['card_id'] == source_entry['card_id'] and v['language'] == src_lang for v in hub_variants):
                    hub_variants.insert(0, source_entry)
                result['variants'] = hub_variants
            conn.close()
            return jsonify(result)

        other_row = _hub_variant_row(conn, source_row, other_lang)
        other_same_rules = bool(other_row and logical_key)
        if not other_row and sc and sn:
            other_table = 'cards' if other_lang == 'tw' else 'jp_cards'
            other_row = fetch_variant_by_set(cursor, other_table, sc, sn)
        # Release the read transaction before HTTP or reading the ephemeral cache.
        conn.close()
        conn = None
        if not other_row and sc and sn:
            if other_lang == 'jp':
                cached = [c for c in _dex_hits() if make_jp_pivot_key((c.get('set') or {}).get('id'), c.get('localId')) == make_jp_pivot_key(sc, sn)]
                card = cached[0] if len(cached) == 1 else find_japanese_card(sc, sn) or fetch_tcgdex_card_by_set('ja', sc, sn)
                if card:
                    _cache_dex([card], 'ja')
                    other_row = tcgdex_card_to_jp_row(card)
            else:
                card = find_chinese_card(sc, sn)
                if card:
                    _cache_dex([card], 'zh-tw')
                    other_row = {'card_id': card.get('id', ''), 'name': card.get('name', ''),
                                 'image_file': tcgdex_image_url(card.get('image'))}
        if other_row:
            result[other_lang] = {
                'card_id': other_row['card_id'],
                'name': other_row['name'],
                'image_url': card_image_url_for(other_row, other_img_prefix),
            }
            if include_variants and logical_key and not any(v['card_id'] == other_row['card_id'] and v['language'] == other_lang for v in hub_variants):
                hub_variants.append({
                    **result[other_lang],
                    'printingId': other_row['card_id'],
                    'language': other_lang,
                    'logical_card_key': logical_key if other_same_rules else None,
                    'same_rules': other_same_rules,
                })

        if include_variants and logical_key:
            if not any(v['card_id'] == source_entry['card_id'] and v['language'] == src_lang for v in hub_variants):
                hub_variants.insert(0, source_entry)
            result['variants'] = hub_variants

        return jsonify(result)

    except Exception as e:
        print(f"Error: {e}")
        if conn:
            conn.close()
        return jsonify({'error': '伺服器內部錯誤，請稍後再試'}), 500


@main_bp.route('/api/card/refresh/<card_id>', methods=['POST'])
@admin_required
@_write_route('cards.refresh_card_detail', 'cards:tw')
def refresh_card_detail(card_id):
    from services.crawler import ledger
    if not re.fullmatch(r'[1-9][0-9]{0,8}', card_id):
        return jsonify({'success': False, 'error': 'Invalid official ID'}), 400
    try:
        with ledger.connection() as conn:
            existing = _db.one(conn, """SELECT set_code,set_name FROM cards WHERE card_id=%s
                AND source='official' AND replaced_by IS NULL AND COALESCE(set_code,'') NOT IN ('','CUSTOM')""", card_id)
        if not existing:
            return jsonify({'success': False, 'error': 'Official printing not found'}), 404
        parsed = crawler.parse_detail_page(card_id)
        if not parsed:
            return jsonify({'success': False, 'error': 'Invalid official page'}), 422
        row = crawler.save_card_with_context(parsed, dict(existing, id=card_id, require_existing=True,
                                                          skip_images=True), returning=True)
        if not isinstance(row, dict) or row.get('card_id') != card_id:
            raise RuntimeError('No confirmed write')
        return jsonify({'success': True, 'card': dict(card_payload_from_row(row, 'images'), language='tw')})
    except Exception as exc:
        ledger.failures('tw', 'refresh', {card_id: exc})
        return jsonify({'success': False, 'error': '無法更新卡牌'}), 500


# ==========================================
# [修改] 新增卡牌 - 需要 Admin 權限
# ==========================================
@main_bp.route('/api/card/add', methods=['POST'])
@admin_required  # [新增] 權限檢查
@_write_route('cards.add_card', 'cards:tw')
def add_card():
    from services.provisional_cards import add_with_image
    from services.crawler.images import MAX_BYTES
    try:
        image = request.files.get('image')
        if not image or not image.filename:
            raise ValueError('Missing image')
        filename = add_with_image(request.form, image.read(MAX_BYTES+1), getattr(current_user, 'username', ''))
        return jsonify({'success': True, 'image_file': filename, 'card_id': request.form['card_id']})
    except (ValueError, TypeError) as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    except Exception:
        logging.exception('Card insert failed')
        return jsonify({'success': False, 'error': '無法新增卡牌'}), 500


@main_bp.route('/api/admin/check_version', methods=['GET'])
@admin_required  # [新增] 權限檢查
def check_version():
    """檢查官網與本地的版本差異（遠端非 200 或解析失敗明確回報 unknown，不誤判為最新）"""
    local_meta = crawler.load_local_meta()
    list_url = crawler.construct_filtered_url(config.DEFAULT_LIST_URL, 1, None, None)

    try:
        response = update_http.request(list_url, session=requests, headers=config.HEADERS, timeout=10)
        if getattr(response, 'status_code', None) != 200:
            return jsonify({
                'success': False,
                'status': 'unknown',
                'error': f'官網回傳異常狀態碼 HTTP {getattr(response, "status_code", "unknown")}',
                'local': local_meta,
                'official': None,
                'needs_update': None,
            }), 502

        soup = BeautifulSoup(response.text, 'html.parser')
        num_tag = soup.find('p', class_='resultNumber')
        num_text = re.sub(r'[^\d]', '', num_tag.get_text(strip=True)) if num_tag else ''
        if not num_text:
            return jsonify({
                'success': False,
                'status': 'unknown',
                'error': '無法從官網頁面解析卡片總數',
                'local': local_meta,
                'official': None,
                'needs_update': None,
            }), 502

        official_count = int(num_text)
        official_pages = 0
        page_tag = soup.find('p', class_='resultTotalPages')
        if page_tag:
            txt = re.sub(r',', '', page_tag.get_text(strip=True))
            m = re.search(r'(\d+)', txt)
            if m:
                official_pages = int(m.group(1))
    except Exception as e:
        print(f"Version check error: {e}")
        return jsonify({
            'success': False,
            'status': 'unknown',
            'error': '無法連線至官網檢查版本',
            'local': local_meta,
            'official': None,
            'needs_update': None,
        }), 502

    return jsonify({
        'success': True,
        'status': 'ok',
        'local': local_meta,
        'official': {
            'total_cards': official_count,
            'total_pages': official_pages
        },
        'needs_update': official_count > local_meta.get('total_cards', 0)
    })

@main_bp.route('/api/crawler/start', methods=['POST'])
@admin_required
@_job_errors
def start_update():
    data = _payload()
    codes = _codes(data.get('target_expansion_codes', []))
    regs = data.get('target_regulations', [1, 2])
    if not isinstance(regs, list) or not 1 <= len(regs) <= 2:
        raise ValueError('Invalid regulations')
    regs = [jobs.integer(v, 'regulation', 1, 2) for v in regs]
    for key in ('custom_url', 'custom_set_code', 'custom_set_name'):
        if data.get(key) is not None and not isinstance(data[key], str):
            raise ValueError('Invalid ' + key)
    url = (data.get('custom_url') or '').strip()
    if url and codes:
        raise ValueError('自定義 URL 與擴充包清單不可同時指定')
    if url:
        ok, err = validate_crawler_url(url)
        if not ok:
            raise ValueError(f'不允許的自定義 URL：{err}')
    elif not codes:
        raise ValueError('請選擇擴充包或指定 URL')

    def work():
        return crawler.run_update_process(codes, regs, _parse_bool_flag(data.get('update_japanese')),
            _parse_bool_flag(data.get('skip_images'), default=True), custom_url=url or None,
            custom_set_code=data.get('custom_set_code'), custom_set_name=data.get('custom_set_name'))
    return _accepted(jobs.run('cards.tw', 'cards:tw', work, params=data, background=True, **_claim()), crawler=True)


from services.crawler import jp_crawler


@main_bp.route('/api/jp/crawler/status')
@admin_required
def jp_crawler_status():
    """取得 JP 爬蟲狀態"""
    return jsonify(jobs.progress(jp_crawler.JP_UPDATE_STATE, 'cards.jp', 'card_db'))


@main_bp.route('/api/jp/crawler/expansions')
@admin_required
@_job_errors
def jp_expansion_list():
    return jsonify(jp_crawler.fetch_jp_expansion_meta(persist=False))


@main_bp.route('/api/jp/crawler/start', methods=['POST'])
@admin_required
@_job_errors
def start_jp_update():
    data = _payload()
    workers, delay = _crawl_limits(data, 30)
    if set(data).difference(('mode','expansions','targets','workers','delay','start_id','end_id','skip_images')):
        raise ValueError('Unknown JP plan field')
    fields = set(data) & {'targets','expansions'}
    limits = set(data) & {'start_id','end_id'}
    mode = data.get('mode', 'sets' if fields else 'range')
    plan = dict(mode=mode, workers=workers, delay=delay, skip_images=_parse_bool_flag(data.get('skip_images')))
    if mode == 'sets' and len(fields) == 1 and not limits:
        codes = _codes(data[fields.pop()])
        if not codes or any(not re.fullmatch(r'[A-Za-z0-9_-]+', c) for c in codes):
            raise ValueError('Missing/invalid JP sets')
        plan['expansions'] = codes
    elif mode == 'range' and not fields and len(limits) == 2:
        start = jobs.integer(data['start_id'], 'start_id', 1, 999999)
        plan.update(start_id=start, end_id=jobs.integer(data['end_id'], 'end_id', start, min(999999, start+99999)))
    else:
        raise ValueError('Specify either JP sets or a bounded range')

    def work():
        if mode == 'sets':
            return jp_crawler.crawl_by_expansions(codes, workers, plan['skip_images'], delay)
        return jp_crawler.crawl_card_range(start, plan['end_id'], workers, plan['skip_images'], delay)
    return _planned('cards.jp', plan, work)


def _crawl_limits(data, default):
    workers = jobs.integer(data.get('workers', default), 'workers')
    delay = float(data.get('delay', .3))
    if not math.isfinite(delay) or not 0 <= delay <= 30 or isinstance(data.get('delay'), bool):
        raise ValueError('Invalid delay')
    return workers, delay


def _planned(pipeline, plan, work):
    run = jobs.run(pipeline, 'cards:jp', work, params=plan, background=True, **_claim())
    return jsonify({'success': True, 'status': 'success', 'job_status': 'queued', 'run_id': run,
                    'msg': '更新任務已啟動', 'plan': plan}), 202


@main_bp.route('/api/admin/cards/repair', methods=['POST'])
@admin_required
@_job_errors
def repair_cards():
    from services.card_identity import hooks
    data = _payload()
    mode = data.get('mode')
    scope = 'cards:tw'
    if mode == 'postprocess':
        work = hooks.reconcile
    elif mode == 'ptcgsp':
        work = crawler.supplement_japanese
    elif mode == 'ids' and isinstance(data.get('ids'), list) and 0 < len(data['ids']) <= 500:
        ids = [jobs.integer(v, 'card_id', 1, 999999) for v in data['ids']]
        skip = _parse_bool_flag(data.get('skip_images', True))
        if data.get('source') == 'jp':
            scope = 'cards:jp'
            def work():
                return jp_crawler.repair_ids(ids, skip_images=skip)
        elif data.get('source') == 'tw':
            codes = _codes([data.get('set_code')])
            def work():
                return crawler.run_update_process(codes, skip_images=skip, repair_ids=ids, update_japanese=False)
        else:
            raise ValueError('Invalid source')
    else:
        raise ValueError('Invalid repair plan')
    return _accepted(jobs.run('cards.repair', scope, work, params=data, background=True, **_claim()))


from services.crawler import limitless_jp_crawler as ljp


@main_bp.route('/api/limitless-jp/test', methods=['POST'])
@admin_required
def limitless_jp_test():
    """測試單卡解析"""
    data = request.json or {}
    set_code = data.get('set_code', 'SV8').strip().upper()
    number = data.get('number', '1')
    html = ljp._fetch(ljp.JP_CARD_URL_TPL.format(set_code=set_code, number=number))
    if not html:
        return jsonify({"status": "error", "msg": "404 或連線失敗"})
    card = ljp.parse_jp_card(html, set_code, str(number))
    if card:
        return jsonify({"status": "success", "card": {
            "name": card["name"],
            "card_type": card["card_type"],
            "sub_type": card["sub_type"],
            "hp": card["hp"],
            "element_type": card["element_type"],
            "weakness_type": card["weakness_type"],
            "weakness_value": card["weakness_value"],
            "resistance_type": card["resistance_type"],
            "resistance_value": card["resistance_value"],
            "retreat_cost": card["retreat_cost"],
            "rarity": card.get("rarity", ""),
            "regulation_mark": card.get("regulation_mark", ""),
            "set_name": card.get("set_name", ""),
            "set_code": card.get("set_code", ""),
            "set_number": card.get("set_number", ""),
            "artist": card.get("artist", ""),
            "skills": card.get("skills", []),
            "description": card.get("description", ""),
            "en_prints": card.get("en_prints", []),
        }})
    return jsonify({"status": "error", "msg": "解析失敗"})


@main_bp.route('/api/limitless-jp/sets', methods=['GET'])
def limitless_jp_sets():
    """取得所有日版系列列表"""
    sets = ljp.fetch_jp_sets()
    return jsonify({"status": "success", "count": len(sets), "sets": sets})


@main_bp.route('/api/limitless-jp/start', methods=['POST'])
@admin_required
@_job_errors
def limitless_jp_start():
    data = _payload()
    workers, delay = _crawl_limits(data, 5)
    fields = set(data).difference(('mode','workers','delay'))
    mode = data.get('mode', 'all' if data.get('target') == 'all' else 'sets')
    plan = dict(mode=mode, workers=workers, delay=delay)
    if mode == 'all' and (not fields or fields == {'target'} and data['target'] == 'all'):
        return _planned('cards.limitless_jp', plan, lambda: ljp.crawl_all(workers, delay))
    if mode != 'sets':
        raise ValueError('Invalid or mixed LJP modes')
    if 'targets' in fields and fields <= {'targets','card_counts'}:
        codes, counts = _codes(data['targets']), data.get('card_counts', {})
    elif 'target' in fields and fields <= {'target','card_count'}:
        codes = _codes([data['target']])
        counts = {codes[0]: data['card_count']} if 'card_count' in fields else {}
    else:
        raise ValueError('Specify LJP targets')
    if not codes or not isinstance(counts, dict) or set(counts).difference(codes):
        raise ValueError('Invalid card_counts or targets')
    sets = []
    for item in codes:
        code, sep, number = item.partition(':')
        if (not re.fullmatch('[A-Za-z0-9_-]+', code) or code.lower() == 'all' or (sep and item in counts)
                or any(s['code'] == code.upper() for s in sets)):
            raise ValueError('Invalid or duplicate set')
        count = number if sep else counts.get(item)
        sets.append({'code': code.upper(), 'card_count': jobs.integer(count,'card_count',1,5000) if count is not None else None})
    plan['sets'] = sets
    return _planned('cards.limitless_jp', plan, lambda: ljp.crawl_sets(sets, workers, delay))


@main_bp.route('/api/limitless-jp/status', methods=['GET'])
@admin_required
def limitless_jp_status():
    """取得 Limitless JP 爬蟲進度"""
    status = jobs.progress(ljp.UPDATE_STATE, 'cards.limitless_jp')
    status['is_running'] = status['running']
    return jsonify(status)


# ==========================================
# [新增] 賽季設定 API - 需要 Admin 權限
# ==========================================

def _read_regulation_settings_payload():
    """唯讀取得賽季設定（哪些字母為標準賽季）"""
    try:
        conn = database.get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT mark, is_standard FROM regulation_settings ORDER BY mark")
        rows = cursor.fetchall()
        conn.close()

        all_marks = []
        standard_marks = []
        for r in rows:
            all_marks.append({'mark': r['mark'], 'is_standard': r['is_standard']})
            if r['is_standard']:
                standard_marks.append(r['mark'])

        return {
            'success': True,
            'marks': all_marks,
            'standard_marks': standard_marks
        }
    except Exception as e:
        print(f"Error: {e}")
        return {
            'success': True,
            'marks': [],
            'standard_marks': ['F', 'G', 'H', 'I', 'J']
        }


@main_bp.route('/api/regulation-settings', methods=['GET'])
def get_public_regulation_settings():
    """公開唯讀賽季設定，供搜尋篩選與前端規則提示使用"""
    return jsonify(_read_regulation_settings_payload())


@main_bp.route('/api/admin/regulation-settings', methods=['GET'])
@admin_required
def get_regulation_settings():
    """取得賽季設定（哪些字母為標準賽季）"""
    return jsonify(_read_regulation_settings_payload())


@main_bp.route('/api/admin/regulation-settings', methods=['PUT'])
@admin_required
def update_regulation_settings():
    """更新賽季設定，同步更新 DB 版本戳、卡牌賽季標記並清除退環境卡的 embedding（P1-19）"""
    raw = request.get_json(silent=True) if callable(getattr(request, 'get_json', None)) else None
    req_json = getattr(request, 'json', None)
    data = raw if (isinstance(raw, dict) and ('standard_marks' in raw or not isinstance(req_json, dict))) else req_json
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': '請提供 JSON 物件'}), 400
    raw_marks = data.get('standard_marks')
    if not isinstance(raw_marks, list) or not raw_marks:
        return jsonify({'success': False, 'error': 'standard_marks 必須為非空陣列（至少包含一個有效賽季字母 A-Z）'}), 400
    valid_marks = []
    for item in raw_marks:
        if not isinstance(item, str):
            return jsonify({'success': False, 'error': 'standard_marks 只能包含英文字母 A-Z'}), 400
        mark = item.strip().upper()
        if len(mark) != 1 or mark not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
            return jsonify({'success': False, 'error': f'無效的賽季標記: {item}'}), 400
        if mark not in valid_marks:
            valid_marks.append(mark)
    valid_marks.sort()

    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫連線失敗'}), 503
    try:
        cursor = conn.cursor()
        for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
            is_std = letter in valid_marks
            cursor.execute(
                """INSERT INTO regulation_settings (mark, is_standard)
                   VALUES (%s, %s)
                   ON CONFLICT (mark) DO UPDATE SET is_standard = EXCLUDED.is_standard""",
                (letter, is_std)
            )

        is_pg = isinstance(getattr(conn, 'server_version', None), int)
        reg_version = None
        rotated_embeddings_deleted = 0
        if is_pg:
            with _db.savepoint(conn):
                if _db.has_table(conn, 'regulation_state'):
                    cursor.execute(
                        """
                        INSERT INTO regulation_state (id, version, updated_at)
                        VALUES (1, 1, CURRENT_TIMESTAMP)
                        ON CONFLICT (id) DO UPDATE SET
                            version = regulation_state.version + 1,
                            updated_at = CURRENT_TIMESTAMP
                        RETURNING version
                        """
                    )
                    vrow = cursor.fetchone()
                    if vrow:
                        reg_version = int(vrow['version'] if isinstance(vrow, dict) else vrow[0])

            # Sync cards & jp_cards regulation_flags when columns exist.
            for tbl in ('cards', 'jp_cards'):
                with _db.savepoint(conn):
                    cols = _db.columns(conn, tbl)
                    if 'regulation_flags' in cols and 'regulation_mark' in cols:
                        cursor.execute(
                            f"""
                            UPDATE {tbl}
                            SET regulation_flags = CASE
                                WHEN UPPER(TRIM(COALESCE(regulation_mark, ''))) = ANY(%s) THEN 'Standard'
                                ELSE 'Expanded'
                            END
                            WHERE COALESCE(regulation_mark, '') <> ''
                            """,
                            (valid_marks,),
                        )

            # Invalidate rotated-out card embeddings & reset card embedding cursors.
            with _db.savepoint(conn):
                if _db.has_table(conn, 'ai_embeddings'):
                    cursor.execute(
                        """
                        DELETE FROM ai_embeddings
                        WHERE source_type = 'card' AND language = 'tw'
                          AND source_id IN (
                              SELECT card_id FROM cards
                              WHERE UPPER(TRIM(COALESCE(regulation_mark, ''))) <> ALL(%s)
                                AND UPPER(TRIM(COALESCE(card_type, ''))) NOT IN ('BASIC ENERGY', '基本能量')
                          )
                        """,
                        (valid_marks,),
                    )
                    rotated_embeddings_deleted += max(0, cursor.rowcount or 0)
                    cursor.execute(
                        """
                        DELETE FROM ai_embeddings
                        WHERE source_type = 'card' AND language = 'jp'
                          AND source_id IN (
                              SELECT card_id FROM jp_cards
                              WHERE UPPER(TRIM(COALESCE(regulation_mark, ''))) <> ALL(%s)
                          )
                        """,
                        (valid_marks,),
                    )
                    rotated_embeddings_deleted += max(0, cursor.rowcount or 0)
            with _db.savepoint(conn):
                if _db.has_table(conn, 'ai_embedding_cursors'):
                    cursor.execute(
                        """
                        UPDATE ai_embedding_cursors
                        SET last_key = '', completed_at = NULL, updated_at = CURRENT_TIMESTAMP
                        WHERE source_key IN ('cards_tw', 'cards_jp')
                        """
                    )

        conn.commit()
        invalidate_standard_marks()
        return jsonify({
            'success': True,
            'message': '賽季設定已更新',
            'standard_marks': valid_marks,
            'regulation_version': reg_version,
            'rotated_embeddings_deleted': rotated_embeddings_deleted,
        })
    except Exception as e:
        print(f"Update regulation settings error: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()


def _expansion_snapshot():
    conn = database.get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""SELECT set_code, set_name, series, MAX(checked_at) OVER () AS synced
            FROM expansion_sets ORDER BY COALESCE(sort_order,999999),last_updated DESC,set_code""")
        rows = cursor.fetchall()
        return rows, rows[0]['synced'] if rows else None
    finally:
        if conn:
            conn.close()


def _refresh_tw():
    expansions = crawler.fetch_expansion_meta()
    if not expansions or getattr(expansions, 'errors', None):
        raise RuntimeError('Incomplete TW expansion metadata')
    return jobs.result(updated=len(expansions))


@main_bp.route('/api/crawler/expansions', methods=['GET'])
@admin_required
@_job_errors
def get_expansions():
    rows, synced = _expansion_snapshot()  # released before claiming or fetching
    force = _parse_bool_flag(request.args.get('force_sync'))
    ttl = config.EXPANSION_META_RESYNC_INTERVAL_SECONDS
    stale = not synced or (datetime.now(timezone.utc).replace(tzinfo=None) - synced).total_seconds() >= ttl
    refresh = None
    if force or not rows or stale:
        async_refresh = bool(rows) and not force
        try:
            refresh = jobs.run('cards.expansions', 'cards:tw', _refresh_tw, background=async_refresh,
                               timeout=25, params={'force': force}, **_claim())
        except jobs.Conflict:
            if not async_refresh:
                raise
        if not async_refresh:
            if not refresh['success']:
                return jsonify({'success': False, 'error': '無法同步系列', 'run_id': refresh['run_id']}), 503
            rows, synced = _expansion_snapshot()
    flat, groups = [], {}
    for row in rows:
        series = row.get('series') or '其他'
        item = {'code': row['set_code'], 'name': row['set_name']}
        groups.setdefault(series, []).append(item)
        flat.append(dict(item, series=series))
    return jsonify({'success': True, 'expansions': flat,
                    'grouped': [{'series': k, 'expansions': v} for k, v in groups.items()],
                    'last_synced': synced.isoformat() if synced else None,
                    'run_id': refresh.get('run_id') if isinstance(refresh, dict) else refresh})


@main_bp.route('/api/crawler/status', methods=['GET'])
@admin_required  # [新增] 權限檢查
def get_update_status():
    """獲取當前更新狀態"""
    return jsonify(jobs.progress(crawler.UPDATE_STATE, 'cards.tw', 'card_db'))


@main_bp.route('/api/crawler/expansions/sync', methods=['POST'])
@admin_required
@_job_errors
def sync_expansions_now():
    from services.card_db_auto_update import sync_expansion_meta

    def work():
        tw, jp = sync_expansion_meta()
        return jobs.result(updated=tw + jp, message=f'已同步 TW={tw} / JP={jp} 個擴充包',
                           stats={'tw': tw, 'jp': jp, 'errors': []})
    result = jobs.run('cards.expansion_sync', 'cards:all', work, timeout=90, **_claim())
    return jsonify(result), 200 if result['success'] else 502


@main_bp.route('/api/admin/deck-mapping/start', methods=['POST'])
@admin_required
@_job_errors
def start_deck_mapping():
    from services.deck_importer.card_mapping import run_mapping
    return _accepted(run_mapping(_payload().get('bot_count', 5), **_claim()))


@main_bp.route('/api/admin/deck-mapping/status', methods=['GET'])
@admin_required
def get_deck_mapping_status():
    """查詢卡牌對照表更新進度"""
    from services.deck_importer.card_mapping import get_mapping_status
    return jsonify({
        'success': True,
        'status': jobs.progress(get_mapping_status(), 'jp_decks.mapping')
    })


@main_bp.route('/api/admin/deck-mapping/stats', methods=['GET'])
@admin_required
def get_deck_mapping_stats():
    """查詢對照表與牌組資料庫統計"""
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫錯誤'}), 500
    try:
        cursor = conn.cursor()
        # id_mapping 統計
        cursor.execute("SELECT COUNT(*) as total FROM id_mapping")
        mapping_total = cursor.fetchone()["total"]
        cursor.execute("SELECT COUNT(*) as total FROM id_mapping WHERE confidence = 'HIGH'")
        mapping_high = cursor.fetchone()["total"]
        # imported_decks 統計
        cursor.execute("SELECT COUNT(*) as total FROM imported_decks")
        decks_total = cursor.fetchone()["total"]
        cursor.execute("SELECT COUNT(*) as total FROM imported_decks WHERE card_list IS NOT NULL AND card_list != '[]'")
        decks_with_cards = cursor.fetchone()["total"]
        cursor.execute("SELECT MAX(deck_date) as latest FROM imported_decks")
        latest_date = cursor.fetchone()["latest"] or "無"
        # cards 表統計
        cursor.execute("SELECT COUNT(*) as total FROM cards")
        cards_total = cursor.fetchone()["total"]
        conn.close()
        return jsonify({
            'success': True,
            'stats': {
                'mapping_total': mapping_total,
                'mapping_high': mapping_high,
                'decks_total': decks_total,
                'decks_with_cards': decks_with_cards,
                'latest_deck_date': latest_date,
                'cards_total': cards_total
            }
        })
    except Exception as e:
        print(f"Error: {e}")
        conn.close()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


# ==========================================
# [新增] 效果角色標籤管理 API（LLM 提取 → pending → 人工審核）
# ==========================================

@main_bp.route('/api/admin/card-roles/label', methods=['POST'])
@admin_required
def start_card_role_labeling():
    """啟動效果角色標籤批次標註（背景執行緒，TW cards 表）"""
    from services.card_roles import tagger
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': '請提供 JSON 物件'}), 400
    raw_limit = data.get('limit')
    raw_workers = data.get('worker_count', 1)
    source = str(data.get('source') or 'cards').strip()
    if source not in ('cards',):
        return jsonify({'success': False, 'error': 'Invalid source'}), 400
    try:
        limit = jobs.integer(raw_limit, 'limit', 1, 5000) if raw_limit not in (None, '') else None
        worker_count = jobs.integer(raw_workers, 'worker_count', 1, 4)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    success, message = tagger.label_cards(
        limit=limit,
        worker_count=worker_count,
        source=source,
    )
    return jsonify({'success': success, 'message': message, 'status': tagger.get_status()}), (202 if success else 409)


@main_bp.route('/api/admin/card-roles/status', methods=['GET'])
@admin_required
def get_card_role_status():
    """查詢標註進度 + 佇列統計（DB 失敗時回報錯誤，不偽裝成全 0）"""
    from services.card_roles import tagger
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫連線失敗', 'status': tagger.get_status(), 'queue': None}), 503
    queue_stats = {'pending': 0, 'approved': 0, 'rejected': 0}
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT status, COUNT(*) AS count FROM card_role_tags GROUP BY status")
        for row in cursor.fetchall():
            queue_stats[str(row['status'])] = int(row['count'])
        return jsonify({'success': True, 'status': tagger.get_status(), 'queue': queue_stats})
    except Exception as e:
        print(f"Card role status error: {e}")
        return jsonify({'success': False, 'error': '無法查詢角色標籤佇列狀態', 'status': tagger.get_status(), 'queue': None}), 500
    finally:
        conn.close()


@main_bp.route('/api/admin/card-roles/list', methods=['GET'])
@admin_required
def list_card_roles():
    """標註列表（join cards 顯示 TW/JP 卡名與卡文，供 evidence 高亮）"""
    from services.card_roles import tagger
    status = (request.args.get('status') or '').strip() or None
    if status == 'all':
        status = None
    role = (request.args.get('role') or '').strip() or None
    page = max(1, int(request.args.get('page', 1)))
    page_size = min(100, max(1, int(request.args.get('page_size', 20))))

    where = []
    params: list = []
    if status:
        where.append("t.status = %s")
        params.append(status)
    if role:
        where.append("t.role = %s")
        params.append(role)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫錯誤'}), 500
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT COUNT(*) AS total FROM card_role_tags t {where_sql}", params)
        total = int(cursor.fetchone()['total'])
        cursor.execute(
            f"""
            SELECT t.id, t.card_id, t.role, t.params, t.evidence_span, t.confidence, t.status,
                   t.validation_errors, t.created_at, t.reviewed_at,
                   c.name AS tw_name, c.japanese_name, c.card_type, c.sub_type,
                   c.set_code, c.set_number, c.image_file, c.description, c.skills_json
            FROM card_role_tags t
            LEFT JOIN cards c ON c.card_id = t.card_id
            {where_sql}
            ORDER BY t.id DESC
            LIMIT %s OFFSET %s
            """,
            params + [page_size, (page - 1) * page_size],
        )
        tags = []
        for row in cursor.fetchall():
            params_json = row.get('params') or {}
            if isinstance(params_json, str):
                try:
                    params_json = json.loads(params_json)
                except Exception:
                    params_json = {}
            errors = row.get('validation_errors') or []
            if isinstance(errors, str):
                try:
                    errors = json.loads(errors)
                except Exception:
                    errors = []
            tags.append({
                'id': row['id'],
                'card_id': row['card_id'],
                'role': row['role'],
                'params': params_json,
                'evidence_span': row['evidence_span'],
                'confidence': round(float(row.get('confidence') or 0), 3),
                'status': row['status'],
                'validation_errors': errors,
                'created_at': str(row['created_at']) if row.get('created_at') else None,
                'reviewed_at': str(row['reviewed_at']) if row.get('reviewed_at') else None,
                'tw_name': row.get('tw_name'),
                'japanese_name': row.get('japanese_name'),
                'card_type': row.get('card_type'),
                'sub_type': row.get('sub_type'),
                'set_code': row.get('set_code'),
                'set_number': row.get('set_number'),
                'image_file': row.get('image_file'),
                'card_text': tagger.build_tw_card_text({
                    'description': row.get('description'),
                    'skills_json': row.get('skills_json'),
                }),
            })
        return jsonify({'success': True, 'tags': tags, 'total': total, 'page': page, 'page_size': page_size})
    except Exception as e:
        print(f"Card role list error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()


@main_bp.route('/api/admin/card-roles/review', methods=['POST'])
@admin_required
def review_card_roles():
    """批准/拒絕標註（支援批量）"""
    data = request.json or {}
    ids = data.get('ids') or []
    action = str(data.get('action') or '')
    if action not in ('approve', 'reject'):
        return jsonify({'success': False, 'error': 'action 必須是 approve 或 reject'}), 400
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'ids 必須是整數陣列'}), 400
    if not ids:
        return jsonify({'success': False, 'error': 'ids 不能為空'}), 400

    status = 'approved' if action == 'approve' else 'rejected'
    reviewer = getattr(current_user, 'username', '') or 'admin'
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫錯誤'}), 500
    try:
        cursor = conn.cursor()
        if 'reviewed_by' in _db.columns(conn, 'card_role_tags'):
            cursor.execute(
                """
                UPDATE card_role_tags
                SET status = %s, reviewed_at = CURRENT_TIMESTAMP, reviewed_by = %s
                WHERE id = ANY(%s) AND status = 'pending'
                """,
                (status, reviewer, ids),
            )
        else:
            cursor.execute(
                """
                UPDATE card_role_tags
                SET status = %s, reviewed_at = CURRENT_TIMESTAMP
                WHERE id = ANY(%s) AND status = 'pending'
                """,
                (status, ids),
            )
        conn.commit()
        return jsonify({'success': True, 'updated': cursor.rowcount})
    except Exception as e:
        print(f"Error: {e}")
        conn.rollback()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()


@main_bp.route('/api/admin/card-roles/clear', methods=['POST'])
@admin_required
@_write_route('admin.clear_roles', 'admin:clear')
def clear_card_roles():
    """清空指定狀態的佇列（pending/rejected），保留人工 approved 並預設將受影響卡重新排入重標"""
    from services.card_roles import tagger
    data = request.get_json(silent=True) or {}
    status = str(data.get('status') or '')
    if status not in ('pending', 'rejected'):
        return jsonify({'success': False, 'error': 'status 必須是 pending 或 rejected'}), 400
    requeue = _parse_bool_flag(data.get('requeue', True), default=True)
    try:
        result = tagger.clear_queue(status, requeue=requeue)
        return jsonify({
            'success': True,
            'deleted': result['deleted'],
            'requeued': result['requeued'],
            'affected_cards': result['affected_cards'],
            'preserved_approved': True,
        })
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


# ==========================================
# [新增] 牌組更新 API（每日 + 完整）
# ==========================================

@main_bp.route('/api/admin/deck-update/daily', methods=['POST'])
@admin_required
@_job_errors
def start_daily_update():
    from services.deck_importer.deck_updater import start_shop
    data = _payload()
    pages = None if config.JP_DECK_AUTHORIZED_PAGINATION else {'DJ': 1, 'DE': 1}
    return _accepted(start_shop('daily', data.get('bot_count', 3), pages_per_source=pages, **_claim()))


@main_bp.route('/api/admin/deck-update/full', methods=['POST'])
@admin_required
@_job_errors
def start_full_update():
    from services.deck_importer.deck_updater import start_shop
    data = _payload()
    workers = jobs.integer(data.get('bot_count', 5), 'bot_count', 1, 16)
    if not config.JP_DECK_AUTHORIZED_PAGINATION:
        holder = jobs.coordinator().active('decks:shop')
        if holder:
            raise jobs.Conflict(holder)
        raise ValueError('未啟用來源分頁授權，請改用每日更新或補漏。')
    return _accepted(start_shop('full', workers, **_claim()))


@main_bp.route('/api/admin/deck-update/status', methods=['GET'])
@admin_required
def get_deck_update_status():
    """查詢牌組更新進度"""
    from services.deck_importer.deck_updater import get_update_status
    return jsonify({'success': True, 'status': get_update_status()})


@main_bp.route('/api/admin/deck-update/gap-fill', methods=['POST'])
@admin_required
@_job_errors
def start_deck_gap_fill():
    from services.deck_importer.deck_updater import start_shop
    data = _payload()
    if not config.JP_DECK_AUTHORIZED_PAGINATION:
        from services.deck_importer.deck_updater import run_history_batch
        return _accepted(run_history_batch(data.get('bot_count', 3), pages_per_run=0,
                                           max_decks=config.JP_DECK_HISTORY_MAX_DECKS, **_claim()))
    return _accepted(start_shop('gap_fill', data.get('bot_count', 3),
                                pages_per_run=data.get('pages', config.JP_DECK_GAP_FILL_PAGES), **_claim()))


@main_bp.route('/api/admin/deck-update/detail-backfill', methods=['POST'])
@admin_required
@_job_errors
def start_deck_detail_backfill():
    from services.deck_importer.deck_updater import start_shop
    data = _payload()
    return _accepted(start_shop('detail_backfill', data.get('bot_count', 3),
                                max_decks=data.get('max_decks'), stale_days=data.get('stale_days'), **_claim()))


@main_bp.route('/api/admin/auto-update/overview')
@admin_required
@_job_errors
def get_update_overview():
    from services.update_overview import overview
    return jsonify({'success': True, 'overview': overview()})


@main_bp.route('/api/admin/auto-update/runs', methods=['GET'])
@admin_required
@_job_errors
def get_auto_update_runs():
    """查詢自動更新執行歷史（JP 牌組 / Limitless 的每次執行結果）"""
    from services.auto_update_runs import list_runs
    service = request.args.get('service')
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    runs = list_runs(service=service, limit=limit)
    return jsonify({'success': True, 'runs': runs, 'note': '時間為 UTC'})


@main_bp.route('/api/admin/auto-update/jobs/<run_id>')
@admin_required
@_job_errors
def update_job_status(run_id):
    row = jobs.coordinator().get(run_id)
    if not row:
        return jsonify({'success': False, 'error': 'Unknown run'}), 404
    row['summary'] = json.loads(row.pop('summary_json') or '{}')
    return jsonify({'success': True, 'job': row})


@main_bp.route('/api/admin/auto-update/jobs/<run_id>/cancel', methods=['POST'])
@admin_required
@_job_errors
def cancel_update_job(run_id):
    accepted = jobs.coordinator().cancel(run_id)
    return jsonify({'success': accepted, 'cancel_requested': accepted, 'run_id': run_id}), 202 if accepted else 409


@main_bp.route('/api/admin/capabilities', methods=['GET'])
@admin_required
def admin_capabilities():
    """前後端共用管理能力契約（P1-20），描述支援參數、預設安全範圍與非同步支援"""
    from services.ai_assistant.indexer import INDEXED_SOURCE_POLICY, VALID_SOURCE_TYPES
    return jsonify({
        'success': True,
        'capabilities': {
            'tw_crawler': {
                'endpoint': '/api/crawler/start',
                'mutually_exclusive': ['custom_url', 'target_expansion_codes'],
                'options': ['target_expansion_codes', 'target_regulations', 'update_japanese', 'skip_images', 'custom_url', 'custom_set_code', 'custom_set_name'],
                'async': True,
            },
            'jp_crawler': {
                'official_endpoint': '/api/jp/crawler/start',
                'limitless_endpoint': '/api/limitless-jp/start',
                'async': True,
            },
            'shop_decks': {
                'daily': '/api/admin/deck-update/daily',
                'full': '/api/admin/deck-update/full',
                'gap_fill': '/api/admin/deck-update/gap-fill',
                'detail_backfill': '/api/admin/deck-update/detail-backfill',
                'clear': {
                    'endpoint': '/api/admin/deck-update/clear',
                    'default_tables': ['imported_decks', 'deck_cards', 'deck_search_index'],
                    'optional_flags': {'clear_id_mapping': False},
                },
            },
            'limitless': {
                'start': '/api/admin/limitless/update/start',
                'options': ['regions', 'include_bling', 'stale_hours', 'max_tournaments', 'max_decks', 'use_tcgdex', 'max_index_pages_per_region', 'max_tournaments_per_region'],
                'manual_async_supported': True,
                'rematch': {
                    'endpoint': '/api/admin/limitless/rematch/start',
                    'languages': ['jp', 'en'],
                    'default_languages': ['jp'],
                },
            },
            'ai_meta': {
                'optimistic_locking': ['base_revision', 'reset_epoch'],
                'accept_proposal_endpoint': '/api/admin/limitless-meta/briefs/<combo_key>/accept-proposal',
            },
            'embeddings': {
                'endpoint': '/api/ai/embeddings/rebuild',
                'source_types': list(VALID_SOURCE_TYPES),
                'policy': INDEXED_SOURCE_POLICY,
            },
            'data_health': {
                'scan': '/api/admin/data-health/scan',
                'scan_async_supported': True,
                'repair': '/api/admin/data-health/repair',
                'repair_binds': ['report_id', 'data_generation'],
            },
            'backfills': {
                'card_identity_async_supported': True,
                'gap_a_async_supported': True,
            },
        },
    })


@main_bp.route('/api/admin/data-health', methods=['GET'])
@admin_required
def get_data_health():
    from services.data_health import get_status, latest_report
    report = latest_report()
    status = get_status()
    if report is None and status.get('phase') == 'error':
        return jsonify({'success': False, 'error': '資料健康狀態無法讀取', 'status': status, 'report': None}), 503
    return jsonify({'success': True, 'status': status, 'report': report})


@main_bp.route('/api/admin/data-health/scan', methods=['POST'])
@admin_required
@_job_errors
def start_data_health_scan():
    from services.data_health import scan_database, start_scan_job, get_status
    payload = _payload()
    if _parse_bool_flag(payload.get('async')):
        return _accepted(start_scan_job(trigger='manual', background=True, **_claim()), '已開始背景健康檢查')
    report = scan_database(trigger='manual')
    if report.get('error'):
        return jsonify({'success': False, 'error': report['error'], 'report': report, 'status': get_status()}), 500
    return jsonify({'success': True, 'report': report, 'status': get_status()})


@main_bp.route('/api/admin/data-health/ack', methods=['POST'])
@admin_required
def ack_data_health():
    from services.data_health import acknowledge
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'success': False, 'error': '請提供 JSON 物件'}), 400
    ok, result = acknowledge(payload.get('report_id'))
    if not ok:
        code = 404 if 'not found' in str(result).lower() else 500
        return jsonify({'success': False, 'error': str(result)}), code
    return jsonify({'success': True, 'report': result})


@main_bp.route('/api/admin/data-health/repair', methods=['POST'])
@admin_required
@_job_errors
def start_data_health_repair():
    from services.data_health import start_repair
    data = _payload()
    return _accepted(
        start_repair(
            report_id=data.get('report_id'),
            expected_generation=data.get('data_generation'),
            **_claim(),
        ),
        '已開始背景修復',
    )


@main_bp.route('/api/admin/provisional/extract', methods=['POST'])
@admin_required
def extract_provisional_card():
    from services.provisional_cards import extract_from_image, save_provisional
    files = request.files.getlist('images') or request.files.getlist('image')
    if not files:
        return jsonify({'success': False, 'error': '請上傳卡圖'}), 400
    approve = str(request.form.get('approve', '0')).lower() in ('1', 'true', 'yes')
    results = []
    from services.crawler import images
    for image in files:
        raw = image.read(images.MAX_BYTES+1)
        item = {'filename': image.filename or 'card.png', 'success': False}
        if not raw or len(raw)>images.MAX_BYTES:
            item['error'] = '圖片大小不符合限制'
            results.append(item)
            continue
        mime = image.mimetype or 'image/jpeg'
        try:
            parsed = extract_from_image(raw, mime=mime)
        except Exception as exc:
            print(f"Error: {exc}")
            item['error'] = '解析失敗，請稍後再試'
            results.append(item)
            continue
        saved = None
        if approve:
            temp_name = images.filename('prov')
            try:
                crawler.validate_card(parsed)
                images.publish(raw, os.path.join(config.IMAGE_FOLDER, temp_name))
                saved = save_provisional(parsed, temp_name, created_by=getattr(current_user, 'username', None), approve=True)
            except Exception:
                images.discard(config.IMAGE_FOLDER, temp_name)
                item['error'] = '無法儲存卡牌'
                results.append(item)
                continue
            saved['image_url'] = f"/images/{temp_name}"

        item.update({'success': True, 'card': saved, 'parsed': parsed})
        results.append(item)
    first = next((row for row in results if row.get('success')), results[0])
    return jsonify({
        'success': any(row.get('success') for row in results),
        'results': results,
        'card': first.get('card'),
        'parsed': first.get('parsed'),
        'error': None if any(row.get('success') for row in results) else (first.get('error') or '全部失敗'),
    })


@main_bp.route('/api/admin/provisional/list', methods=['GET'])
@admin_required
def list_provisional_cards_api():
    from services.provisional_cards import list_provisional
    return jsonify({'success': True, 'cards': list_provisional()})


def _card_identity_admin(*, backfill=False):
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫連線失敗'}), 503
    try:
        if not _db.has_table(conn, 'card_printings'):
            return jsonify({'success': False, 'error': '請先套用 Migration 006'}), 503
        if backfill:
            counts = run_full_backfill(conn)
            conn.commit()
            return jsonify({'success': True, 'counts': counts})
        docs = export_contract_from_db(conn)
        result = {'success': True, 'manifest': docs['cards-manifest.json']}
        if _parse_bool_flag(request.args.get('full')):
            result['contract'] = docs
        return jsonify(result)
    except Exception as exc:
        conn.rollback()
        print(f'Card identity admin operation failed: {exc}')
        return jsonify({'success': False, 'error': '卡牌識別資料處理失敗'}), 500
    finally:
        conn.close()


@main_bp.route('/api/admin/card-identity/backfill', methods=['POST'])
@admin_required
def backfill_card_identity():
    raw = request.get_json(silent=True) if callable(getattr(request, 'get_json', None)) else None
    data = raw if isinstance(raw, dict) else {}
    if _parse_bool_flag(data.get('async')):
        @_job_errors
        def _enqueue():
            def work():
                conn = database.get_db_connection()
                if not conn:
                    raise RuntimeError('資料庫連線失敗')
                try:
                    if not _db.has_table(conn, 'card_printings'):
                        raise RuntimeError('請先套用 Migration 006')
                    counts = run_full_backfill(conn)
                    conn.commit()
                    return jobs.result(updated=sum(int(v) for v in counts.values() if isinstance(v, int)), counts=counts)
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
            return _accepted(jobs.run('card_identity.backfill', 'cards:all', work, background=True, params=data, **_claim()), '已開始背景卡牌識別回填')
        return _enqueue()
    return _card_identity_admin(backfill=True)


@main_bp.route('/api/admin/card-identity/battle-contract', methods=['GET'])
@admin_required
def card_identity_battle_contract():
    return _card_identity_admin()


@main_bp.route('/api/admin/card-bindings', methods=['GET'])
@admin_required
def list_card_bindings():
    from services.card_locale_bindings import list_bindings
    status = request.args.get('status') or None
    return jsonify({'success': True, 'bindings': list_bindings(status=status)})


@main_bp.route('/api/admin/card-bindings/review', methods=['POST'])
@admin_required
def review_card_binding():
    from services.card_locale_bindings import review_binding
    payload = request.get_json(silent=True) or {}
    if (not isinstance(payload, dict) or payload.get('action') not in ('approve', 'reject')
            or not re.fullmatch(r'[1-9][0-9]{0,17}', str(payload.get('id')))):
        return jsonify({'success': False, 'message': 'Invalid review action or id'}), 400
    ok, message = review_binding(
        int(payload['id']),
        action=payload['action'],
        tw_card_id=payload.get('tw_card_id'),
        reviewer=getattr(current_user, 'username', '') or '',
    )
    return jsonify({'success': ok, 'message': message}), (200 if ok else 400)


@main_bp.route('/api/admin/deck-update/clear', methods=['POST'])
@admin_required
@_job_errors
def clear_all_imported_decks():
    """刪除所有已匯入的牌組資料（imported_decks + deck_cards + deck_search_index）。

    id_mapping（本地卡 → ptcgtw variant_id）預設**保留**：佢係 PTCG Live 匯出
    (/api/tools/convert-live) 同日本牌組解析嘅樞紐，清牌組唔應該順手炸掉佢。
    如真係要一併清除，必須明確傳 clear_id_mapping=true（JSON body 或 query string）。
    """
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'success': False, 'error': '請提供 JSON 物件'}), 400
    clear_mapping = _parse_bool_flag(
        payload.get('clear_id_mapping', request.args.get('clear_id_mapping')),
        default=False,
    )

    def clear():
        conn = database.get_db_connection()
        try:
            cursor = conn.cursor()
            # Match detail refresh order even if an old deployment is still draining.
            if isinstance(getattr(conn, 'server_version', None), int):
                cursor.execute('SELECT 1 FROM imported_decks ORDER BY id FOR UPDATE')
            for sql in build_clear_imported_decks_sql(clear_id_mapping=clear_mapping):
                cursor.execute(sql)
            conn.commit()
            return jobs.result(updated=1, id_mapping_cleared=clear_mapping,
                               message='已清除日本牌組資料；' + ('已清除' if clear_mapping else '保留') + ' id_mapping')
        finally:
            if conn:
                conn.close()
    result = jobs.run('admin.clear', 'admin:clear', clear, params={'clear_id_mapping': clear_mapping}, **_claim())
    return jsonify(result) if result['success'] else (jsonify(result), 500)


# ==========================================
# [新增] 日本牌組推薦 API
# ==========================================

# ==========================================
# Limitless DeckList API
# ==========================================

@main_bp.route('/api/limitless-tournaments/list')
def get_limitless_tournaments():
    from services.limitless_decks.repository import list_tournaments

    result = list_tournaments(
        q=request.args.get('q', '').strip(),
        page=int(request.args.get('page', 1) or 1),
        region=request.args.get('region', '').strip(),
        fmt=request.args.get('format', '').strip(),
    )
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-tournaments/<path:tournament_id>/decks')
def get_limitless_tournament_decks(tournament_id):
    from services.limitless_decks.repository import list_tournament_decks

    result = list_tournament_decks(tournament_id, q=request.args.get('q', '').strip())
    if not result.get('success') and result.get('error') == 'Tournament not found':
        return jsonify(result), 404
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-meta/field')
def get_limitless_meta_field():
    from services.limitless_decks.meta_field import build_field_stats

    days = request.args.get('days', 30)
    fmt = request.args.get('format', 'standard').strip() or 'standard'
    try:
        days = int(days or 30)
    except (TypeError, ValueError):
        days = 30
    result = build_field_stats(days=days, fmt=fmt)
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-meta/briefs')
def get_limitless_meta_briefs():
    from services.limitless_decks.meta_field import list_briefs

    result = list_briefs()
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-meta/briefs/<path:combo_key>')
def get_limitless_meta_brief(combo_key):
    from services.limitless_decks.meta_field import get_brief

    result = get_brief(combo_key)
    return jsonify(result), 200 if result.get('success') else 404


@main_bp.route('/api/limitless-decks/<path:deck_id>/combo')
def get_limitless_deck_combo(deck_id):
    from services.limitless_decks.meta_field import get_deck_combo

    combo = get_deck_combo(deck_id)
    if not combo:
        return jsonify({'success': False, 'error': 'combo not available'}), 404
    return jsonify({'success': True, 'combo': combo})


@main_bp.route('/api/admin/limitless-meta/briefs/<path:combo_key>', methods=['PUT'])
@admin_required
def put_limitless_meta_brief(combo_key):
    from services.limitless_decks.meta_field import update_brief

    data = request.get_json(silent=True) or {}
    actor = getattr(current_user, 'username', '') or 'admin'
    result = update_brief(
        combo_key,
        analysis=data.get('analysis') if isinstance(data.get('analysis'), dict) else None,
        label_zh=data.get('label_zh'),
        note=str(data.get('note') or 'manual edit'),
        source='human',
        actor=actor,
        base_revision=data.get('base_revision'),
        expected_reset_epoch=data.get('reset_epoch'),
    )
    status = 200 if result.get('success') else (409 if result.get('conflict') else 400)
    return jsonify(result), status


@main_bp.route('/api/admin/limitless-meta/briefs/<path:combo_key>/revise', methods=['POST'])
@admin_required
def revise_limitless_meta_brief(combo_key):
    from services.limitless_decks.meta_field import revise_brief_with_ai

    data = request.get_json(silent=True) or {}
    message = str(data.get('message') or '').strip()
    if not message:
        return jsonify({'success': False, 'error': '請輸入要改邊啲分析'}), 400
    result = revise_brief_with_ai(combo_key, message)
    status = 200 if result.get('success') else (409 if result.get('conflict') else 400)
    return jsonify(result), status


@main_bp.route('/api/admin/limitless-meta/briefs/<path:combo_key>/accept-proposal', methods=['POST'])
@admin_required
def accept_limitless_meta_proposal(combo_key):
    from services.limitless_decks.meta_field import accept_brief_proposal

    data = request.get_json(silent=True) or {}
    actor = getattr(current_user, 'username', '') or 'admin'
    result = accept_brief_proposal(
        combo_key,
        actor=actor,
        base_revision=data.get('base_revision'),
    )
    status = 200 if result.get('success') else (409 if result.get('conflict') else 400)
    return jsonify(result), status


@main_bp.route('/api/admin/limitless-meta/reset', methods=['POST'])
@admin_required
@_write_route('admin.reset_meta', 'admin:reset')
def reset_limitless_meta_data():
    from services.limitless_decks.meta_field import reset_meta_data

    actor = getattr(current_user, 'username', '') or 'admin'
    result = reset_meta_data(actor=actor)
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/admin/limitless-meta/annotate/status')
@admin_required
def get_limitless_meta_annotate_status():
    from services.limitless_decks.meta_field import get_annotate_status
    return jsonify({'success': True, 'status': get_annotate_status()})


@main_bp.route('/api/admin/limitless-meta/briefs/<path:combo_key>/annotate', methods=['POST'])
@admin_required
def annotate_one_limitless_brief(combo_key):
    from services.limitless_decks.meta_field import start_brief_annotations
    result = start_brief_annotations([combo_key])
    result['success'] = True
    return jsonify(result)


@main_bp.route('/api/admin/limitless-meta/briefs/run', methods=['POST'])
@admin_required
def run_limitless_meta_briefs():
    from services.limitless_decks.meta_field import run_monthly_briefs

    data = request.get_json(silent=True) or {}
    result = run_monthly_briefs(
        days=int(data.get('days') or 30),
        quota=int(data.get('quota') or 20),
        fmt=str(data.get('format') or 'standard'),
    )
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-decks/list')
def get_limitless_decks():
    from services.limitless_decks.repository import list_decks

    result = list_decks(
        q=request.args.get('q', '').strip(),
        page=int(request.args.get('page', 1) or 1),
        sort=request.args.get('sort', 'date'),
        region=request.args.get('region', '').strip(),
        fmt=request.args.get('format', '').strip(),
    )
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-decks/<path:deck_id>')
def get_limitless_deck(deck_id):
    from services.limitless_decks.repository import get_deck_detail, get_deck_metadata

    if request.args.get('full') in ('1', 'true', 'yes'):
        result = get_deck_detail(deck_id, use_tcgdex=_parse_bool_flag(request.args.get('use_tcgdex'), default=True))
    else:
        result = get_deck_metadata(deck_id)
    if not result.get('success') and result.get('error') == 'Deck not found':
        return jsonify(result), 404
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-decks/<path:deck_id>/cards')
def get_limitless_deck_cards(deck_id):
    from services.limitless_decks.repository import get_deck_cards

    result = get_deck_cards(
        deck_id,
        language=request.args.get('language', 'tw'),
        mode=request.args.get('mode', 'normal'),
        include_debug=request.args.get('include_debug') in ('1', 'true', 'yes'),
        use_tcgdex=_parse_bool_flag(request.args.get('use_tcgdex'), default=True),
    )
    if not result.get('success') and result.get('error') == 'Deck not found':
        return jsonify(result), 404
    return jsonify(result), 200 if result.get('success') else 500


@main_bp.route('/api/limitless-decks/<path:deck_id>/import', methods=['POST'])
@login_required
def import_limitless_deck(deck_id):
    from services.limitless_decks.repository import import_deck

    data = request.json or {}
    try:
        result = import_deck(
            deck_id,
            language=data.get('language', 'tw'),
            mode=data.get('mode', 'normal'),
            use_tcgdex=_parse_bool_flag(data.get('use_tcgdex'), default=True),
        )
    except Exception as exc:
        print(f"Error: {exc}")
        return jsonify({'success': False, 'error': '導入失敗，請稍後再試'}), 500
    return jsonify(result), 200 if result.get('success') else 400


@main_bp.route('/api/admin/limitless/update/start', methods=['POST'])
@admin_required
@_job_errors
def start_limitless_update():
    from services.limitless_decks.updater import start_update
    return _accepted(start_update(_payload(), **_claim()))


@main_bp.route('/api/admin/limitless/update/status', methods=['GET'])
@admin_required
def get_limitless_update_status():
    from services.limitless_decks.updater import get_status

    return jsonify({'success': True, 'status': jobs.progress(get_status(), 'limitless')})


@main_bp.route('/api/admin/limitless/update/indexes', methods=['POST'])
@admin_required
@_job_errors
def refresh_limitless_indexes():
    from services.limitless_decks.updater import refresh_indexes, validated_options
    raw = dict(_payload())
    is_async = _parse_bool_flag(raw.pop('async', False))
    data = validated_options(raw)

    def work():
        index = refresh_indexes(data['regions'], data.get('max_tournaments'),
                                max_pages_per_region=data.get('max_index_pages_per_region'),
                                max_tournaments_per_region=data.get('max_tournaments_per_region'))
        return jobs.result(updated=index['tournaments'], failed=int(not index['tournaments']), **index)
    return _limitless_response('indexes', work, data, background=is_async)


def _limitless_response(kind, work, data, *, background=False):
    if background:
        run_id = jobs.run('limitless.' + kind, 'decks:limitless', work, background=True, params=data, **_claim())
        return _accepted(run_id, f'Limitless {kind} 任務已排程')
    result = jobs.run('limitless.' + kind, 'decks:limitless', work, timeout=120, params=data, **_claim())
    return jsonify({'success': result['success'], 'run_id': result['run_id'], 'result': result,
                    'error': None if result['success'] else result['message']}), 200 if result['success'] else 502


@main_bp.route('/api/admin/limitless/update/tournament/<path:tournament_id>', methods=['POST'])
@admin_required
@_job_errors
def update_limitless_tournament(tournament_id):
    from services.limitless_decks.updater import update_tournament, validated_options
    raw = dict(_payload())
    is_async = _parse_bool_flag(raw.pop('async', False))
    data = validated_options({'stale_hours': 0, **raw})
    return _limitless_response('tournament', lambda: update_tournament(
        tournament_id, data['include_bling'], data['stale_hours'], data.get('max_decks'),
        use_tcgdex=data['use_tcgdex']), dict(data, tournament_id=tournament_id), background=is_async)


@main_bp.route('/api/admin/limitless/update/deck/<path:deck_id>', methods=['POST'])
@admin_required
@_job_errors
def update_limitless_deck(deck_id):
    from services.limitless_decks.updater import update_deck, validated_options
    raw = dict(_payload())
    is_async = _parse_bool_flag(raw.pop('async', False))
    data = validated_options(raw)
    return _limitless_response('deck', lambda: update_deck(deck_id, data['include_bling'],
        use_tcgdex=data['use_tcgdex']), dict(data, deck_id=deck_id), background=is_async)


@main_bp.route('/api/admin/limitless/rematch/stats')
@admin_required
def limitless_rematch_stats():
    from services.limitless_decks.rematcher import missing_stats

    try:
        langs_raw = (request.args.get('languages') or '').strip()
        languages = [x.strip() for x in langs_raw.split(',') if x.strip()] if langs_raw else None
        return jsonify({'success': True, 'stats': missing_stats(languages=languages)})
    except Exception as e:
        print(f"Error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


@main_bp.route('/api/admin/limitless/rematch/start', methods=['POST'])
@admin_required
@_job_errors
def start_limitless_rematch():
    from services.limitless_decks.rematcher import start_rematch
    data = _payload()
    return _accepted(start_rematch(data.get('deck_ids'), data.get('limit'), data.get('use_tcgdex'),
                                   data.get('languages'), **_claim()))


@main_bp.route('/api/admin/limitless/rematch/status')
@admin_required
def limitless_rematch_status():
    from services.limitless_decks.rematcher import get_status

    return jsonify({'success': True, 'status': jobs.progress(get_status(), 'limitless.rematch')})


@main_bp.route('/api/admin/limitless/rematch/stop', methods=['POST'])
@admin_required
def stop_limitless_rematch():
    from services.limitless_decks.rematcher import stop_rematch, get_status

    success, message = stop_rematch()
    return jsonify({'success': success, 'message': message, 'status': jobs.progress(get_status(), 'limitless.rematch')})


def _deck_variant_aliases(conn, *, card_ids=(), variant_ids=()):
    """Resolve snapshot search and tags in bulk, including Hub-only variant IDs."""
    keys = [str(value) for value in (card_ids or variant_ids)]
    if not keys:
        return {}

    def lookup(hub):
        field = 'p.legacy_card_id' if card_ids else 'a.external_key'
        ph = ','.join(['%s'] * len(keys))
        matches = {}
        for row in _db.rows(hub.conn, f"""SELECT a.external_key, p.legacy_card_id
            FROM external_card_aliases a JOIN card_printings p ON p.logical_card_key=a.logical_card_key
            WHERE a.source='ptcgtw_variant' AND p.source_system='official_tw' AND {field} IN ({ph})
            ORDER BY CASE WHEN p.printing_id=a.printing_id THEN 0 ELSE 1 END, p.printing_id""", *keys):
            matches.setdefault(row['external_key'], row['legacy_card_id'])
        return matches

    return try_hub(conn, lookup) or {}


def _normalize_variant_int(raw_id):
    """Parse integer variant_id from int, '12', or 'v_12'; return None otherwise."""
    if raw_id is None or isinstance(raw_id, bool):
        return None
    text = str(raw_id).strip()
    if text.startswith('v_'):
        text = text[2:]
    return int(text) if text.isdecimal() else None


def _build_jp_search_term_specs(conn, cursor, safe_terms, *, is_pg):
    """Expand each search term independently (no global OR merge, no 80-id truncation)."""
    specs = []
    like_op = "ILIKE" if is_pg else "LIKE"
    for term in safe_terms:
        aliases = {term}
        bare = re.sub(r'(?i)(ex|gx|vstar|vmax|v)$', '', term).strip()
        if bare:
            aliases.update({bare, f"{bare}ex", f"{bare}EX"})
        term_card_ids = []
        term_variant_ids = set()
        try:
            like_params = []
            like_sql = []
            for seed in ({term, bare} if bare else {term}):
                like_sql.append(f"name {like_op} %s OR japanese_name {like_op} %s")
                like_params.extend([f"%{seed}%", f"%{seed}%"])
            cursor.execute(
                f"SELECT card_id, name, japanese_name FROM cards WHERE {' OR '.join(like_sql)}",
                like_params,
            )
            for row in cursor.fetchall():
                cid = row.get("card_id")
                if cid:
                    term_card_ids.append(str(cid))
                for name in (row.get("name"), row.get("japanese_name")):
                    text = str(name or "").strip()
                    if text:
                        aliases.add(text)
            if term_card_ids:
                known = _deck_variant_aliases(conn, card_ids=term_card_ids)
                for vid in known:
                    parsed = _normalize_variant_int(vid)
                    if parsed is not None:
                        term_variant_ids.add(parsed)
                if is_pg:
                    cursor.execute(
                        "SELECT external_variant_id FROM id_mapping WHERE local_card_id = ANY(%s)",
                        (term_card_ids,),
                    )
                else:
                    ph = ','.join(['%s'] * len(term_card_ids))
                    cursor.execute(
                        f"SELECT external_variant_id FROM id_mapping WHERE local_card_id IN ({ph})",
                        term_card_ids,
                    )
                for mapped in cursor.fetchall():
                    parsed = _normalize_variant_int(mapped.get("external_variant_id"))
                    if parsed is not None:
                        term_variant_ids.add(parsed)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
        specs.append({
            "term": term,
            "aliases": sorted(a for a in aliases if a),
            "patterns": [f"%{a}%" for a in sorted(aliases) if a],
            "card_ids": sorted(set(term_card_ids)),
            "variant_ids": sorted(term_variant_ids),
        })
    return specs


@main_bp.route('/api/decks/japanese/list')
def get_japanese_decks():
    """
    日本牌組列表 — 嚴格多詞跨列 AND + 精確 typed variant_id 查詢（P0-11 / P1-14 / Audit B P1-17）
    - 每個詞各自對 deck_search_index / deck_cards / jsonb card_list 做獨立 EXISTS，再以 AND 交集
    - 列表與 total COUNT 共用完全一致的 WHERE 條件，杜絕分頁與總數漂移
    - variant_id 僅做精確整數比對（支援 int / "12" / "v_12"），絕不做子字串 LIKE
    """
    search_query = request.args.get('q', '').strip()
    sort_mode = request.args.get('sort', 'match_count')
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    per_page = 20

    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫未找到'}), 404

    try:
        cursor = conn.cursor()
        is_pg = isinstance(getattr(conn, 'server_version', None), int)
        search_terms = [t for t in re.split(r'[\s\u3000]+', search_query) if t] if search_query else []

        if search_terms:
            safe_terms = [t.replace("%", "").replace("_", "") for t in search_terms if t.replace("%", "").replace("_", "")]
            if not safe_terms:
                return jsonify({'success': True, 'decks': [], 'total': 0, 'page': page, 'pages': 1, 'suggestion': None})

            specs = _build_jp_search_term_specs(conn, cursor, safe_terms, is_pg=is_pg)

            if is_pg:
                json_valid_sql = (
                    "pg_input_is_valid(d.card_list, 'jsonb')"
                    if conn.server_version >= 160000
                    else "left(btrim(d.card_list), 1) = '['"
                )
                term_wheres = []
                where_params = []
                all_patterns = []
                all_variant_ids = set()

                for spec in specs:
                    patterns = spec["patterns"]
                    card_ids = spec["card_ids"]
                    variant_ids = spec["variant_ids"]
                    all_patterns.extend(patterns)
                    all_variant_ids.update(variant_ids)

                    branches = [
                        """EXISTS (
                            SELECT 1 FROM deck_search_index dsi
                            WHERE dsi.deck_id = d.id AND dsi.count > 0 AND dsi.card_name ILIKE ANY(%s)
                        )"""
                    ]
                    where_params.append(patterns)

                    if card_ids:
                        branches.append(
                            """EXISTS (
                                SELECT 1 FROM deck_cards dc
                                JOIN cards c ON c.card_id = dc.local_card_id
                                WHERE dc.deck_id = d.id AND dc.quantity > 0
                                  AND (c.name ILIKE ANY(%s) OR c.japanese_name ILIKE ANY(%s) OR c.card_id = ANY(%s))
                            )"""
                        )
                        where_params.extend([patterns, patterns, card_ids])
                    else:
                        branches.append(
                            """EXISTS (
                                SELECT 1 FROM deck_cards dc
                                JOIN cards c ON c.card_id = dc.local_card_id
                                WHERE dc.deck_id = d.id AND dc.quantity > 0
                                  AND (c.name ILIKE ANY(%s) OR c.japanese_name ILIKE ANY(%s))
                            )"""
                        )
                        where_params.extend([patterns, patterns])

                    if variant_ids:
                        branches.append(
                            f"""(
                                d.card_list IS NOT NULL AND d.card_list <> ''
                                AND {json_valid_sql}
                                AND jsonb_typeof(d.card_list::jsonb) = 'array'
                                AND EXISTS (
                                    SELECT 1 FROM jsonb_array_elements(d.card_list::jsonb) elem
                                    WHERE COALESCE(NULLIF(regexp_replace(COALESCE(elem->>'c', '0'), '[^0-9-]', '', 'g'), ''), '0')::int > 0
                                      AND regexp_replace(COALESCE(elem->>'id', ''), '^v_', '') ~ '^[0-9]+$'
                                      AND (regexp_replace(COALESCE(elem->>'id', ''), '^v_', ''))::bigint = ANY(%s::bigint[])
                                )
                            )"""
                        )
                        where_params.append(variant_ids)

                    term_wheres.append("(" + " OR ".join(branches) + ")")

                combined_where = " AND ".join(term_wheres)
                cursor.execute(f"SELECT COUNT(*) AS cnt FROM imported_decks d WHERE {combined_where}", where_params)
                total_count = int(cursor.fetchone()['cnt'])

                unique_patterns = sorted(set(all_patterns))
                order_clause = "matched_card_count DESC, d.deck_date DESC, d.id DESC"
                if sort_mode == 'date':
                    order_clause = "d.deck_date DESC, matched_card_count DESC, d.id DESC"

                list_sql = f"""
                    SELECT d.id, d.deck_code, d.title, d.deck_date, d.image_url, d.card_list, d.tags,
                           %s AS match_count,
                           GREATEST(
                               COALESCE((
                                   SELECT SUM(dsi.count) FROM deck_search_index dsi
                                   WHERE dsi.deck_id = d.id AND dsi.count > 0 AND dsi.card_name ILIKE ANY(%s)
                               ), 0),
                               1
                           ) AS matched_card_count
                    FROM imported_decks d
                    WHERE {combined_where}
                    ORDER BY {order_clause}
                    LIMIT %s OFFSET %s
                """
                cursor.execute(
                    list_sql,
                    [len(safe_terms), unique_patterns] + where_params + [per_page, (page - 1) * per_page],
                )
                deck_rows = cursor.fetchall()
            else:
                # SQLite fallback with identical per-term AND + exact variant_id semantics.
                cursor.execute("SELECT id, deck_code, title, deck_date, image_url, card_list, tags FROM imported_decks")
                all_decks = cursor.fetchall()
                index_by_deck = {}
                if _db.has_table(conn, 'deck_search_index'):
                    cursor.execute("SELECT deck_id, card_name, count FROM deck_search_index WHERE count > 0")
                    for r in cursor.fetchall():
                        index_by_deck.setdefault(r['deck_id'], []).append((str(r['card_name'] or ''), int(r['count'] or 0)))
                cards_by_deck = {}
                if _db.has_table(conn, 'deck_cards'):
                    dc_cols = _db.columns(conn, 'deck_cards')
                    qty_col = 'quantity' if 'quantity' in dc_cols else ('count' if 'count' in dc_cols else None)
                    cid_col = 'local_card_id' if 'local_card_id' in dc_cols else ('card_id' if 'card_id' in dc_cols else None)
                    if qty_col and cid_col:
                        cursor.execute(
                            f"""SELECT dc.deck_id, dc.{cid_col} AS card_id, dc.{qty_col} AS count, c.name, c.japanese_name
                               FROM deck_cards dc LEFT JOIN cards c ON c.card_id = dc.{cid_col}
                               WHERE dc.{qty_col} > 0"""
                        )
                        for r in cursor.fetchall():
                            cards_by_deck.setdefault(r['deck_id'], []).append(r)

                matched = []
                for row in all_decks:
                    did = row['id']
                    try:
                        parsed_cl = json.loads(row['card_list']) if row.get('card_list') else []
                    except Exception:
                        parsed_cl = []
                    if not isinstance(parsed_cl, list):
                        parsed_cl = []
                    cl_variants = set()
                    for item in parsed_cl:
                        if not isinstance(item, dict):
                            continue
                        try:
                            qty = int(item.get('c', 0))
                        except (TypeError, ValueError):
                            qty = 0
                        if qty <= 0:
                            continue
                        vid = _normalize_variant_int(item.get('id'))
                        if vid is not None:
                            cl_variants.add(vid)

                    ok_all = True
                    matched_sum = 0
                    for spec in specs:
                        lower_aliases = [a.lower() for a in spec['aliases']]
                        vid_set = set(spec['variant_ids'])
                        cid_set = set(spec['card_ids'])
                        term_hit = False
                        for cname, cnt in index_by_deck.get(did, []):
                            low = cname.lower()
                            if any(a in low for a in lower_aliases):
                                term_hit = True
                                matched_sum += cnt
                        if not term_hit:
                            for crow in cards_by_deck.get(did, []):
                                n1 = str(crow.get('name') or '').lower()
                                n2 = str(crow.get('japanese_name') or '').lower()
                                if str(crow.get('card_id') or '') in cid_set or any(a in n1 or a in n2 for a in lower_aliases):
                                    term_hit = True
                                    matched_sum += int(crow.get('count') or 0)
                        if not term_hit and vid_set and (cl_variants & vid_set):
                            term_hit = True
                            matched_sum += 1
                        if not term_hit:
                            ok_all = False
                            break
                    if ok_all:
                        item_row = dict(row)
                        item_row['match_count'] = len(safe_terms)
                        item_row['matched_card_count'] = max(1, matched_sum)
                        matched.append(item_row)

                if sort_mode == 'date':
                    matched.sort(key=lambda r: (str(r.get('deck_date') or ''), int(r.get('matched_card_count') or 0), int(r['id'])), reverse=True)
                else:
                    matched.sort(key=lambda r: (int(r.get('matched_card_count') or 0), str(r.get('deck_date') or ''), int(r['id'])), reverse=True)
                total_count = len(matched)
                start_idx = (page - 1) * per_page
                deck_rows = matched[start_idx:start_idx + per_page]

            has_full_match = total_count > 0
        else:
            # 無搜索：顯示最新牌組
            cursor.execute("SELECT COUNT(*) as cnt FROM imported_decks")
            total_count = cursor.fetchone()['cnt']
            cursor.execute("""
                SELECT id, deck_code, title, deck_date, image_url, card_list, tags
                FROM imported_decks ORDER BY deck_date DESC, id DESC LIMIT %s OFFSET %s
            """, (per_page, (page - 1) * per_page))
            deck_rows = cursor.fetchall()
            has_full_match = True

        # Hashtags follow the same Hub-first mapping as deck detail/import.
        parsed_decks = []
        variant_ids = set()
        for row in deck_rows:
            try:
                cl = json.loads(row['card_list']) if row.get('card_list') else []
            except Exception:
                cl = []
            if not isinstance(cl, list):
                cl = []
            parsed_decks.append((row, cl))
            for item in cl:
                if not isinstance(item, dict):
                    continue
                vid = _normalize_variant_int(item.get('id'))
                if vid is not None:
                    variant_ids.add(vid)

        mapping_cache = _deck_variant_aliases(conn, variant_ids=variant_ids)
        variants = [vid for vid in variant_ids if str(vid) not in mapping_cache]
        if variants:
            ph = ','.join(['%s'] * len(variants))
            cursor.execute(
                f"SELECT external_variant_id, local_card_id FROM id_mapping WHERE external_variant_id IN ({ph})",
                variants
            )
            for m in cursor.fetchall():
                mapping_cache[str(m['external_variant_id'])] = m['local_card_id']

        name_cache = {}
        if mapping_cache:
            lids = list({lid for lid in mapping_cache.values() if lid})
            if lids:
                ph = ','.join(['%s'] * len(lids))
                cursor.execute(f"SELECT card_id, name, card_type FROM cards WHERE card_id IN ({ph})", lids)
                for c in cursor.fetchall():
                    name_cache[c['card_id']] = (c['name'], c['card_type'])

        results = []
        for row, cl in parsed_decks:
            dynamic_tags = []
            poke_counts = {}
            matched_names = set()
            for item in cl:
                if not isinstance(item, dict):
                    continue
                vid = _normalize_variant_int(item.get('id'))
                if vid is None:
                    continue
                try:
                    qty = int(item.get('c', 0))
                except (TypeError, ValueError):
                    qty = 0
                if qty <= 0:
                    continue
                lid = mapping_cache.get(str(vid))
                if lid and lid in name_cache:
                    cname, ctype = name_cache[lid]
                    if 'Pokémon' in ctype or 'Pokemon' in ctype:
                        poke_counts[cname] = poke_counts.get(cname, 0) + qty
                    # 標記搜索匹配的卡片
                    for term in search_terms:
                        if term in cname:
                            matched_names.add(cname)

            # 排序：搜索匹配的卡片優先顯示，然後按數量
            def tag_sort_key(item):
                name, cnt = item
                return (0 if name in matched_names else 1, -cnt)
            top3 = sorted(poke_counts.items(), key=tag_sort_key)[:3]
            dynamic_tags = [f"{name}:{cnt}" for name, cnt in top3]
            if not dynamic_tags and row.get('tags'):
                try:
                    dynamic_tags = json.loads(row['tags'])
                except Exception:
                    dynamic_tags = []

            results.append({
                'code': row['deck_code'],
                'title': row['title'],
                'date': row['deck_date'],
                'image': row.get('image_url', ''),
                'tags': dynamic_tags,
                'match_count': row.get('match_count', 0),
                'matched_card_count': int(row.get('matched_card_count') or 0),
            })

        suggestion = None
        if search_terms and not has_full_match:
            suggestion = {
                'message': f"沒有同時包含「{'」和「'.join(search_terms)}」的牌組",
                'terms': search_terms,
            }

        return jsonify({
            'success': True,
            'decks': results,
            'total': total_count,
            'page': page,
            'pages': max(1, (total_count + per_page - 1) // per_page),
            'suggestion': suggestion,
        })
    except Exception as e:
        print(f"Get JP decks error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()

@main_bp.route('/api/decks/japanese/<deck_code>')
def get_japanese_deck_content(deck_code):
    """獲取特定日本牌組內容 — 從 card_list + Hub / id_mapping 即時解析（拒絕損毀 JSON 與非正數張數）"""
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫錯誤'}), 500

    try:
        cursor = conn.cursor()

        # 取得牌組 metadata + card_list
        cursor.execute(
            "SELECT title, card_list FROM imported_decks WHERE deck_code = %s",
            (deck_code,)
        )
        row = cursor.fetchone()
        if not row:
            conn.close()
            return jsonify({'success': False, 'error': '找不到牌組'}), 404

        deck_title = row['title'] or deck_code
        raw_cl = row.get('card_list')
        if raw_cl:
            try:
                card_list = json.loads(raw_cl) if isinstance(raw_cl, str) else raw_cl
            except (json.JSONDecodeError, TypeError):
                conn.close()
                return jsonify({'success': False, 'error': '牌組資料格式損毀，無法解析'}), 500
            if not isinstance(card_list, list):
                conn.close()
                return jsonify({'success': False, 'error': '牌組資料格式損毀，無法解析'}), 500
        else:
            card_list = []

        valid_entries = []
        for item in card_list:
            if not isinstance(item, dict):
                continue
            variant_id = _normalize_variant_int(item.get('id'))
            if variant_id is None:
                continue
            raw_count = item.get('c')
            if raw_count is None or isinstance(raw_count, bool):
                continue
            try:
                count = int(raw_count)
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            valid_entries.append((variant_id, count))

        output_cards = []
        missing_cards = []
        fallback_count = 0
        conn.close()
        prefetched = prefetch_variants(vid for vid, _ in valid_entries)
        conn = database.get_db_connection()
        cursor = conn.cursor()
        for variant_id, count in valid_entries:
            resolved = resolve_variant(
                cursor,
                variant_id,
                prefetched=prefetched,
                write_mapping=False,
            )
            if resolved.get('card_row'):
                if resolved.get('source') not in ('id_mapping', 'identity_hub'):
                    fallback_count += 1
                output_cards.extend(card_row_to_payload(
                    resolved['card_row'],
                    count=count,
                    include_logic=True,
                    logic_loader=database.get_card_logic,
                ))
            elif resolved.get('missing'):
                missing = dict(resolved['missing'])
                missing['count'] = count
                missing_cards.append(missing)
        conn.close()

        return jsonify({
            'success': True,
            'name': deck_title,
            'deck': output_cards,
            'missing_cards': missing_cards,
            'fallback_count': fallback_count,
        })
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

# ==========================================
# [新增] PTCG Live 轉換工具 API
# ==========================================

def validate_deck_for_format(conn, deck, *, fmt='standard', faces=None):
    """Read-only Wave 4.4B gate: resolve catalog evidence in bulk, never from the client."""
    norm = deck_contract.normalize_deck_entries(deck)
    ids = sorted({line['printingId'] for line in norm['lines']})
    facts = {}
    marks = None
    if ids and not norm['errors']:
        # Legacy TW IDs may predate the Hub. Only a same-rule official sibling
        # can attest to a legal reprint; a translated name alone cannot.
        rows = _db.rows(conn, """
            SELECT r.pid, c.card_id, c.name, c.card_type, c.sub_type, c.evolution_stage,
                   c.japanese_name, c.rarity, c.regulation_mark, l.logical_card_key,
                   l.canonical_tw_name, l.canonical_jp_name, l.canonical_en_name,
                   l.card_supertype, l.card_subtype, l.stage, l.rules_fingerprint,
                   COALESCE(c.set_code,p.set_code) AS set_code, COALESCE(c.set_number,p.set_number) AS set_number,
                   c.image_file, COALESCE(NULLIF(c.image_url,''),p.image_url) AS image_url,
                   c.element_type,c.hp,c.skills_json,c.description,c.retreat_cost,c.weakness_type,c.weakness_value,
                   c.resistance_type,c.resistance_value,p.region,p.legacy_card_id,
                   ARRAY(SELECT mark FROM regulation_settings WHERE is_standard ORDER BY mark) AS standard_marks,
                   ARRAY(SELECT s.regulation_mark FROM card_printings s
                         WHERE s.logical_card_key = l.logical_card_key AND s.source_system = 'official_tw'
                           AND NOT s.is_provisional AND s.regulation_mark <> '') AS regulation_marks
              FROM unnest(%s::text[]) AS r(pid)
              LEFT JOIN cards c ON c.card_id = regexp_replace(r.pid, '^tw:', '')
                   AND c.replaced_by IS NULL AND COALESCE(c.source, 'official') = 'official'
              LEFT JOIN card_printings p ON p.printing_id = CASE
                   WHEN strpos(r.pid, ':') > 0 THEN r.pid
                   WHEN starts_with(r.pid, 'jp') THEN 'jp:' || r.pid
                   WHEN starts_with(r.pid, 'prov_') THEN 'prov:' || r.pid
                   ELSE 'tw:' || r.pid END
              LEFT JOIN logical_cards l USING (logical_card_key)
             WHERE c.card_id IS NOT NULL OR l.logical_card_key IS NOT NULL
        """, ids)
        for row in rows:
            # Keep legality, print identity and the release card faces on one SQL snapshot.
            marks = row.pop('standard_marks')
            row['legality_verified'] = bool(row['regulation_marks'])
            pid = row['pid']
            facts[pid] = row
            if faces is not None:
                face = {k: v for k, v in row.items() if v is not None and k != 'pid'}
                cid = row['card_id'] or row['legacy_card_id'] or pid
                face.update(printingId=pid, id=cid, card_id=cid,
                            name=row['name'] or row['canonical_tw_name'] or row['canonical_jp_name']
                            or row['canonical_en_name'] or pid,
                            card_type=row['card_type'] or row['card_supertype'],
                            sub_type=row['sub_type'] or row['card_subtype'])
                faces[pid] = card_payload_from_row(face, 'images_jp' if row['region'] == 'jp' else 'images')
    if fmt == 'standard' and marks is None:
        marks = [r['mark'] for r in _db.rows(conn, 'SELECT mark FROM regulation_settings WHERE is_standard')]
    return deck_contract.validate_deck(deck, fmt=fmt, card_lookup=facts, standard_marks=marks)


def _editor_faces(conn, ids, faces):
    """Fill display gaps from exact local prints, never from a name or replacement.

    This is deliberately separate from the facts used for validation/publication:
    having a custom, JP or provisional picture is not evidence of legality.
    """
    tw, jp = {}, {}
    for pid in ids:
        if pid.startswith('jp'):
            index, raw = jp, pid.removeprefix('jp:')
        elif ':' not in pid or pid.startswith(('tw:', 'prov:')):
            index, raw = tw, pid.split(':', 1)[-1]
        else:
            continue
        if pid not in faces or not faces[pid].get('image_file'):
            index.setdefault(raw, []).append(pid)
    for lang, index in (('tw', tw), ('jp', jp)):
        if not index:
            continue
        table = 'jp_cards' if lang == 'jp' else 'cards'
        names = 'chinese_name' if lang == 'jp' else 'japanese_name,image_url'
        rows = _db.rows(conn, f'''SELECT card_id,card_type,name,sub_type,hp,element_type,skills_json,description,
                       image_file,retreat_cost,weakness_type,weakness_value,resistance_type,resistance_value,
                       regulation_mark,rarity,evolution_stage,set_code,set_number,{names}
                       FROM {table} WHERE card_id = ANY(%s::text[])''', list(index))
        for row in rows:
            face = card_payload_from_row(row, 'images_jp' if lang == 'jp' else 'images')
            for pid in index[row['card_id']]:
                current = faces.get(pid, {})
                fields = {k: v for k, v in face.items() if v is not None and v != ''}
                faces[pid] = dict({**current, **fields}, printingId=pid, id=row['card_id'], language=lang)


@main_bp.route('/api/deck/validate', methods=['POST'])
def validate_editor_deck():
    """Read-only preflight for a local draft. Publishing always rechecks the saved revision."""
    try:
        workspace.require(request.is_json, 'json_required')
        data = workspace.decode(request.get_data())
        workspace.require(isinstance(data, dict) and 'content' in data and
                          not data.keys() - {'content', 'include_faces'})
        content, include = data['content'], data.get('include_faces', False)
        workspace.require(type(include) is bool, 'invalid_include_faces')
        info = workspace.inspect_content(workspace.encode(content), legacy=False)
        workspace.require(not info['read_only'], 'invalid_content', 422, classification=info['classification'])
        ids = {line['printingId'] for line in deck_contract.normalize_deck_entries(content)['lines']}
        workspace.require(not include or len(ids) <= 256, 'too_many_printings', 413)
        conn = database.get_db_connection()
        workspace.require(conn, 'database_unavailable', 503)
        with closing(conn), conn.cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            faces = {} if include else None
            report = validate_deck_for_format(conn, content, fmt='standard', faces=faces)
            if include:
                _editor_faces(conn, ids, faces)
            result = dict(success=True, validation=report)
            if include:
                result['faces'] = faces
            return jsonify(result)
    except workspace.Problem as exc:
        return jsonify(exc.body), 400 if exc.body['error'] == 'invalid_json' else exc.status
    except Exception as exc:
        if getattr(exc, 'code', None) == 413:
            return jsonify(success=False, error='request_too_large'), 413
        logging.error('Validation unavailable: %s', type(exc).__name__)
        return jsonify(success=False, error='validation_unavailable'), 500


def _live_items(conn, deck):
    norm = deck_contract.normalize_deck_entries(deck)
    if norm['errors'] or not norm['total']:
        raise deck_contract.DeckContractError('Invalid Live deck', norm['errors'])
    items = {}
    for line in norm['entries']:
        card = line['card']
        pid = line['printingId']
        cid = pid.removeprefix('tw:')
        name = card.get('name') or card.get('card_name') or ''
        key = cid or (name, card.get('set_code'), card.get('set_number'))
        if key not in items:
            items[key] = {**card, 'card_id': cid, 'printingId': pid or cid, 'count': 0, 'name': name}
        items[key]['count'] += line['qty']

    # Slim and old saved decks can omit the type (needed for the Live section).
    ids = [cid for cid, item in items.items() if item['card_id'] and not (item['name'] and item.get('card_type'))]
    if ids and _db.has_table(conn, 'cards'):
        ph = ','.join(['%s'] * len(ids))
        for row in _db.rows(conn, f'SELECT * FROM cards WHERE card_id IN ({ph})', *ids):
            item = items[str(row['card_id'])]
            for field in ('name', 'card_type', 'set_code', 'set_number'):
                if not item.get(field):
                    item[field] = row.get(field) or ''
    return list(items.values())


def _live_variant_id(conn, item):
    """Look up the PHP API's ID only after the actual Live-code lookup missed."""
    cid = item['card_id']

    def by_identity(hub):
        key = hub.resolve_to_logical(card_id=cid, set_code=item.get('set_code'), set_number=item.get('set_number'))
        if key:
            alias = _db.one(conn, """SELECT external_key FROM external_card_aliases
                WHERE source='ptcgtw_variant' AND logical_card_key=%s
                ORDER BY CASE WHEN printing_id=%s THEN 0 ELSE 1 END, confidence DESC, external_key LIMIT 1""",
                            key, 'tw:' + cid)
            return key, alias

    key, alias = try_hub(conn, by_identity) or (None, None)
    if alias:
        return alias['external_key']
    with _db.savepoint(conn):
        if not _db.has_table(conn, 'id_mapping'):
            return None
        row = _db.one(conn, 'SELECT external_variant_id FROM id_mapping WHERE local_card_id=%s LIMIT 1', cid)
        if not row and key:
            # Once the rules are known, another card with the same name is not
            # evidence of a match. Only use a legacy mapping on a real sibling.
            row = _db.one(conn, """SELECT m.external_variant_id FROM id_mapping m JOIN card_printings p
                ON p.legacy_card_id=m.local_card_id WHERE p.logical_card_key=%s AND p.source_system='official_tw'
                ORDER BY p.printing_id LIMIT 1""", key)
        elif not row and item['name']:
            row = _db.one(conn, """SELECT m.external_variant_id FROM id_mapping m JOIN cards c
                ON m.local_card_id=c.card_id WHERE c.name=%s ORDER BY c.card_id LIMIT 1""", item['name'])
        return row['external_variant_id'] if row else None


@main_bp.route('/api/tools/convert-live', methods=['POST'])
@login_required
def convert_to_live():
    """Export locally first; never send locally resolved deck entries to ptcgtw.shop."""
    data = request.json
    deck = data.get('deck') if isinstance(data, dict) else None
    if not deck:
        return jsonify({'success': False, 'error': '牌組為空'}), 400
    if not isinstance(deck, (list, dict)):
        return jsonify({'success': False, 'error': '牌組格式無效'}), 400
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '無法連線至映射資料庫 (imported_decks.db)'}), 500

    debug_log, failures, not_found = [], [], {}
    codes = {}

    def remote_fallback(item):
        # The API returns a whole deck (no variant IDs on its lines). Request one
        # distinct missing variant so reordered/merged lines can never be misassigned.
        variant = _live_variant_id(conn, item)
        if not variant:
            return None
        vid = 'v_' + str(variant).removeprefix('v_')
        if vid in codes:
            return codes[vid]
        codes[vid] = None  # cache upstream failures as well as positive matches
        conn.rollback()  # end this route's read-only transaction before waiting on PHP
        payload = [{'variant_id': vid, 'copies': item['count'], 'debug_name': item['name']}]
        try:
            response = update_http.request('https://ptcgtw.shop/index_function/api/19_ptcgtw_to_live_api.php',
                                     session=requests, method='post', attempts=1,
                                     json=payload, timeout=10, headers={
                                         'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                                         'Content-Type': 'application/json'})
            if response.status_code != 200:
                failures.append(f'外部 API 錯誤: {response.status_code}')
                return None
            data = response.json()
        except Exception:
            failures.append('外部 API 連線失敗')
            return None
        debug_log.extend(data.get('debug_log') or [])
        for missing in data.get('not_found') or []:
            name = missing.get('name_tw') if isinstance(missing, dict) else missing
            not_found[item['card_id']] = f"{name or item['name'] or 'Unknown'} (無英文版)"
        text = (data.get('deck_string') or '').strip()
        lines = [line for line in text.splitlines() if parse_ptcgl_line(line)]
        if len(lines) == 1:
            codes[vid] = lines[0]
        elif '\n' not in text and parse_ptcgl_line('1 ' + text):
            codes[vid] = text
        return codes.get(vid)

    try:
        try:
            items = _live_items(conn, deck)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': '牌組張數無效'}), 400

        result = export_tw_deck_to_ptcgl(items, conn=conn, allow_remote_fallback=True,
                                         remote_fallback_fn=remote_fallback, allow_name_fallback=False)
        stats = result['stats']
        if not stats['exported_cards'] and failures:
            return jsonify({'success': False, 'error': failures[0]}), 502
        fmt_resolved = lambda rows: [{
            'card_id': r['card_id'],
            'printingId': r.get('printingId') or r['card_id'],
            'name': r.get('name') or '',
            'count': r['count'],
            'qty': r['count'],
            'ptcgl_code': r['ptcgl_code'],
            'en_name': r.get('en_name') or '',
            'method': r.get('method') or '',
        } for r in rows]
        resolved_local = fmt_resolved(result['resolved_local'])
        resolved_remote = fmt_resolved(result['resolved_remote'])
        unresolved_rows = [{
            'card_id': c['card_id'],
            'printingId': c.get('printingId') or c['card_id'],
            'name': c.get('name') or '',
            'count': c['count'],
            'qty': c['count'],
            'reason': not_found.get(c['card_id'], ''),
        } for c in result['unresolved']]
        payload = {
            'success': True, 'deck_string': result['live_text'] if stats['exported_cards'] else '',
            'not_found': [not_found.get(c['card_id'], f"{c['name']} ({c['card_id']})") for c in result['unresolved']],
            'resolved_local': resolved_local, 'resolved_remote': resolved_remote,
            'unresolved': unresolved_rows, 'unresolved_cards': stats['total_cards'] - stats['exported_cards'],
            'warnings': result['warnings'],
            'debug_log': debug_log, 'resolution_stats': stats,
            'resolved_local_count': stats['resolved_local'], 'resolved_remote_count': stats['resolved_remote'],
        }
        if not stats['exported_cards']:
            payload['message'] = '沒有找到任何可對應的卡片'
        return jsonify(payload)
    except Exception as exc:
        print(f'Live convert error: {exc}')
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()

# ==========================================
# [新增] 用戶管理 API - 需要 Admin 權限
# ==========================================

@main_bp.route('/api/admin/users', methods=['GET'])
@admin_required
def get_all_users():
    """獲取所有用戶列表"""
    try:
        conn = User._get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT id, username, email, role, is_verified, ai_enabled, created_at FROM users ORDER BY created_at DESC")
        rows = cursor.fetchall()
        conn.close()

        users = []
        for row in rows:
            users.append({
                'id': row['id'],
                'username': row['username'],
                'email': row['email'],
                'role': row['role'],
                'is_verified': bool(row['is_verified']),
                'ai_enabled': bool(row.get('ai_enabled', 0)),
                'created_at': row['created_at']
            })
        
        return jsonify({'success': True, 'users': users})
    except Exception as e:
        print(f"Get users error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

@main_bp.route('/api/admin/users/role', methods=['POST'])
@admin_required
def update_user_role():
    """更新用戶角色"""
    try:
        data = request.json
        user_id = data.get('user_id')
        new_role = data.get('role')
        
        if not user_id or not new_role:
            return jsonify({'success': False, 'error': '缺少必要參數'}), 400
        
        if new_role not in ['admin', 'user']:
            return jsonify({'success': False, 'error': '無效的角色'}), 400
        
        # 不能修改自己的角色
        if user_id == current_user.id:
            return jsonify({'success': False, 'error': '無法修改自己的角色'}), 400
        
        conn = User._get_db()
        cursor = conn.cursor()

        # [安全] 最後一位管理員保護：不可將最後一位 admin 降級
        if new_role != 'admin':
            cursor.execute("SELECT role FROM users WHERE id = %s", (user_id,))
            _target = cursor.fetchone()
            if _target and _target['role'] == 'admin':
                cursor.execute("SELECT COUNT(*) AS c FROM users WHERE role = 'admin'")
                if cursor.fetchone()['c'] <= 1:
                    conn.close()
                    return jsonify({'success': False, 'error': '無法移除最後一位管理員'}), 400

        cursor.execute("UPDATE users SET role = %s WHERE id = %s", (new_role, user_id))
        conn.commit()
        conn.close()
        
        return jsonify({'success': True, 'message': f'用戶角色已更新為 {new_role}'})
    except Exception as e:
        print(f"Update role error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

@main_bp.route('/api/admin/users/verify', methods=['POST'])
@admin_required
def admin_verify_user():
    """手動驗證用戶"""
    try:
        data = request.json
        user_id = data.get('user_id')
        
        if not user_id:
            return jsonify({'success': False, 'error': '缺少用戶 ID'}), 400
        
        conn = User._get_db()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET is_verified = 1 WHERE id = %s", (user_id,))
        conn.commit()
        conn.close()
        
        return jsonify({'success': True, 'message': '用戶已驗證'})
    except Exception as e:
        print(f"Verify user error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500

@main_bp.route('/api/admin/users/delete', methods=['POST'])
@admin_required
def delete_user():
    """Account purge, including links, releases, commands and documents, is atomic."""
    try:
        data = request.get_json(silent=True)
        user_id = data.get('user_id') if isinstance(data, dict) else None
        if not isinstance(user_id, str) or not user_id or '\0' in user_id:
            return jsonify({'success': False, 'error': '缺少用戶 ID'}), 400
        if user_id == current_user.id:
            return jsonify({'success': False, 'error': '無法刪除自己的帳號'}), 400
        with closing(User._get_db()) as conn, conn, conn.cursor() as cursor:
            # Same row lock as Workspace commands. Lock admins in stable order
            # so concurrent requests can't both delete the last other admin.
            cursor.execute("SELECT id,role FROM users WHERE id=%s OR role='admin' ORDER BY id FOR UPDATE",
                           (user_id,))
            users = {u['id']: u['role'] for u in cursor.fetchall()}
            if user_id not in users:
                return jsonify({'success': False, 'error': '用戶不存在'}), 404
            if users[user_id] == 'admin' and len(users) <= 1:
                return jsonify({'success': False, 'error': '無法刪除最後一位管理員'}), 400
            if users.get(current_user.id) != 'admin':
                return jsonify({'success': False, 'error': '權限不足'}), 403
            cursor.execute('DELETE FROM users WHERE id=%s RETURNING id', (user_id,))
            if not cursor.fetchone():
                return jsonify({'success': False, 'error': '用戶不存在'}), 404
        return jsonify({'success': True, 'message': '用戶已刪除'})
    except Exception as exc:
        logging.error('Account purge failed: %s', type(exc).__name__)
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


@main_bp.route('/api/admin/users/<user_id>', methods=['PUT'])
@admin_required
def admin_update_user(user_id):
    """管理員編輯用戶資料（用戶名、Email、密碼）"""
    try:
        data = request.json

        # 不能編輯自己
        if user_id == current_user.id:
            return jsonify({'success': False, 'error': '無法編輯自己的帳號，請至個人設定修改。'}), 400

        kwargs = {}
        if 'username' in data and data['username']:
            kwargs['username'] = data['username'].strip()
        if 'email' in data and data['email']:
            kwargs['email'] = data['email'].strip()
        if 'password' in data and data['password']:
            kwargs['password'] = data['password'].strip()
        if 'ai_enabled' in data:
            kwargs['ai_enabled'] = bool(data['ai_enabled'])

        success, message = User.update_profile(user_id, **kwargs)
        if success:
            return jsonify({'success': True, 'message': message})
        else:
            return jsonify({'success': False, 'error': message}), 400

    except Exception as e:
        print(f"Admin update user error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500


# ==========================================
# AI 設定 API（admin 可編輯 LLM/Agent 配置，存於 ai_settings 表）
# ==========================================

_AI_SETTING_KEYS = [
    'AI_BASE_URL', 'AI_API_KEY', 'AI_MODEL',
    'AI_PROVIDER',
    'AI_CHAT_PROVIDER', 'AI_CHAT_BASE_URL', 'AI_CHAT_API_KEY', 'AI_CHAT_MODEL', 'AI_CHAT_TIMEOUT',
    'AI_VISION_PROVIDER', 'AI_VISION_BASE_URL', 'AI_VISION_API_KEY', 'AI_VISION_MODEL', 'AI_VISION_TIMEOUT',
    'AI_EMBEDDING_BASE_URL', 'AI_EMBEDDING_API_KEY', 'AI_EMBEDDING_MODEL',
    'AI_EMBEDDING_DIMENSIONS', 'AI_TIMEOUT',
    'AI_THINKING_ENABLED', 'AI_REASONING_EFFORT',
]

@main_bp.route('/api/admin/ai-settings', methods=['GET'])
@admin_required
def get_ai_settings():
    """回傳目前生效的 AI 設定（API key 只顯示尾 4 碼）"""
    import os as _os
    result = {}
    for key in _AI_SETTING_KEYS:
        value = ai_settings.get_ai_setting(key) or _os.environ.get(key) or ''
        if 'KEY' in key and value:
            result[key] = ('*' * (len(value) - 4)) + value[-4:]
        else:
            result[key] = value
    return jsonify({'success': True, 'settings': result})


@main_bp.route('/api/admin/ai-settings', methods=['PUT'])
@admin_required
def update_ai_settings():
    """更新 AI 設定。API key 傳空字串表示不修改；其餘欄位空值表示清除（回到環境變量）"""
    data = request.json or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid payload'}), 400

    # 驗證：提供 chat API key 時，對應模型不可為空（否則新 key 會配上空模型，
    # 令 AI 靜默失效）。模型未在本次 payload 提供時，沿用目前生效值。
    import os as _os

    def _effective(key):
        # 有提供此欄位就以 payload 為準（空值 = 清除，回退環境變量）；
        # 未提供才沿用目前生效值。
        if key in data:
            return str(data.get(key) or '').strip()
        return ai_settings.get_ai_setting(key) or _os.environ.get(key) or ''

    for key_field, model_field in (('AI_API_KEY', 'AI_MODEL'), ('AI_CHAT_API_KEY', 'AI_CHAT_MODEL')):
        provided_key = str(data.get(key_field) or '').strip() if key_field in data else ''
        if provided_key and not _effective(model_field):
            return jsonify({
                'success': False,
                'error': f'提供了 {key_field} 但 {model_field} 為空：請同時填寫模型名稱。',
            }), 400

    updated = []
    for key, raw_value in data.items():
        if key not in _AI_SETTING_KEYS:
            continue
        value = str(raw_value or '').strip()
        if 'KEY' in key and not value:
            continue  # key 空值 = 不修改
        if ai_settings.set_ai_setting(key, value):
            updated.append(key)
    # 儲存成功即清快取，令新設定即時生效（無需重啟）。
    ai_settings.clear_cache()
    return jsonify({'success': True, 'updated': updated})


# ==========================================
# 結構化邏輯抽取 API - 需要 Admin 權限
# ==========================================

@main_bp.route('/api/admin/logic-extractor/gap-a/status', methods=['GET'])
@admin_required
def get_gap_a_logic_status():
    """讀取 Gap A threshold-only 抽取層狀態。"""
    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫連線失敗'}), 500

    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'processed_cards'
              AND column_name IN ('predicates', 'extractor_version', 'source_text_hash')
        """)
        columns = {row['column_name'] for row in cursor.fetchall()}
        migration_ready = {'predicates', 'extractor_version', 'source_text_hash'}.issubset(columns)

        processed_count = 0
        if migration_ready:
            cursor.execute(
                "SELECT COUNT(*) AS count FROM processed_cards WHERE extractor_version = %s",
                (LOGIC_EXTRACTOR_VERSION,)
            )
            row = cursor.fetchone()
            processed_count = row['count'] if row else 0

        return jsonify({
            'success': True,
            'extractor_version': LOGIC_EXTRACTOR_VERSION,
            'scope': 'gap_a_threshold_only',
            'migration_ready': migration_ready,
            'available_columns': sorted(columns),
            'processed_count': processed_count,
            'note': 'Missing action predicates do not mean a card has no action effect.'
        })
    except Exception as e:
        print(f"Gap A logic status error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()


@main_bp.route('/api/admin/logic-extractor/gap-a/backfill', methods=['POST'])
@admin_required
@_job_errors
def run_gap_a_logic_backfill():
    """執行 Gap A threshold-only 抽取回填。預設 dry-run，不寫 DB；支援 async=true 非同步排程。"""
    data = request.get_json(silent=True) or {}
    dry_run = _request_bool(data.get('dry_run'), True)
    confirm = _request_bool(data.get('confirm'), False)
    is_async = _parse_bool_flag(data.get('async'))

    if not dry_run and not confirm:
        return jsonify({
            'success': False,
            'error': '實際寫入 processed_cards 需要 dry_run=false 且 confirm=true'
        }), 400

    try:
        limit = data.get('limit')
        offset = int(data.get('offset') or 0)
        skip_empty = _request_bool(data.get('skip_empty'), True)
        limit = int(limit) if limit not in (None, '') else None
        if limit is not None and limit <= 0:
            return jsonify({'success': False, 'error': 'limit 必須大於 0'}), 400
        if offset < 0:
            return jsonify({'success': False, 'error': 'offset 不能小於 0'}), 400
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'limit/offset 參數格式錯誤'}), 400

    if is_async:
        def work():
            conn = database.get_db_connection()
            if not conn:
                raise RuntimeError('資料庫連線失敗')
            try:
                summary = backfill_gap_a_threshold_only(
                    conn, limit=limit, offset=offset, dry_run=dry_run, skip_empty=skip_empty,
                )
                if dry_run:
                    conn.rollback()
                else:
                    conn.commit()
                return jobs.result(updated=int(summary.get('updated') or 0), summary=summary)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return _accepted(jobs.run('logic_extractor.gap_a', 'cards:all', work, background=True, params=data, **_claim()), '已開始背景邏輯抽取回填')

    conn = database.get_db_connection()
    if not conn:
        return jsonify({'success': False, 'error': '資料庫連線失敗'}), 500

    try:
        summary = backfill_gap_a_threshold_only(
            conn,
            limit=limit,
            offset=offset,
            dry_run=dry_run,
            skip_empty=skip_empty,
        )
        if dry_run:
            conn.rollback()
        else:
            conn.commit()
        return jsonify({'success': summary.get('success', True), 'summary': summary})
    except Exception as e:
        conn.rollback()
        print(f"Gap A logic backfill error: {e}")
        return jsonify({'success': False, 'error': '伺服器內部錯誤，請稍後再試'}), 500
    finally:
        conn.close()

# Workspace and Publication. The service owns the single commit (including
# history, share projection and idempotency); handlers never trust a body owner.
def _document(fn, *path, write=False, saved_alias=False):
    try:
        workspace.require(not any(isinstance(arg, str) and '\0' in arg for arg in path))
        body = None
        if write:
            if not request.is_json:
                raise workspace.Problem(400, 'json_required')
            try:
                body = workspace.decode(request.get_data())
            except workspace.Problem:
                raise workspace.Problem(400, 'invalid_json')
            workspace.require(isinstance(body, dict))
            if saved_alias:
                path = (workspace.text(body.pop('item_id', None), 'item_id'),)
        owner = current_user.id if current_user.is_authenticated else None
        # Another tab may switch the login cookie between a client-side session
        # check and this request (especially create, with no item ID yet).
        # A supplied precondition can only refuse a request, never choose its owner.
        expected = request.headers.get('X-Workspace-Account')
        if isinstance(expected, str):
            workspace.require(owner is not None and unquote(expected) == str(owner), 'account_changed', 401)
        result = workspace.run(fn, owner, path, validate_deck_for_format, write=write, body=body)
        if fn is publications.publish:
            result['share_url'] = f"{request.host_url}card/{result['share_id']}"
        return jsonify(result)
    except workspace.Problem as exc:
        return jsonify(exc.body), exc.status
    except Exception as exc:
        if getattr(exc, 'code', None) == 413:
            return jsonify({'success': False, 'error': 'request_too_large'}), 413
        # DB exception details can contain private content or even credentials.
        logging.error('Document %s failed: %s', fn.__name__, type(exc).__name__)
        return jsonify({'success': False, 'error': 'document_operation_failed'}), 500


@main_bp.route('/api/workspace')
@login_required
def get_workspace():
    return _document(workspace.tree)


@main_bp.route('/api/workspace/item', methods=['POST'])
@login_required
def create_workspace_item():
    return _document(workspace.create, write=True)


@main_bp.route('/api/workspace/item/<item_id>')
@login_required
def get_workspace_item(item_id):
    return _document(workspace.get_item, item_id)


@main_bp.route('/api/workspace/item/<item_id>', methods=['PUT'])
@login_required
def update_workspace_item(item_id):
    return _document(workspace.update, item_id, write=True)


@main_bp.route('/api/workspace/item/<item_id>/move', methods=['POST'])
@login_required
def move_workspace_item(item_id):
    return _document(workspace.move, item_id, write=True)


@main_bp.route('/api/workspace/item/<item_id>/delete-preview')
@login_required
def preview_workspace_delete(item_id):
    return _document(workspace.delete_preview, item_id)


@main_bp.route('/api/workspace/item/<item_id>', methods=['DELETE'])
@login_required
def delete_workspace_item(item_id):
    return _document(workspace.delete, item_id, write=True)


@main_bp.route('/api/workspace/item/<item_id>/timeline')
@login_required
def get_workspace_item_timeline(item_id):
    return _document(workspace.timeline, item_id)


@main_bp.route('/api/workspace/item/<item_id>/timeline/<timeline_id>')
@login_required
def get_workspace_snapshot(item_id, timeline_id):
    return _document(workspace.snapshot_detail, item_id, timeline_id)


@main_bp.route('/api/workspace/item/<item_id>/timeline/<timeline_id>/restore', methods=['POST'])
@login_required
def restore_workspace_item_timeline(item_id, timeline_id):
    return _document(workspace.restore, item_id, timeline_id, write=True)


@main_bp.route('/api/workspace/item/<item_id>/publish', methods=['POST'])
@login_required
def publish_workspace_deck(item_id):
    return _document(publications.publish, item_id, write=True)


@main_bp.route('/api/deck/save', methods=['POST'])
@login_required
def save_deck():
    # Compatibility URL, NOT a second write path. Requires a saved document.
    return _document(publications.publish, write=True, saved_alias=True)


@main_bp.route('/api/workspace/item/<item_id>/shares')
@login_required
def workspace_shares(item_id):
    return _document(publications.links, item_id)


@main_bp.route('/api/deck/<deck_id>/revoke', methods=['POST'])
@login_required
def revoke_deck(deck_id):
    return _document(publications.revoke, deck_id, write=True)


@main_bp.route('/api/deck/<deck_id>/releases')
@login_required
def deck_releases(deck_id):
    return _document(publications.history, deck_id)


@main_bp.route('/api/deck/<deck_id>')
def get_deck(deck_id):
    return _document(publications.detail, deck_id, request.args.get('redirect_policy', 'original'))


@main_bp.route('/api/decks/public')
def get_public_decks():
    return _document(publications.listing, request.args.get('q', '').strip())


@main_bp.route('/api/admin/decks')
@admin_required
def get_all_decks():
    return _document(publications.listing, request.args.get('q', '').strip(), True,
                     request.args.get('all', 'false').lower() == 'true')


@main_bp.route('/api/admin/deck/<deck_id>')
@admin_required
def get_deck_detail(deck_id):
    return _document(publications.detail, deck_id, 'original', True)
