// One account scope, one EditorSession per open document (including guests).
// Never look up the active tab from an asynchronous operation.
const EditorAPI = (() => {
    const uid = () => globalThis.crypto?.randomUUID?.() ||
        `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
    const version = n => Number.isSafeInteger(n) && n > 0;
    const itemPath = id => `/api/workspace/item/${encodeURIComponent(id)}`;
    const linkPath = code => `/api/deck/${encodeURIComponent(code)}`;
    const total = (cards, meta) => cards.length + (meta?.unresolved || []).reduce((n, row) => n + row.qty, 0);
    const encode = (tab, title = tab.title) => DeckCodec.encode(tab.deck, { ...tab.meta, title });
    const required = condition => {
        if (!condition) throw problem(0, { error: 'invalid_response' });
    };
    const messages = {
        400: '資料格式不正確，請檢查欄位。', 401: '登入已失效，請用同一帳戶重新登入。',
        403: '沒有權限。請另存副本。', 404: '找不到項目，可能已刪除或沒有權限。',
        409: '版本有衝突，請重新載入或另存副本。', 413: '內容過大。',
        422: '無法處理這份牌表，請檢查內容。', 429: '要求過多，請稍後再試。',
        invalid_response: '未能確認伺服器回應。請用原要求重試。',
        invalid_pending: '待送版本與本機草稿不符，已停止同步。請核對後另存副本。',
        share_conflict: '分享版本已改變，請重新讀取分享紀錄。',
        active_shares: '請先撤回所有有效分享（包括私人連結）。',
        subtree_conflict: '資料夾內容已改變，請重新整理後再預覽。',
        revision_integrity: '版本資料不一致，請保留本機副本並聯絡管理員。',
        choose_update_or_new: '此文件曾經發佈，請重新讀取並選擇更新或另發連結。',
        request_id_reused: '要求識別碼衝突，請先核對伺服器版本。',
        standard_validation_failed: '未通過標準賽驗證，不能發佈。',
        read_only_content: '內容只供檢視，請先核對原文。',
        invalid_parent: '父層無效，請先移到有效資料夾。',
        account_changed: '登入帳戶已改變，已停止存取此帳戶。'
    };
    function problem(status, data = {}) {
        const reason = data.error || '';
        const message = (Object.hasOwn(messages, reason) && messages[reason]) || messages[status] || (status ? '伺服器暫時無法處理。' : '未能連線，請稍後重試。');
        const revision = data.current_revision || data.current_share_revision;
        return Object.assign(new Error(`${status ? `${status} · ` : ''}${message}${revision ? `（伺服器 v${revision}）` : ''}`), {
            status, reason, revision, validation: data.validation,
            retryable: !status || status === 401 || status === 408 || status === 429 || status >= 500
        });
    }
    function checkItem(item, id, type = 'deck') {
        required(item && item.id && item.id === id && item.type === type && version(item.revision) && typeof item.name === 'string');
    }
    function checkWrite(data, id, base, type = 'deck') {
        checkItem(data.item, id, type);
        required(data.revision === base + 1 && data.revision === data.item.revision &&
            data.validation?.structure_ok !== false && !data.item.read_only);
        const count = data.item.card_count;
        if (type === 'deck') required(data.validation?.structure_ok === true && Number.isSafeInteger(count) && count >= 0 &&
            (!('total_cards' in data.validation) || data.validation.total_cards === count));
        required(data.timeline?.item_id === id && data.timeline.revision === data.revision &&
            (!('card_count' in data.timeline) || data.timeline.card_count === count));
    }
    return { uid, version, itemPath, linkPath, total, encode, required, problem, checkItem, checkWrite };
})();

// One local entry per draft, not one shared "current deck". sessionStorage
// keeps the set of open tabs for this browser window only. Other windows can
// recover a local copy but never implicitly resume a write from this window.
class EditorJournal {
    constructor(owner, warn) {
        this.owner = owner;
        this.prefix = `ptcg.editor.v1.${encodeURIComponent(owner).replaceAll('.', '%2E')}.`;
        this.warn = warn;
        this.seen = new Map();
    }

    readWindow(key, fallback) {
        try { return JSON.parse(sessionStorage.getItem(this.prefix + key)) ?? fallback; }
        catch { this.warn(); return fallback; }
    }

    writeWindow(key, value) {
        try { sessionStorage.setItem(this.prefix + key, JSON.stringify(value)); }
        catch { this.warn(); }
    }

    static instanceDocument(record) {
        // Recovery otherwise uses only record.meta and drops name-only instances.
        // An instance backup must never turn a stray count into extra copies.
        const { instances, meta = {}, title } = record;
        if (!Array.isArray(instances) || !meta || typeof meta !== 'object' || Array.isArray(meta)) throw Error();
        const { unresolved = [] } = meta;
        const decoded = DeckCodec.decode(instances);
        if (!Array.isArray(unresolved) || EditorAPI.total(decoded.cards, decoded.meta) !== instances.length) throw Error();
        return DeckCodec.encode(decoded.cards, { ...meta, title, unresolved: [...unresolved, ...decoded.meta.unresolved] });
    }

    list() {
        const records = [];
        try {
            for (let i = 0; i < localStorage.length; i++) {
                const key = localStorage.key(i);
                if (!key?.startsWith(this.prefix)) continue;
                try {
                    const raw = localStorage.getItem(key);
                    const record = JSON.parse(raw);
                    if (record.owner !== this.owner || key !== this.prefix + record.draftId || !record.draftId) throw Error();
                    if (record.instances != null) {
                        if (record.document != null) throw Error();
                        record.document = EditorJournal.instanceDocument(record);
                    }
                    if (!this.seen.has(key)) this.seen.set(key, raw);
                    records.push(record);
                } catch { this.warn(); } // never overwrite corrupt entries with an empty deck
            }
        } catch { this.warn(); }
        return records.sort((a, b) => b.time - a.time);
    }

    remove(draftId) {
        const key = this.prefix + draftId;
        if (!this.seen.has(key)) return;
        try {
            if (this.seen.get(key) === localStorage.getItem(key)) localStorage.removeItem(key);
            this.seen.delete(key);
        } catch { this.warn(); }
    }

    persist(tab, backupTitle = null) {
        if (this.owns && !this.owns(tab)) return false;
        // A conflict backup is a detached copy of an owned tab, not another
        // active editor. Validate the actual source before dropping its binding.
        if (backupTitle !== null) {
            if (tab.readOnly || !tab.dirty || typeof backupTitle !== 'string' || !backupTitle) return false;
            const id = EditorAPI.uid();
            tab = { deck:tab.deck, meta:tab.meta, title:backupTitle, dirty:true, source:'scratch',
                editSeq:1, ackedSeq:0, localId:id, draftId:id };
        }
        if (tab.readOnly && tab.dirty) return false;
        if (!tab.dirty) {
            if (tab.hasBackup) {
                this.remove(tab.localId);
                // A duplicated window can still own a newer copy under the old
                // key. A later pagehide of this *clean* tab must not remove it.
                tab.localId = EditorAPI.uid();
                tab.hasBackup = false;
            }
            tab.localIssue = '';
            return true;
        }
        try {
            const item = tab.workspaceItem;
            const record = {
                owner: this.owner, draftId: tab.localId, editorId: tab.draftId, title: tab.title, time: Date.now(),
                source: tab.source, editSeq: tab.editSeq, ackedSeq: tab.ackedSeq,
                item: item && { id: item.id, name: item.name, type: item.type, parent_id: item.parent_id,
                    revision: tab.baseRevision, card_count: item.card_count },
                action: tab.lastAction, pending: tab.pendingSave, error: tab.syncError
            };
            try { record.document = EditorAPI.encode(tab); }
            catch {
                // Keep the original local rows only if we can recover them.
                record.instances = tab.deck;
                record.meta = tab.meta;
                try { EditorJournal.instanceDocument(record); }
                catch {
                    tab.localIssue = '草稿含有無法還原的資料，未有覆寫本機備份。請勿關閉，請先核對牌表。';
                    return false;
                }
            }
            // Check after encoding, just before writing: another window might
            // have changed this draft. Never change the frozen editor identity.
            let key = this.prefix + record.draftId, raw = JSON.stringify(record);
            if ((this.seen.get(key) ?? null) !== localStorage.getItem(key)) {
                record.draftId = EditorAPI.uid();
                key = this.prefix + record.draftId;
                raw = JSON.stringify(record);
            }
            localStorage.setItem(key, raw);
            if (localStorage.getItem(key) !== raw) throw Error();
            this.seen.set(key, raw);
            tab.localId = record.draftId; // never remember an uncommitted fork when storage is full
            tab.hasBackup = true;
            tab.localIssue = '';
            return true;
        } catch {
            tab.localIssue = '本機儲存失敗，請勿關閉。請先匯出備份或騰出瀏覽器空間。';
            return false;
        }
    }
}

class WorkspaceSession {
    constructor(owner, deckSession, hooks) {
        this.id = EditorAPI.uid();
        this.owner = owner;
        this.manager = deckSession;
        this.hooks = hooks;
        this.controller = new AbortController();
        this.lanes = new Map();
        this.editors = new Map();
        this.deleted = new Set();
        this.deleting = new Set();
        this.reads = new Map();
        this.journal = new EditorJournal(owner, hooks.storageWarning);
        this.journal.owns = tab => this.owns(tab);
        const entries = this.journal.readWindow('requests', []);
        this.requests = Array.isArray(entries) ? entries.filter(row => row?.key && typeof row.fingerprint === 'string') : [];
    }

    get alive() { return !this.controller.signal.aborted; }

    dispose() {
        this.controller.abort();
        this.editors.forEach(editor => editor.stopTimer());
        this.editors.clear();
    }

    owns(tab, id = tab?.workspaceItemId) {
        return this.alive && tab?.sessionId === this.id && this.editors.get(tab.id)?.tab === tab && this.manager.deckTabs.value.includes(tab) &&
            tab.workspaceItemId === id && !this.deleted.has(id);
    }

    register(tab) {
        if (!this.alive || (tab.sessionId && tab.sessionId !== this.id)) return;
        tab.sessionId = this.id;
        tab.draftId ||= EditorAPI.uid();
        tab.localId ||= tab.draftId;
        this.editors.set(tab.id, new EditorSession(this, tab));
    }
    forget(tab) {
        if (this.editors.get(tab.id)?.tab !== tab) return;
        this.stopTimer(tab);
        this.editors.delete(tab.id);
    }
    stopTimer(tab) { if (this.owns(tab)) this.editors.get(tab.id).stopTimer(); }
    schedule(tab) { if (this.owns(tab)) this.editors.get(tab.id).schedule(); }
    save(tab, retry = false) { return this.owns(tab) ? this.editors.get(tab.id).save(retry) : Promise.resolve(false); }
    drain(tab) { return this.owns(tab) ? this.editors.get(tab.id).drain() : Promise.resolve(false); }

    // Reserve all keys synchronously before waiting: a subtree delete is a
    // single barrier across every affected lane. Failures never poison a lane.
    enqueue(keys, task) {
        const ids = [...new Set([].concat(keys))];
        const run = Promise.all(ids.map(id => this.lanes.get(id))).then(() => {
            if (!this.alive || ids.some(id => this.deleted.has(id))) return false;
            return task();
        });
        const tail = run.then(() => {}, () => {}).finally(() => {
            ids.forEach(id => { if (this.lanes.get(id) === tail) this.lanes.delete(id); });
        });
        ids.forEach(id => this.lanes.set(id, tail));
        return run;
    }

    async request(url, method = 'GET', body) {
        const { required, problem } = EditorAPI;
        if (!this.alive || this.expired || this.owner === 'guest') throw problem(401);
        const controller = new AbortController();
        const abort = () => controller.abort();
        this.controller.signal.addEventListener('abort', abort, { once: true });
        const timeout = setTimeout(abort, 30000);
        try {
            // Checked atomically against the login cookie by _document. Also
            // fence GETs: a cookie switch must not populate the old user's tree.
            const headers = { 'X-Workspace-Account': encodeURIComponent(this.owner.slice(5)) };
            if (body) headers['Content-Type'] = 'application/json';
            const res = await fetch(url, { method, headers, body, cache: 'no-store', signal: controller.signal });
            let data;
            try { data = await res.json(); }
            catch { throw problem(res.ok ? 0 : res.status, { error: res.ok ? 'invalid_response' : '' }); }
            if (this.expired) throw problem(401);
            if (!res.ok) throw problem(res.status, data || {});
            required(data?.success === true && !controller.signal.aborted && this.alive);
            return data;
        } catch (error) {
            if (error.status === 401 && this.alive && !this.expired) {
                this.expired = true;
                this.editors.forEach(editor => editor.stopTimer());
                this.hooks.expired();
            }
            throw error.status != null ? error : problem(0);
        } finally {
            clearTimeout(timeout);
            this.controller.signal.removeEventListener('abort', abort);
        }
    }

    // Keep an idempotency key until a definitive reply, even if a dialog
    // is closed, the response is malformed, or this window is reloaded.
    async command(method, url, fields, check, scope = '') {
        if (!this.alive || this.expired || this.owner === 'guest') throw EditorAPI.problem(401);
        const fingerprint = JSON.stringify([method, url, fields, scope]);
        let entry = this.requests.find(row => row.fingerprint === fingerprint);
        if (!entry) {
            entry = { fingerprint, key: EditorAPI.uid() };
            this.requests.push(entry);
            this.journal.writeWindow('requests', this.requests);
        }
        const body = JSON.stringify({ ...fields, request_id: entry.key });
        let done = false;
        try {
            const data = await this.request(url, method, body);
            EditorAPI.required(this.alive && !this.expired && data.request_id === entry.key);
            check(data);
            if (data.item?.type === 'deck') {
                if ('content' in fields) EditorAPI.required(EditorSession.sameJSON(data.item.content, fields.content));
                if ('content' in data) { // A timeline restore echoes the snapshot twice.
                    EditorAPI.required(EditorSession.sameJSON(data.item.content, data.content));
                    let decoded;
                    try { decoded = DeckCodec.decode(data.content); }
                    catch { throw EditorAPI.problem(0, { error: 'invalid_response' }); }
                    EditorAPI.required(EditorAPI.total(decoded.cards, decoded.meta) === data.item.card_count);
                }
            }
            done = true;
            return data;
        } catch (e) {
            done = e.retryable === false;
            throw e;
        } finally {
            if (done && this.alive) {
                this.requests = this.requests.filter(row => row !== entry);
                this.journal.writeWindow('requests', this.requests);
            }
        }
    }

}

// The reactive tab is the document state. Its editor and draft ID are stable
// for its lifetime, even when a local backup has to fork in another window.
class EditorSession {
    constructor(scope, tab) {
        this.scope = scope;
        this.tab = tab;
        this.draftId = tab.draftId;
        // Check recovered data before a new edit could make a mismatched body
        // appear to be a legitimate earlier sequence.
        if (tab.pendingSave && !this.matchesPending(tab.pendingSave)) {
            scope.hooks.saveFailed(tab, EditorAPI.problem(409, { error: 'invalid_pending' }));
        }
    }

    // PostgreSQL JSONB and workspace.encode can reorder object keys, never array positions.
    static sameJSON(a, b) {
        if (a === b) return true;
        if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b)) return false;
        const keys = Object.keys(a);
        return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && EditorSession.sameJSON(a[k], b[k]));
    }

    matchesPending(sent) {
        try {
            if (sent.content.schemaVersion !== 2 || sent.content.title !== (sent.name ?? this.tab.workspaceItem.name)) return false;
            const {cards, meta} = DeckCodec.decode(sent.content);
            if (EditorAPI.total(cards, meta) !== sent.count) return false;
            if (sent.seq < this.tab.editSeq) return true; // replay, then drain the newer edit
            // Hydration may have supplied new display names without an edit.
            const withoutFaces = doc => ({ ...doc, lines: doc.lines.map(({ printingId, qty }) => ({ printingId, qty })) });
            return EditorSession.sameJSON(withoutFaces(sent.content), withoutFaces(EditorAPI.encode(this.tab)));
        } catch { return false; }
    }

    stopTimer() {
        clearTimeout(this.timer);
        this.timer = null;
    }

    schedule() {
        const { scope: s, tab } = this;
        this.stopTimer();
        if (!s.owns(tab) || !tab.workspaceItemId || tab.syncError || tab.paused || tab.readOnly || tab.invalidParent || s.expired) return;
        this.timer = setTimeout(() => this.save(), 2000);
    }

    save(retry = false) {
        const { scope: s, tab } = this;
        if (!s.owns(tab)) return Promise.resolve(false);
        if (!tab.workspaceItemId) return Promise.resolve(s.journal.persist(tab));
        this.stopTimer();
        const id = tab.workspaceItemId;
        if (!tab.dirty || s.deleting.has(id)) return Promise.resolve(!tab.dirty && !tab.syncError);
        if (this.scheduledSave) return this.scheduledSave;
        if (tab.saving) return Promise.resolve(s.lanes.get(id)).then(() => s.owns(tab, id) && !tab.dirty);
        this.scheduledSave = s.enqueue(id, () => s.owns(tab, id) && this.drain(retry))
            .finally(() => { this.scheduledSave = null; });
        return this.scheduledSave;
    }

    // Called INSIDE a lane. Only a matching ACK advances ackedSeq. An edit
    // made while waiting gets a fresh body and the newly confirmed revision.
    async drain(retry = false) {
        const { scope: s, tab, draftId } = this;
        const { encode, uid, version, required, checkWrite, itemPath } = EditorAPI;
        const id = tab.workspaceItemId;
        if (!s.owns(tab, id) || tab.readOnly || tab.invalidParent || s.expired || s.deleting.has(id)) return false;
        if (tab.syncError && !(retry && tab.syncError.retryable)) return false;
        if (tab.paused && !retry) return false;
        tab.paused = false;
        tab.syncError = null;
        tab.saving = true;
        try {
            while (tab.dirty && s.owns(tab, id)) {
                this.stopTimer();
                if (!tab.pendingSave) {
                    let content;
                    try { content = encode(tab); }
                    catch (error) { throw Object.assign(new Error(`未能編碼牌組：${error.message}`), { status: 422 }); }
                    tab.pendingSave = Object.freeze({
                        owner: s.owner, sessionId: s.id, draftId, itemId: id, seq: tab.editSeq,
                        count: EditorAPI.total(tab.deck, tab.meta), name: tab.title !== tab.workspaceItem.name ? tab.title : undefined,
                        base: tab.baseRevision, key: uid(),
                        content, action: Array.from(String(tab.lastAction || '修改牌組')).slice(0, 120).join('')
                    });
                }
                const sent = tab.pendingSave;
                required(sent.owner === s.owner && sent.sessionId === s.id && sent.draftId === draftId &&
                    sent.itemId === id && version(sent.base) && sent.base === tab.baseRevision &&
                    version(sent.seq) && sent.seq > tab.ackedSeq && sent.seq <= tab.editSeq && sent.key && sent.content);
                const body = JSON.stringify({ request_id: sent.key, base_revision: sent.base, content: sent.content,
                    name: sent.name, timeline_action: sent.action, timeline_source: 'editor' });
                s.journal.persist(tab);
                const data = await s.request(itemPath(id), 'PUT', body);
                if (!s.owns(tab, id)) return false;
                required(sent === tab.pendingSave && tab.draftId === draftId && tab.baseRevision === sent.base && data.request_id === sent.key);
                checkWrite(data, id, sent.base);
                if ('content' in data.item) required(EditorSession.sameJSON(data.item.content, sent.content));
                required(data.item.card_count === sent.count && data.item.name === (sent.name?.trim() ?? tab.workspaceItem.name));
                tab.baseRevision = data.revision;
                tab.ackedSeq = sent.seq;
                tab.dirty = tab.editSeq !== sent.seq;
                tab.pendingSave = null;
                s.hooks.applyACK(tab, data);
                s.journal.persist(tab);
                s.hooks.remember();
                if (tab.syncError) return false; // a newer remote revision was already observed
            }
            return s.owns(tab, id) && !tab.dirty && !tab.syncError;
        } catch (e) {
            if (!s.owns(tab, id)) return false;
            this.stopTimer();
            const corrected = [400, 413, 422].includes(e.status) && tab.pendingSave?.seq < tab.editSeq;
            if (!e.retryable) tab.pendingSave = null;
            s.hooks.saveFailed(tab, corrected ? {
                message: `${e.message} 其後的修改尚未送出，請核對後儲存。`, status: e.status, retryable: true
            } : e);
            s.journal.persist(tab);
            return false;
        } finally {
            tab.saving = false;
        }
    }
}
