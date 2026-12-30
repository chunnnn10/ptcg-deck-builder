"""
自動更新執行歷史 — 將每次背景更新（JP 牌組 / Limitless）的執行結果寫入
auto_update_runs 表，供 admin 檢視與排錯。時間統一以 UTC 字串記錄。
"""
import json

from services.card_identity import _db


def project(cursor, row, finished, stats, summary):
    """Compatibility projection: same transaction and exact snapshot as the job."""
    service, _, kind = row['pipeline'].partition('.')
    _db.execute(cursor, """INSERT INTO auto_update_runs
        (run_id,attempt,service,kind,started_at,finished_at,success,message,stats_json,failure_count)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (row['run_id'], row['attempt'], service[:32], (stats.get('mode') or kind or 'daily')[:32],
         row['started_at'] or row['created_at'], finished, stats['success'], stats['message'], summary,
         stats['failed_count'] + stats['pending_count'] + stats['quarantined_count']))


def record_run(service, kind, success, message, stats=None, failure_count=0, **kwargs):
    """Compatibility for legacy callers; managed stages return results instead."""
    from services import update_jobs as jobs
    def work():
        return jobs.result(updated=int(success), failed=max(int(not success), failure_count),
                           message=message, mode=kind, legacy=stats or {})
    if jobs.current():
        return work()
    return jobs.run(service, 'decks:all', work)


def list_runs(service=None, limit=50):
    """列出最近的執行記錄（時間為 UTC）。"""
    import database
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('History database unavailable')
    try:
        cursor = conn.cursor()
        if service:
            cursor.execute(
                "SELECT * FROM auto_update_runs WHERE service = %s ORDER BY started_at DESC NULLS LAST LIMIT %s",
                (service, limit),
            )
        else:
            cursor.execute(
                "SELECT * FROM auto_update_runs ORDER BY started_at DESC NULLS LAST LIMIT %s",
                (limit,),
            )
        rows = cursor.fetchall()
        result = []
        for row in rows:
            stats = {}
            try:
                stats = json.loads(row.get('stats_json') or '{}')
            except Exception:
                pass
            result.append({
                'id': row['id'], 'run_id': row.get('run_id'), 'attempt': row.get('attempt'),
                'service': row['service'],
                'kind': row['kind'],
                'started_at': row['started_at'],
                'finished_at': row['finished_at'],
                'success': row['success'],
                'message': row['message'],
                'failure_count': row['failure_count'],
                'stats': stats,
            })
        return result
    finally:
        conn.close()
