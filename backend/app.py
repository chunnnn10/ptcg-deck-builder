import sys
import os
import signal
import atexit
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
    if request.path.startswith(('/api/auth/user', '/api/workspace', '/api/deck/', '/api/decks/public', '/api/admin/deck/', '/api/admin/decks')):
        resp.headers['Cache-Control'] = 'private, no-store'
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
    """Only local ancillary services use flock. Never gate database dispatch on it."""
    global _SERVICE_LOCK_HANDLE
    try:
        import fcntl
        handle = open(os.environ.get('PTCG_SERVICE_LOCK', '/tmp/ptcg_background.lock'), 'a')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        _SERVICE_LOCK_HANDLE = handle
        return True
    except (ImportError, OSError):
        app.logger.exception('Cannot start local backup/health services')
        return False


def start_background_update_threads():
    if not _should_start_background_workers():
        return
    from services import update_jobs, update_scheduler
    # Do not run database operations in an asynchronous signal handler. Gunicorn
    # installs its worker handler before app import; chain it for graceful exit.
    atexit.register(update_jobs.stop)
    if threading.current_thread() is threading.main_thread():
        previous = signal.getsignal(signal.SIGTERM)

        def terminate(signum, frame):
            update_jobs.shutdown.set()
            if callable(previous):
                return previous(signum, frame)
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, terminate)
    threading.Thread(target=update_scheduler.run, name='update-dispatch', daemon=True).start()
    if _acquire_service_lock():
        if config.ENABLE_USER_BACKUP:
            from services.user_backup import start_backup_scheduler
            threading.Thread(target=start_backup_scheduler, daemon=True).start()
        from services.data_health import run_startup_scan
        threading.Thread(target=run_startup_scan, daemon=True).start()


_configured = isinstance(getattr(config, 'DATABASE_URL', None), str) and bool(config.DATABASE_URL)
if _configured:
    if os.environ.get('PTCG_SCHEMA_MIGRATED') == '1':
        database.verify_schema()
    else:
        database.init_db()


@app.route('/api/ready')
def ready():
    if _configured:
        try:
            database.verify_schema()
            return {'ready': True}
        except Exception:
            app.logger.exception('Database readiness failed')
    return {'ready': False}, 503


@app.before_request
def require_configuration():
    if not _configured and request.method not in ('GET', 'HEAD', 'OPTIONS'):
        return {'success': False, 'error': 'Database not configured'}, 503


app.register_blueprint(main_bp)
app.register_blueprint(battle_bp)
from studio_pwa import register as register_studio_pwa
register_studio_pwa(app)
if _configured:
    start_background_update_threads()

if __name__ == '__main__':
    if not _configured:
        raise RuntimeError('DATABASE_URL is required')
    app.run(debug=config.FLASK_DEBUG, port=5000, host='0.0.0.0')
