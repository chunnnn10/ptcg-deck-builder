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
from services.card_identity.hooks import try_hub
from services.regulation import standard_marks as _standard_marks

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
        if not url: return ""
        if not url.startswith("http"): url = urljoin(config.BASE_URL, url)
        if not os.path.exists(config.IMAGE_FOLDER): os.makedirs(config.IMAGE_FOLDER)
        
        # 檢查檔案是否已存在，若存在且大小正常則跳過
        file_path = os.path.join(config.IMAGE_FOLDER, filename)
        if os.path.exists(file_path) and os.path.getsize(file_path) > 1000:
            return filename

        response = update_http.request(url, headers=config.HEADERS, stream=True, timeout=15)
        if response.status_code == 200:
            file_path = os.path.join(config.IMAGE_FOLDER, filename)
            with open(file_path, 'wb') as f:
                for chunk in response.iter_content(1024):
                    f.write(chunk)
            return filename
    except Exception as e:
        log_update(f"圖片下載錯誤 {filename}: {e}")
    return ""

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


def fetch_expansion_meta(*, live_only=False):
    """
    從 HK 官網動態抓取 #productSelectorModal 中的完整擴充包列表。
    若即時抓取失敗，fallback 到參考 HTML 檔案。
    回傳 dict: { code: {'name': ..., 'series': ...} }
    """
    log_update("正在同步官方擴充包列表 (HK)...")
    soup = None

    # 1) 嘗試即時抓取 HK 站
    url = "https://asia.pokemon-card.com/hk/card-search/list/"
    try:
        response = update_http.request(url, headers=config.HEADERS, timeout=6, attempts=1, budget=8)
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, 'html.parser')
            log_update("成功連線至 HK 官網")
        else:
            log_update(f"HK 官網回應異常: {response.status_code}")
    except Exception as e:
        log_update(f"HK 官網連線失敗: {e}")

    # 2) 解析 modal
    expansion_list = _parse_expansion_modal(soup) if soup else []

    # 3) Fallback：若即時抓取結果為空，使用參考 HTML
    if not expansion_list and not live_only:
        log_update("即時抓取擴充包列表為空，嘗試讀取參考 HTML...")
        try:
            if os.path.exists(_REFERENCE_HTML_PATH):
                with open(_REFERENCE_HTML_PATH, 'r', encoding='utf-8') as f:
                    ref_soup = BeautifulSoup(f.read(), 'html.parser')
                expansion_list = _parse_expansion_modal(ref_soup)
                log_update(f"已從參考 HTML 載入 {len(expansion_list)} 個擴充包")
            else:
                log_update(f"參考 HTML 不存在: {_REFERENCE_HTML_PATH}")
        except Exception as e:
            log_update(f"參考 HTML 讀取失敗: {e}")

    # 4) Fallback 2：仍為空則嘗試 TW 站舊方法
    if not expansion_list:
        log_update("HK modal 解析失敗，嘗試 TW 站舊方法...")
        try:
            tw_url = "https://asia.pokemon-card.com/tw/card-search/list/"
            resp = update_http.request(tw_url, headers=config.HEADERS, timeout=6, attempts=1, budget=8)
            if resp.status_code == 200:
                tw_soup = BeautifulSoup(resp.text, 'html.parser')
                for inp in tw_soup.find_all('input', class_='expansionCode'):
                    code = inp.get('value', '').strip()
                    label_id = inp.get('id')
                    label_tag = tw_soup.find('label', attrs={'for': label_id})
                    name = label_tag.get_text(strip=True) if label_tag else code
                    if code:
                        expansion_list.append({'code': code, 'name': name, 'series': ''})
        except Exception as e:
            log_update(f"TW 站 fallback 也失敗: {e}")

    # 5) 寫入資料庫
    if not expansion_list:
        log_update("無法取得任何擴充包列表！")
        return {}

    conn = database.get_db_connection()
    if not conn:
        return {}

    try:
        cursor = conn.cursor()
        expansion_map = {}
        for idx, exp in sorted(enumerate(expansion_list), key=lambda pair: pair[1]['code']):
            code, name, series = exp['code'], exp['name'], exp.get('series', '')
            sort_order = exp.get('sort_order', idx)
            cursor.execute(
                """INSERT INTO expansion_sets (set_code, set_name, series, sort_order, last_updated, checked_at)
                   VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                   ON CONFLICT (set_code) DO UPDATE
                   SET checked_at = CURRENT_TIMESTAMP, set_name = EXCLUDED.set_name,
                       series = EXCLUDED.series,
                       sort_order = EXCLUDED.sort_order,
                       last_updated = CASE
                           WHEN expansion_sets.set_name IS DISTINCT FROM EXCLUDED.set_name
                             OR expansion_sets.series IS DISTINCT FROM EXCLUDED.series
                             OR expansion_sets.sort_order IS DISTINCT FROM EXCLUDED.sort_order
                           THEN CURRENT_TIMESTAMP
                           ELSE expansion_sets.last_updated
                       END""",
                (code, name, series, sort_order)
            )
            expansion_map[code] = {'name': name, 'series': series}
        conn.commit()
        log_update(f"已同步 {len(expansion_map)} 個擴充包資訊 (含系列分組)")
        return {exp['code']: expansion_map[exp['code']] for exp in expansion_list}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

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
    url = f"https://asia.pokemon-card.com/tw/card-search/detail/{card_id}/"
    try:
        response = update_http.request(url, headers=config.HEADERS, timeout=15)
        if response.status_code != 200: return None
        soup = BeautifulSoup(response.text, 'html.parser')

        # ── Name & Stage ──
        card_type = "Pokémon"
        sub_type = "Basic"
        evolution_stage = "Basic"
        name = "Unknown"
        super_type = ""

        header = soup.select_one('h1.pageHeader.cardDetail')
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
        evolves_from = None
        evolution_parents = []  # [{name: '呱頭蛙', evolves_from: '呱呱泡蛙'}, ...]
        evo = soup.select_one('.evolution')
        if evo:
            active_step = evo.select_one('.step.active')
            if active_step:
                current_ul = active_step.find_parent('ul')
                while current_ul:
                    wrapper_li = current_ul.find_parent('li')
                    if wrapper_li:
                        upper_ul = wrapper_li.find_parent('ul')
                        if upper_ul:
                            step_li = upper_ul.select_one('li.step')
                            if step_li:
                                step_a = step_li.find('a')
                                if step_a:
                                    step_name = step_a.get_text(strip=True)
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
                                                if grand_step:
                                                    grand_a = grand_step.find('a')
                                                    if grand_a:
                                                        evolution_parents.append({
                                                            'name': step_name,
                                                            'evolves_from': grand_a.get_text(strip=True)
                                                        })
                            current_ul = upper_ul
                        else:
                            break
                    else:
                        break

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
        return {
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


def _sync_tw_identity(conn, card_id, artist=''):
    """Read the final UPSERT values (including retained rarity and JP metadata)."""
    def sync(hub):
        card = _db.one(conn, 'SELECT * FROM cards WHERE card_id=%s', str(card_id))
        if not card or card.get('source') in ('provisional', 'replaced') or card.get('replaced_by'):
            return
        identity = hub.upsert_card_record({**card, 'artist': artist}, region='tw')
        uid = str(card.get('jp_id') or '').strip()
        if not uid:
            return
        # PTCGSP sometimes returns its first name hit for several different rules.
        # As in backfill, don't let the last worker claim an ambiguous ID.
        keys = list(_db.rows(conn, '''SELECT DISTINCT p.logical_card_key FROM cards c
            JOIN card_printings p ON p.legacy_card_id=c.card_id AND p.source_system='official_tw'
            WHERE c.jp_id=%s LIMIT 2''', uid))
        if len(keys) > 1:
            _db.execute(conn.cursor(), "DELETE FROM external_card_aliases WHERE source='ptcgsp' AND external_key=%s",
                        (uid,)).close()
        else:
            hub.bind_alias('ptcgsp', uid, **identity, locale='ja', confidence=0.5,
                           display_name=card.get('japanese_name') or '')

    try_hub(conn, sync)


def save_card_with_context(data, context):
    """使用 PostgreSQL UPSERT (ON CONFLICT) 寫入卡片"""
    source_url = data['image_url_source']
    img_filename = f"{data['card_id']}_no_image.png"
    if source_url:
        img_filename = os.path.basename(urlparse(source_url).path)

    if context.get('skip_images'):
        img_filename_to_save = img_filename
    else:
        download_res = download_image(source_url, img_filename)
        img_filename_to_save = download_res if download_res else ''

    skills_json = json.dumps(data['skills'], ensure_ascii=False)

    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('TW database unavailable')

    try:
        cursor = conn.cursor()

        # 保留舊的日文資料
        cursor.execute(
            "SELECT japanese_name, jp_id FROM cards WHERE card_id = %s",
            (data['card_id'],)
        )
        existing_row = cursor.fetchone()
        jp_name = existing_row['japanese_name'] if existing_row else None
        jp_id = existing_row['jp_id'] if existing_row else None

        # 賽制標記必須依「卡牌自己的賽季字母」判定，唔可以跟爬取目標賽制，
        # 否則同一次 reg=[1,2] 掃描會將所有卡一律標成 Standard。
        regulation_mark = (data.get('regulation_mark') or '').strip().upper()
        reg_flag = _regulation_flag_for_mark(cursor, regulation_mark)
        description = data.get('description', '')

        cursor.execute("""
            INSERT INTO cards (
                card_id, image_file, card_type, name, sub_type,
                hp, element_type, weakness_type, weakness_value,
                resistance_type, resistance_value, retreat_cost,
                skills_json, rarity, processing_status,
                evolution_stage, evolves_from, set_code, set_name, set_number,
                japanese_name, jp_id, regulation_flags, regulation_mark,
                description,
                flavor_text, pokedex_number, pokedex_category, height, weight
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, 0,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s,
                %s, %s, %s, %s, %s
            )
            ON CONFLICT (card_id) DO UPDATE SET
                image_file = EXCLUDED.image_file,
                card_type = EXCLUDED.card_type,
                name = EXCLUDED.name,
                sub_type = EXCLUDED.sub_type,
                hp = EXCLUDED.hp,
                element_type = EXCLUDED.element_type,
                weakness_type = EXCLUDED.weakness_type,
                weakness_value = EXCLUDED.weakness_value,
                resistance_type = EXCLUDED.resistance_type,
                resistance_value = EXCLUDED.resistance_value,
                retreat_cost = EXCLUDED.retreat_cost,
                skills_json = EXCLUDED.skills_json,
                rarity = COALESCE(NULLIF(EXCLUDED.rarity, ''), cards.rarity),
                evolution_stage = EXCLUDED.evolution_stage,
                evolves_from = EXCLUDED.evolves_from,
                set_code = EXCLUDED.set_code,
                set_name = EXCLUDED.set_name,
                set_number = EXCLUDED.set_number,
                regulation_flags = EXCLUDED.regulation_flags,
                regulation_mark = EXCLUDED.regulation_mark,
                description = EXCLUDED.description,
                flavor_text = EXCLUDED.flavor_text,
                pokedex_number = EXCLUDED.pokedex_number,
                pokedex_category = EXCLUDED.pokedex_category,
                height = EXCLUDED.height,
                weight = EXCLUDED.weight
        """, (
            data['card_id'], img_filename_to_save, data['card_type'], data['name'], data['sub_type'],
            data['hp'], data['element_type'], data['weakness_type'], data['weakness_value'],
            data['resistance_type'], data['resistance_value'], data['retreat_cost'],
            skills_json, data['rarity'],
            data['evolution_stage'], data['evolves_from'],
            context['set_code'], context['set_name'], data['set_number'],
            jp_name, jp_id, reg_flag, regulation_mark,
            description,
            data.get('flavor_text', ''), data.get('pokedex_number', ''),
            data.get('pokedex_category', ''), data.get('height', ''), data.get('weight', '')
        ))
        _sync_tw_identity(conn, data['card_id'], data.get('artist'))
        conn.commit()
        try:
            from services.provisional_cards import replace_if_official_match
            replace_if_official_match(data.get('name'), data.get('card_id'))
        except Exception as exc:
            print(f">>> [Crawler] provisional replace skipped: {exc}", flush=True)

        # 唔再級聯寫入進化鏈佔位卡。
        # 原本做法會為每個進化前寶可夢寫一張 card_id 非純數字嘅假卡，
        # 喺多 worker 併發下仲會因「存在檢查」競態而穩定產生幽靈卡，
        # 污染搜尋、系列統計同 AI 對應。真實卡本身已有 evolves_from 文字欄位，
        # 前端進化鏈顯示靠佢就夠，毋須假卡。
        return 'updated' if existing_row else 'inserted'
    except Exception as e:
        conn.rollback()
        log_update(f"DB寫入失敗 {data['name']}: {e}")
        raise
    finally:
        conn.close()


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
                outcomes.append(process(task) or 'failed')
            except Exception as exc:
                outcomes.append('failed')
                log_update(f'Worker error: {exc}')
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
        return save_card_with_context(card, task) if card else 'failed'
    return _consume(q, process)


def _ptcgsp_match(cards_summary, set_code, set_number):
    code = str(set_code or '').strip().upper()
    number = str(set_number or '').split('/', 1)[0].strip()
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
                return item
    return cards_summary[0]


def fetch_japanese_data(chinese_name, set_code=None, set_number=None):
    """從 PTCGSP 獲取日文資訊"""
    if not chinese_name: return None, None
    try:
        params = {"keyword": chinese_name, "page": 1, "keywordType": '["n","e"]'}
        resp_list = update_http.request(JP_API_SEARCH_URL, headers=JP_HEADERS, params=params, timeout=10)
        
        if resp_list.status_code != 200: return None, None
        cards_summary = resp_list.json().get('data', {}).get('cards', [])
        
        if not cards_summary: return None, None
        
        uid = _ptcgsp_match(cards_summary, set_code, set_number).get('uid')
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
        if not (jp_name or jp_id):
            return 'failed'
        conn = database.get_db_connection()
        if not conn:
            raise RuntimeError('DB unavailable')
        try:
            conn.cursor().execute('UPDATE cards SET japanese_name=%s, jp_id=%s WHERE card_id=%s',
                                  (jp_name, jp_id, card_id))
            _sync_tw_identity(conn, card_id)
            conn.commit()
            return 'updated'
        finally:
            conn.close()
    return _consume(q, process)


# ==========================================
# 主流程控制
# ==========================================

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


def collect_official_ids(base_list_url, expansion_code, regulations):
    """只掃官方列表頁，收集 card_id，唔打詳情。

    防重複掃描：當已指定 expansion_code 時，官方列表本身已鎖定單一擴充包，
    regulation 篩選對同一系列幾乎無差別，逐個 regulation 掃會令請求量翻倍。
    故此在指定 expansion_code 時只掃一次；只在冇 expansion_code（自定義/no filter）
    時才逐個 regulation 掃。
    """
    found = []
    seen = set()

    if expansion_code:
        regs = [None]
    else:
        # 去除重複且保留次序
        deduped = []
        for r in (regulations or [None]):
            if r not in deduped:
                deduped.append(r)
        regs = deduped or [None]

    for reg in regs:
        first_url = construct_filtered_url(base_list_url, 1, expansion_code, reg)
        pages = _detect_total_pages(first_url)
        for page in range(1, pages + 1):
            list_url = construct_filtered_url(base_list_url, page, expansion_code, reg)
            for card_id in _extract_list_ids(list_url):
                if card_id in seen:
                    continue
                seen.add(card_id)
                found.append(card_id)
    return found


def _existing_card_ids(card_ids):
    if not card_ids:
        return set()
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('TW database unavailable')
    have = set()
    try:
        cursor = conn.cursor()
        for start in range(0, len(card_ids), 500):
            chunk = card_ids[start:start + 500]
            cursor.execute("SELECT card_id FROM cards WHERE card_id = ANY(%s)", (chunk,))
            for row in cursor.fetchall():
                have.add(str(row['card_id'] if isinstance(row, dict) else row[0]))
    finally:
        conn.close()
    return have


def run_update_process(*args, **kwargs):
    with update_lock:
        UPDATE_STATE.update(running=True, progress=0, completed_tasks=0, total_tasks=0, logs=[])
    try:
        return _run_update_process(*args, **kwargs)
    finally:
        with update_lock:
            UPDATE_STATE['running'] = False


def _run_update_process(target_expansion_codes=None, target_regulations=None,
                      update_japanese=True, skip_images=True,
                      custom_url=None, custom_set_code=None, custom_set_name=None):
    """
    Args:
        target_expansion_codes (list): 例如 ['M3', 'AS6b']。如果為 None，則不限制（不建議）。
        target_regulations (list): 例如 [1, 2]。1=標準, 2=開放。
        custom_url (str): 自定義列表 URL（舊版更新方法）。若提供且未指定 expansion_codes，
            直接以該 URL 為基礎逐頁爬取，不自動覆寫 expansionCodes，可用於更新尚未建檔的系列。
        custom_set_code (str): 自定義模式寫入 cards.set_code 的代碼（預設 'CUSTOM'）。
        custom_set_name (str): 自定義模式寫入 cards.set_name 的名稱（預設 'Custom URL Import'）。
    """
    global UPDATE_STATE
    outcomes = []

    # 1. 確保擁有最新的擴充包代碼對照表
    expansion_map = fetch_expansion_meta(live_only=True)
    if not expansion_map and not custom_url:
        raise RuntimeError('TW expansion detection unavailable')

    # 決定 base URL
    if custom_url:
        # 防禦性檢查：即使呼叫端未驗證，這裡也必須通過 SSRF 白名單驗證
        ok, err = validate_fetch_url(custom_url)
        if not ok:
            log_update(f"⛔ 拒絕不安全的自定義 URL：{err}")
            with update_lock:
                UPDATE_STATE['running'] = False
                UPDATE_STATE['message'] = f'自定義 URL 不安全：{err}'
            return
        base_list_url = custom_url
        log_update(f"🔗 自定義 URL 模式：{custom_url}")
    else:
        base_list_url = config.DEFAULT_LIST_URL

    # 自定義 URL 模式且未指定 expansion_codes：直接逐頁抓該 URL 的所有卡牌
    use_custom_mode = bool(custom_url) and not target_expansion_codes
    if use_custom_mode:
        custom_code = (custom_set_code or 'CUSTOM').strip() or 'CUSTOM'
        custom_name = (custom_set_name or 'Custom URL Import').strip() or 'Custom URL Import'
        target_expansion_codes = [None]  # placeholder，循環只跑一次
        target_regulations = [None]  # 不覆寫 regulation
        exp_name = custom_name
        log_update(f"📄 自定義系列 code={custom_code}, name={custom_name}")
    else:
        custom_code = custom_set_code or ''

    # 如果沒有指定且非自定義模式，預設只更新前 1 個系列
    if not use_custom_mode and not target_expansion_codes:
        log_update("未指定擴充包，將僅更新擴充包列表中前 1 個系列...")
        target_expansion_codes = list(expansion_map.keys())[:1]

    if not target_regulations:
        target_regulations = [1, 2]  # 預設跑雙賽制掃描

    with update_lock:
        UPDATE_STATE['running'] = True
        UPDATE_STATE['progress'] = 0
        UPDATE_STATE['logs'] = []
        UPDATE_STATE['message'] = "初始化任務..."
        UPDATE_STATE['total_tasks'] = 0
        UPDATE_STATE['completed_tasks'] = 0

    log_update(f"🎯 目標系列: {target_expansion_codes}")
    log_update(f"⚖️ 目標賽制: {target_regulations}")

    task_queue = queue.Queue()
    found_ids_in_batch = set()

    # ==========================
    # 階段一：掃描列表
    # ==========================

    for exp_code in target_expansion_codes:
        if use_custom_mode:
            exp_info = {}
            exp_name = custom_name
            effective_code = custom_code
        else:
            exp_info = expansion_map.get(exp_code, {})
            exp_info_obj = exp_info if isinstance(exp_info, dict) else {}
            exp_name = exp_info_obj.get('name', 'Unknown Set')
            effective_code = exp_code

        jobs.checkpoint()
        scan_exp_code = None if use_custom_mode else exp_code
        log_update(f"對照官方列表: [{effective_code}] {exp_name}")
        official_ids = collect_official_ids(base_list_url, scan_exp_code, target_regulations)
        local_ids = _existing_card_ids(official_ids)
        missing_ids = [card_id for card_id in official_ids if card_id not in local_ids]
        log_update(
            f"[{effective_code}] 官方 {len(official_ids)} 張，本地已有 {len(local_ids)} 張，缺 {len(missing_ids)} 張"
        )
        if not official_ids:
            outcomes.append('failed')
            log_update(f"[{effective_code}] 官方列表係空")
            continue
        outcomes.extend(['unchanged'] * len(local_ids))
        if not missing_ids:
            log_update(f"[{effective_code}] 數量齊，唔打詳情、唔下載圖")
            continue
        task_template = {
            'set_code': effective_code,
            'set_name': exp_name,
            'regulation': (target_regulations[0] if target_regulations else 1) or 1,
            'skip_images': skip_images,
        }
        for card_id in missing_ids:
            if card_id in found_ids_in_batch:
                continue
            found_ids_in_batch.add(card_id)
            payload = dict(task_template)
            payload['id'] = card_id
            task_queue.put(payload)
            with update_lock:
                UPDATE_STATE['total_tasks'] += 1

    log_update(f"掃描完成，共發現 {task_queue.qsize()} 張卡片需處理。")

    # ==========================
    # 階段二：詳情下載與 DB 更新
    # ==========================
    if not task_queue.empty():
        for batch in jobs.drain(task_queue, worker_robot, 5):
            outcomes.extend(batch)

    if update_japanese:
        jp_queue = queue.Queue()
        conn = database.get_db_connection()
        if not conn:
            raise RuntimeError('JP supplement DB unavailable')
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT card_id, name, set_code, set_number FROM cards WHERE japanese_name IS NULL OR japanese_name = ''")
            jp_missing = cursor.fetchall()
        finally:
            conn.close()
        with update_lock:
            UPDATE_STATE['total_tasks'] += len(jp_missing)
        for row in jp_missing:
            jp_queue.put((row['card_id'], row['name'], row.get('set_code'), row.get('set_number')))
        if jp_missing:
            for batch in jobs.drain(jp_queue, jp_worker_robot, 5):
                outcomes.extend(batch)
    else:
        log_update("已略過日文補完。")

    # 清走舊有嘅進化鏈假卡（card_id 非純數字嘅級聯殘留）
    try:
        cleanup_placeholder_cards()
    except Exception as e:
        log_update(f"清理假卡時出錯（非致命）: {e}")

    # 更新 server_meta.json（供 /api/admin/check_version 比對版本用）。
    # 失敗唔可以影響爬取結果，故整個流程包喺 try/except 內。
    try:
        conn = database.get_db_connection()
        if conn:
            try:
                cur = conn.cursor()
                cur.execute("SELECT COUNT(*) AS total FROM cards")
                row = cur.fetchone()
                total_cards = int(row['total']) if row else 0
            finally:
                conn.close()
            save_local_meta(total_cards)
            log_update(f"已更新 server_meta.json，總卡數 {total_cards}")
    except Exception as e:
        log_update(f"更新 server_meta.json 時出錯（非致命）: {e}")

    failed = outcomes.count('failed') or int(not outcomes)
    message = f'任務結束：{failed} 失敗' if failed else '任務完成'
    with update_lock:
        UPDATE_STATE.update(progress=100, message=message)
    return jobs.result(inserted=outcomes.count('inserted'), updated=outcomes.count('updated'),
                       unchanged=outcomes.count('unchanged'), failed=failed, message=message)
