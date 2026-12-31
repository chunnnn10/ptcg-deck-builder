// /Pokemon/public/js/auth.js

function useAuth({ prepareLeave = () => true } = {}) {
    const { ref, reactive, onMounted } = Vue;

    const user = ref(null);
    const isAuthenticated = Vue.computed(() => user.value !== null);
    const authGeneration = ref(0);
    const authError = ref('');
    let attempt = 0;
    const identityEvent = 'ptcg.identity.changed';
    const showAuthModal = ref(false);
    const showUserMenu = ref(false); // [新增] 用戶選單開關
    const authMode = ref('login'); // 'login' 或 'register'
    const authNotice = ref(''); // 彈窗內的提示訊息（如未登錄配額用盡）
    const authForm = reactive({ username: '', email: '', password: '' });
    const isLoading = ref(false);

    // === 忘記密碼狀態 ===
    const showForgotModal = ref(false);
    const forgotStep = ref('email'); // 'email' | 'reset'
    const forgotEmail = ref('');
    const forgotToken = ref('');
    const forgotPassword = ref('');
    const forgotPassword2 = ref('');
    const forgotMessage = ref('');
    const forgotLoading = ref(false);
    const forgotVerifyLink = ref('');

    function accept(identity, broadcast = false) {
        user.value = identity;
        showUserMenu.value = false;
        showAuthModal.value = false;
        authForm.username = authForm.email = authForm.password = '';
        authNotice.value = authError.value = '';
        if (authGeneration.value) {
            showForgotModal.value = false;
            forgotToken.value = forgotEmail.value = forgotPassword.value = forgotPassword2.value = '';
            forgotMessage.value = forgotVerifyLink.value = '';
        }
        authGeneration.value++;
        if (broadcast) {
            // No identity, credentials or private document data in the event.
            try { localStorage.setItem(identityEvent, EditorAPI.uid()); } catch { /* Workspace also checks the cookie atomically. */ }
        }
    }

    async function readIdentity(signal) {
        const res = await fetch('/api/auth/user', { cache: 'no-store', signal });
        if (!res.ok) throw EditorAPI.problem(res.status);
        const data = await res.json();
        EditorAPI.required(data?.is_authenticated === false || (data?.is_authenticated === true && data.user?.id != null));
        return data.is_authenticated ? data.user : null;
    }

    const checkAuth = async () => {
        if (isLoading.value) return false;
        const ticket = ++attempt;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 12000);
        try {
            const identity = await readIdentity(controller.signal);
            if (ticket !== attempt) return false;
            accept(identity);
            return true;
        } catch {
            if (ticket !== attempt) return false;
            if (!authGeneration.value) accept(null);
            authError.value = '未能確認登入狀態。本機草稿仍會保留，請連線後再核對。';
            return false;
        } finally { clearTimeout(timeout); }
    };

    const login = async () => {
        if (isLoading.value) return false;
        if (!authForm.username || !authForm.password) return alert('請輸入帳號／電郵及密碼');
        if (!prepareLeave()) return false;
        const ticket = ++attempt;
        isLoading.value = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        try {
            const res = await fetch('/api/auth/login', {
                signal: controller.signal,
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username: authForm.username, password: authForm.password })
            });
            const data = await res.json();
            if (ticket !== attempt) return false;
            if (!res.ok || data?.success !== true || data.user?.id == null) {
                authNotice.value = data?.error || '登入失敗。';
                return false;
            }
            accept(data.user, true);
            return true;
        } catch {
            if (ticket === attempt) authNotice.value = '未能確認登入，請檢查連線。';
            return false;
        } finally { clearTimeout(timeout); isLoading.value = false; }
    };

    const register = async () => {
        if (isLoading.value) return;
        if (!authForm.username || !authForm.email || !authForm.password) return alert("請填寫所有欄位");
        isLoading.value = true;
        try {
            const res = await fetch('/api/auth/register', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(authForm)
            });
            const data = await res.json();
            if (data.success) {
                let msg = data.message;
                // 如果有驗證連結 (開發模式)，顯示它
                if (data.verify_link) {
                    msg += "\n\n驗證連結：\n" + data.verify_link;
                }
                alert(msg);
                showAuthModal.value = false;
                authMode.value = 'login';
                authForm.password = '';
            } else {
                alert(data.error || "註冊失敗");
            }
        } catch (e) {
            alert("連線錯誤");
        } finally {
            isLoading.value = false;
        }
    };

    const logout = async () => {
        if (isLoading.value || !confirm('確定登出？未同步的變更只會保留於此瀏覽器，請用同一帳戶復原。處理中的要求可能已提交，重登後請核對。') || !prepareLeave()) return false;
        const ticket = ++attempt;
        isLoading.value = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        try {
            const res = await fetch('/api/auth/logout', { method: 'POST', signal: controller.signal });
            const data = await res.json();
            if (ticket !== attempt) return false;
            if (!res.ok || data?.success !== true) throw Error();
            accept(null, true);
            return true;
        } catch {
            if (ticket === attempt) authError.value = '未能確認登出，請檢查連線後再試。';
            return false;
        } finally { clearTimeout(timeout); isLoading.value = false; }
    };

    const identityChanged = event => {
        if (event.key !== identityEvent) return;
        ++attempt;
        accept(null); // stop queued operations before the new identity check
        checkAuth();
    };

    const openAuthModal = (mode = 'login') => {
        authMode.value = mode;
        authForm.username = '';
        authForm.email = '';
        authForm.password = '';
        authNotice.value = '';
        showAuthModal.value = true;
    };

    // 未登錄查詢配額用盡時，由 app.js 的 fetch 攔截觸發此事件
    const requestLogin = () => {
        openAuthModal('login');
        authNotice.value = '未登錄每日查詢次數已用完，請登入或註冊後繼續使用。';
    };

    // === 忘記密碼方法 ===
    const openForgotModal = () => {
        showAuthModal.value = false;
        showForgotModal.value = true;
        forgotStep.value = 'email';
        forgotEmail.value = '';
        forgotToken.value = '';
        forgotPassword.value = '';
        forgotPassword2.value = '';
        forgotMessage.value = '';
        forgotVerifyLink.value = '';
    };

    const closeForgotModal = () => {
        showForgotModal.value = false;
    };

    const submitForgotEmail = async () => {
        if (!forgotEmail.value.trim()) {
            forgotMessage.value = '請輸入 Email';
            return;
        }
        forgotLoading.value = true;
        forgotMessage.value = '';
        forgotVerifyLink.value = '';
        try {
            const res = await fetch('/api/auth/forgot-password', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email: forgotEmail.value.trim() })
            });
            const data = await res.json();
            if (data.success) {
                forgotMessage.value = data.message;
                if (data.verify_link) {
                    forgotVerifyLink.value = data.verify_link;
                }
            } else {
                forgotMessage.value = data.error || '發送失敗';
            }
        } catch (e) {
            forgotMessage.value = '連線錯誤';
        } finally {
            forgotLoading.value = false;
        }
    };

    const submitResetPassword = async () => {
        if (!forgotPassword.value) {
            forgotMessage.value = '請輸入新密碼';
            return;
        }
        if (forgotPassword.value.length < 6) {
            forgotMessage.value = '密碼長度至少需要 6 個字元';
            return;
        }
        if (forgotPassword.value !== forgotPassword2.value) {
            forgotMessage.value = '兩次輸入的密碼不一致';
            return;
        }
        forgotLoading.value = true;
        forgotMessage.value = '';
        try {
            const res = await fetch('/api/auth/reset-password', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    token: forgotToken.value,
                    password: forgotPassword.value
                })
            });
            const data = await res.json();
            if (data.success) {
                forgotMessage.value = data.message;
                // 3 秒後關閉 modal
                setTimeout(() => {
                    showForgotModal.value = false;
                    openAuthModal('login');
                }, 3000);
            } else {
                forgotMessage.value = data.error || '重設失敗';
            }
        } catch (e) {
            forgotMessage.value = '連線錯誤';
        } finally {
            forgotLoading.value = false;
        }
    };

    // 檢查 URL 是否帶有 reset token (從郵件連結進入)
    const checkResetToken = () => {
        const path = window.location.pathname;
        const match = path.match(/^\/reset-password\/(.+)$/);
        if (match) {
            forgotToken.value = match[1];
            showForgotModal.value = true;
            forgotStep.value = 'reset';
        }
    };

    onMounted(() => {
        window.addEventListener('ptcg:need-login', requestLogin);
        window.addEventListener('storage', identityChanged);
        checkResetToken();
    });
    Vue.onUnmounted(() => {
        ++attempt;
        window.removeEventListener('ptcg:need-login', requestLogin);
        window.removeEventListener('storage', identityChanged);
    });

    return {
        user, isAuthenticated, showAuthModal, showUserMenu, authMode, authForm, authNotice, isLoading,
        checkAuth, login, register, logout, openAuthModal, authGeneration, authError,
        // 忘記密碼
        showForgotModal, forgotStep, forgotEmail, forgotToken,
        forgotPassword, forgotPassword2, forgotMessage, forgotLoading, forgotVerifyLink,
        openForgotModal, closeForgotModal, submitForgotEmail, submitResetPassword
    };
}