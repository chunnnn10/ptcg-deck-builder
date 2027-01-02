"""Admin-only member writes. Never trust a role cached before the transaction."""
import logging
from contextlib import closing, contextmanager

from psycopg2 import Error as DatabaseError
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.security import generate_password_hash

from models import User
from . import workspace


class MemberError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def respond(command, actor_id, request, *path):
    """Use the existing strict JSON decoder (including duplicate-key checks)."""
    try:
        data = workspace.decode(request.get_data()) if request.is_json else None
        if not isinstance(data, dict) or not data:
            raise MemberError('請提供要更新的欄位')
        message = command(actor_id, data, *path)
        return {'success': True, 'message': message}, 200
    except (workspace.Problem, BadRequest):
        return {'success': False, 'error': '無效的 JSON 資料'}, 400
    except RequestEntityTooLarge:
        return {'success': False, 'error': '請求內容過大'}, 413
    except MemberError as exc:
        return {'success': False, 'error': str(exc)}, exc.status
    except Exception as exc:
        # SQLSTATE is stable across driver versions, including deferred errors at commit.
        state = exc.pgcode if isinstance(exc, DatabaseError) else None
        if state == '23505':  # concurrent unique constraint violation
            return {'success': False, 'error': '用戶名稱或 Email 已被使用'}, 400
        if state in ('55P03', '40P01', '40001'):  # lock timeout, deadlock or serialization
            return {'success': False, 'error': '用戶資料正在更新，請稍後再試'}, 503
        # Database error text can include email addresses, hashes or connection details.
        logging.error('Admin member %s failed: %s', command.__name__, type(exc).__name__)
        return {'success': False, 'error': '伺服器內部錯誤，請稍後再試'}, 500


def _target(actor_id, user_id, self_error):
    if not isinstance(user_id, str) or not user_id or user_id != user_id.strip() or '\0' in user_id:
        raise MemberError('缺少或無效的用戶 ID')
    if user_id == actor_id:
        raise MemberError(self_error)
    return user_id


@contextmanager
def _locked(actor_id, user_id, *, new_role=None):
    with closing(User._get_db()) as conn, conn, conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '3s'")
        if new_role is not None:
            # Same set and order as delete_user, including on promotion. Count
            # only the locked rows, not a separate pre-lock snapshot.
            cur.execute("SELECT id,role FROM users WHERE id=%s OR role='admin' ORDER BY id FOR UPDATE",
                        (user_id,))
        else:
            # Non-role changes need only the operator and target, in the same order.
            cur.execute('''SELECT id,role,username,email,is_verified,ai_enabled FROM users
                           WHERE id IN (%s,%s) ORDER BY id FOR UPDATE''', (actor_id, user_id))
        users = {row['id']: row for row in cur.fetchall()}
        target = users.get(user_id)
        if not target:
            raise MemberError('用戶不存在', 404)
        # As in delete_user, if the target is an admin the set is all admins.
        if new_role == 'user' and target['role'] == 'admin' and len(users) <= 1:
            raise MemberError('無法移除最後一位管理員')
        if users.get(actor_id, {}).get('role') != 'admin':
            raise MemberError('權限不足', 403)
        yield cur, target


def _save(cur, target, **fields):
    # Column names are supplied only by the commands below, never by the client.
    changes = {key: value for key, value in fields.items() if target.get(key) != value}
    if not changes:
        return  # Already in the requested state, confirmed under lock.
    assignments = ', '.join(f'{column} = %s' for column in changes)
    cur.execute(f'UPDATE users SET {assignments} WHERE id = %s RETURNING id',
                (*changes.values(), target['id']))
    if not cur.fetchone():
        raise MemberError('用戶不存在', 404)


def change_role(actor_id, data):
    if data.keys() != {'user_id', 'role'}:
        raise MemberError('請只提供用戶 ID 和角色')
    user_id = _target(actor_id, data['user_id'], '無法修改自己的角色')
    role = data['role']
    if role not in ('admin', 'user'):
        raise MemberError('無效的角色')
    with _locked(actor_id, user_id, new_role=role) as (cur, target):
        _save(cur, target, role=role)
    return f'用戶角色已更新為 {role}'


def verify(actor_id, data):
    if data.keys() != {'user_id'}:
        raise MemberError('請只提供用戶 ID')
    user_id = _target(actor_id, data['user_id'], '無法驗證自己的帳號')
    with _locked(actor_id, user_id) as (cur, target):
        _save(cur, target, is_verified=1)
    return '用戶已驗證'


def update(actor_id, data, user_id):
    _target(actor_id, user_id, '無法編輯自己的帳號，請至個人設定修改。')
    if data.keys() - {'username', 'email', 'password', 'ai_enabled'}:
        raise MemberError('包含不允許修改的欄位')
    fields = {}
    if 'ai_enabled' in data:
        if not isinstance(data['ai_enabled'], bool):
            raise MemberError('AI 使用權必須是布林值')
        fields['ai_enabled'] = int(data['ai_enabled'])
    for key, label in (('username', '用戶名稱'), ('email', 'Email'), ('password', '密碼')):
        if key in data:
            value = data[key]
            if not isinstance(value, str) or not value.strip():
                raise MemberError(f'{label}必須是非空白字串')
            fields[key] = value.strip()
    if 'email' in fields:
        email = fields['email']
        local, _, domain = email.partition('@')
        if not local or not domain or '@' in domain or any(c.isspace() for c in email):
            raise MemberError('無效的 Email')
    if 'password' in fields:
        # Keep the existing admin form's trimming and hash format. Do the
        # expensive work before taking row locks, not in User.update_profile's
        # separate connection and transaction.
        fields['password_hash'] = generate_password_hash(fields.pop('password'))

    with _locked(actor_id, user_id) as (cur, target):
        for key, error in (('username', '用戶名稱已被使用'), ('email', 'Email 已被使用')):
            if key in fields and fields[key] != target[key]:
                # Login accepts either identifier in the same input.
                cur.execute('SELECT 1 FROM users WHERE id <> %s AND (username = %s OR email = %s)',
                            (user_id, fields[key], fields[key]))
                if cur.fetchone():
                    raise MemberError(error)
        _save(cur, target, **fields)
    return '更新成功'
