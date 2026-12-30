import sys
import os
import time
from flask import Flask, request
from flask_login import LoginManager
import config
import database
from routes import main_bp
from battle_api import battle_bp
from models import User
import threading

app = Flask(__name__, static_folder='../frontend', template_folder='../frontend/html')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024

app.secret_key = config.SECRET_KEY
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = config.SESSION_COOKIE_SAMESITE
app.config['SESSION_COOKIE_SECURE'] = config.SESSION_COOKIE_SECURE
app.config['PREFERRED_URL_SCHEME'] = config.PREFERRED_URL_SCHEME
if config.SERVER_NAME:
    app.config['SERVER_NAME'] = config.SERVER_NAME

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'main.index'


@login_manager.unauthorized_handler
def unauthorized():
    """API 請求回傳 401 JSON，瀏覽器頁面請求才重導向登入頁。"""
    from flask import request as flask_request, jsonify
    if flask_request.path.startswith('/api/'):
        return jsonify({'success': False, 'error': '請先登入'}), 401
    return '請先登入', 401

# ── 安全響應頭：CSP + 基本防護 ──
_CSP = (
    "default-src 'self'; "
    # 'unsafe-eval'：Vue 全域版（含 runtime compiler）編譯內聯模板必需
    "script-src 'self' 'unsafe-eval' https://unpkg.com https://cdnjs.cloudflare.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com https://cdnjs.cloudflare.com; "
    "font-src 'self' data: https://cdnjs.cloudflare.com; "
    "img-src 'self' data: blob: https:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

@app.after_request
def apply_security_headers(resp):
    resp.headers.setdefault('Content-Security-Policy', _CSP)
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')

    # HSTS：只可在 HTTPS 回應上加（明文 HTTP 加會被瀏覽器忽略，亦無意義，
    # 而且在 http 上也回 HSTS 會令測試/本機開發產生誤導）。
    # 反向代理（Caddy/nginx）終結 TLS 時，request.is_secure 依賴 ProxyFix / X-Forwarded-Proto。
    if request.is_secure:
        resp.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains',
        )
    return resp

# 將 backend/ 加入 sys.path 以便所有其他模組可用
backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

@login_manager.user_loader
def load_user(user_id):
    return User.get(user_id)

def _should_start_background_workers():
    return not config.FLASK_DEBUG or os.environ.get('WERKZEUG_RUN_MAIN') == 'true'


_SERVICE_LOCK_HANDLE = None


def _acquire_service_lock():
    """跨 process 檔案鎖：gunicorn 多 worker 時，確保背景服務只由其中一個 worker 啟動。

    冇呢個鎖而 workers > 1，每個 worker 都會各自起一套背景爬蟲 + 備份排程，
    造成重複抓取、DB 競爭同資源浪費。
    """
    global _SERVICE_LOCK_HANDLE
    try:
        import fcntl
        lock_path = os.environ.get('PTCG_SERVICE_LOCK', '/tmp/ptcg_background.lock')
        handle = open(lock_path, 'w')
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _SERVICE_LOCK_HANDLE = handle
        return True
    except Exception:
        return False


def _sleep_interval(seconds, minimum=60):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        seconds = minimum
    time.sleep(max(minimum, seconds))


def _initial_delay(extra_seconds=0):
    delay = max(0, int(config.DECK_AUTO_UPDATE_INITIAL_DELAY_SECONDS or 0) + extra_seconds)
    if delay:
        time.sleep(delay)


def _wait_for_async_update(get_status, service_name, poll_seconds=15, max_wait_seconds=None):
    """等待背景更新完成，含整體超時——避免更新卡死時服務循環永遠阻塞。
    逾時只放棄等待（任務仍在背景執行），並記錄警示。"""
    if max_wait_seconds is None:
        max_wait_seconds = max(60, int(config.AUTO_UPDATE_MAX_WAIT_SECONDS))
    deadline = time.time() + max_wait_seconds
    while True:
        try:
            status = get_status()
            if not status.get('running'):
                print(
                    f">>> [{service_name}] completed: {status.get('message', 'finished')}",
                    flush=True,
                )
                return
        except Exception as exc:
            print(f">>> [{service_name}] status check failed: {exc}", flush=True)
            return
        if time.time() >= deadline:
            print(
                f">>> [{service_name}] WARNING: update still running after "
                f"{max_wait_seconds}s, skipping wait (task continues in background)",
                flush=True,
            )
            return
        time.sleep(poll_seconds)


def run_jp_deck_auto_update_service():
    print(">>> [JP Deck Auto Update] background service enabled", flush=True)
    _initial_delay()

    while True:
        try:
            from services.deck_importer.deck_updater import (
                get_update_status, run_daily_update, run_gap_fill_update, save_run_meta,
            )

            now_str = time.strftime('%Y-%m-%d %H:%M:%S')
            next_run_str = time.strftime(
                '%Y-%m-%d %H:%M:%S',
                time.localtime(time.time() + max(60, int(config.JP_DECK_AUTO_UPDATE_INTERVAL_SECONDS))),
            )
            print(f">>> [JP Deck Auto Update] {now_str} starting daily sync", flush=True)

            # 1) 每日：掃描最新 5 頁，匯入新牌組
            success, message = run_daily_update(worker_count=config.JP_DECK_AUTO_UPDATE_WORKERS)
            print(f">>> [JP Deck Auto Update] {message}", flush=True)
            if success:
                _wait_for_async_update(get_update_status, "JP Deck Auto Update", poll_seconds=15)
            save_run_meta('daily', next_run_str)

            # 2) 輪轉增量缺漏偵測：每日掃描 10 頁，~198 天覆蓋全部 2060 頁
            if config.ENABLE_JP_DECK_GAP_FILL:
                gsuccess, gmessage = run_gap_fill_update(
                    worker_count=config.JP_DECK_AUTO_UPDATE_WORKERS,
                    pages_per_run=config.JP_DECK_GAP_FILL_PAGES,
                )
                print(f">>> [JP Deck Auto Update] {gmessage}", flush=True)
                if gsuccess:
                    _wait_for_async_update(get_update_status, "JP Deck Auto Update", poll_seconds=15)
                save_run_meta('gap_fill', next_run_str)

            # 3) 綁定觸發 LimitLess 牌組庫同步（同一 24h 週期；runner 鎖防重複）
            _run_limitless_daily_cycle()
        except Exception as e:
            import traceback
            print(f">>> [JP Deck Auto Update] error: {e}", flush=True)
            traceback.print_exc()
        _sleep_interval(config.JP_DECK_AUTO_UPDATE_INTERVAL_SECONDS)


def _run_limitless_daily_cycle():
    """執行一次 LimitLess 牌組庫同步；獨立服務與 JP 每日服務綁定共用。
    start_update 內含 runner 鎖，多處同時觸發只會跑一次。"""
    try:
        from services.limitless_decks.updater import get_status, start_update

        options = {
            "mode": "auto-daily",
            "include_bling": config.LIMITLESS_AUTO_UPDATE_INCLUDE_BLING,
            "regions": config.LIMITLESS_AUTO_UPDATE_REGIONS,
            "stale_hours": config.LIMITLESS_AUTO_UPDATE_STALE_HOURS,
            "max_index_pages_per_region": config.LIMITLESS_AUTO_UPDATE_MAX_INDEX_PAGES_PER_REGION,
            "max_tournaments_per_region": config.LIMITLESS_AUTO_UPDATE_MAX_TOURNAMENTS_PER_REGION,
            "max_decks": config.LIMITLESS_AUTO_UPDATE_MAX_DECKS,
        }
        print(
            f">>> [Limitless Auto Update] {time.strftime('%Y-%m-%d %H:%M:%S')} starting daily sync",
            flush=True,
        )
        success, message = start_update(options)
        print(f">>> [Limitless Auto Update] {message}", flush=True)
        if success:
            _wait_for_async_update(get_status, "Limitless Auto Update", poll_seconds=30)
        else:
            status = get_status()
            if status.get('running'):
                _wait_for_async_update(get_status, "Limitless Auto Update", poll_seconds=30)
    except Exception as e:
        import traceback
        print(f">>> [Limitless Auto Update] error: {e}", flush=True)
        traceback.print_exc()


def run_limitless_auto_update_service():
    print(">>> [Limitless Auto Update] background service enabled", flush=True)
    _initial_delay(extra_seconds=60)

    while True:
        _run_limitless_daily_cycle()
        _sleep_interval(config.LIMITLESS_AUTO_UPDATE_INTERVAL_SECONDS)


def start_background_update_threads():
    if not _should_start_background_workers():
        print(">>> [Auto Update] skipped in Flask reloader monitor process", flush=True)
        return

    # 多 worker 時只准一個 process 起背景服務，避免重複爬取同互相爭資源。
    if not _acquire_service_lock():
        print(">>> [Auto Update] background services already owned by another worker; skipped", flush=True)
        return

    if config.ENABLE_JP_DECK_AUTO_UPDATE:
        threading.Thread(target=run_jp_deck_auto_update_service, daemon=True).start()
    else:
        print(">>> [JP Deck Auto Update] disabled by ENABLE_JP_DECK_AUTO_UPDATE", flush=True)

    if config.ENABLE_LIMITLESS_AUTO_UPDATE:
        threading.Thread(target=run_limitless_auto_update_service, daemon=True).start()
    else:
        print(">>> [Limitless Auto Update] disabled by ENABLE_LIMITLESS_AUTO_UPDATE", flush=True)

    if config.ENABLE_USER_BACKUP:
        from services.user_backup import start_backup_scheduler
        threading.Thread(target=start_backup_scheduler, daemon=True).start()
    else:
        print(">>> [User Backup] disabled by ENABLE_USER_BACKUP", flush=True)

    if config.ENABLE_CARD_DB_AUTO_UPDATE:
        from services.card_db_auto_update import run_card_db_auto_update_service
        threading.Thread(target=run_card_db_auto_update_service, daemon=True).start()
    else:
        print(">>> [Card DB Auto Update] disabled by ENABLE_CARD_DB_AUTO_UPDATE", flush=True)

    from services.data_health import run_startup_scan
    threading.Thread(target=run_startup_scan, daemon=True).start()

database.init_db()
app.register_blueprint(main_bp)
app.register_blueprint(battle_bp)
start_background_update_threads()

if __name__ == '__main__':
    app.run(debug=config.FLASK_DEBUG, port=5000, host='0.0.0.0')
