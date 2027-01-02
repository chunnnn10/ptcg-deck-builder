// The editor owns the drafts. Only a confirmed change of identity (or explicit
// re-login) starts a new WorkspaceSession via app.js's authGeneration watcher.
function useAuth({ prepareLeave = () => true } = {}) {
    const { ref, computed, reactive, nextTick } = Vue;
    const user = ref(null);
    const isAuthenticated = computed(() => user.value !== null);
    const authGeneration = ref(0);
    const authError = ref('');
    const showUserMenu = ref(false);
    const identityEvent = 'ptcg.identity.changed';

    const showAuthModal = ref(false);
    const showForgotModal = ref(false);
    const authMode = ref('login');
    const forgotStep = ref('email');
    const authView = computed(() => showForgotModal.value ? forgotStep.value : showAuthModal.value ? authMode.value : '');
    const authNotice = ref('');
    const forgotMessage = ref('');
    const feedback = computed({
        get: () => showForgotModal.value ? forgotMessage.value : authNotice.value,
        set: value => { (showForgotModal.value ? forgotMessage : authNotice).value = value; }
    });
    const authInvalid = ref('');
    const authOffline = ref(navigator.onLine === false);
    const authSlow = ref(false);
    const authBusy = ref('');
    const isLoading = computed(() => ['login', 'register', 'logout'].includes(authBusy.value));
    const forgotLoading = computed(() => ['forgot-password', 'reset-password'].includes(authBusy.value));
    const authViewport = ref({});

    const pages = {
        login: { title: '登入帳戶', icon: 'account_circle', submit: login, label: '登入' },
        register: { title: '註冊帳戶', icon: 'person_add', submit: register, label: '註冊' },
        verify: { title: '請查收驗證電郵', icon: 'mark_email_unread' },
        email: { title: '忘記密碼', icon: 'key', submit: submitForgotEmail, label: '寄出重設連結', path: 'forgot-password' },
        sent: { title: '請查看電郵', icon: 'mail' },
        reset: { title: '重設密碼', icon: 'lock_reset', submit: submitResetPassword, label: '重設密碼', path: 'reset-password' },
        expired: { title: '重設連結已失效', icon: 'schedule' },
        logout: { title: '登出帳戶？', icon: 'logout' }
    };
    const authPage = computed(() => pages[authView.value]);

    // Keep the imperative API. Native forms read from the controls at submit
    // time (including silent autofill); they never bind secrets to the DOM as attributes.
    const authForm = reactive({ username: '', email: '', password: '' });
    const forgotEmail = ref('');
    const forgotPassword = ref('');
    const forgotPassword2 = ref('');
    const forgotToken = ref('');
    const forgotVerifyLink = ref(''); // compatibility only; never expose a link from a response
    const form = () => document.getElementById('studio-auth-form');
    const draftWarning = '有草稿未能儲存到本機。請先匯出備份或騰出空間，再切換帳戶。';
    const uncertain = '未能確認帳戶狀態，請重新核對。';
    let pending = null;
    let disposed = false;
    let needsRebind = false;

    function clearFields() {
        form()?.reset();
        authForm.username = authForm.email = authForm.password = '';
        forgotEmail.value = forgotPassword.value = forgotPassword2.value = forgotToken.value = '';
        forgotVerifyLink.value = authNotice.value = forgotMessage.value = authInvalid.value = '';
    }

    function fitViewport() {
        const viewport = window.visualViewport;
        if (!authView.value || !viewport) return;
        authViewport.value = { height: `${viewport.height}px`, top: `${viewport.offsetTop}px` };
        nextTick(() => {
            const field = document.activeElement;
            if (field?.matches('#studio-auth-form input')) field.scrollIntoView({ block: 'nearest' });
        });
    }

    function focusStep() {
        nextTick(() => {
            const body = document.getElementById('studio-auth-body');
            if (!body) return;
            body.scrollTop = 0;
            // Do not raise the mobile keyboard on arrival from a reset link.
            const first = window.matchMedia('(pointer: fine)').matches && body.querySelector('input');
            (first || document.getElementById('studio-auth-title')).focus({ preventScroll: true });
        });
    }

    function fail(text, field = 'form') {
        feedback.value = text;
        authInvalid.value = field;
        nextTick(() => {
            if (authInvalid.value !== field) return;
            const target = document.getElementById(field === 'form' ? 'auth-response' : field);
            target?.focus({ preventScroll: true });
            target?.scrollIntoView({ block: 'nearest' });
        });
        return false;
    }

    function clearAuthIssue() {
        if (!authInvalid.value || authBusy.value) return;
        authInvalid.value = feedback.value = '';
    }

    function finish(job) {
        clearTimeout(job.slow);
        clearTimeout(job.timeout);
        pending = null;
        authBusy.value = '';
        authSlow.value = false;
    }

    function cancelPending() {
        if (!pending) return;
        const job = pending;
        finish(job);
        job.controller.abort();
        if (job.kind === 'login' || job.kind === 'logout') authError.value = uncertain;
    }

    function closeAuthModal() {
        const wasOpen = !!authView.value;
        if (authBusy.value !== 'user') cancelPending();
        clearFields();
        showAuthModal.value = showForgotModal.value = false;
        authMode.value = 'login';
        forgotStep.value = 'email';
        // The header replaces its button on login/logout; the shell restores
        // focus itself when the original trigger still exists.
        nextTick(() => {
            if (wasOpen && !disposed && !authView.value && document.activeElement === document.body &&
                !document.querySelector('[data-layer]')) document.querySelector('.account-btn')?.focus({ preventScroll: true });
        });
    }

    function enter(view, message = '') {
        if (authBusy.value !== 'user') cancelPending();
        clearFields();
        showUserMenu.value = false;
        const forgot = ['email', 'sent', 'reset', 'expired'].includes(view);
        showAuthModal.value = !forgot;
        showForgotModal.value = forgot;
        authMode.value = forgot ? 'login' : view;
        forgotStep.value = forgot ? view : 'email';
        feedback.value = message;
        fitViewport();
        focusStep();
    }

    function openAuthModal(mode = 'login') {
        enter(mode === 'register' ? 'register' : 'login');
    }
    const openForgotModal = () => enter('email');
    function requestLogin() {
        // Several quota failures can arrive together or after a successful login.
        if (authView.value || isAuthenticated.value || authBusy.value) return;
        enter('login', '今天的訪客查詢次數已用完。登入後可繼續查詢。');
    }

    function broadcast() {
        // A random invalidation marker only. No user, address, token or draft.
        try { localStorage.setItem(identityEvent, EditorAPI.uid()); } catch { /* server still checks X-Workspace-Account */ }
    }

    function identityOf(data) {
        const u = data?.user;
        if (!u || typeof u.username !== 'string' || !u.username) return null;
        if (!Number.isSafeInteger(u.id) && !(typeof u.id === 'string' && u.id)) return null;
        // /user includes email, /login does not. Keep only editor capabilities.
        return { id: u.id, username: u.username, role: u.role, is_admin: u.is_admin === true, ai_enabled: u.ai_enabled };
    }

    function accept(identity, force = false) {
        const initial = !authGeneration.value;
        const change = initial || force || needsRebind || identity?.id !== user.value?.id;
        if (change && !initial && !prepareLeave()) {
            // Storage can fill while a request is pending, or another window
            // can switch accounts. Never bind the unsaved editor to the new user.
            needsRebind = true;
            user.value = null;
            showUserMenu.value = false;
            closeAuthModal();
            authError.value = '登入狀態已改變。請勿關閉分頁。' + draftWarning;
            return false;
        }
        needsRebind = false;
        authError.value = '';
        if (!initial && change) closeAuthModal();
        showUserMenu.value = false;
        user.value = identity;
        if (change) authGeneration.value++;
        return true;
    }

    function failure(kind, status, data, interrupted = '') {
        const message = interrupted || (status === 429 ? '操作次數太多，請稍後再試。'
            : status === 403 ? '你沒有權限執行這項操作。如需協助，請聯絡管理員。'
            : status >= 500 ? '服務暫時未能回應，請稍後再試。' : '');
        if (kind === 'user') {
            if (!authGeneration.value) accept(null);
            authError.value = `${message || '未能確認登入狀態。'} 本機草稿不受影響。`;
            if (authView.value === 'login' || authView.value === 'logout') fail(authError.value);
            return false;
        }
        if (kind === 'logout' || kind === 'login') {
            if (interrupted || status >= 500 || (status >= 200 && status < 300)) authError.value = uncertain;
            if (kind === 'logout' && !authView.value) {
                authError.value = message || '未能確認登出，請重新核對。';
                return false;
            }
        }
        if (message) return fail(message);
        // Server text can contain private data. Only classify known outcomes.
        if (kind === 'login' && status === 401) {
            if (/尚未驗證|未驗證/.test(data?.error)) {
                return fail('帳戶尚未驗證。請開啟驗證電郵中的連結，再回來登入。連結有效一小時。請檢查垃圾郵件，如已過期，請聯絡管理員。');
            }
            const password = form()?.elements.namedItem('password');
            if (password) password.value = '';
            return fail('用戶名稱、電郵或密碼不正確，請再試。', 'auth-2');
        }
        if (kind === 'reset-password' && (status === 410 || (status === 400 && /連結|過期|token/.test(data?.error)))) {
            enter('expired');
            return false;
        }
        if (status === 401) return fail('登入已失效，請重新登入。');
        if (kind === 'register' && status === 400) return fail('未能註冊。請核對填寫的資料，或稍後再試。');
        return fail('未能確認操作結果，請稍後再試。');
    }

    // One job owns both timers and the UI. Retire it synchronously *before*
    // changing screen/account. An old fetch or JSON parse may still resolve.
    async function request(kind, payload, success) {
        if (disposed || pending) return false;
        if (authOffline.value) return failure(kind, 0, null, '目前離線，請連線後再試。');
        const job = pending = { kind, controller: new AbortController() };
        authBusy.value = kind;
        if (kind !== 'user') feedback.value = authInvalid.value = '';
        job.slow = setTimeout(() => { if (pending === job) authSlow.value = true; }, 3500);
        job.timeout = setTimeout(() => {
            if (pending !== job) return;
            cancelPending();
            failure(kind, 0, null, '等候逾時，未能確認結果。請檢查連線後再試。');
        }, kind === 'user' ? 12000 : 30000);
        let res, data;
        try {
            const options = { cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer', signal: job.controller.signal };
            if (kind !== 'user') options.method = 'POST';
            if (payload) {
                options.headers = { 'Content-Type': 'application/json' };
                options.body = JSON.stringify(payload);
            }
            res = await fetch(`/api/auth/${kind}`, options);
            data = await res.json().catch(() => null);
        } catch { /* do not log request, error or response bodies */ }
        if (pending !== job) return false;
        finish(job);
        if (!res) return failure(kind, 0, null, '連線中斷，未能確認結果。請檢查連線後再試。');
        if (kind === 'logout' && res.status === 401) return success(); // cookie already expired
        if (!res.ok || !data || (kind !== 'user' && data.success !== true)) return failure(kind, res.status, data);
        return success(data);
    }

    function checkAuth() {
        if (!pending && authError.value) {
            clearAuthIssue();
            authError.value = '正在重新核對登入狀態…';
        }
        return request('user', null, data => {
            if (data.is_authenticated === false) return accept(null);
            const identity = data.is_authenticated === true && identityOf(data);
            return identity ? accept(identity) : failure('user', 200);
        });
    }

    function nextAuthField(event) {
        if (event.isComposing || event.keyCode === 229) return;
        const next = event.target.closest('.auth-field')?.nextElementSibling?.querySelector('input');
        if (!next) return;
        event.preventDefault();
        next.focus();
    }

    function formValues(event, fallback) {
        return event?.currentTarget ? Object.fromEntries(new FormData(event.currentTarget)) : fallback;
    }

    function login(event) {
        if (pending) return false;
        const { username, password } = formValues(event, authForm);
        authForm.password = '';
        if (!username) return fail('請輸入用戶名稱或電郵。', 'auth-0');
        if (!password) return fail('請輸入密碼。', 'auth-2');
        if (!prepareLeave()) return fail(draftWarning);
        return request('login', { username, password }, data => {
            const identity = identityOf(data);
            if (!identity) return failure('login', 200);
            broadcast();
            return accept(identity, true);
        });
    }

    function register(event) {
        if (pending) return false;
        const { username, email, password } = formValues(event, authForm);
        authForm.email = '';
        authForm.password = '';
        if (!username) return fail('請輸入用戶名稱。', 'auth-0');
        if (!email) return fail('請輸入電郵地址。', 'auth-1');
        if (!password) return fail('請輸入密碼。', 'auth-2');
        return request('register', { username, email, password }, data => {
            enter('verify', /未發送|發送失敗/.test(data.message) ? '帳戶已建立，但未能寄出驗證電郵。請聯絡管理員，毋須重新註冊。' : '');
            return true;
        });
    }

    function submitForgotEmail(event) {
        if (pending) return false;
        const email = formValues(event, { email: forgotEmail.value }).email.trim();
        forgotEmail.value = '';
        if (!email) return fail('請輸入登記時使用的電郵地址。', 'auth-3');
        return request('forgot-password', { email }, data => {
            if (/未發送|發送失敗/.test(data.message)) return fail('重設電郵服務暫時無法使用，請稍後再試或聯絡管理員。');
            enter('sent', '如這個電郵地址已登記，你會收到重設密碼的電郵。請在 30 分鐘內開啟連結。');
            return true;
        });
    }

    function submitResetPassword(event) {
        if (pending) return false;
        const { password, confirm: second } = formValues(event, { password: forgotPassword.value, confirm: forgotPassword2.value });
        forgotPassword.value = forgotPassword2.value = '';
        if (!forgotToken.value) { enter('expired'); return false; }
        if (!password || Array.from(password).length < 6) return fail('新密碼最少要有 6 個字元。', 'auth-4');
        if (password !== second) return fail('兩次輸入的密碼不一致，請再確認。', 'auth-5');
        return request('reset-password', { token: forgotToken.value, password }, () => {
            enter('login', '密碼已重設。請用新密碼登入。');
            return true;
        });
    }

    function confirmLogout(switchAccount = false) {
        if (pending || !isAuthenticated.value) return false;
        if (!prepareLeave()) return fail(draftWarning);
        return request('logout', null, () => {
            broadcast();
            if (!accept(null, true)) return false;
            if (switchAccount) enter('login', '已登出。請登入另一個帳戶。');
            return true;
        });
    }

    function openLogoutModal() {
        if (pending || !isAuthenticated.value) return;
        enter('logout');
    }

    function logout(event) {
        if (pending || !isAuthenticated.value) return false;
        if (event?.currentTarget) {
            // The header popover disappears before the shell records the trigger.
            document.querySelector('.account-btn')?.focus({ preventScroll: true });
            return openLogoutModal();
        }
        // Existing non-UI callers await a confirmed boolean.
        if (!confirm('確定登出？未同步的變更只會保留於此瀏覽器，請用同一帳戶復原。處理中的要求可能已提交，重登後請核對。')) return false;
        return confirmLogout();
    }

    function identityChanged(event) {
        if (event.key !== identityEvent) return;
        cancelPending();
        closeAuthModal();
        // Dispose the old account immediately, before waiting for /user. A
        // guest has no private session to dispose, so keep their undo history.
        if (user.value && !accept(null)) return;
        checkAuth();
    }

    function networkChanged() {
        authOffline.value = navigator.onLine === false;
        if (!authOffline.value || !pending) return;
        const kind = pending.kind;
        cancelPending();
        failure(kind, 0, null, '連線中斷，未能確認結果。請重新連線。');
    }

    function leavePage() {
        cancelPending();
        closeAuthModal();
        showUserMenu.value = false;
    }
    function restorePage(event) {
        if (event.persisted) identityChanged({ key: identityEvent });
    }

    // Remove the token from this history entry before the editor makes requests.
    // No query string, token or fragment is copied into state or a return URL.
    function takeResetLink() {
        if (!location.pathname.startsWith('/reset-password/')) return;
        const match = location.pathname.match(/^\/reset-password\/([^/]+)$/);
        try { history.replaceState(null, '', '/'); } catch { /* sandboxed history */ }
        if (!match) return enter('expired');
        enter('reset');
        forgotToken.value = match[1];
    }
    takeResetLink();

    const listeners = { 'ptcg:need-login': requestLogin, storage: identityChanged, online: networkChanged,
        offline: networkChanged, pagehide: leavePage, pageshow: restorePage };
    Vue.onMounted(() => {
        for (const [name, handler] of Object.entries(listeners)) window.addEventListener(name, handler);
        window.visualViewport?.addEventListener('resize', fitViewport);
        window.visualViewport?.addEventListener('scroll', fitViewport);
    });
    Vue.onUnmounted(() => {
        disposed = true;
        leavePage();
        for (const [name, handler] of Object.entries(listeners)) window.removeEventListener(name, handler);
        window.visualViewport?.removeEventListener('resize', fitViewport);
        window.visualViewport?.removeEventListener('scroll', fitViewport);
    });

    return {
        user, isAuthenticated, showAuthModal, showUserMenu, authMode, authForm, authNotice, isLoading,
        checkAuth, login, register, logout, openLogoutModal, openAuthModal, authGeneration, authError,
        showForgotModal, forgotStep, forgotEmail, forgotToken, forgotPassword, forgotPassword2, forgotMessage,
        forgotLoading, forgotVerifyLink, openForgotModal, closeForgotModal: closeAuthModal, submitForgotEmail, submitResetPassword,
        authView, authViewport, authInvalid, authOffline, authBusy, authSlow, clearAuthIssue, closeAuthModal, confirmLogout,
        nextAuthField, authFeedback: feedback, authPage
    };
}
