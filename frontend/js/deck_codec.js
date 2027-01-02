// Boundary between ordered editor instances, imported quantity rows and DeckV2.
// This module never writes a tab. Only the server can attest to Standard legality.
(() => {
    'use strict';
    const weights = ['qty', 'count', 'quantity'];
    const identities = ['uniqueId', 'instanceId', 'instance_id'];
    const twNames = ['canonical_tw_name', 'chinese_name', 'tw_name', 'name_tw', 'zh_name', 'name_zh'];
    const otherNames = ['japanese_name', 'canonical_jp_name', 'jp_card_name', 'jp_name', 'english_name',
        'canonical_en_name', 'en_name', 'name_en', 'logical_card_key'];
    const originalNames = ['name', 'card_name', ...twNames, ...otherNames];
    const identityNames = [...twNames, 'name', 'card_name', ...otherNames]; // deck_contract._ALL_NAME_FIELDS
    const firstName = (card, keys) => keys.map(k => card[k]).find(v => typeof v === 'string' && v.trim());
    const formats = new Set(['standard', 'expanded', 'free']);
    const maxCards = 10000; // same expansion ceiling as workspace.inspect_content
    const isObject = x => !!x && typeof x === 'object' && !Array.isArray(x);
    const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
    const clone = obj => JSON.parse(JSON.stringify(obj)); // also works for Vue proxies
    let counter = 0;
    function check(ok, reason, index) {
        if (!ok) throw new Error((index == null ? '' : `第 ${index + 1} 行：`) + reason);
    }
    function printingId(card) {
        if (!isObject(card)) return '';
        for (const key of ['printingId', 'printing_id', 'card_id', 'id']) {
            const value = card[key];
            if ((typeof value === 'string' || Number.isSafeInteger(value)) && String(value).trim()) {
                return String(value).trim();
            }
        }
        if (typeof card.image_file !== 'string') return '';
        const file = card.image_file.split(/[\\/]/).pop();
        const dot = file.lastIndexOf('.');
        return (dot < 0 ? file : file.slice(0, dot)).trim();
    }
    // Match the catalog's region lookup without rewriting the saved ID.
    function printKey(id) {
        if (!id || id.includes(':')) return id;
        return (id.startsWith('jp') ? 'jp:' : id.startsWith('prov_') ? 'prov:' : 'tw:') + id;
    }
    function clean(row) {
        const stripped = { ...row.card, ...row };
        for (const key of [...weights, ...identities, 'card']) delete stripped[key];
        return stripped;
    }
    function instance(row) {
        check(isObject(row), '卡片格式錯誤');
        const card = clean(row);
        const pid = printingId(card);
        check(pid, '找不到印刷編號；請放入待核對清單');
        const uniqueId = globalThis.crypto?.randomUUID?.() || `i${Date.now().toString(36)}-${++counter}`;
        return { ...card, printingId: pid, uniqueId };
    }
    function parseQty(row, strict, requireQty, index) {
        const keys = weights.filter(k => has(row, k));
        if (strict) check(keys.length === 1 && keys[0] === 'qty', 'DeckV2 必須只使用 qty', index);
        if (requireQty) check(keys.length, '缺少張數', index);
        const quantities = keys.map(k => {
            const v = row[k];
            const n = k !== 'qty' && typeof v === 'string' && /^\d+$/.test(v.trim()) ? Number(v) : v;
            check(Number.isSafeInteger(n) && n > 0, '張數必須是正整數', index);
            return n;
        });
        check(new Set(quantities).size <= 1, '張數互相矛盾', index);
        return quantities[0] ?? 1;
    }
    function checkedCard(row, strict, index) {
        check(isObject(row) && (!has(row, 'card') || isObject(row.card)), '卡片格式錯誤', index);
        const inner = row.card;
        if (inner) {
            // The line owns the quantity. A legacy joined card may repeat it, never supply a second weight.
            check(!has(inner, 'card') && !identities.some(k => has(inner, k)), '卡面不可夾帶另一行或實例編號', index);
            if (weights.some(k => has(inner, k))) {
                check(!strict && parseQty(inner, false, true, index) === parseQty(row, false, true, index), '卡面與數量行的張數不符', index);
            }
            if ((row.printingId || row.printing_id != null) && (inner.printingId || inner.printing_id != null)) {
                check(printingId(row) === printingId(inner), '內外印刷編號不符', index);
            }
        }
        // Do not enumerate every field of every reactive face on each autosave.
        const card = inner ? { ...inner, ...row } : row;
        for (const k of ['id', 'card_id', 'printing_id', ...identities]) {
            const value = card[k];
            check(value == null || typeof value === 'string' || Number.isSafeInteger(value), '卡片編號格式錯誤', index);
        }
        for (const k of ['name', 'card_name', 'logical_card_key', 'image_file']) {
            check(card[k] == null || typeof card[k] === 'string', '卡片資料格式錯誤', index);
        }
        check(!has(card, 'printingId') || (typeof card.printingId === 'string' && card.printingId.trim()), '印刷編號格式錯誤', index);
        if (inner || card.printing_id != null) {
            const ids = [row.printingId, row.printing_id, inner?.printingId, inner?.printing_id];
            check(new Set(ids.filter(id => id != null && String(id).trim()).map(id => printKey(String(id).trim()))).size <= 1,
                '印刷編號互相矛盾', index);
        }
        check(!(card.missing || card.unresolved === true) || !printingId(card), '未配對的牌表行不可當作印刷', index);
        return card;
    }
    function metadata(doc) {
        const { title = '', format = 'standard', rulesVersion = '', sourceRef = null, unresolved = [] } = doc;
        check(typeof title === 'string' && typeof rulesVersion === 'string' && formats.has(format) &&
              (sourceRef === null || isObject(sourceRef)) && Array.isArray(unresolved), '牌組標題、賽制、版本或來源格式錯誤');
        return { title, format, rulesVersion, sourceRef: clone(sourceRef) };
    }
    function pendingLine(card, qty, index) {
        const name = firstName(card, originalNames);
        check(name && !printingId(card) && !has(card, 'printingId'), '未解行須有原文且不可含印刷編號', index);
        const pending = { ...clone(clean(card)), name, qty };
        check(!pending.image_file?.trim(), '待核對行不可含卡圖檔名', index);
        delete pending.image_file; // empty placeholders in old files break append and recovery
        return pending;
    }
    function decode(raw, { lines = false } = {}) {
        const v2 = isObject(raw);
        check(Array.isArray(raw) || (v2 && raw.schemaVersion === 2 && Array.isArray(raw.lines)), '請提供牌表陣列或 DeckV2 文件');
        if (v2) check(!['instances', 'cards', 'deck', 'entries'].some(k => Array.isArray(raw[k])), '不可同時提供多份牌表，請分開匯入');
        const { title, ...meta } = metadata(v2 ? raw : {});
        const rows = v2 ? raw.lines.concat(raw.unresolved || []) : raw;
        const cards = [], unresolved = [], warnings = [];
        let total = 0;
        const occurrences = new Map(), legacyPrints = new Map();
        const parsed = rows.map((row, i) => {
            const card = checkedCard(row, v2, i);
            const pid = printingId(card);
            const byInstance = identities.some(k => row[k] != null && row[k] !== '');
            if (v2) check(!identities.some(k => has(row, k)) && (i < raw.lines.length ? has(row, 'printingId') : !pid), 'DeckV2 的印刷行與未解行不可混用', i);
            let qty = parseQty(row, v2, lines, i);
            if (byInstance && qty !== 1) {
                warnings.push({ code: 'stale_count_on_instance', index: i, stale_count: qty });
                qty = 1;
            }
            const identity = pid ? JSON.stringify([pid]) : JSON.stringify([firstName(card, identityNames)?.trim(),
                card.set_code == null ? null : String(card.set_code), card.set_number == null ? null : String(card.set_number)]);
            occurrences.set(identity, (occurrences.get(identity) || 0) + 1);
            const explicit = lines || v2 || (has(row, 'printingId') && has(row, 'qty'));
            // Detect aliases among legacy rows, not between an explicit qty
            // line and a joined import. Keep the exact-ID check in either case.
            const legacy = !explicit && pid && printKey(pid);
            if (legacy) legacyPrints.set(legacy, (legacyPrints.get(legacy) || 0) + 1);
            total += qty;
            check(total <= maxCards, '牌表超過可展開上限', i);
            return { card, pid, qty, identity, explicit, legacy };
        });
        for (const [i, { card, pid, qty, identity, explicit, legacy }] of parsed.entries()) {
            check(explicit || qty === 1 || (occurrences.get(identity) === 1 && (!legacy || legacyPrints.get(legacy) === 1)),
                '舊檔重複數量行，請確認實際張數', i);
            if (!pid) unresolved.push(pendingLine(card, qty, i));
            else for (let j = 0; j < qty; j++) cards.push(instance(card));
        }
        return { title, cards, meta: { ...meta, unresolved }, warnings };
    }
    function expand(raw, options) {
        const { cards, meta } = decode(raw, options);
        check(!meta.unresolved.length, '仍有未解行，請先核對');
        return cards;
    }
    function encode(cards, options = {}) {
        check(Array.isArray(cards), '請提供逐張牌表');
        const doc = { schemaVersion: 2, ...metadata(options), lines: [], unresolved: [] };
        let total = cards.length;
        for (const [i, row] of cards.entries()) {
            const card = checkedCard(row, true, i);
            const pid = printingId(row);
            check(pid && (row === card || pid === printingId(card)) && !weights.some(k => has(row, k)), '請先將數量行展開為逐張實例', i);
            const prev = doc.lines.at(-1);
            if (prev?.printingId === pid) prev.qty++;
            else {
                const line = { printingId: pid, qty: 1 };
                if (typeof card.name === 'string' && card.name) line.name = card.name;
                doc.lines.push(line);
            }
        }
        for (const [i, row] of (options.unresolved || []).entries()) {
            check(isObject(row) && !identities.some(k => has(row, k)), '待核對行不可含實例編號', i);
            const qty = parseQty(row, true, true, i);
            doc.unresolved.push(pendingLine(checkedCard(row, true, i), qty, i));
            total += qty;
        }
        check(total <= maxCards, '牌表超過可展開上限');
        return doc;
    }

    const normalize = s => String(s || '').normalize('NFKC').toLowerCase().replace(/[\s'’`【】\[\]<>「」・·]/g, '')
        .replace(/^(老大的指令|頭目指令|博士的研究|妮莫|professorsresearch|bosssorders|博士の研究|ボスの指令)\([^()]*\)$/, '$1');
    // Browser hints, not authority. Imported flags like standard_legal are never used to publish.
    const aliases = new Map([['リザードンex','噴火龍ex'], ['charizardex','噴火龍ex'], ['博士の研究','博士的研究'],
        ['professorsresearch','博士的研究'], ['ボスの指令','老大的指令'], ['bosssorders','老大的指令']]);
    function copyKey(card) {
        const key = normalize(card.canonical_tw_name || card.chinese_name || card.tw_name || card.name_tw ||
            card.zh_name || card.name_zh || card.name || card.card_name || card.canonical_jp_name || card.canonical_en_name);
        return key ? 'name::' + (aliases.get(key) || key) : 'printing::' + printingId(card);
    }
    function isBasicEnergy(card) {
        const type = normalize(card.card_type || card.card_supertype || card.supertype);
        if (type && !/^(?:basicenergy|energy|能量|能量卡|基本能量|エネルギー)$/.test(type)) return false;
        const labels = [type, card.sub_type, card.card_subtype, card.subtype].map(normalize);
        if (labels.some(s => /^(?:special|specialenergy|特殊|特殊能量|特殊エネルギー)$/.test(s)) ||
            String(card.logical_card_key || '').startsWith('energy::special::')) return false;
        return labels.some(s => /^(?:basicenergy|基本能量|基本エネルギー)$/.test(s)) ||
            [card.canonical_tw_name, card.chinese_name, card.name, card.card_name, card.japanese_name, card.canonical_en_name]
                .some(s => /^(?:基本)?(?:[草火水雷超鬥惡鋼妖]能量|[草炎水雷超闘悪鋼妖]エネルギー)$|^(?:basic)?(?:grass|fire|water|lightning|psychic|fighting|darkness|metal|fairy|\{[grwlpfdmy]\})energy$/.test(normalize(s)));
    }
    async function lookup(content, includeFaces) {
        const res = await fetch('/api/deck/validate', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ content, include_faces: includeFaces }), cache: 'no-store' });
        const data = await res.json();
        check(res.ok && data?.success === true && isObject(data.validation) && (!includeFaces || isObject(data.faces)), data?.error || '未能核對卡庫');
        return data;
    }
    function checkedFace(face, pid) {
        if (face?.printingId !== pid || face.catalogMissing) return null;
        return clean(checkedCard(face, true));
    }
    async function hydrate(cards) {
        // Request IDs only. Never send titles, provenance, local notes or AI history to load images.
        const copies = cards.map(c => ({ ...c }));
        const ids = [...new Set(copies.map(printingId))];
        const faces = new Map();
        for (let i = 0; i < ids.length; i += 256) {
            const content = ids.slice(i, i + 256).map(printingId => ({ printingId, qty: 1 }));
            const result = await lookup(content, true);
            for (const {printingId: pid} of content) {
                const face = checkedFace(result.faces[pid], pid);
                if (face) faces.set(pid, face);
            }
        }
        return copies.map(card => {
            const pid = printingId(card), face = faces.get(pid);
            return face ? { ...card, ...face, printingId: pid, catalogMissing: false } :
                { ...card, printingId: pid, name: card.name || pid, catalogMissing: true };
        });
    }
    async function validate(content) { return (await lookup(content, false)).validation; }
    globalThis.DeckCodec = Object.freeze({ printingId, printKey, instance, expand, decode, encode, copyKey, isBasicEnergy, checkedFace, hydrate, validate });
})();
