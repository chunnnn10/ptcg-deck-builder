"""
Limitless TCG 日本卡牌爬蟲
Source: https://limitlesstcg.com/cards/jp/

用法：
  # 測試單卡
  py -c "from backend.services.crawler.limitless_jp_crawler import test_single; test_single('SV8', 1)"

  # 爬取單一系列
  py -c "from backend.services.crawler.limitless_jp_crawler import crawl_set; crawl_set('SV8', 137)"
"""
import re
import time
import os
import sys
import logging
import threading
from typing import Optional
from urllib.parse import urljoin

# 確保 backend/ 在 sys.path 中 (相容於獨立執行和 Flask 內執行)
_backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

import requests
from services import update_http, update_jobs as jobs
from bs4 import BeautifulSoup

import database
from services.card_identity import CardIdentityHub, _db
from services.card_identity.hub import legacy_at_pivot
from services.card_identity.jp_writers import lock_jp_pivot, write_jp_row
from services.card_identity.keys import make_jp_pivot_key, normalize_set_code, normalize_set_number

logger = logging.getLogger(__name__)

# ==========================================
# 常數
# ==========================================
LIMITLESS_BASE = "https://limitlesstcg.com"
JP_SETS_URL = f"{LIMITLESS_BASE}/cards/jp"
JP_CARD_URL_TPL = f"{LIMITLESS_BASE}/cards/jp/{{set_code}}/{{number}}"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,zh;q=0.9,en;q=0.8",
}

TYPE_KEYWORDS = [
    'Grass', 'Fire', 'Water', 'Lightning', 'Psychic',
    'Fighting', 'Darkness', 'Metal', 'Dragon', 'Colorless', 'Fairy'
]

SYMBOL_MAP = {
    'G': 'Grass', 'R': 'Fire', 'W': 'Water', 'L': 'Lightning',
    'P': 'Psychic', 'F': 'Fighting', 'D': 'Darkness', 'M': 'Metal',
    'N': 'Dragon', 'Y': 'Fairy', 'C': 'Colorless',
}

# ==========================================
# 全域狀態 (供前端輪詢)
# ==========================================
UPDATE_STATE = {
    'running': False,
    'progress': 0,
    'message': '就緒',
    'logs': [],
    'current_set': '',
    'completed_sets': 0,
    'total_sets': 0,
}

# 保護 UPDATE_STATE 的鎖：路由層用於檢查並佔用「爬取進行中」狀態
state_lock = threading.Lock()


def _jp_log(msg: str):
    """寫入爬蟲日誌"""
    print(f"[Limitless JP] {msg}")
    with state_lock:
        UPDATE_STATE['message'] = msg
        UPDATE_STATE['logs'].insert(0, f"[{__import__('time').strftime('%H:%M:%S')}] {msg}")
        if len(UPDATE_STATE['logs']) > 200:
            UPDATE_STATE['logs'].pop()


# ==========================================
# HTTP
# ==========================================
def _fetch(url: str, max_retries: int = 3, timeout: int = 15) -> Optional[str]:
    """GET 頁面，回傳 HTML 字串。404 回傳 None。"""
    try:
        resp = update_http.request(url, headers=HEADERS, timeout=timeout, attempts=max_retries)
        resp.raise_for_status()
        return resp.text
    except requests.RequestException:
        return None


# ==========================================
# 系列列表
# ==========================================
def fetch_jp_sets() -> list[dict]:
    """
    從 /cards/jp 列表頁抓取所有日版系列。
    回傳 [{'code': 'SV8', 'name': 'Super Electric Breaker', 'count': 137}, ...]
    """
    html = _fetch(JP_SETS_URL)
    if not html:
        logger.error("無法抓取系列列表")
        return []

    soup = BeautifulSoup(html, 'lxml')
    sets = {}
    seen_codes = set()

    for a in soup.select('a[href^="/cards/jp/"]'):
        href = a.get('href', '')
        # 跳過翻譯連結和帶 query string 的
        if '?' in href:
            continue
        # 提取 set_code (最後一段)
        parts = href.strip('/').split('/')
        if len(parts) != 3:
            continue
        code = parts[-1].strip().upper()

        if code in seen_codes:
            continue
        seen_codes.add(code)

        # 找父層取得完整文字 (含卡牌數量)
        parent = a.find_parent('tr') or a.find_parent('div')
        if not parent:
            continue
        parent_text = parent.get_text(' ', strip=True)

        # 從文字解析: <Name> <Code> <Day> <Month> <Year> <Count> <Pct%>
        # 用 regex 提取 code 後的數字 (跳過日期)
        # 格式: "... M5 22 May 26 81 0.00%" → count = 81
        #        "... MC 19 Dec 25 774 38.50%" → count = 774
        count_match = re.search(
            rf'{re.escape(code)}\s+\d+\s+\w+\s+\d+\s+(\d+)\s+[\d.]+%',
            parent_text
        )
        if count_match:
            card_count = int(count_match.group(1))
            # 提取名稱 (code 之前的文字)
            name = parent_text[:parent_text.index(code)].strip()
            sets[code] = {'code': code, 'name': name, 'card_count': card_count}

    result = list(sets.values())
    logger.info(f"從系列列表取得 {len(result)} 個系列，共 {sum(s['card_count'] for s in result)} 張卡")
    return result


# ==========================================
# 卡片解析
# ==========================================
def parse_jp_card(html: str, set_code: str = "", number: str = "") -> Optional[dict]:
    """從 Limitless JP 詳情頁 HTML 提取完整卡牌資料。解析失敗回傳 None。"""
    soup = BeautifulSoup(html, 'lxml')
    data = {}

    # ── 卡片 ID (從 HTML comment) ──
    cid_match = re.search(r'<!-- CARD ID (\d+) -->', html)
    data['_card_id'] = int(cid_match.group(1)) if cid_match else 0

    # ── 圖片 URL ──
    img_tag = soup.select_one('.card-image img')
    if img_tag:
        data['image_url'] = img_tag.get('src') or img_tag.get('data-src', '')
    if not data.get('image_url'):
        og_img = soup.select_one('meta[property="og:image"]')
        if og_img:
            data['image_url'] = og_img.get('content', '')

    # ── 名稱 ──
    name_tag = soup.select_one('.card-text-name a')
    if not name_tag:
        return None
    data['name'] = name_tag.get_text(strip=True)

    # ── 屬性 & HP ──
    title_el = soup.select_one('.card-text-title')
    title_text = title_el.get_text(' ', strip=True) if title_el else ''

    data['element_type'] = 'Colorless'
    for t in TYPE_KEYWORDS:
        if f'- {t}' in title_text or title_text.startswith(f'{t}'):
            data['element_type'] = t
            break

    hp_match = re.search(r'(\d+)\s*HP', title_text)
    data['hp'] = int(hp_match.group(1)) if hp_match else 0

    # ── 卡片類型 & 子類型 & 進化鏈 ──
    type_el = soup.select_one('.card-text-type')
    raw_text = type_el.get_text(' ', strip=True) if type_el else ''
    # 壓縮多餘空白字元
    type_text = re.sub(r'\s+', ' ', raw_text).strip()
    data['evolves_from'] = ''

    if type_text:
        # 檢查是否有進化資訊
        if 'Evolves from' in type_text:
            # 提取 <a> 中的進化來源名稱
            evo_link = type_el.select_one('a')
            if evo_link:
                data['evolves_from'] = evo_link.get_text(strip=True)
            # 截取 sub_type（Evolves from 前面的部分）
            evo_idx = type_text.index('Evolves from')
            type_text = type_text[:evo_idx].strip()
            # 去除尾部殘留的 " -"
            type_text = re.sub(r'\s*-\s*$', '', type_text).strip()

        if ' - ' in type_text:
            parts = type_text.split(' - ', 1)
            data['card_type'] = parts[0].strip()
            data['sub_type'] = parts[1].strip()
        else:
            data['card_type'] = type_text.strip()
            data['sub_type'] = ''
    else:
        data['card_type'] = ''
        data['sub_type'] = ''

    # ── 技能 ──
    skills = []
    for attack_div in soup.select('.card-text-attack'):
        skill = _parse_skill(attack_div, 'attack')
        if skill:
            skills.append(skill)
    for ability_div in soup.select('.card-text-ability'):
        skill = _parse_skill(ability_div, 'ability')
        if skill:
            skills.append(skill)
    data['skills'] = skills

    # ── 訓練家/能量描述 ──
    data['description'] = ''
    if data['card_type'] in ('Trainer', 'Energy'):
        for sec in soup.select('.card-text .card-text-section'):
            if sec.select_one('.card-text-attack, .card-text-ability, .card-text-title'):
                continue
            desc_text = sec.get_text(' ', strip=True)
            if desc_text and 'Weakness:' not in desc_text and 'Illustrated by' not in desc_text:
                data['description'] = desc_text
                break

    # ── 弱點 / 抗性 / 撤退 ──
    wrr_el = soup.select_one('.card-text-wrr')
    if wrr_el:
        wrr_text = wrr_el.get_text(' ', strip=True)

        w_match = re.search(r'Weakness:\s*(\w+)', wrr_text)
        if w_match and w_match.group(1).lower() != 'none':
            data['weakness_type'] = w_match.group(1)
            w_val = re.search(r'Weakness:\s*\w+\s*([×x+\-]\d+)', wrr_text)
            data['weakness_value'] = w_val.group(1) if w_val else '×2'
        else:
            data['weakness_type'] = ''
            data['weakness_value'] = ''

        r_match = re.search(r'Resistance:\s*(\w+)', wrr_text)
        if r_match and r_match.group(1).lower() != 'none':
            data['resistance_type'] = r_match.group(1)
            r_val = re.search(r'Resistance:\s*\w+\s*([\-−]\d+)', wrr_text)
            data['resistance_value'] = r_val.group(1) if r_val else '-30'
        else:
            data['resistance_type'] = ''
            data['resistance_value'] = ''

        ret_match = re.search(r'Retreat:\s*(\d+)', wrr_text)
        data['retreat_cost'] = int(ret_match.group(1)) if ret_match else 0
    else:
        data['weakness_type'] = ''
        data['weakness_value'] = ''
        data['resistance_type'] = ''
        data['resistance_value'] = ''
        data['retreat_cost'] = 0

    # ── 繪師 ──
    artist_el = soup.select_one('.card-text-artist a')
    data['artist'] = artist_el.get_text(strip=True) if artist_el else ''

    # ── 賽季標記 ──
    reg_el = soup.select_one('.regulation-mark')
    if reg_el:
        reg_text = reg_el.get_text(strip=True)
        reg_match = re.search(r'^(\w+)\s*Regulation Mark', reg_text)
        data['regulation_mark'] = reg_match.group(1) if reg_match else ''
    else:
        data['regulation_mark'] = ''

    # ── 格式合法性 ──
    data['standard_jp_legal'] = False
    data['expanded_jp_legal'] = False
    for item in soup.select('.card-legality-item'):
        label = item.select_one('div:first-child')
        status = item.select_one('.legal, .not-legal')
        if label and status:
            label_text = label.get_text(strip=True)
            is_legal = 'legal' in status.get('class', [])
            if 'Standard (JP)' in label_text:
                data['standard_jp_legal'] = is_legal
            elif 'Expanded (JP)' in label_text:
                data['expanded_jp_legal'] = is_legal

    # ── 系列資訊 ──
    data['set_code'] = set_code
    data['set_number'] = number
    data['set_name'] = ''
    data['rarity'] = ''

    prints_current = soup.select_one('.card-prints-current')
    if prints_current:
        set_link = prints_current.select_one('a[href^="/cards/jp/"]')
        if set_link:
            href = set_link.get('href', '')
            code_match = re.search(r'/cards/jp/([\w-]+)', href)
            if code_match:
                data['set_code'] = code_match.group(1)

        text_lg = prints_current.select_one('.text-lg')
        if text_lg:
            set_text = text_lg.get_text(strip=True)
            name_match = re.match(r'^(.+?)\s*\((\w+)\)$', set_text)
            if name_match:
                data['set_name'] = name_match.group(1).strip()
                if not data.get('set_code'):
                    data['set_code'] = name_match.group(2)

        for span in prints_current.select('span:not(.text-lg)'):
            span_text = span.get_text(strip=True)
            cn_match = re.match(r'#(\d+)\s*·\s*(.+)', span_text)
            if cn_match:
                data['set_number'] = cn_match.group(1)
                data['rarity'] = cn_match.group(2).strip()

    # ── Int. Prints 英文版連結 (供後續對照) ──
    en_prints = []
    for a in soup.select('table.card-prints-versions a[href^="/cards/en/"]'):
        href = a.get('href', '')
        en_match = re.search(r'/cards/en/([\w-]+)/([\w-]+)', href)
        if en_match:
            en_prints.append({
                'set_name': a.get_text(strip=True).split('#', 1)[0].strip(),
                'set_code': en_match[1], 'set_number': en_match[2],
                'url': urljoin(LIMITLESS_BASE, href),
            })
    data['en_prints'] = en_prints

    return data


def _parse_skill(div, skill_type: str) -> Optional[dict]:
    """解析單個攻擊或特性"""
    skill = {'type': skill_type, 'name': '', 'cost': [], 'damage': '', 'effect': ''}

    if skill_type == 'ability':
        info_tag = div.select_one('.card-text-ability-info')
        if info_tag:
            raw = info_tag.get_text(strip=True)
            skill['name'] = raw.replace('Ability:', '').strip()
    else:
        info_tag = div.select_one('.card-text-attack-info')
        if not info_tag:
            return None

        for symbol in info_tag.select('.ptcg-symbol'):
            sym_text = symbol.get_text(strip=True)
            for ch in sym_text:
                if ch in SYMBOL_MAP:
                    skill['cost'].append(SYMBOL_MAP[ch])

        full_text = info_tag.get_text(' ', strip=True)
        for symbol in info_tag.select('.ptcg-symbol'):
            full_text = full_text.replace(symbol.get_text(strip=True), '', 1)
        full_text = full_text.strip()

        dmg_match = re.search(r'(\d+[×x+\-]?\s*\d*)\s*$', full_text)
        if dmg_match:
            skill['damage'] = dmg_match.group(1).strip()
            skill['name'] = full_text[:dmg_match.start()].strip()
        else:
            skill['damage'] = ''
            skill['name'] = full_text.strip()

    effect_tag = div.select_one('.card-text-attack-effect, .card-text-ability-effect')
    if effect_tag:
        skill['effect'] = effect_tag.get_text(strip=True)

    return skill if skill['name'] else None


# ==========================================
# 資料庫寫入 (jp_cards)
# ==========================================
def _record_limitless(conn, card: dict) -> None:
    """The JP page has an English translation, *not* an official Japanese name."""
    code = normalize_set_code(card.get('set_code'))
    number = normalize_set_number(card.get('set_number'))
    pivot = make_jp_pivot_key(code, number)
    if not pivot:
        raise ValueError('Limitless needs a JP set and collector number')
    lock_jp_pivot(conn, card)
    owners = list(legacy_at_pivot(conn, 'jp_cards', code, number))
    official = next((r for r in owners if (r.get('source_system') or 'official_jp') == 'official_jp'), None)
    fallback = next((r for r in owners if r.get('source_system') == 'limitless_jp'), None)
    tw = next(legacy_at_pivot(conn, 'cards', code, number), {})
    if not official:
        fallback = {**card, 'card_id': (fallback or {}).get('card_id') or f'jp_{code}_{number}',
                    'card_type': card.get('card_type') or 'Pokémon', 'name': card.get('name') or '',
                    'set_code': code, 'set_number': number, 'image_file': '', 'image_status': 'remote',
                    'chinese_name': card.get('chinese_name') or tw.get('name'),
                    'evolves_from': card.get('evolves_from') or tw.get('evolves_from'),
                    'regulation_flags': 'Standard' if card.get('standard_jp_legal') else 'Expanded'}
        write_jp_row(conn, fallback, source_system='limitless_jp')
    if not _db.has_table(conn, 'logical_cards'):
        return
    hub = CardIdentityHub(conn)
    if tw and not hub.resolve_to_logical(card_id=tw['card_id']):
        hub.upsert_card_record(tw)
    owner = hub.upsert_card_record(official or fallback, region='jp',
                                   source_system='official_jp' if official else 'limitless_jp')
    jp_name = (official or {}).get('name') or ''
    hub.bind_alias('limitless_jp', pivot, **owner, locale='ja', display_name=jp_name,
                   set_code=code, set_number=number)
    if card.get('_card_id'):
        hub.bind_alias('limitless_jp', card['_card_id'], **owner, locale='ja', display_name=jp_name,
                       set_code=code, set_number=number)
    prints = list(card.get('en_prints') or [])
    if card.get('en_set_code'):
        prints.append({'set_code': card['en_set_code'], 'set_number': card.get('en_set_number')})
    linked = False
    for en in prints:
        link = re.search(r'/cards/en/([\w-]+)/([\w-]+)', en.get('url') or '')
        result = hub.link_english_printing(
            jp_set_code=code, jp_set_number=number, jp_name=jp_name,
            en_set_code=en.get('set_code') or (link[1] if link else ''),
            en_set_number=en.get('set_number') or (link[2] if link else ''),
            en_name=en.get('name') or card.get('en_name') or card['name'],
        )
        linked = linked or result is not None
    if not linked:
        # A translation alone is searchable, but is NOT a valid Live set/number.
        hub.bind_alias('limitless_en', 'translation/' + pivot, **owner, locale='en', display_name=card['name'])


def save_to_jp_cards(card: dict, conn=None) -> bool:
    """Save aliases and, only for an unclaimed JP pivot, a tagged legacy fallback."""
    own_conn = conn is None
    if own_conn:
        conn = database.get_db_connection()
        if not conn:
            return False
    try:
        with _db.savepoint(conn):
            _record_limitless(conn, card)
        if own_conn:
            conn.commit()
        return True
    except Exception as e:
        try:
            if own_conn:
                conn.rollback()
        except Exception:
            pass
        logger.error(f"DB write error for {card.get('name', '?')}: {e}")
        return False
    finally:
        # 自己開嘅連線必須自己關；舊版每存一張卡就漏一條 Postgres 連線。
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _connection_usable(conn) -> bool:
    """psycopg2 connection.closed == 0 代表仍然開著。"""
    if conn is None:
        return False
    try:
        return not getattr(conn, "closed", 0)
    except Exception:
        return False


# ==========================================
# 單卡測試
# ==========================================
def test_single(set_code: str, number, print_result: bool = True):
    """測試單卡解析 — 從網路抓取並印出結果。"""
    url = JP_CARD_URL_TPL.format(set_code=set_code.upper(), number=number)
    if print_result:
        print(f"🌐 抓取: {url}")

    html = _fetch(url)
    if not html:
        print(f"❌ 404 或連線失敗")
        return None

    card = parse_jp_card(html, set_code.upper(), str(number))
    if not card:
        print(f"❌ 解析失敗")
        return None

    if print_result:
        print(f"  名稱:     {card['name']}")
        print(f"  類型:     {card['card_type']} - {card['sub_type']}")
        print(f"  屬性:     {card['element_type']}  HP: {card['hp']}")
        print(f"  弱點:     {card['weakness_type']} {card['weakness_value']}")
        print(f"  抗性:     {card['resistance_type']} {card['resistance_value']}")
        print(f"  撤退:     {card['retreat_cost']}")
        print(f"  賽季:     {card['regulation_mark']}")
        print(f"  Std JP:   {'✅' if card['standard_jp_legal'] else '❌'}")
        print(f"  系列:     {card['set_name']} ({card['set_code']}) #{card['set_number']}")
        print(f"  稀有度:   {card['rarity']}")
        print(f"  繪師:     {card['artist']}")
        if card['skills']:
            for i, sk in enumerate(card['skills']):
                cost = ''.join(c[0] for c in sk['cost']) if sk['cost'] else '-'
                print(f"  技能[{i}]:  [{sk['type']}] {sk['name']} [{cost}] {sk['damage']}")
                if sk['effect']:
                    print(f"           ↳ {sk['effect'][:120]}")
        if card.get('description'):
            print(f"  描述:     {card['description'][:120]}...")
        print(f"  ✅ 解析成功！")
    return card


# ==========================================
# 批量爬取
# ==========================================
def enumerate_cards(code):
    """Use actual same-set detail links, including noncontiguous and suffixed numbers."""
    from urllib.parse import urljoin, urlsplit
    if not re.fullmatch(r'[A-Z0-9_-]+', code):
        raise ValueError('Invalid LJP code')
    url = f'{JP_SETS_URL}/{code}'
    seen, keys = set(), {}
    while url:
        jobs.checkpoint()
        if url in seen or len(seen) >= 100:
            raise ValueError('Repeated/truncated LJP listing')
        seen.add(url)
        html = _fetch(url)
        if not html:
            raise ValueError(f'Missing LJP listing {code}')
        following = None
        for a in BeautifulSoup(html, 'html.parser').select('a[href]'):
            link = urljoin(url, a['href'])
            parsed = urlsplit(link)
            if parsed.scheme != 'https' or parsed.netloc != urlsplit(JP_SETS_URL).netloc:
                continue
            match = re.fullmatch(rf'/cards/jp/{re.escape(code)}/([A-Z0-9_-]+)/?', parsed.path, re.I)
            if match:
                keys[match[1]] = None
            elif ('next' in (a.get('rel') or []) or 'next' in (a.get('class') or [])) and parsed.path.rstrip('/').upper() == f'/CARDS/JP/{code}':
                following = link
        url = following
    if not keys or len(keys) > 5000:
        raise ValueError(f'No valid LJP numbers for {code}')
    return list(keys)


def crawl_set(set_code: str, card_count: int, num_workers: int = 5,
              delay: float = 0.3, save: bool = True, *, nested=False):
    import queue
    num_workers = jobs.integer(num_workers, 'workers')
    if card_count is not None:
        card_count = jobs.integer(card_count, 'card_count', 1, 5000)
    if not 0 <= delay <= 30:
        raise ValueError('delay must be 0..30 seconds')
    tasks = queue.Queue()
    set_code = set_code.upper()
    numbers = enumerate_cards(set_code)
    discrepancy = int(card_count is not None and len(numbers) != card_count)
    for number in numbers:
        tasks.put(number)

    def worker(wid, tasks):
        session = requests.Session()
        conn = None
        ok = missing = 0
        failed = {}
        try:
            session.headers.update(HEADERS)
            while True:
                num = tasks.get(timeout=2)
                try:
                    if num is None:
                        break
                    jobs.checkpoint()
                    try:
                        url = JP_CARD_URL_TPL.format(set_code=set_code, number=num)
                        resp = update_http.request(url, session=session, timeout=15)
                        if resp.status_code == 404:
                            missing += 1
                            failed[num] = "404"
                        else:
                            resp.raise_for_status()
                            card = parse_jp_card(resp.text, set_code, str(num))
                            if not card:
                                raise ValueError('Missing card')
                            if save:
                                card['set_total'] = str(card_count or len(numbers))
                                if not _connection_usable(conn):
                                    conn = database.get_db_connection()
                                if not conn or not save_to_jp_cards(card, conn=conn):
                                    raise RuntimeError('Card was not saved')
                                from services.crawler import ledger
                                ledger.confirmed(conn.cursor(), 'ljp', set_code, num, card)
                                conn.commit()
                            ok += 1
                    except Exception as exc:
                        if conn:
                            conn.rollback()
                        failed[num] = str(exc)
                        _jp_log(f'Worker {wid} #{num}: {exc}')
                    time.sleep(delay)
                finally:
                    tasks.task_done()
            return ok, missing, failed
        finally:
            try:
                if conn:
                    conn.close()
            finally:
                session.close()

    if not nested:
        UPDATE_STATE.update(running=True, current_set=set_code, total_sets=1, progress=0)
    try:
        batches = jobs.drain(tasks, worker, num_workers)
        ok = sum(b[0] for b in batches)
        missing = sum(b[1] for b in batches)
        failed = {k:v for _, _, failures in batches for k,v in failures.items()}
        if save and failed:
            from services.crawler import ledger
            ledger.failures('ljp', set_code, failed)
        return jobs.result(updated=ok, failed=len(failed)+discrepancy, failed_ids=list(failed),
                           expected=card_count, enumerated=len(numbers), count_mismatch=bool(discrepancy),
                           ok=ok, error=len(failed)-missing+discrepancy, **{'404': missing})
    finally:
        if not nested:
            UPDATE_STATE.update(running=False, progress=100)


def crawl_sets(sets, workers=10, delay=0.3):
    workers = jobs.integer(workers, 'workers')
    if not sets or not 0 <= delay <= 30:
        raise ValueError('Invalid LJP plan')
    UPDATE_STATE.update(running=True, progress=0, logs=[], completed_sets=0, total_sets=len(sets))
    try:
        ok = missing = errors = 0
        results = {}
        for i, item in enumerate(sets, 1):
            jobs.checkpoint()
            code = item['code']
            UPDATE_STATE['current_set'] = code
            try:
                stats = crawl_set(code, item['card_count'], workers, delay, nested=True)
            except ValueError as exc:
                stats = jobs.result(failed=1, message=str(exc), ok=0, error=1, **{'404': 0})
            results[code] = stats
            ok += stats['ok']
            missing += stats['404']
            errors += stats['error']
            UPDATE_STATE.update(completed_sets=i, progress=i * 100 // len(sets))
        return jobs.result(updated=ok, failed=errors+missing, sets=results, ok=ok, error=errors, **{'404': missing})
    finally:
        UPDATE_STATE['running'] = False


def crawl_all(workers=10, delay=0.3):
    return crawl_sets(fetch_jp_sets(), workers, delay)
