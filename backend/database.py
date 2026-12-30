import json
import uuid
import psycopg2
import psycopg2.extras
import config
from services.limitless_decks.schema import LIMITLESS_SCHEMA_SQL
from migration_bundle import migrations, DIRECTORY
from services.ai_assistant.schema import ai_schema_sql

# 使用 RealDictCursor 讓查詢結果可以像 dict 一樣用 column name 取值
def get_db_connection():
    try:
        from services.update_jobs import guard_connection
        if not config.DATABASE_URL:
            raise RuntimeError('DATABASE_URL is required')
        conn = psycopg2.connect(config.DATABASE_URL, connect_timeout=5,
            options='-c timezone=UTC -c lock_timeout=3000 -c statement_timeout=30000 -c idle_in_transaction_session_timeout=60000')
        conn.cursor_factory = psycopg2.extras.RealDictCursor
        conn.autocommit = False
        return guard_connection(conn)
    except Exception as e:
        print(f"DB Connection Error: {e}")
        return None


# Compatibility with Phase 1 tooling; do not keep a second copy of the DDL.
JP_EXPANSION_PHASE1_DDL = tuple(p.read_text(encoding='utf8') for p in DIRECTORY.glob('005_*.sql'))

# 判斷「某 jp_expansion_sets 行 (alias s) 已經有 jp_cards (alias c) 收錄」嘅共用條件。
# 優先用 card_set_code slug；兼容舊行（set_code 本身已經係 slug，例如 SV-P）及以
# set_name 完全相同作最後回退。detect_new_jp_expansion_codes 與 data_health 共用。
JP_EXPANSION_CARD_MATCH_SQL = """(
    (COALESCE(s.card_set_code, '') <> '' AND UPPER(c.set_code) = UPPER(s.card_set_code))
    OR UPPER(c.set_code) = UPPER(s.set_code)
    OR (COALESCE(s.set_name, '') <> '' AND c.set_name = s.set_name)
)"""


# ==========================================
# 卡牌查詢
# ==========================================

# processed_cards 欄位結構唔會喺 process 運行期間變，cache 住免得每次查 information_schema
_processed_columns_cache = None

def _processed_card_columns(cursor):
    global _processed_columns_cache
    if _processed_columns_cache is None:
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
        result = {row['column_name'] for row in cursor.fetchall()}
        # table 仲未建（例如 deploy 早期）就唔好 cache 空結果
        _processed_columns_cache = result or None
    return _processed_columns_cache

def _logic_select_fields(columns):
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
    return select_fields

def _logic_from_row(row):
    predicates = row.get('predicates') or []
    if isinstance(predicates, str):
        try:
            predicates = json.loads(predicates)
        except Exception:
            predicates = []
    if predicates:
        return {
            "version": row.get('extractor_version'),
            "scope": row.get('extractor_version'),
            "source_language": row.get('source_language'),
            "source_card_id": row.get('source_card_id'),
            "source_text_hash": row.get('source_text_hash'),
            "predicates": predicates,
            "validation_errors": row.get('validation_errors') or [],
        }
    if row.get('logic_json'):
        if isinstance(row['logic_json'], dict):
            return row['logic_json']
        try:
            return json.loads(row['logic_json'])
        except Exception:
            pass
    return None

def get_card_logic_batch(card_ids):
    """批次查多張卡嘅 logic，回傳 {card_id: logic_dict}。

    查法同 get_card_logic 一致（先 processed_cards 直查，再經 jp_cards 同 set_number 對應），
    但全程一條 connection 一個 query，畀匯入牌組等逐張查會好慢嘅場景用。
    """
    ids = []
    seen = set()
    for card_id in (card_ids or []):
        value = str(card_id or '').strip()
        if value and value not in seen:
            seen.add(value)
            ids.append(value)
    if not ids:
        return {}
    conn = get_db_connection()
    if not conn:
        return {}
    try:
        cursor = conn.cursor()
        columns = _processed_card_columns(cursor)
        select_fields = _logic_select_fields(columns)
        cte_select = ", ".join(f"{expr} AS {name}" for name, expr in select_fields)
        final_select = ", ".join(name for name, _ in select_fields)
        # 同單卡版一致：card_id 同佢嘅 base_id（去尾段）都入 SQL 查
        lookup_ids = []
        lookup_seen = set()
        for card_id in ids:
            for value in (card_id, card_id.rsplit('.', 1)[0] if '.' in card_id else ''):
                if value and value not in lookup_seen:
                    lookup_seen.add(value)
                    lookup_ids.append(value)
        cursor.execute(
            f"""
            WITH candidate_logic AS (
                SELECT 0 AS priority, pc.card_id AS matched_id, {cte_select}
                FROM processed_cards pc
                WHERE pc.card_id = ANY(%s)
                UNION ALL
                SELECT 1 AS priority, c.card_id AS matched_id, {cte_select}
                FROM cards c
                JOIN jp_cards j
                  ON c.set_code = j.set_code
                 AND split_part(c.set_number, '/', 1) ~ '^[0-9]+$'
                 AND split_part(j.set_number, '/', 1) ~ '^[0-9]+$'
                 AND split_part(c.set_number, '/', 1)::int = split_part(j.set_number, '/', 1)::int
                JOIN processed_cards pc ON pc.card_id = j.card_id AND j.source_system='official_jp'
                WHERE c.card_id = ANY(%s)
            )
            SELECT matched_id, priority, {final_select}
            FROM candidate_logic
            ORDER BY matched_id, priority
            """,
            (lookup_ids, lookup_ids),
        )
        rows_by_id = {}
        for row in cursor.fetchall():
            item = dict(row)
            matched_id = str(item.pop('matched_id') or '')
            priority = int(item.pop('priority') or 0)
            rows_by_id.setdefault(matched_id, []).append((priority, item))

        results = {}
        for card_id in ids:
            base_id = card_id.rsplit('.', 1)[0] if '.' in card_id else ''
            candidates = list(rows_by_id.get(card_id, []))
            if base_id and base_id != card_id:
                candidates.extend(rows_by_id.get(base_id, []))
            # 原單卡版語義：候選按 priority 排（0 先），攞第一個有 logic 嘅
            for _, row in sorted(candidates, key=lambda pair: pair[0]):
                logic = _logic_from_row(row)
                if logic is not None:
                    results[card_id] = logic
                    break
        return results
    except Exception:
        return {}
    finally:
        conn.close()

def get_card_logic(card_id):
    if not card_id:
        return None
    return get_card_logic_batch([card_id]).get(str(card_id))

# ==========================================
# 工作區
# ==========================================

def build_tree(items):
    item_map = {item['id']: {**item, 'children': []} for item in items}
    tree = []
    for item in items:
        node = item_map[item['id']]
        parent_id = item.get('parent_id')
        if parent_id and parent_id in item_map:
            item_map[parent_id]['children'].append(node)
        else:
            tree.append(node)
    return tree

def get_user_workspace_tree(user_id):
    conn = get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, name, parent_id, item_type, content, sort_order, created_at, updated_at
            FROM user_workspace
            WHERE user_id = %s
            ORDER BY sort_order ASC, created_at ASC
        """, (user_id,))
        rows = cursor.fetchall()
        items = []
        for row in rows:
            item = {
                'id': row['id'],
                'name': row['name'],
                'parent_id': row['parent_id'],
                'type': row['item_type'],
                'sort_order': row['sort_order'],
                'created_at': str(row['created_at']) if row['created_at'] else None,
                'updated_at': str(row['updated_at']) if row['updated_at'] else None
            }
            if row['item_type'] == 'deck':
                try:
                    item['content'] = json.loads(row['content']) if row['content'] else []
                    item['card_count'] = len(item['content'])
                except Exception:
                    item['content'] = []
                    item['card_count'] = 0
            items.append(item)
        return build_tree(items)
    except Exception as e:
        print(f"Get workspace tree error: {e}")
        return []
    finally:
        conn.close()

def create_workspace_item(user_id, name, item_type, parent_id=None, content=None):
    conn = get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        item_id = str(uuid.uuid4())
        content_json = json.dumps(content or [], ensure_ascii=False)
        cursor.execute("""
            SELECT COALESCE(MAX(sort_order), -1) + 1 as next_order
            FROM user_workspace
            WHERE user_id = %s AND (parent_id = %s OR (parent_id IS NULL AND %s IS NULL))
        """, (user_id, parent_id, parent_id))
        next_order = cursor.fetchone()['next_order']
        cursor.execute("""
            INSERT INTO user_workspace (id, user_id, name, parent_id, item_type, content, sort_order)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (item_id, user_id, name, parent_id, item_type, content_json, next_order))
        conn.commit()
        return {
            'id': item_id, 'name': name, 'type': item_type,
            'parent_id': parent_id, 'content': content or [], 'sort_order': next_order
        }
    except Exception as e:
        conn.rollback()
        print(f"Create workspace item error: {e}")
        return None
    finally:
        conn.close()

def update_workspace_item(item_id, user_id, **kwargs):
    conn = get_db_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM user_workspace WHERE id = %s AND user_id = %s", (item_id, user_id))
        if not cursor.fetchone():
            return False
        updates = []
        values = []
        if 'name' in kwargs:
            updates.append("name = %s")
            values.append(kwargs['name'])
        if 'content' in kwargs:
            updates.append("content = %s")
            values.append(json.dumps(kwargs['content'], ensure_ascii=False))
        if 'parent_id' in kwargs:
            updates.append("parent_id = %s")
            values.append(kwargs['parent_id'])
        if 'sort_order' in kwargs:
            updates.append("sort_order = %s")
            values.append(kwargs['sort_order'])
        if updates:
            updates.append("updated_at = CURRENT_TIMESTAMP")
            sql = f"UPDATE user_workspace SET {', '.join(updates)} WHERE id = %s AND user_id = %s"
            values.extend([item_id, user_id])
            cursor.execute(sql, values)
            conn.commit()
        return True
    except Exception as e:
        conn.rollback()
        print(f"Update workspace item error: {e}")
        return False
    finally:
        conn.close()

def delete_workspace_item(item_id, user_id):
    conn = get_db_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, item_type FROM user_workspace WHERE id = %s AND user_id = %s", (item_id, user_id))
        if not cursor.fetchone():
            return False
        def _delete_children(pid):
            cursor.execute("SELECT id FROM user_workspace WHERE parent_id = %s AND user_id = %s", (pid, user_id))
            for child in cursor.fetchall():
                _delete_children(child['id'])
                cursor.execute("DELETE FROM user_workspace WHERE id = %s", (child['id'],))
        _delete_children(item_id)
        cursor.execute("DELETE FROM user_workspace WHERE id = %s AND user_id = %s", (item_id, user_id))
        conn.commit()
        return True
    except Exception as e:
        conn.rollback()
        print(f"Delete workspace item error: {e}")
        return False
    finally:
        conn.close()

def get_workspace_item(item_id, user_id):
    conn = get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, name, parent_id, item_type, content, sort_order, created_at, updated_at
            FROM user_workspace WHERE id = %s AND user_id = %s
        """, (item_id, user_id))
        row = cursor.fetchone()
        if not row:
            return None
        item = {
            'id': row['id'], 'name': row['name'], 'parent_id': row['parent_id'],
            'type': row['item_type'], 'sort_order': row['sort_order'],
            'created_at': str(row['created_at']) if row['created_at'] else None,
            'updated_at': str(row['updated_at']) if row['updated_at'] else None
        }
        if row['item_type'] == 'deck':
            try:
                item['content'] = json.loads(row['content']) if row['content'] else []
            except Exception:
                item['content'] = []
        return item
    except Exception as e:
        print(f"Get workspace item error: {e}")
        return None
    finally:
        conn.close()

# ==========================================
# 初始化 (delegates to init_db.py for schema)
# ==========================================

def _workspace_card_count(content):
    if isinstance(content, list):
        return len(content)
    return 0

def _workspace_timeline_row(row):
    if not row:
        return None
    return {
        'id': row['id'],
        'item_id': row['item_id'],
        'action': row['action'],
        'source': row['source'],
        'card_count': row['card_count'] or 0,
        'created_at': str(row['created_at']) if row['created_at'] else None,
    }

def _insert_workspace_timeline(cursor, item_id, user_id, action, source, content):
    timeline_id = str(uuid.uuid4())
    content = content if isinstance(content, list) else []
    content_json = json.dumps(content, ensure_ascii=False)
    cursor.execute("""
        INSERT INTO user_workspace_timeline
            (id, item_id, user_id, action, source, content_json, card_count)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id, item_id, action, source, card_count, created_at
    """, (
        timeline_id,
        item_id,
        user_id,
        (action or '編輯牌組')[:120],
        (source or 'editor')[:80],
        content_json,
        _workspace_card_count(content),
    ))
    row = cursor.fetchone()
    cursor.execute("""
        DELETE FROM user_workspace_timeline
        WHERE item_id = %s
          AND user_id = %s
          AND id NOT IN (
              SELECT id
              FROM user_workspace_timeline
              WHERE item_id = %s AND user_id = %s
              ORDER BY created_at DESC
              LIMIT 50
          )
    """, (item_id, user_id, item_id, user_id))
    return _workspace_timeline_row(row)

def create_workspace_timeline(item_id, user_id, action='編輯牌組', source='editor', content=None):
    conn = get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, item_type, content
            FROM user_workspace
            WHERE id = %s AND user_id = %s
        """, (item_id, user_id))
        item = cursor.fetchone()
        if not item or item['item_type'] != 'deck':
            return None
        if content is None:
            try:
                content = json.loads(item['content']) if item['content'] else []
            except Exception:
                content = []
        timeline = _insert_workspace_timeline(cursor, item_id, user_id, action, source, content)
        conn.commit()
        return timeline
    except Exception as e:
        conn.rollback()
        print(f"Create workspace timeline error: {e}")
        return None
    finally:
        conn.close()

def get_workspace_timeline(item_id, user_id, limit=50):
    conn = get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id
            FROM user_workspace
            WHERE id = %s AND user_id = %s AND item_type = 'deck'
        """, (item_id, user_id))
        if not cursor.fetchone():
            return []
        cursor.execute("""
            SELECT id, item_id, action, source, card_count, created_at
            FROM user_workspace_timeline
            WHERE item_id = %s AND user_id = %s
            ORDER BY created_at DESC
            LIMIT %s
        """, (item_id, user_id, min(int(limit or 50), 50)))
        return [_workspace_timeline_row(row) for row in cursor.fetchall()]
    except Exception as e:
        print(f"Get workspace timeline error: {e}")
        return []
    finally:
        conn.close()

def restore_workspace_timeline(item_id, user_id, timeline_id):
    conn = get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, item_type
            FROM user_workspace
            WHERE id = %s AND user_id = %s
            FOR UPDATE
        """, (item_id, user_id))
        item = cursor.fetchone()
        if not item or item['item_type'] != 'deck':
            return None
        cursor.execute("""
            SELECT content_json, created_at
            FROM user_workspace_timeline
            WHERE id = %s AND item_id = %s AND user_id = %s
        """, (timeline_id, item_id, user_id))
        snapshot = cursor.fetchone()
        if not snapshot:
            return None
        try:
            content = json.loads(snapshot['content_json']) if snapshot['content_json'] else []
        except Exception:
            content = []
        content_json = json.dumps(content, ensure_ascii=False)
        cursor.execute("""
            UPDATE user_workspace
            SET content = %s, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s AND user_id = %s
        """, (content_json, item_id, user_id))
        timeline = _insert_workspace_timeline(
            cursor,
            item_id,
            user_id,
            '還原版本',
            'timeline_restore',
            content,
        )
        conn.commit()
        return {'content': content, 'timeline': timeline}
    except Exception as e:
        conn.rollback()
        print(f"Restore workspace timeline error: {e}")
        return None
    finally:
        conn.close()

def _verify(cursor, bundle):
    cursor.execute('SELECT name,checksum FROM schema_migrations')
    if {r['name']: r['checksum'] for r in cursor.fetchall()} != {k: v[0] for k, v in bundle.items()}:
        raise RuntimeError('Missing, modified or unknown migrations')
    for table, columns in {
        'crawler_sources': 'source,checked_at,changed_at,last_complete_at,content_hash,entries',
        'crawler_manifests': 'source,set_code,expected_count,ids,gaps,content_hash,state,next_page,retry_at',
        'crawler_pages': 'source,set_code,page,ids,content_hash,checked_at',
        'crawler_items': 'source,set_code,item_id,content_hash,checked_at',
        'crawler_retries': 'source,scope,item_id,error,attempts',
        'cards': 'image_url,image_status,artist',
        'identity_outbox': 'stage,entity_id,input_version,payload,done_at',
        'card_promotions': 'temp_id,official_id,before_state,after_state,evidence,reversed_at',
        'card_redirects': 'source_id,target_id,reason',
        'user_workspace': 'promotion_revision',
        'card_logic_versions': 'card_id,source_hash,extractor_version,scope,status,diagnostics,superseded_at',
        'mapping_decisions': 'source,external_key,target_id,priority,version,status',
        'mapping_scan': 'variant_id,state,checked_at,retry_at',
        'rate_limit_events': 'action,ip,ts',
        'anon_quota': 'ip,day,count',
        'processed_cards': 'predicates,source_text_hash,extractor_version',
        'expansion_sets': 'set_code,set_name,series,sort_order,last_updated,checked_at',
        'jp_expansion_sets': 'set_code,set_name,series,sort_order,last_updated,pg_id,card_set_code',
        'jp_cards': 'source_system,set_total,image_url,image_status,artist',
        'logical_cards': ('logical_card_key,card_supertype,card_subtype,canonical_jp_name,canonical_tw_name,'
                          'canonical_en_name,hp,element_type,stage,regulation_marks,rules_fingerprint,'
                          'processed_card_id,metadata_json,created_at,updated_at'),
        'card_printings': ('logical_card_key,printing_id,region,source_system,set_code,set_number,normalized_number,'
                           'jp_pivot_key,regulation_mark,rarity,artist,image_url,local_image_path,is_provisional,'
                           'legacy_card_id,created_at,updated_at'),
        'external_card_aliases': ('id,source,external_key,printing_id,logical_card_key,locale,display_name,'
                                 'set_code,set_number,extra_json,confidence,updated_at'),
        'card_locale_bindings': ('id,source_key,source_lang,source_set_code,source_set_number,source_name,'
                                'tw_card_id,tw_name,tw_set_code,tw_set_number,status,method,context,reviewed_by,'
                                'reviewed_at,created_at,updated_at,printing_id,logical_card_key'),
        'id_mapping': 'external_variant_id,local_card_id,confidence,score,matched_at,match_detail,source',
        'update_job_runs': ('run_id,pipeline,scope,slot_key,idempotency_key,params_hash,trigger_source,actor,status,'
                            'epoch,attempt,retry_at,cancel_requested_at,started_at,finished_at,planned_count,'
                            'committed_inserted,committed_updated,verified_unchanged,quarantined_count,'
                            'failed_count,pending_count,summary_json,error_message,created_at,updated_at'),
        'update_resource_leases': 'scope,owner_id,run_id,epoch,acquired_at,lease_until,heartbeat_at,metadata_json',
        'update_job_attempts': 'run_id,attempt,epoch,status,finished_at,summary_json',
        'update_cursors': 'source,next_page',
        'update_host_limits': 'host,next_at,permits',
        'auto_update_runs': 'id,run_id,attempt,service,kind,success,message,started_at,finished_at,stats_json,failure_count',
        'imported_decks': 'card_list,updated_at,list_updated_at,detail_updated_at,detail_generation,detail_status,raw_detail_json,detail_error',
        'shop_detail_queue': 'deck_code,source,state,attempts,last_error,raw_payload,enqueued_at,updated_at,retry_at',
        'shop_source_bounds': 'source_path,known_pages,per_page,last_page_count,known_total,probe_status,last_verified_at,last_checked_at,last_error',
        'deck_search_index_staging': 'generation,deck_id,card_name,count',
        'deck_search_index_state': 'id,active_generation,rebuilt_at',
        'limitless_deck_cards': 'deck_id,mode,language,binding_source,generation,binding_confidence',
        'limitless_deck_snapshots': 'deck_id,mode,language,generation,raw_hash,card_count,line_count,status,gap_reason,fetched_at',
        'limitless_deck_staging': 'deck_id,mode,language,generation,raw_hash,title,raw_text,cards_json,staged_at',
        'limitless_tournament_deck_entries': 'entry_id,tournament_id,deck_id,is_active,retired_at,snapshot_generation',
        'format_meta_state': 'id,reset_epoch,last_reset_at,last_reset_by',
        'format_meta_reset_backups': 'id,reset_epoch,actor,briefs_json,cache_count,created_at',
        'format_brief_revisions': 'id,combo_key,revision,reset_epoch,source,verified,actor,note,label_zh,analysis,created_at',
        'format_archetype_briefs': ('combo_key,revision,reset_epoch,analysis_source,verified,verified_by,verified_at,'
                                    'pending_proposal,proposal_base_revision,proposal_reset_epoch,proposal_status,'
                                    'proposal_created_at,profile_version,sample_version'),
        'format_window_cache': 'cache_key,payload,computed_at,version_stamp,reset_epoch',
        'card_role_label_progress': 'card_id,processed_at,attempt_count,card_text_hash,model_version,rules_version,outcome,last_error',
        'card_role_tags': 'id,card_id,role,status,reviewed_by,card_text_hash,model_version,rules_version',
        'regulation_state': 'id,version,updated_at',
        'ai_embedding_cursors': 'source_key,last_key,regulation_version,model,completed_at,updated_at',
        'data_health_reports': 'id,trigger,needs_repair,acknowledged,repair_started,data_generation,probes_json,repair_plan_json',
    }.items():
        cursor.execute(f'SELECT {columns} FROM {table} LIMIT 0')
    for index in ('uq_current_logic','uq_card_promotion','idx_identity_pending','uq_update_job_slot','uq_update_job_idempotency','uq_deck_search_index_deck_card',
                  'idx_update_job_active','idx_id_mapping_confidence','idx_jp_expansion_sets_card_set_code',
                  'idx_imported_decks_detail_status','idx_shop_detail_queue_state_updated','idx_dsi_staging_gen_deck',
                  'idx_limitless_deck_cards_gen','idx_limitless_snapshots_status','idx_limitless_entries_active',
                  'idx_format_brief_revisions_key'):
        cursor.execute('SELECT 1 FROM pg_index WHERE indexrelid=%s::regclass AND indisvalid', (index,))
        if not cursor.fetchone():
            raise RuntimeError(f'Missing required index {index}')


def verify_schema():
    conn = get_db_connection()
    if not conn:
        raise RuntimeError('Database unavailable')
    try:
        _verify(conn.cursor(), migrations())
    finally:
        conn.close()


def init_db():
    """Serialize the base schema, versioned upgrades and readiness in ONE transaction."""
    bundle = migrations()
    conn = get_db_connection()
    if not conn:
        raise RuntimeError('Database unavailable during initialization')
    try:
        cursor = conn.cursor()
        cursor.execute("SET LOCAL lock_timeout = '20s'; SET LOCAL statement_timeout = '120s'")
        cursor.execute('SELECT pg_advisory_xact_lock(2026123001)')
        cursor.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            name TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP)""")
        cursor.execute('SELECT name,checksum FROM schema_migrations')
        applied = {r['name']: r['checksum'] for r in cursor.fetchall()}
        if (set(applied) != set(list(bundle)[:len(applied)]) or
                any(bundle.get(k, (None,))[0] != v for k, v in applied.items())):
            raise RuntimeError('Modified or missing applied migration')
        if len(applied) == len(bundle):
            # Never rerun legacy ALTERs or re-create empty tables over a damaged installation.
            _verify(cursor, bundle)
            conn.commit()
            return
        # Support installations predating both initializers, before creating indexes.
        cursor.execute("""ALTER TABLE IF EXISTS cards
            ADD COLUMN IF NOT EXISTS japanese_name VARCHAR, ADD COLUMN IF NOT EXISTS evolution_stage VARCHAR,
            ADD COLUMN IF NOT EXISTS evolves_from VARCHAR, ADD COLUMN IF NOT EXISTS set_code VARCHAR,
            ADD COLUMN IF NOT EXISTS set_name VARCHAR, ADD COLUMN IF NOT EXISTS set_number VARCHAR,
            ADD COLUMN IF NOT EXISTS jp_id VARCHAR, ADD COLUMN IF NOT EXISTS regulation_flags VARCHAR,
            ADD COLUMN IF NOT EXISTS regulation_mark VARCHAR DEFAULT '', ADD COLUMN IF NOT EXISTS description TEXT DEFAULT ''""")
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS cards (
            card_id VARCHAR PRIMARY KEY,
            image_file TEXT,
            card_type VARCHAR NOT NULL CHECK (card_type IN ('Pokémon', 'Trainer', 'Energy')),
            name TEXT NOT NULL,
            sub_type VARCHAR,
            hp INTEGER,
            element_type VARCHAR,
            weakness_type VARCHAR,
            weakness_value VARCHAR,
            resistance_type VARCHAR,
            resistance_value VARCHAR,
            retreat_cost INTEGER,
            skills_json JSONB,
            rarity VARCHAR,
            processing_status INTEGER DEFAULT 0,
            japanese_name VARCHAR,
            evolution_stage VARCHAR,
            evolves_from VARCHAR,
            set_code VARCHAR,
            set_number VARCHAR,
            set_name VARCHAR,
            jp_id VARCHAR,
            regulation_flags VARCHAR,
            regulation_mark VARCHAR DEFAULT '',
            description TEXT DEFAULT '',
            flavor_text TEXT,
            pokedex_number VARCHAR,
            pokedex_category VARCHAR,
            height VARCHAR,
            weight VARCHAR
        )
        """)
        cursor.execute("ALTER TABLE cards ADD COLUMN IF NOT EXISTS source VARCHAR DEFAULT 'official'")
        cursor.execute("ALTER TABLE cards ADD COLUMN IF NOT EXISTS replaced_by VARCHAR")
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_cards_set_code ON cards(set_code)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_cards_set_code_number ON cards(set_code, set_number)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS decks (
            id VARCHAR PRIMARY KEY,
            name TEXT,
            content TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            is_public INTEGER DEFAULT 0,
            user_id VARCHAR
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id VARCHAR PRIMARY KEY,
            username VARCHAR UNIQUE NOT NULL,
            email VARCHAR UNIQUE,
            password_hash VARCHAR NOT NULL,
            role VARCHAR DEFAULT 'user',
            is_verified INTEGER DEFAULT 0,
            ai_enabled INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        # 兼容舊庫：欄位可能不存在
        cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS ai_enabled INTEGER DEFAULT 0")

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_workspace (
            id VARCHAR PRIMARY KEY,
            user_id VARCHAR NOT NULL,
            name VARCHAR NOT NULL,
            parent_id VARCHAR DEFAULT NULL,
            item_type VARCHAR NOT NULL CHECK (item_type IN ('folder', 'deck')),
            content TEXT DEFAULT '[]',
            sort_order INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_workspace_timeline (
            id VARCHAR PRIMARY KEY,
            item_id VARCHAR NOT NULL REFERENCES user_workspace(id) ON DELETE CASCADE,
            user_id VARCHAR NOT NULL,
            action TEXT,
            source TEXT,
            content_json TEXT NOT NULL,
            card_count INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_workspace_timeline_item_created
        ON user_workspace_timeline(item_id, created_at DESC)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS expansion_sets (
            set_code VARCHAR PRIMARY KEY,
            set_name VARCHAR,
            series VARCHAR DEFAULT '',
            sort_order INTEGER DEFAULT 999999,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS jp_cards (
            card_id VARCHAR PRIMARY KEY,
            image_file TEXT,
            card_type VARCHAR NOT NULL CHECK (card_type IN ('Pokémon', 'Trainer', 'Energy')),
            name TEXT NOT NULL,
            sub_type VARCHAR,
            hp INTEGER,
            element_type VARCHAR,
            weakness_type VARCHAR,
            weakness_value VARCHAR,
            resistance_type VARCHAR,
            resistance_value VARCHAR,
            retreat_cost INTEGER,
            skills_json JSONB,
            rarity VARCHAR,
            processing_status INTEGER DEFAULT 0,
            chinese_name VARCHAR,
            evolution_stage VARCHAR,
            evolves_from VARCHAR,
            set_code VARCHAR,
            set_number VARCHAR,
            set_total VARCHAR,
            set_name VARCHAR,
            regulation_flags VARCHAR,
            regulation_mark VARCHAR DEFAULT '',
            description TEXT DEFAULT '',
            flavor_text TEXT,
            pokedex_number VARCHAR,
            pokedex_category VARCHAR,
            height VARCHAR,
            weight VARCHAR
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_jp_cards_name ON jp_cards(name)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_jp_cards_set_code ON jp_cards(set_code)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_jp_cards_set_code_number ON jp_cards(set_code, set_number)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS jp_expansion_sets (
            set_code VARCHAR PRIMARY KEY,
            set_name VARCHAR,
            series VARCHAR DEFAULT '',
            sort_order INTEGER DEFAULT 999999,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            pg_id VARCHAR,
            card_set_code VARCHAR
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS imported_decks (
            id SERIAL PRIMARY KEY,
            deck_code VARCHAR UNIQUE,
            name VARCHAR,
            imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            deck_date VARCHAR,
            title VARCHAR,
            image_url TEXT,
            tags TEXT,
            card_list TEXT DEFAULT '[]'
        )
        """)
        cursor.execute("""
        ALTER TABLE imported_decks
            ADD COLUMN IF NOT EXISTS card_list TEXT DEFAULT '[]'
        """)
        # ptcgtw.shop 新結構欄位（列表頁完整欄位 + 詳情更新時間）
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS source VARCHAR(16) DEFAULT 'jp'")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS source_url TEXT")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS deck_name TEXT")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS event_name TEXT")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS report_text TEXT")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS images_json TEXT")
        cursor.execute("ALTER TABLE imported_decks ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_imported_decks_deck_date_desc ON imported_decks(deck_date DESC)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_imported_decks_updated_at ON imported_decks(updated_at)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS deck_cards (
            id SERIAL PRIMARY KEY,
            deck_id INTEGER REFERENCES imported_decks(id) ON DELETE CASCADE,
            local_card_id VARCHAR,
            quantity INTEGER
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS id_mapping (
            external_variant_id INTEGER PRIMARY KEY,
            local_card_id VARCHAR
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS processed_cards (
            card_id VARCHAR PRIMARY KEY,
            card_name VARCHAR,
            original_text TEXT,
            logic_json TEXT,
            status VARCHAR,
            attempts INTEGER DEFAULT 0,
            last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_changes (
            id SERIAL PRIMARY KEY,
            card_id VARCHAR,
            change_json TEXT,
            reason TEXT,
            status VARCHAR,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS api_logs (
            id SERIAL PRIMARY KEY,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            provider VARCHAR,
            model VARCHAR,
            status VARCHAR,
            duration REAL,
            tokens_in INTEGER,
            tokens_out INTEGER,
            error_msg TEXT
        )
        """)

        # 動態 AI 設定（admin 面板可編輯 LLM/Agent 配置，覆蓋環境變量）
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_settings (
            key VARCHAR PRIMARY KEY,
            value TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS deck_search_index (
            deck_id INTEGER REFERENCES imported_decks(id) ON DELETE CASCADE,
            card_name TEXT NOT NULL,
            count INTEGER DEFAULT 1,
            CONSTRAINT uq_deck_search_index_deck_card UNIQUE (deck_id, card_name)
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_dsi_deck ON deck_search_index(deck_id)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_dsi_name ON deck_search_index(card_name)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_dsi_deck_card_name ON deck_search_index(deck_id, card_name)
        """)

        # 自動更新執行歷史（JP 牌組 / Limitless 每日更新的每次執行結果）
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS auto_update_runs (
            id SERIAL PRIMARY KEY,
            service VARCHAR(32) NOT NULL,
            kind VARCHAR(32) DEFAULT '',
            started_at TIMESTAMP,
            finished_at TIMESTAMP,
            success BOOLEAN,
            message TEXT,
            stats_json TEXT,
            failure_count INTEGER DEFAULT 0
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_auto_update_runs_started ON auto_update_runs(started_at DESC)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS regulation_settings (
            mark VARCHAR PRIMARY KEY,
            is_standard BOOLEAN DEFAULT FALSE
        )
        """)
        # 預設標準賽季字母 (F, G, H, I, J)
        cursor.execute("""
        INSERT INTO regulation_settings (mark, is_standard)
        VALUES ('F', TRUE), ('G', TRUE), ('H', TRUE), ('I', TRUE), ('J', TRUE)
        ON CONFLICT (mark) DO NOTHING
        """)

        # 效果角色標籤（card_roles）：LLM 提取 + 人工審核的粗粒度功能角色
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS card_role_tags (
            id SERIAL PRIMARY KEY,
            card_id VARCHAR NOT NULL,
            role VARCHAR NOT NULL,
            params JSONB DEFAULT '{}'::jsonb,
            evidence_span TEXT NOT NULL,
            source VARCHAR DEFAULT 'llm',
            confidence REAL DEFAULT 0,
            status VARCHAR DEFAULT 'pending',
            validation_errors TEXT[] DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            reviewed_at TIMESTAMP,
            UNIQUE (card_id, role, params)
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_card_role_tags_status ON card_role_tags(status)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_card_role_tags_card ON card_role_tags(card_id)
        """)
        # 標註進度：記錄已由 LLM 處理過的 card_id（支援中斷續跑、避免重複花費）
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS card_role_label_progress (
            card_id VARCHAR PRIMARY KEY,
            processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            attempt_count INTEGER DEFAULT 1
        )
        """)

        cursor.execute(LIMITLESS_SCHEMA_SQL)
        from services.limitless_decks.meta_field import SCHEMA_SQL
        cursor.execute(SCHEMA_SQL)
        cursor.execute("SELECT 1 FROM pg_available_extensions WHERE name='pg_trgm'")
        if cursor.fetchone():
            cursor.execute('CREATE EXTENSION IF NOT EXISTS pg_trgm')
        cursor.execute("SELECT 1 FROM pg_available_extensions WHERE name='vector'")
        vector = bool(cursor.fetchone())
        cursor.execute(ai_schema_sql(vector=vector))
        if not vector:
            print('Optional pgvector unavailable: embedding search disabled', flush=True)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS data_health_reports (
            id SERIAL PRIMARY KEY,
            trigger VARCHAR(32) DEFAULT 'manual',
            started_at TIMESTAMP,
            finished_at TIMESTAMP,
            summary_json TEXT,
            needs_repair BOOLEAN DEFAULT FALSE,
            acknowledged BOOLEAN DEFAULT FALSE,
            repair_started BOOLEAN DEFAULT FALSE
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_data_health_reports_started
        ON data_health_reports(started_at DESC)
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS provisional_cards (
            id SERIAL PRIMARY KEY,
            temp_card_id VARCHAR UNIQUE NOT NULL,
            name TEXT,
            japanese_name TEXT,
            english_name TEXT,
            card_type VARCHAR,
            sub_type VARCHAR,
            hp INTEGER,
            element_type VARCHAR,
            skills_json JSONB,
            rarity VARCHAR,
            set_code VARCHAR,
            set_number VARCHAR,
            description TEXT,
            image_file TEXT,
            raw_ai_json JSONB,
            status VARCHAR DEFAULT 'pending',
            replaced_by VARCHAR,
            created_by VARCHAR,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_provisional_cards_status
        ON provisional_cards(status)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_provisional_cards_name
        ON provisional_cards(name)
        """)
        for name, (checksum, sql) in bundle.items():
            if name not in applied:
                cursor.execute(sql)
                cursor.execute('INSERT INTO schema_migrations(name,checksum) VALUES (%s,%s)', (name, checksum))
        _verify(cursor, bundle)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
