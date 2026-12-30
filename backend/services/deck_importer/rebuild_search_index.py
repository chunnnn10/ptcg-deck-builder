"""
搜尋加速：重建 deck_search_index（從 card_list + id_mapping + cards）
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../..'))
import database, json
from services import update_jobs as jobs
from services.deck_importer.card_resolver import resolve_variant
from services.deck_importer.search_index import write_search_index_rows

def rebuild():
    return jobs.run('jp_decks.rebuild', 'decks:all', _rebuild)


def _rebuild():
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('DB connection failed')
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM deck_search_index")
        conn.commit()

        cursor.execute("SELECT card_id, name FROM cards")
        card_names = {r['card_id']: r['name'] for r in cursor.fetchall()}

        cursor.execute("SELECT id, card_list FROM imported_decks WHERE card_list IS NOT NULL AND card_list != '[]'")
        total = 0
        batch = []
        mapping = {}
        for row in cursor.fetchall():
            deck_id = row['id']
            try:
                cl = json.loads(row['card_list'])
            except:
                continue
            for item in cl:
                vid = item.get('id')
                qty = item.get('c', 1)
                lid = mapping.get(vid)
                if not lid:
                    resolved = resolve_variant(cursor, vid, write_mapping=False)
                    lid = resolved.get('local_card_id')
                    if lid:
                        mapping[vid] = lid
                        if lid not in card_names and resolved.get('card_row'):
                            card_names[lid] = resolved['card_row'].get('name', '')
                if lid and lid in card_names:
                    batch.append((deck_id, card_names[lid], qty))
            total += 1
            if len(batch) >= 5000:
                # 同一副牌同名異圖先累加張數（舊版 ON CONFLICT DO NOTHING 會吃掉第 2 個異圖）
                write_search_index_rows(cursor, batch)
                conn.commit()
                batch = []
            if total % 5000 == 0:
                print(f"  {total} decks...")
        if batch:
            write_search_index_rows(cursor, batch)
            conn.commit()
        return jobs.result(updated=total)
    except Exception as e:
        conn.rollback()
        print(f"Error: {e}")
        raise
    finally:
        conn.close()

if __name__ == '__main__':
    if not rebuild()['success']:
        raise SystemExit(1)
