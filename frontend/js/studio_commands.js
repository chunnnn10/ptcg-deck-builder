// One catalogue for mouse, touch, keyboard and assistive-technology users. Only
// actions available to the current account are discoverable, even via search.
function useStudioCommands({ auth, workspace, deckManager, ioManager, preferences, administration,
    showMenu, showShortcuts, openActivity, closeSidePanel, focusSearch, simulation }) {
    const toolQuery = Vue.ref('');
    const normal = value => value.normalize('NFKC').toLocaleLowerCase().replace(/\s+/g, '');
    const groups = Vue.computed(() => {
        const t = deckManager.activeDeckTab.value;
        const waiting = !t || t.hydrating || t.locked || t.closing;
        const blocked = waiting || t.readOnly;
        const signedIn = auth.isAuthenticated.value;
        const bound = !!t?.workspaceItemId;
        const share = () => signedIn ? workspace.openSaveModal() : auth.openAuthModal('login');
        const tools = [];
        const add = (section, icon, label, run, keywords = '', disabled = false, special = '') => {
            if (!normal(section + label + keywords).includes(normal(toolQuery.value))) return;
            if (section !== tools.at(-1)?.title) tools.push({title: section, items: []});
            tools.at(-1).items.push({icon, label, run, disabled:!!disabled, special});
        };
        const doc = '目前牌組', browse = '探索', practice = '測試', personal = '我的工具';
        add(doc, 'login', '匯入牌組', () => ioManager.openImportModal(), '導入文字列表 JSON 六位分享碼');
        add(doc, 'ios_share', '匯出牌組', () => ioManager.openExportModal(), 'JSON 文字 複製', blocked);
        add(doc, 'image', '牌表 PNG / 列印', () => ioManager.openPrintModal(), '圖像圖片下載卡表 A3 A4', blocked);
        add(doc, 'sports_esports', 'PTCG Live', () => ioManager.openLiveModal(), '轉換複製', blocked);
        if (bound) add(doc, 'save', '更新目前文件', () => workspace.saveCurrentDeck(), '儲存存檔', blocked || t.saving);
        add(doc, 'save_as', bound ? '另存副本' : signedIn ? '儲存到工作區' : '儲存於本機', () => workspace.saveAsNewDeck(null), '存檔草稿', blocked || t.saving);
        add(doc, 'share', '分享牌組', share, '公開發佈分享碼', blocked);
        add(browse, 'public', '公開牌組', () => ioManager.openDeckLibrary(), '推薦牌組庫');
        add(browse, 'flag', '奶爸賽事', () => ioManager.openJpDeckLibrary(), '日本國際');
        add(browse, 'emoji_events', 'Limitless', () => ioManager.openLimitlessDeckLibrary(), '全球比賽日本');
        add(practice, 'science', '起手模擬', () => simulation.openSimModal(), '機率抽牌', blocked || t.meta?.unresolved?.length);
        add(practice, 'swords', '用此牌組對戰', () => document.getElementById('btn-send-to-battle')?.click(), '3D', waiting);
        add(practice, 'open_in_new', '對戰沙盒', null, '戰鬥大廳', false, 'battle');
        add(personal, 'settings', '個人設定', () => preferences.openStudioSettings(), '偏好外觀顏色密度藍黃語言');
        if (signedIn) add(personal, 'link', '管理我的分享', () => workspace.openShareManagement(), '按碼撤回');
        if (auth.user.value?.is_admin) add(personal, 'admin_panel_settings', '管理中心', () => administration.openAdminCenter(), 'admin 管理面板資料健康更新用戶');
        add(personal, 'keyboard', '快捷鍵', () => { showShortcuts.value = true; }, '鍵盤');
        if (toolQuery.value.trim()) {
            add('工作台', 'style', '牌組畫布', closeSidePanel);
            add('工作台', 'folder_open', '工作區', () => openActivity('workspace'), '草稿文件資料夾');
            add('工作台', 'search', '卡牌庫', focusSearch, '搜尋查找');
            add('工作台', 'auto_awesome', 'AI 助手', () => openActivity('ai'), 'AI 對話聊天換牌');
        }
        if (!blocked && (t.deck?.length || t.meta?.unresolved?.length)) {
            add('整理', 'delete', '清空目前分頁', () => deckManager.clearDeck(), '刪除全部', false, 'danger');
        }
        return tools;
    });
    const closeTools = () => { showMenu.value = false; };
    const openTools = (search = false) => {
        auth.showUserMenu.value = false;
        toolQuery.value = '';
        showMenu.value = true;
        if (search) Vue.nextTick(() => document.getElementById('find-tool')?.focus());
    };
    const pickTool = action => {
        if (action.disabled) return;
        closeTools();
        action.run?.(); // remain inside the user gesture for new tabs, sharing and clipboard
    };
    function navigateTools(e) {
        if (e.isComposing || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
        const root = e.currentTarget;
        const choices = [...root.querySelectorAll('[data-command]:not(:disabled)')];
        const pos = choices.indexOf(e.target);
        if (e.key === 'Enter' && e.target.id === 'find-tool' && toolQuery.value.trim()) {
            e.preventDefault();
            const safe = choices.filter(el => !el.classList.contains('danger'));
            if (safe.length === 1 && choices.length === 1) safe[0].click();
            else choices[0]?.focus();
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            const step = e.key === 'ArrowDown' ? 1 : -1;
            const next = pos < 0 && step < 0 ? choices.at(-1) : choices[pos + step];
            (next || root.querySelector('#find-tool'))?.focus();
        }
    }
    Vue.watch(showMenu, open => { if (!open) toolQuery.value = ''; });
    return { toolQuery, toolGroups: groups, openTools, closeTools, pickTool, navigateTools };
}
