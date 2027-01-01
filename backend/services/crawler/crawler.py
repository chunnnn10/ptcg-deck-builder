import threading
import queue
import tempfile
from datetime import datetime, timezone
from services import update_http, update_jobs as jobs
import os
import json
import re
import socket
import ipaddress
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
import config
import database
from services.card_identity import _db
import sqlite3
from services.card_identity import CardIdentityHub, hooks
from services.card_identity.keys import make_jp_pivot_key
from services.crawler import ledger, images
from services.regulation import standard_marks as _standard_marks
try:
    from battle_engine.evolution_chains import normalize_card_name as _norm_evo_name
    from battle_engine.evolution_chains import resolve_evolves_from as _resolve_evolves_from
except ImportError:
    from backend.battle_engine.evolution_chains import normalize_card_name as _norm_evo_name
    from backend.battle_engine.evolution_chains import resolve_evolves_from as _resolve_evolves_from

# ==========================================
# 全域狀態變數
# ==========================================
UPDATE_STATE = {
    'running': False,
    'progress': 0,      # 0-100
    'message': '就緒',
    'logs': [],         # 最近的幾條日誌
    'total_tasks': 0,
    'completed_tasks': 0
}
update_lock = threading.Lock()

TYPE_MAP = {
    "Grass.png": "Grass", "Fire.png": "Fire", "Water.png": "Water",
    "Lightning.png": "Lightning", "Psychic.png": "Psychic", "Fighting.png": "Fighting",
    "Darkness.png": "Darkness", "Metal.png": "Metal", "Fairy.png": "Fairy",
    "Dragon.png": "Dragon", "Colorless.png": "Colorless"
}

# PTCGSP API Config
JP_BASE_DOMAIN = "https://ptcgsp.com"
JP_API_SEARCH_URL = f"{JP_BASE_DOMAIN}/api/cards/"
JP_API_DETAIL_URL = f"{JP_BASE_DOMAIN}/api/cards/"
JP_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "zh-HK,zh;q=0.9,en-US;q=0.8,en;q=0.7,zh-TW;q=0.6",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Referer": "https://ptcgsp.com/cards", 
}

# ==========================================
# URL 安全防護（SSRF）
# ==========================================

DEFAULT_CRAWLER_ALLOWED_HOSTS = ('asia.pokemon-card.com',)
MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 單次回應上限 5MB


def _crawler_allowed_hosts():
    raw = os.environ.get('PTCG_CRAWLER_ALLOWED_HOSTS', '')
    hosts = [h.strip().lower() for h in raw.split(',') if h.strip()]
    return tuple(hosts) if hosts else DEFAULT_CRAWLER_ALLOWED_HOSTS


def _is_private_address(ip_str):
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (ip.is_loopback or ip.is_private or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def validate_fetch_url(url, allowed_hosts=None):
    # 驗證爬蟲要擷取的 URL（SSRF 防護）：
    # 僅允許 http/https、不得含帳密、僅允許標準埠、主機須在白名單、DNS 不得指向內網。
    # 回傳 (ok, error_message)。
    if not url or not str(url).strip():
        return False, 'URL 不可為空'
    try:
        parsed = urlparse(str(url).strip())
    except Exception:
        return False, 'URL 格式錯誤'
    if parsed.scheme not in ('http', 'https'):
        return False, '僅允許 http/https URL'
    if parsed.username or parsed.password:
        return False, 'URL 不可包含帳號或密碼'
    try:
        port = parsed.port
    except ValueError:
        return False, 'URL 埠號錯誤'
    if port is not None and port not in (80, 443):
        return False, '僅允許標準埠 (80/443)'
    host = (parsed.hostname or '').lower()
    if not host:
        return False, 'URL 缺少主機名稱'
    hosts = tuple(h.lower() for h in (allowed_hosts or _crawler_allowed_hosts()))
    if host not in hosts:
        return False, '不允許的主機：%s' % host
    # DNS 解析後再次檢查，避免 DNS rebinding / 內網位址
    try:
        infos = socket.getaddrinfo(host, port or (443 if parsed.scheme == 'https' else 80), proto=socket.IPPROTO_TCP)
    except Exception as e:
        return False, '無法解析主機：%s' % e
    for info in infos:
        ip_str = info[4][0]
        if _is_private_address(ip_str):
            return False, '不允許連接內部位址：%s' % ip_str
    return True, None


def _safe_get(url, headers=None, timeout=10, stream=False):
    # 經過 SSRF 驗證的 requests.get 包裝，並限制回應大小。
    ok, err = validate_fetch_url(url)
    if not ok:
        raise ValueError('不安全的 URL：%s' % err)
    resp = update_http.request(url, headers=headers, timeout=timeout, stream=stream, max_bytes=MAX_RESPONSE_BYTES)
    cl = resp.headers.get('Content-Length')
    if cl and cl.isdigit() and int(cl) > MAX_RESPONSE_BYTES:
        resp.close()
        raise ValueError('回應過大')
    return resp

# ==========================================
# 資料庫與輔助函數
# ==========================================

def log_update(msg):
    """寫入更新日誌"""
    print(f"[Update] {msg}")
    with update_lock:
        UPDATE_STATE['message'] = msg
        UPDATE_STATE['logs'].insert(0, msg)
        if len(UPDATE_STATE['logs']) > 50:
            UPDATE_STATE['logs'].pop()

def load_local_meta():
    if os.path.exists(config.META_FILE_PATH):
        try:
            with open(config.META_FILE_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except: pass
    return {'total_cards': 0, 'last_update': 'N/A'}

def save_local_meta(count):
    # This file is only the selector's display cache, never a scheduler cursor.
    path = config.META_FILE_PATH
    with tempfile.NamedTemporaryFile(mode='w', dir=os.path.dirname(path), delete=False,
                                     encoding='utf-8') as temp:
        try:
            json.dump({'total_cards': count, 'last_update': datetime.now(timezone.utc).isoformat()}, temp)
            temp.close()
            os.replace(temp.name, path)
        except BaseException:
            os.unlink(temp.name)
            raise


def extract_type_from_img(img_tag):
    """從 <img> 標籤的 src 檔名提取能量屬性。防禦: 若非 Tag 物件則返回 None。"""
    if img_tag is None:
        return None
    if not hasattr(img_tag, 'get'):
        return None
    src = img_tag.get('src', '')
    if not src:
        return None
    filename = src.split('/')[-1]
    return TYPE_MAP.get(filename, filename.replace('.png', ''))

def determine_card_type(sub_type_text, hp):
    trainer_keywords = ['物品', '支援者', '競技場', '寶可夢道具', 'Item', 'Supporter', 'Stadium', 'Tool']
    energy_keywords = ['基本能量', '特殊能量', 'Energy']
    if any(k in sub_type_text for k in trainer_keywords): return "Trainer"
    if any(k in sub_type_text for k in energy_keywords): return "Energy"
    if hp > 0: return "Pokémon"
    return "Pokémon"

def download_image(url, filename):
    try:
        images.download(url, os.path.join(config.IMAGE_FOLDER, filename), config.HEADERS, _crawler_allowed_hosts())
        return filename
    except Exception as exc:
        log_update(f'Image failed: {exc}')
        return ''

# ==========================================
# 參考 HTML 檔路徑 (fallback)
# ==========================================
_REFERENCE_HTML_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '參考資料', 'HK', '擴充包彈窗完整HTML路徑.html'
)

# ==========================================
# 核心爬蟲邏輯 (網站解析)
# ==========================================

def _parse_expansion_modal(soup):
    """
    從 BeautifulSoup 物件解析 #productSelectorModal 或 .modalWindow 中的擴充包列表。
    回傳 list[dict]: [{'code': 'M4', 'name': '擴充包「忍者飛旋」', 'series': '超級進化'}, ...]
    """
    expansions = []
    # 優先找 #productSelectorModal，其次 .modalWindow
    modal = soup.select_one('#productSelectorModal') or soup.select_one('.modalWindow')
    if not modal:
        return expansions

    seen_codes = set()
    ordinal = 0  # 官網列表出現次序（越細越新），用作穩定排序
    current_series = ''
    for row in modal.select('.conditionRow'):
        # 系列標籤
        series_label = row.select_one('.conditionLabel')
        if series_label:
            toggle = series_label.select_one('.toggleAccordion')
            raw = series_label.get_text(strip=True)
            if toggle:
                raw = raw.replace(toggle.get_text(strip=True), '').strip()
            if raw and len(raw) < 20:
                current_series = raw

        # 擴充包 checkbox
        for opt in row.select('.options'):
            inp = opt.select_one('input.expansionCode')
            label = opt.select_one('label')
            if inp and label:
                code = inp.get('value', '').strip()
                name = label.get_text(strip=True)
                if not code or not name:
                    continue
                # 官網同一代碼可能重複出現（例如 SP5 出現 3 次），只保留第一次
                if code in seen_codes:
                    continue
                seen_codes.add(code)
                expansions.append({
                    'code': code,
                    'name': name,
                    'series': current_series,
                    'sort_order': ordinal,
                })
                ordinal += 1

    return expansions


class ExpansionMap(dict):
    """Compatible selector result, with explicit live-source/persistence diagnostics."""
    def __init__(self):
        super().__init__()
        self.errors = {}
        self.failed_ids = []


def fetch_expansion_meta(*, live_only=False):
    snapshots, result = {}, ExpansionMap()
    for source in ('hk', 'tw'):
        url = f'https://asia.pokemon-card.com/{source}/card-search/list/'
        try:
            response = update_http.request(url, headers=config.HEADERS, timeout=6, attempts=1, budget=8)
            if response.status_code != 200:
                raise ValueError(f'HTTP {response.status_code}')
            soup = BeautifulSoup(response.text, 'html.parser')
            rows = _parse_expansion_modal(soup)
            if not rows and source == 'tw':
                for inp in soup.select('input.expansionCode'):
                    code = (inp.get('value') or '').strip()
                    label = soup.find('label', attrs={'for': inp.get('id')})
                    if code:
                        rows.append(dict(code=code, name=label.get_text(strip=True) if label else code))
            if not rows:
                raise ValueError('Missing expansion list')
            snapshots[source] = rows
        except Exception as exc:
            result.errors[source] = str(exc)
            snapshots[source] = []
    merged = {}
    for rows in snapshots.values():
        for exp in rows:
            merged.setdefault(exp['code'], exp)
    if not merged and not live_only and os.path.exists(_REFERENCE_HTML_PATH):
        # Never publish an offline snapshot as a fresh live observation.
        with open(_REFERENCE_HTML_PATH, encoding='utf-8') as f:
            for exp in _parse_expansion_modal(BeautifulSoup(f.read(), 'html.parser')):
                result[exp['code']] = {'name': exp['name'], 'series': exp.get('series', '')}
    accepted = {}
    try:
        with ledger.connection(write=True) as conn:
            cur = conn.cursor()
            for index, (code, exp) in sorted(enumerate(merged.items()), key=lambda pair: pair[1][0]):
                try:
                    with _db.savepoint(conn):
                        name, series = exp['name'], exp.get('series', '')
                        cur.execute('''INSERT INTO expansion_sets AS s(set_code,set_name,series,sort_order,checked_at)
                            VALUES(%s,%s,%s,%s,CURRENT_TIMESTAMP) ON CONFLICT(set_code) DO UPDATE SET
                            checked_at=CURRENT_TIMESTAMP,set_name=excluded.set_name,series=excluded.series,
                            sort_order=excluded.sort_order,last_updated=CASE WHEN (s.set_name,s.series,s.sort_order)
                                IS DISTINCT FROM (excluded.set_name,excluded.series,excluded.sort_order)
                                THEN CURRENT_TIMESTAMP ELSE s.last_updated END RETURNING set_code''',
                                    (code, name, series, exp.get('sort_order', index)))
                        if not cur.fetchone():
                            raise RuntimeError('No TW meta row returned')
                        ledger.confirmed(cur, 'meta', 'tw', code, exp)
                    accepted[code] = dict(name=name, series=series)
                except Exception as exc:
                    ledger.retry(cur, 'meta', 'tw', code, exc)
                    result.errors['set:' + code] = str(exc)
                    result.failed_ids.append(code)
            for source, rows in snapshots.items():
                error = result.errors.get(source, '')
                if any(e['code'] not in accepted for e in rows):
                    error = 'Incomplete persistence'
                ledger.observe(cur, source, rows, error)
    except Exception as exc:
        ledger.failures('meta', 'tw', dict.fromkeys(merged, exc))
        raise
    result.update((code, accepted[code]) for code in merged if code in accepted)
    return result


# HK/TW rarity[] values. Only use filters explicitly selected for this card;
# the first option of an unfiltered search page says nothing about rarity.
_RARITY_CODES = dict(enumerate((
    'C', 'U', 'R', 'RR', 'RRR', 'PR', 'TR', 'SR', 'HR', 'UR', '-', 'K',
    'A', 'AR', 'SAR', 'S', 'SSR', 'ACE', 'BWR', 'MUR', 'MA',
), 1))


def _detail_rarity(soup):
    tag = soup.select_one('.rarity, .cardRarity, .rarityMark, [data-rarity]')
    if tag:
        image = tag.select_one('img[alt]')
        value = (tag.get('data-rarity') or tag.get('alt') or
                 (image.get('alt') if image else '') or tag.get_text(strip=True))
    else:
        selected = soup.select(".rarityOption input[name='rarity[]'][checked]")
        if len(selected) != 1:
            return ''
        label = selected[0].find_parent(class_='rarityOption').select_one('label')
        value = (label.get_text(strip=True) if label else '') or selected[0].get('value', '')
    text = re.sub(r'^(?:稀有度|Rarity)\s*[:：]?\s*', '', str(value).strip(), flags=re.I)
    return _RARITY_CODES.get(int(text), '') if text.isdecimal() else text


def _evolution_targets(evo, name, evolves_from):
    if not evo:
        return ''
    # The lists are nested. Exclude earlier stages and siblings of the active card.
    active = evo.select_one('.step.active')
    stage = active.find_parent('ul') if active else None
    classes = stage.get('class', []) if stage else []
    if 'third' in classes:
        return ''
    selector = '.evolutionStep.third .step a'
    if 'second' not in classes:
        selector += ', .evolutionStep.second .step a'
    names = (a.get_text(strip=True) for a in evo.select(selector))
    return ', '.join(dict.fromkeys(n for n in names if n and n not in (name, evolves_from)))


def parse_detail_page(card_id):
    """
    參照 official_hk.py 的優秀結構重寫。
    重點修復：
    1. 訓練家/競技場卡不再被誤判為 Pokémon Basic
    2. 精準提取 flavor_text、pokedex_number、height、weight
    """
    if not re.fullmatch(r'[1-9][0-9]{0,8}', str(card_id)):
        return None
    url = f"https://asia.pokemon-card.com/tw/card-search/detail/{card_id}/"
    try:
        response = update_http.request(url, headers=config.HEADERS, timeout=15, allow_redirects=False)
        if response.status_code != 200: return None
        soup = BeautifulSoup(response.text, 'html.parser')

        # ── Name & Stage ──
        card_type = "Pokémon"
        sub_type = "Basic"
        evolution_stage = "Basic"
        name = "Unknown"
        super_type = ""

        header = soup.select_one('h1.pageHeader.cardDetail')
        if not header:
            return None
        if header:
            stage_el = header.select_one('span.evolveMarker')
            if stage_el:
                sub_type = stage_el.get_text(strip=True)
                evolution_stage = sub_type
            # 移除 span 文字取得純名稱
            full_name = header.get_text(strip=True)
            for span in header.select('span'):
                full_name = full_name.replace(span.get_text(strip=True), '').strip()
            name = full_name

        # 檢測 Super Type (V, VMAX, VSTAR, ex, ...)
        header_text = header.get_text(strip=True) if header else ''
        if 'V-UNION' in header_text or 'V-UNION' in name:
            super_type = 'V-UNION'
        elif 'VMAX' in header_text or 'VMAX' in sub_type:
            super_type = 'VMAX'
        elif 'VSTAR' in header_text or 'VSTAR' in sub_type:
            super_type = 'VSTAR'
        elif 'ex' in name and ('寶可夢ex' in header_text or 'ex' in sub_type):
            super_type = 'ex'
        elif 'GX' in header_text:
            super_type = 'GX'
        elif 'V' in name and ('寶可夢V' in header_text):
            super_type = 'V'

        # ── Image ──
        img_div = soup.find('div', class_='cardImage')
        img_url = img_div.find('img')['src'] if (img_div and img_div.find('img')) else ''

        if not _valid_title(name) or not img_url:
            return None
        _validate_image_identity(urljoin(url, img_url), card_id)

        # ── HP & Element Type ──
        hp = 0
        hp_span = soup.find('span', class_='number')
        if hp_span:
            try:
                hp = int(hp_span.get_text(strip=True))
            except ValueError:
                hp = 0

        element_type = 'Colorless'
        main_info = soup.find('p', class_='mainInfomation')
        if main_info:
            type_img = main_info.find('img')
            extracted = extract_type_from_img(type_img)
            if extracted:
                element_type = extracted

        # ── Skills ──
        skills = []
        skill_section = soup.find('div', class_='skillInformation')
        if skill_section:
            for skill_div in skill_section.find_all('div', class_='skill'):
                skill_data = {}
                name_span = skill_div.find('span', class_='skillName')
                raw_name = name_span.get_text(strip=True) if name_span else ''

                if raw_name.startswith('[特性]'):
                    skill_data['type'] = 'ability'
                    skill_data['name'] = raw_name.replace('[特性]', '').strip()
                else:
                    skill_data['type'] = 'attack'
                    skill_data['name'] = raw_name

                dmg_span = skill_div.find('span', class_='skillDamage')
                skill_data['damage'] = dmg_span.get_text(strip=True) if dmg_span else ''

                cost_span = skill_div.find('span', class_='skillCost')
                costs = []
                if cost_span:
                    for img in cost_span.find_all('img'):
                        c_type = extract_type_from_img(img)
                        if c_type: costs.append(c_type)
                skill_data['cost'] = costs

                eff_p = skill_div.find('p', class_='skillEffect')
                skill_data['effect'] = eff_p.get_text(strip=True) if eff_p else ''
                skills.append(skill_data)

        # ── 智慧分類：從 <h3 class="commonHeader"> 檢測訓練家子類型 ──
        trainer_type_map = {
            '物品': 'Item', '物品卡': 'Item',
            '支援者': 'Supporter', '支援者卡': 'Supporter',
            '競技場': 'Stadium', '競技場卡': 'Stadium',
            '寶可夢道具': 'Pokémon Tool', '道具': 'Pokémon Tool',
        }
        description = ''  # 訓練家卡的效果文字

        if skill_section:
            header = skill_section.find('h3', class_='commonHeader')
            if header:
                header_text = header.get_text(strip=True)
                for kw, sub in trainer_type_map.items():
                    if kw in header_text:
                        card_type = 'Trainer'
                        sub_type = sub
                        break

        # ── 智慧分類：從技能名稱檢測訓練家子類型（後備） ──
        if card_type == 'Pokémon' and skills:
            all_skill_names = ' '.join([s['name'] for s in skills])
            all_skill_text = all_skill_names + ' ' + ' '.join([s.get('effect', '') for s in skills])

            trainer_kw_map = [
                (['物品卡', '[物品規則]', '物品'], 'Item'),
                (['支援者卡', '[支援者規則]', '支援者'], 'Supporter'),
                (['競技場卡', '[競技場規則]', '競技場'], 'Stadium'),
                (['寶可夢道具', '[寶可夢道具規則]', '寶可夢道具'], 'Pokémon Tool'),
            ]
            for keywords, sub in trainer_kw_map:
                if any(kw in all_skill_names for kw in keywords):
                    card_type = 'Trainer'
                    sub_type = sub
                    break

        # ── 提取訓練家卡描述（分離純描述 vs 真實招式） ──
        # 訓練家卡可能有兩種技能：
        # 1) 純文字效果（skillName 為空、無 damage、無 cost）→ 放 description
        # 2) 真實招式/特性（有名稱或傷害或能量）→ 保留在 skills（例如寶可夢道具的攻擊）
        if card_type == 'Trainer' and skills:
            real_skills = []
            desc_parts = []
            for s in skills:
                has_name = bool(s.get('name', '').strip())
                has_damage = bool(s.get('damage', '').strip())
                has_cost = bool(s.get('cost'))
                if has_name or has_damage or has_cost:
                    real_skills.append(s)
                else:
                    effect = s.get('effect', '').strip()
                    if effect:
                        desc_parts.append(effect)
            skills = real_skills
            if desc_parts and not description:
                description = '\n'.join(desc_parts)

        # ── 後備：從全頁面文本掃描訓練家關鍵字 ──
        page_text = soup.get_text()
        if card_type == 'Pokémon' and not hp:
            for keywords, sub in [
                (['物品卡', '物品規則'], 'Item'),
                (['支援者卡', '支援者規則'], 'Supporter'),
                (['競技場卡', '競技場規則'], 'Stadium'),
                (['寶可夢道具', '寶可夢道具規則'], 'Pokémon Tool'),
            ]:
                if any(kw in page_text for kw in keywords):
                    card_type = 'Trainer'
                    sub_type = sub
                    if skills:
                        real_skills = []
                        desc_parts = []
                        for s in skills:
                            has_name = bool(s.get('name', '').strip())
                            has_damage = bool(s.get('damage', '').strip())
                            has_cost = bool(s.get('cost'))
                            if has_name or has_damage or has_cost:
                                real_skills.append(s)
                            else:
                                effect = s.get('effect', '').strip()
                                if effect:
                                    desc_parts.append(effect)
                        skills = real_skills
                        if desc_parts and not description:
                            description = '\n'.join(desc_parts)
                    break

        # ── Energy 檢測 ──
        has_battle_stats = soup.select_one('.subInformation') is not None
        if card_type == 'Pokémon' and not hp and not has_battle_stats:
            card_name_lower = (name or '').lower()
            if '能量' in name or 'energy' in card_name_lower:
                card_type = 'Energy'
                element_type = ''
                sub_type = 'Basic'
            elif '特殊能量' in page_text or 'special energy' in card_name_lower:
                card_type = 'Energy'
                element_type = ''
                sub_type = 'Special'

        # Final determination: if we have skills and HP/type, it's Pokémon
        if card_type == 'Pokémon' and element_type and (hp > 0 or skills):
            card_type = 'Pokémon'

        # ── Weakness / Resistance / Retreat ──
        weakness_type = ''; weakness_val = ''
        resistance_type = ''; resistance_val = ''
        retreat_cost = 0

        sub_info = soup.select_one('.subInformation')
        if sub_info:
            weak_td = sub_info.select_one('td.weakpoint')
            if weak_td:
                w_img = weak_td.select_one('img[src]')
                if w_img:
                    weakness_type = extract_type_from_img(w_img)
                w_text = weak_td.get_text(strip=True)
                w_match = re.search(r'[×＋＋](\d+)', w_text)
                if w_match:
                    weakness_val = '×' + w_match.group(1)
                elif '×2' in w_text:
                    weakness_val = '×2'

            resist_td = sub_info.select_one('td.resist')
            if resist_td:
                r_img = resist_td.select_one('img[src]')
                if r_img:
                    resistance_type = extract_type_from_img(r_img)
                r_text = resist_td.get_text(strip=True)
                r_match = re.search(r'[-－](\d+)', r_text)
                if r_match:
                    resistance_val = '-' + r_match.group(1)

            escape_td = sub_info.select_one('td.escape')
            if escape_td:
                retreat_cost = len(escape_td.select('img[src]'))

        # ── Evolution ──
        # HTML 結構: <ul.evolutionStep.second> → <li.step><a>呱頭蛙</a></li>
        #                                     → <li> → <ul.evolutionStep.third>
        #                                               → <li.step.active> 超級甲賀忍蛙ex
        # evolves_from = 上一層 ul 中的 li.step 文字
        # evolution_parents = 所有上層祖先的 {name, evolves_from} 列表 (用來級聯寫入)
        def _step_text(step_el):
            if not step_el:
                return ''
            step_a = step_el.find('a')
            return (step_a or step_el).get_text(strip=True)

        evolves_from = None
        evolution_parents = []  # [{name: '呱頭蛙', evolves_from: '呱呱泡蛙'}, ...]
        evo = soup.select_one('.evolution')
        if evo:
            active_step = evo.select_one('.step.active')
            if not active_step and name:
                # 訓練家寶可夢（如 <瑪俐的>詐唬魔）在官網 .evolution 區塊有時缺少 .active，改以正規化名稱比對
                target_norm = _norm_evo_name(name)
                for candidate in evo.select('li.step'):
                    if _norm_evo_name(_step_text(candidate)) == target_norm:
                        active_step = candidate
                        break
            if active_step:
                current_ul = active_step.find_parent('ul')
                while current_ul:
                    wrapper_li = current_ul.find_parent('li')
                    if wrapper_li:
                        upper_ul = wrapper_li.find_parent('ul')
                        if upper_ul:
                            step_li = upper_ul.select_one('li.step')
                            step_name = _step_text(step_li)
                            if step_name:
                                if not evolves_from:
                                    evolves_from = step_name
                                # 找該 step 的上一層
                                parent_of_step_ul = step_li.find_parent('ul')
                                if parent_of_step_ul:
                                    parent_wrapper_li = parent_of_step_ul.find_parent('li')
                                    if parent_wrapper_li:
                                        grand_ul = parent_wrapper_li.find_parent('ul')
                                        if grand_ul:
                                            grand_step = grand_ul.select_one('li.step')
                                            grand_name = _step_text(grand_step)
                                            if grand_name:
                                                evolution_parents.append({
                                                    'name': step_name,
                                                    'evolves_from': grand_name,
                                                })
                            current_ul = upper_ul
                        else:
                            break
                    else:
                        break
            elif evolution_stage in ('1階進化', 'Stage 1', '2階進化', 'Stage 2'):
                parent_sel = ('.evolutionStep.first li.step'
                              if evolution_stage in ('1階進化', 'Stage 1')
                              else '.evolutionStep.second li.step')
                candidates = list(dict.fromkeys(filter(None, (_step_text(el) for el in evo.select(parent_sel)))))
                if len(candidates) == 1:
                    evolves_from = candidates[0]

        if card_type == 'Pokémon' and not evolves_from and evolution_stage in ('1階進化', 'Stage 1', '2階進化', 'Stage 2'):
            inferred = _resolve_evolves_from(name, evolution_stage)
            if inferred:
                evolves_from = inferred

        # ── Regulation Mark & Collector Number ──
        regulation_mark = ''
        set_number = ''
        exp_col = soup.select_one('.expansionColumn, .expansionLinkColumn')
        if exp_col:
            # 賽季字母 (.alpha)
            alpha_el = exp_col.select_one('.alpha')
            if alpha_el:
                regulation_mark = alpha_el.get_text(strip=True)
            # 收藏編號
            cn_el = exp_col.select_one('.collectorNumber')
            if cn_el:
                set_number = cn_el.get_text(strip=True)

        if not set_number:
            cn_el = soup.select_one('.collectorNumber')
            if cn_el:
                set_number = cn_el.get_text(strip=True)

        # ── Pokédex Info ──
        pokedex_number = ''
        pokedex_category = ''
        height = ''
        weight = ''
        flavor_text = ''

        extra = soup.select_one('.extraInformation')
        if extra:
            h3 = extra.select_one('h3')
            if h3:
                pk_text = h3.get_text(strip=True)
                pk_num_match = re.search(r'No\.(\d+)', pk_text)
                if pk_num_match:
                    pokedex_number = pk_num_match.group(1)
                pk_cat = re.sub(r'No\.\d+', '', pk_text).strip()
                if pk_cat:
                    pokedex_category = pk_cat

            size = extra.select_one('.size')
            if size:
                values = size.select('.value')
                if len(values) >= 1:
                    height = values[0].get_text(strip=True)
                if len(values) >= 2:
                    weight = values[1].get_text(strip=True)

            disc = extra.select_one('.discription, .description') or extra.select_one('p')
            if disc:
                text = disc.get_text(strip=True)
                if '身高' not in text and len(text) > 5:
                    flavor_text = text

        illustrator = soup.select_one('.illustrator a') or soup.select_one('.illustrator, .artist')
        parsed = {
            'card_id': str(card_id), 'name': name, 'card_type': card_type,
            'sub_type': sub_type, 'super_type': super_type,
            'image_url_source': img_url, 'hp': hp, 'element_type': element_type,
            'skills': skills, 'description': description,
            'weakness_type': weakness_type, 'weakness_value': weakness_val,
            'resistance_type': resistance_type, 'resistance_value': resistance_val,
            'retreat_cost': retreat_cost, 'rarity': _detail_rarity(soup),
            'artist': illustrator.get_text(strip=True) if illustrator else '',
            'evolves_to': _evolution_targets(evo, name, evolves_from),
            'regulation_mark': regulation_mark,
            'evolution_stage': evolution_stage, 'evolves_from': evolves_from,
            'evolution_parents': evolution_parents,
            'set_number': set_number,
            'pokedex_number': pokedex_number, 'pokedex_category': pokedex_category,
            'height': height, 'weight': weight, 'flavor_text': flavor_text
        }
        validate_card({**parsed, 'set_code': 'detail'}, official=True)
        return parsed
    except Exception as e:
        log_update(f"解析錯誤 ID {card_id}: {e}")
        return None


def _regulation_flag_for_mark(cursor, mark):
    """依卡牌自己的賽季字母決定 regulation_flags，而非爬取目標賽制。"""
    mark = (mark or '').strip().upper()
    if not mark:
        return ''
    return 'Standard' if mark in _standard_marks() else 'Expanded'


def cleanup_placeholder_cards():
    """刪除會與官方數字卡重複的進化鏈假卡（card_id 非純數字）。

    返回刪除行數。這些假卡係級聯寫入產生，冇 HP / 圖 / set_number，會污染搜尋同統計。
    """
    conn = database.get_db_connection()
    if not conn:
        return 0
    try:
        cursor = conn.cursor()
        # 只刪兩種已知假卡：新舊級聯寫入產生嘅
        #   placeholder::<set>::<name> 同 <set_code>_<name>
        # 用 set_code 前綴比對，避免誤刪 tcgdex(jp<id>) 等其他來源卡。
        cursor.execute(
            """
            DELETE FROM cards p
            WHERE (
                    p.card_id LIKE 'placeholder::%'
                 OR p.card_id LIKE p.set_code || '\\_%' ESCAPE '\\'
            )
              AND left(p.card_id, 5) <> 'prov_'
              AND EXISTS (
                  SELECT 1 FROM cards real
                  WHERE real.card_id ~ '^[0-9]+$'
                    AND real.set_code = p.set_code
                    AND real.name = p.name
              )
            """
        )
        deleted = cursor.rowcount or 0
        conn.commit()
        if deleted:
            log_update(f"清理重複進化假卡 {deleted} 張")
        return deleted
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        log_update(f"清理進化假卡失敗: {e}")
        return 0
    finally:
        conn.close()


def _valid_title(name):
    return bool(isinstance(name, str) and name.strip() and len(name) <= 180 and
                not re.search(r'unknown|maintenance|維護|系統繁忙|not found|錯誤|^未知$', name.strip(), re.I))


def _skills(value):
    if isinstance(value, str):
        value = json.loads(value or '[]')
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(s, dict) and any(
            str(s.get(k) or '').strip() for k in ('name', 'damage', 'text', 'effect')) for s in value):
        raise ValueError('Malformed card skills')
    return value


def validate_card(card, *, official=False, previous=None):
    kind = card.get('card_type')
    if not _valid_title(card.get('name')) or kind not in ('Pokémon', 'Energy', 'Trainer'):
        raise ValueError('Invalid card title/type')
    skills = _skills(card.get('skills', card.get('skills_json')))
    hp = int(card.get('hp') or 0)
    if not 0 <= hp <= 9999 or (kind == 'Pokémon' and (not hp or not card.get('element_type') or not skills)):
        raise ValueError('Incomplete Pokémon')
    if kind == 'Trainer' and not (card.get('description') or skills):
        raise ValueError('Missing Trainer rules')
    if kind == 'Energy' and not card.get('sub_type'):
        raise ValueError('Missing Energy subtype')
    if official:
        if card.get('source') not in ('official', None):
            raise ValueError('Untrusted official source')
        number = str(card.get('set_number') or '').strip()
        if not re.fullmatch(r'[1-9][0-9]{0,8}', str(card['card_id'])) or not number or not card.get('set_code'):
            raise ValueError('Missing official printing')
        if not re.search(r'\d', number) or 'unknown' in number.lower():
            raise ValueError('Invalid collector number')
        if previous:
            if previous.get('source') not in ('official', None) or previous.get('replaced_by'):
                raise ValueError('Cannot overwrite another source')
            if (previous['card_type'] != kind or (previous.get('skills_json') and not skills)
                    or (previous.get('description') and not card.get('description'))
                    or (previous.get('hp') and not hp)):
                raise ValueError('Card quality regression')
            if previous.get('set_code') not in ('', None, 'CUSTOM') and previous.get('set_number'):
                if make_jp_pivot_key(previous['set_code'], previous['set_number']) != make_jp_pivot_key(card['set_code'], number):
                    raise ValueError('Official printing changed')
    return skills


def sync_identity(conn, card_id, old_uid=None, artist=''):
    card = _db.one(conn, 'SELECT * FROM cards WHERE card_id=%s FOR UPDATE', str(card_id))
    if not card or card.get('source') == 'replaced' or card.get('replaced_by'):
        return
    hub = CardIdentityHub(conn)
    if card.get('source') in ('provisional', 'variant'):
        hub.upsert_card_record(card, region='prov' if card['source'] == 'provisional' else 'tw',
                               source_system='provisional' if card['source'] == 'provisional' else 'admin_variant')
        return
    if artist:
        card['artist'] = artist
    uid = str(card.get('jp_id') or '').strip()
    for claim in sorted(set(filter(None, (uid, old_uid)))):
        if not isinstance(conn, sqlite3.Connection):
            conn.cursor().execute('SELECT pg_advisory_xact_lock(hashtext(%s))', ('ptcgsp:' + claim,))
        _db.execute(conn.cursor(), "DELETE FROM external_card_aliases WHERE source='ptcgsp' AND external_key=%s",
                    (claim,)).close()
    identity = hub.upsert_card_record(card, region='tw')
    if uid:
        keys = list(_db.rows(conn, '''SELECT DISTINCT p.logical_card_key FROM cards c
            LEFT JOIN card_printings p ON p.legacy_card_id=c.card_id AND p.source_system='official_tw'
            WHERE c.jp_id=%s AND COALESCE(c.source,'official')='official' AND c.replaced_by IS NULL LIMIT 2''', uid))
        if len(keys) == 1 and keys[0]['logical_card_key'] == identity['logical_card_key']:
            hub.bind_alias('ptcgsp', uid, **identity, locale='ja', confidence=0.5,
                           display_name=card.get('japanese_name') or '')


def _sync_tw_identity(conn, card_id, artist='', old_uid=None):
    if isinstance(conn, sqlite3.Connection):
        return hooks.try_hub(conn, lambda _: sync_identity(conn, card_id, old_uid, artist))
    hooks.enqueue(conn, 'tw', card_id, ledger.digest([card_id, old_uid, artist]), {'old_uid': old_uid})
    return hooks.deliver(conn, 'tw', card_id, lambda: sync_identity(conn, card_id, old_uid, artist))


_TW_FIELDS = '''card_id image_file card_type name sub_type hp element_type weakness_type weakness_value
    resistance_type resistance_value retreat_cost skills_json rarity evolution_stage evolves_from set_code
    set_name set_number japanese_name jp_id regulation_flags regulation_mark description flavor_text
    pokedex_number pokedex_category height weight source image_url image_status artist'''.split()


def write_card(conn, data, *, official=False, require_existing=False):
    """Single allowlisted writer for official, admin and provisional projections. No commit here."""
    row = dict(data)
    key = str(row['card_id'])
    cur = conn.cursor()
    previous = _db.one(conn, 'SELECT * FROM cards WHERE card_id=%s FOR UPDATE', key)
    if require_existing and (not previous or previous.get('source') != 'official'):
        raise ValueError('Missing official card')
    if previous and not official:
        raise ValueError('Card ID already exists')
    row['skills_json'] = json.dumps(validate_card(row, official=official, previous=previous), ensure_ascii=False)
    row['hp'] = int(row.get('hp') or 0)
    row['card_id'] = key
    if official:
        row['source'] = 'official'
        mark = (row.get('regulation_mark') or '').strip().upper()
        row['regulation_flags'] = _regulation_flag_for_mark(cur, mark)
        for field in ('image_file', 'image_url', 'artist', 'rarity', 'regulation_flags', 'regulation_mark'):
            row[field] = row.get(field) or (previous or {}).get(field) or ''
    fields = [f for f in _TW_FIELDS if f in row]
    if isinstance(conn, sqlite3.Connection):
        fields = [f for f in fields if f in _db.columns(conn, 'cards')]
    updates = ','.join(f'{f}=excluded.{f}' for f in fields if f not in ('card_id','jp_id','japanese_name'))
    conflict = (f"ON CONFLICT(card_id) DO UPDATE SET {updates} WHERE cards.source='official' AND cards.replaced_by IS NULL"
                if official else '')
    saved = _db.one(conn, f"""INSERT INTO cards({','.join(fields)}) VALUES({','.join(['%s']*len(fields))})
                            {conflict} RETURNING *""", *(row[f] for f in fields))
    if not saved:
        raise RuntimeError('No card returned')
    if official and not isinstance(conn, sqlite3.Connection):
        ledger.confirmed(cur, 'tw', row['set_code'], key, saved)
        cur.execute("DELETE FROM crawler_retries WHERE source='tw' AND scope='refresh' AND item_id=%s", (key,))
        hooks.enqueue(conn, 'promotion', key, ledger.digest(saved))
    _sync_tw_identity(conn, key, row.get('artist'), (previous or {}).get('jp_id'))
    return saved, 'updated' if previous else 'inserted'


def save_card_with_context(data, context, *, returning=False):
    if not data or str(data['card_id']) != str(context.get('id', data['card_id'])):
        raise ValueError('Wrong TW card ID')
    row = {**data, 'set_code': context['set_code'], 'set_name': context['set_name']}
    validate_card(row, official=True)
    url = data.get('image_url_source') or ''
    if url:
        url = urljoin('https://asia.pokemon-card.com/', url)
        _validate_image_identity(url, row['card_id'])
    local = ''
    if url and not context.get('skip_images'):
        local = download_image(url, images.filename(str(row['card_id'])))
    row.update(image_file=local, image_url=url,
               image_status='ready' if local else 'skipped' if context.get('skip_images') else 'failed')
    try:
        with ledger.connection(write=True) as conn:
            saved, outcome = write_card(conn, row, official=True, require_existing=context.get('require_existing'))
    except BaseException:
        images.discard(config.IMAGE_FOLDER, local)
        raise
    return saved if returning else outcome


def _validate_image_identity(url, key):
    parsed = urlparse(url)
    match = re.fullmatch(r'/(?:tw|hk)/card-img/(?:tw|hk)(\d+)\.(?:png|jpe?g|webp)', parsed.path, re.I)
    if (parsed.scheme != 'https' or parsed.netloc != 'asia.pokemon-card.com' or not match
            or int(match[1]) != int(key)):
        raise ValueError('Wrong official image source or ID')


def _consume(q, process):
    outcomes = []
    while True:
        try:
            task = q.get(timeout=1)
        except queue.Empty:
            break
        try:
            if task is None:
                break
            jobs.checkpoint()
            try:
                outcome = process(task) or 'failed'
            except Exception as exc:
                outcome = 'failed'
                log_update(f'Worker error: {exc}')
            outcomes.append(outcome)
            if isinstance(task, dict):
                task['outcome'] = outcome
            with update_lock:
                UPDATE_STATE['completed_tasks'] += 1
                total = UPDATE_STATE['total_tasks']
                if total:
                    UPDATE_STATE['progress'] = min(99, UPDATE_STATE['completed_tasks'] * 100 / total)
        finally:
            q.task_done()
    return outcomes


def worker_robot(worker_id, q):
    def process(task):
        card = parse_detail_page(task['id'])
        return save_card_with_context(card, task) if card else 'quarantined'
    return _consume(q, process)


def _ptcgsp_match(cards_summary, set_code, set_number):
    code = str(set_code or '').strip().upper()
    number = str(set_number or '').split('/', 1)[0].strip()
    matches = {}
    if code and number:
        for item in cards_summary:
            if not isinstance(item, dict):
                continue
            info = item.get('set_f') or {}
            candidate = info.get('code') if isinstance(info, dict) else None
            if not item.get('uid') or str(candidate or item.get('set_code') or '').strip().upper() != code:
                continue
            # PTCGSP exposes the TW collector number in .../SV2a_F_010.jpg.
            filename = urlparse(item.get('img_url_f') or '').path
            match = re.search(r'(\d+)\.(?:jpe?g|png|webp)$', filename, re.I)
            printed = match.group(1) if match else str(item.get('set_number') or '').split('/', 1)[0].strip()
            if printed == number or (printed.isdecimal() and number.isdecimal() and int(printed) == int(number)):
                matches[str(item['uid'])] = item
    return next(iter(matches.values())) if len(matches) == 1 else None


def fetch_japanese_data(chinese_name, set_code=None, set_number=None):
    """從 PTCGSP 獲取日文資訊"""
    if not chinese_name: return None, None
    try:
        params = {"keyword": chinese_name, "page": 1, "keywordType": '["n","e"]'}
        resp_list = update_http.request(JP_API_SEARCH_URL, headers=JP_HEADERS, params=params, timeout=10)
        
        if resp_list.status_code != 200: return None, None
        cards_summary = resp_list.json().get('data', {}).get('cards', [])
        
        if not cards_summary: return None, None
        
        uid = (_ptcgsp_match(cards_summary, set_code, set_number) or {}).get('uid')
        if not uid: return None, None
        
        resp_detail = update_http.request(f"{JP_API_DETAIL_URL}{uid}", headers=JP_HEADERS, timeout=10)
        
        if resp_detail.status_code == 200:
            name_j = resp_detail.json().get('data', {}).get('name_j')
            if name_j and name_j != '未知':
                return name_j, uid
    except:
        pass
    return None, None

def jp_worker_robot(worker_id, q):
    def process(task):
        card_id, name, *printing = task
        jp_name, jp_id = fetch_japanese_data(name, *printing)
        if not jp_name or not jp_id or len(printing) != 2:
            ledger.failures('ptcgsp', 'missing', {card_id: 'No unique matching printing'})
            return 'quarantined'
        with ledger.connection(write=True) as conn:
            cur = conn.cursor()
            row = _db.one(conn, 'SELECT * FROM cards WHERE card_id=%s FOR UPDATE', card_id)
            if (not row or row.get('source') not in ('official', None) or row.get('replaced_by')
                    or make_jp_pivot_key(row['set_code'], row['set_number']) != make_jp_pivot_key(*printing)):
                raise ValueError('PTCGSP stale target')
            cur.execute('UPDATE cards SET japanese_name=%s,jp_id=%s WHERE card_id=%s', (jp_name, jp_id, card_id))
            _sync_tw_identity(conn, card_id, old_uid=row.get('jp_id'))
            if not isinstance(conn, sqlite3.Connection):
                ledger.confirmed(cur, 'ptcgsp', 'missing', card_id, [jp_name, jp_id])
        return 'updated'
    return _consume(q, process)


def supplement_japanese(limit=500):
    with ledger.connection() as conn:
        cur = conn.cursor()
        cur.execute("""SELECT c.card_id,name,set_code,set_number FROM cards c
            LEFT JOIN crawler_retries r ON r.source='ptcgsp' AND scope='missing' AND item_id=c.card_id
            WHERE c.source='official' AND c.replaced_by IS NULL AND c.card_id ~ '^[0-9]+$'
            AND (COALESCE(trim(japanese_name),'')='' OR COALESCE(trim(jp_id),'')='')
            ORDER BY r.updated_at NULLS FIRST,c.card_id LIMIT %s""", (limit,))
        rows = cur.fetchall()
    tasks = queue.Queue()
    for r in rows:
        tasks.put((r['card_id'], r['name'], r['set_code'], r['set_number']))
    results = [v for batch in jobs.drain(tasks, jp_worker_robot, 5) for v in batch] if rows else []
    return jobs.result(updated=results.count('updated'), failed=results.count('failed'),
                       quarantined=results.count('quarantined'), planned=len(rows))


def construct_filtered_url(base_url, page_no, expansion_code, regulation):
    try:
        parsed = urlparse(base_url)
        query_params = parse_qs(parsed.query)
        query_params['pageNo'] = [str(page_no)]

        # 加入關鍵過濾條件
        # 關鍵修復：expansion_code 為 None/空字串時，保留 base_url 既有 expansionCodes
        # （自定義 URL 模式下使用者已在 URL 內指定條件，不應被覆寫為單一系列）
        if expansion_code:
            query_params['expansionCodes'] = [expansion_code]
        if regulation:
            query_params['regulation'] = [str(regulation)]

        new_query = urlencode(query_params, doseq=True)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
    except Exception as e:
        return base_url


def _detect_total_pages(first_url):
    res = _safe_get(first_url, headers=config.HEADERS, timeout=10)
    if res.status_code != 200:
        raise RuntimeError(f'TW page count unavailable: HTTP {res.status_code}')
    soup = BeautifulSoup(res.text, 'html.parser')
    page_tag = soup.find('p', class_='resultTotalPages')
    if page_tag:
        match = re.search(r'(\d+)', page_tag.get_text(strip=True))
        if match:
            return int(match.group(1))
    if soup.find('li', class_='card') and not page_tag:
        return 1
    raise RuntimeError('Unverified TW page count')


def _extract_list_ids(list_url):
    resp = _safe_get(list_url, headers=config.HEADERS, timeout=10)
    if resp.status_code != 200:
        raise RuntimeError(f'TW list unavailable: HTTP {resp.status_code}')
    soup = BeautifulSoup(resp.text, 'html.parser')
    ids = []
    for item in soup.find_all('li', class_='card'):
        link = item.find('a')
        match = link and re.search(r'/detail/(\d+)/', link.get('href', ''))
        if match:
            ids.append(match.group(1))
    if not ids:
        raise RuntimeError('Unexpected empty TW list page')
    return ids


def collect_official_ids(base_list_url, expansion_code, regulations, *, scan=None):
    scan = scan or ledger.Scan('tw', expansion_code)
    try:
        regs = [None] if expansion_code else list(dict.fromkeys(regulations or [None]))
        for reg in regs:
            pages = _detect_total_pages(construct_filtered_url(base_list_url, 1, expansion_code, reg))
            for page in range(scan.next_page if expansion_code else 1, pages + 1):
                url = construct_filtered_url(base_list_url, page, expansion_code, reg)
                scan.add(scan.next_page, _extract_list_ids(url))
        scan.finish()
    except Exception as exc:
        scan.interrupt(exc)
    return scan.ids


def _existing_card_ids(card_ids, set_code=None, *, skip_images=True):
    return ledger.existing('tw', card_ids, code=set_code, folder=None if skip_images else config.IMAGE_FOLDER)


def run_update_process(*args, **kwargs):
    with update_lock:
        UPDATE_STATE.update(running=True, progress=0, completed_tasks=0, total_tasks=0, logs=[])
    try:
        return _run_update_process(*args, **kwargs)
    finally:
        with update_lock:
            UPDATE_STATE['running'] = False


def _run_update_process(target_expansion_codes=None, target_regulations=None,
                        update_japanese=True, skip_images=True, custom_url=None,
                        custom_set_code=None, custom_set_name=None, *, repair_ids=None):
    if custom_url and (target_expansion_codes or not validate_fetch_url(custom_url)[0]):
        raise ValueError('Invalid custom URL plan')
    meta = {} if custom_url else fetch_expansion_meta(live_only=True)
    if not custom_url and not meta:
        raise RuntimeError('TW expansion detection unavailable')
    codes = [custom_set_code or 'CUSTOM'] if custom_url else list(dict.fromkeys(target_expansion_codes or []))
    if not codes or (repair_ids and (len(codes) != 1 or custom_url)):
        raise ValueError('Provide set(s); repair requires exactly one official set')
    tasks, scans, payloads, pages, conflicts = queue.Queue(), [], {}, {}, set()
    unchanged = set()
    for code in codes:
        jobs.checkpoint()
        if not custom_url and code not in meta:
            raise ValueError(f'Unknown TW expansion: {code}')
        scan = ledger.Scan('custom', code) if custom_url else ledger.resume('tw', code)
        scans.append(scan)
        ids = collect_official_ids(custom_url or config.DEFAULT_LIST_URL, None if custom_url else code,
                                   [None] if custom_url else target_regulations, scan=scan)
        if scan.state != 'listed':
            pages[code] = {'page': scan.next_page, 'status': scan.state, 'error': scan.error}
        local = _existing_card_ids(ids, code, skip_images=skip_images)
        if repair_ids:
            if not set(map(str, repair_ids)).issubset(ids):
                raise ValueError('Repair ID not on the official set list')
            ids = list(dict.fromkeys(map(str, repair_ids)))
            local = set()
        for key in ids:
            if key in payloads or key in unchanged:
                conflicts.add(key)
            elif key in local:
                unchanged.add(key)
            else:
                payloads[key] = dict(id=key, set_code=code, set_name=custom_set_name or meta.get(code, {}).get('name') or code,
                                     skip_images=skip_images)
    for key in conflicts:
        payloads.pop(key, None)
        unchanged.discard(key)
    for task in payloads.values():
        tasks.put(task)
    with update_lock:
        UPDATE_STATE['total_tasks'] = len(payloads)
    outcomes = [v for b in jobs.drain(tasks, worker_robot, 5) for v in b] if payloads else []
    failed = {k: v.get('outcome', 'failed') for k, v in payloads.items()
              if v.get('outcome') not in ('inserted', 'updated')}
    failed.update(dict.fromkeys(conflicts, 'Ambiguous series'))
    for scan in scans:
        have = _existing_card_ids(scan.ids, scan.code, skip_images=skip_images)
        gaps = (set(scan.ids) - have) | (set(scan.ids) & set(failed))
        scan.save(gaps)
        ledger.failures(scan.source, scan.code, {k: failed.get(k, 'Missing image or card') for k in gaps})
    post = hooks.reconcile(stages=['tw', 'promotion'], ids=payloads, limit=max(1, len(payloads)*2)) if payloads else jobs.result()
    supplement = supplement_japanese() if update_japanese else jobs.result()
    errors = getattr(meta, 'errors', {})
    with update_lock:
        UPDATE_STATE.update(progress=100)
    return jobs.result(inserted=outcomes.count('inserted'), updated=outcomes.count('updated'),
                       unchanged=len(unchanged), failed=outcomes.count('failed')+len(pages)+len(errors),
                       quarantined=outcomes.count('quarantined')+len(conflicts), pending=post['failed_count'],
                       failed_ids=failed, failed_pages=pages, errors=errors, postprocess=post, supplement=supplement)
