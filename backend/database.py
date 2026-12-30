import json
import uuid
import psycopg2
import psycopg2.extras
import config
from services.limitless_decks.schema import LIMITLESS_SCHEMA_SQL
from services.ai_assistant.schema import ai_schema_sql

# 使用 RealDictCursor 讓查詢結果可以像 dict 一樣用 column name 取值
def get_db_connection():
    try:
        conn = psycopg2.connect(config.DATABASE_URL)
        conn.cursor_factory = psycopg2.extras.RealDictCursor
        conn.autocommit = False
        return conn
    except Exception as e:
        print(f"DB Connection Error: {e}")
        return None


def _ensure_expansion_table_ready(cursor, table):
    """冪等地令系列表具備 sort_order 欄位同 set_code 唯一約束，並清走重複行。

    生產環境舊庫可能冇 sort_order 欄位又或者有重複 set_code（早期冇唯一約束造成），
    會令之後所有 UPSERT 靜默失敗。呢個函式每次 sync 前都可以安全重跑。

    用 SAVEPOINT 隔離每個步驟，任何一步失敗只回滾該步，唔會拖冧外層交易
    （例如 init_db 嘅單一交易，裡面仲有其他未 commit 嘅 DDL）。
    """
    def _run(sql):
        try:
            cursor.execute("SAVEPOINT _ensure_exp")
        except Exception:
            return
        try:
            cursor.execute(sql)
            cursor.execute("RELEASE SAVEPOINT _ensure_exp")
        except Exception:
            try:
                cursor.execute("ROLLBACK TO SAVEPOINT _ensure_exp")
                cursor.execute("RELEASE SAVEPOINT _ensure_exp")
            except Exception:
                pass

    _run(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 999999")
    # 移除重複 set_code，保留 last_updated 最新嘅一行（時間相同時保留實體位置較後者）
    _run(
        f"""
        DELETE FROM {table} a
        USING {table} b
        WHERE a.set_code = b.set_code
          AND (
                a.last_updated < b.last_updated
             OR (a.last_updated = b.last_updated AND a.ctid < b.ctid)
          )
        """
    )
    # 保證 set_code 有唯一索引，令 ON CONFLICT (set_code) 生效
    _run(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_set_code_key ON {table} (set_code)")

    if table == 'jp_expansion_sets':
        # Phase 1：jp_expansion_sets.set_code 係官方搜尋頁 JS 嘅數字 pg（如 "954"），
        # 但 jp_cards.set_code 係詳情頁 /ex/M5/ 嘅網址 slug（如 "M5"）。
        # 保留 set_code（= pg，現有 API / crawl_expansion_card_ids 仍用佢做 ?pg=）
        # 同時新增 pg_id（明確嘅官方數字 ID）同 card_set_code（對應 jp_cards.set_code 嘅 slug）。
        for sql in JP_EXPANSION_PHASE1_DDL:
            _run(sql)


# Phase 1 (migration 005)：jp_expansion_sets 雙鍵欄位，database.py 同
# migrations/005_phase1_stability_fixes.sql 必須保持一致。
JP_EXPANSION_PHASE1_DDL = (
    "ALTER TABLE jp_expansion_sets ADD COLUMN IF NOT EXISTS pg_id VARCHAR",
    "ALTER TABLE jp_expansion_sets ADD COLUMN IF NOT EXISTS card_set_code VARCHAR",
    "UPDATE jp_expansion_sets SET pg_id = set_code WHERE pg_id IS NULL OR pg_id = ''",
    # 非數字 pg（如 SV-P / M-P）本身已經係 slug
    """
    UPDATE jp_expansion_sets SET card_set_code = UPPER(set_code)
    WHERE COALESCE(card_set_code, '') = ''
      AND set_code !~ '^[0-9]+$'
      AND COALESCE(set_code, '') <> ''
    """,
    "CREATE INDEX IF NOT EXISTS idx_jp_expansion_sets_card_set_code ON jp_expansion_sets (UPPER(card_set_code))",
    # 舊資料回填：jp_cards.set_name（詳情頁擴充包連結文字）同官方 label 相同時，
    # 取該系列最多卡牌使用嘅 slug 作為 card_set_code。
    """
    UPDATE jp_expansion_sets s
    SET card_set_code = m.card_set_code
    FROM (
        SELECT DISTINCT ON (c.set_name) c.set_name, UPPER(c.set_code) AS card_set_code
        FROM jp_cards c
        WHERE COALESCE(c.set_name, '') <> '' AND COALESCE(c.set_code, '') <> ''
        GROUP BY c.set_name, UPPER(c.set_code)
        ORDER BY c.set_name, COUNT(*) DESC, UPPER(c.set_code)
    ) m
    WHERE COALESCE(s.card_set_code, '') = ''
      AND COALESCE(s.set_name, '') <> ''
      AND m.set_name = s.set_name
    """,
)


# 判斷「某 jp_expansion_sets 行 (alias s) 已經有 jp_cards (alias c) 收錄」嘅共用條件。
# 優先用 card_set_code slug；兼容舊行（set_code 本身已經係 slug，例如 SV-P）及以
# set_name 完全相同作最後回退。detect_new_jp_expansion_codes 與 data_health 共用。
JP_EXPANSION_CARD_MATCH_SQL = """(
    (COALESCE(s.card_set_code, '') <> '' AND UPPER(c.set_code) = UPPER(s.card_set_code))
    OR UPPER(c.set_code) = UPPER(s.set_code)
    OR (COALESCE(s.set_name, '') <> '' AND c.set_name = s.set_name)
)"""


def ensure_expansion_table(table):
    """對外版本：開自己嘅連線去整理指定系列表。回傳是否成功。"""
    if table not in ('expansion_sets', 'jp_expansion_sets'):
        return False
    conn = get_db_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        _ensure_expansion_table_ready(cursor, table)
        conn.commit()
        return True
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"ensure_expansion_table({table}) failed: {e}")
        return False
    finally:
        conn.close()


def _ensure_schema_integrity(cursor):
    """冪等修復生產庫嘅 schema 漂移（每次啟動都可安全重跑）：
    1. jp_cards.set_total 欄位（crawler 一直寫入，但舊 schema 從未建立）
    2. deck_cards.deck_id 外鍵必須係 ON DELETE CASCADE
    3. deck_search_index 必須有 (deck_id, card_name) 唯一索引，令 ON CONFLICT DO NOTHING 生效

    每個步驟用 SAVEPOINT 隔離，任何一步失敗只回滾該步，唔會拖凷 init_db 嘅外層交易。
    """
    def _run(sql):
        try:
            cursor.execute("SAVEPOINT _ensure_schema")
        except Exception:
            return
        try:
            cursor.execute(sql)
            cursor.execute("RELEASE SAVEPOINT _ensure_schema")
        except Exception:
            try:
                cursor.execute("ROLLBACK TO SAVEPOINT _ensure_schema")
                cursor.execute("RELEASE SAVEPOINT _ensure_schema")
            except Exception:
                pass

    # 1) jp_cards.set_total（卡牌總張數字串，如 "081"）
    _run("ALTER TABLE jp_cards ADD COLUMN IF NOT EXISTS set_total VARCHAR")

    # 2) deck_cards.deck_id -> imported_decks(id) ON DELETE CASCADE
    _run("""
        DO $$
        DECLARE r RECORD;
        BEGIN
            IF to_regclass('public.deck_cards') IS NULL
               OR to_regclass('public.imported_decks') IS NULL THEN
                RETURN;
            END IF;
            FOR r IN
                SELECT c.conname
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                WHERE t.relname = 'deck_cards'
                  AND c.contype = 'f'
                  AND a.attname = 'deck_id'
                  AND c.confdeltype <> 'c'
            LOOP
                EXECUTE format('ALTER TABLE deck_cards DROP CONSTRAINT %I', r.conname);
            END LOOP;
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                WHERE t.relname = 'deck_cards'
                  AND c.contype = 'f'
                  AND a.attname = 'deck_id'
                  AND c.confdeltype = 'c'
            ) THEN
                ALTER TABLE deck_cards
                    ADD CONSTRAINT deck_cards_deck_id_fkey
                    FOREIGN KEY (deck_id) REFERENCES imported_decks(id) ON DELETE CASCADE NOT VALID;
            END IF;
        END $$;
    """)

    # 3) deck_search_index 去重 + 唯一索引
    _run("""
        DELETE FROM deck_search_index a
        USING deck_search_index b
        WHERE a.deck_id = b.deck_id
          AND a.card_name = b.card_name
          AND a.ctid < b.ctid
    """)
    _run("CREATE UNIQUE INDEX IF NOT EXISTS uq_deck_search_index_deck_card ON deck_search_index (deck_id, card_name)")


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
                JOIN processed_cards pc ON pc.card_id = j.card_id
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

def init_db():
    """Called by app.py on startup — ensure tables exist."""
    conn = get_db_connection()
    if not conn:
        print("Cannot connect to DB for init.")
        return
    try:
        cursor = conn.cursor()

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
        _ensure_expansion_table_ready(cursor, 'expansion_sets')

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
        _ensure_expansion_table_ready(cursor, 'jp_expansion_sets')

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
        cursor.execute(ai_schema_sql())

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
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS card_locale_bindings (
            id SERIAL PRIMARY KEY,
            source_key VARCHAR UNIQUE NOT NULL,
            source_lang VARCHAR DEFAULT 'jp',
            source_set_code VARCHAR,
            source_set_number VARCHAR,
            source_name TEXT,
            tw_card_id VARCHAR,
            tw_name TEXT,
            tw_set_code VARCHAR,
            tw_set_number VARCHAR,
            status VARCHAR DEFAULT 'pending',
            method VARCHAR DEFAULT 'auto',
            context TEXT,
            reviewed_by VARCHAR,
            reviewed_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_card_locale_bindings_status
        ON card_locale_bindings(status)
        """)

        _ensure_schema_integrity(cursor)

        conn.commit()
        print("Database initialized successfully.")
    except Exception as e:
        conn.rollback()
        print(f"Init DB Error: {e}")
    finally:
        conn.close()
