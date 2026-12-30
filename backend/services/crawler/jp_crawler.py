"""
日本 PTCG 官方網站爬蟲
Source: https://www.pokemon-card.com/card-search/
爬取策略: 遍歷 card ID → GET details.php/card/{id}/regu/all → 解析 HTML

對照 official_hk.py 的 dataclass 模式 + crawler.py 的多線程架構
"""
import re
import os
import json
import time
import sqlite3
from services.crawler import ledger, images
from services.card_identity import hooks
import logging
import threading
import queue
from typing import Optional
from urllib.parse import urljoin
from dataclasses import dataclass, field

import requests
from services import update_http, update_jobs as jobs
from bs4 import BeautifulSoup, Tag

import config
import database
from services.card_identity import CardIdentityHub, _db
from services.card_identity.jp_writers import lock_jp_pivot, write_jp_row
from services.logic_extractor.adapter import upsert_gap_a_for_jp_card

logger = logging.getLogger(__name__)

# ==========================================
# 常數
# ==========================================
JP_BASE_URL = "https://www.pokemon-card.com"
JP_DETAIL_URL_TEMPLATE = "https://www.pokemon-card.com/card-search/details.php/card/{card_id}/regu/all"
JP_IMAGE_DIR = os.path.join(config.ROOT_DIR, 'data', 'images_jp')

JP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Referer": "https://www.pokemon-card.com/card-search/index.php",
}

# CSS class → 英文屬性名
ENERGY_ICON_MAP = {
    "icon-grass": "Grass",
    "icon-fire": "Fire",
    "icon-water": "Water",
    "icon-lightning": "Lightning",
    "icon-psychic": "Psychic",
    "icon-fighting": "Fighting",
    "icon-darkness": "Darkness",
    "icon-metal": "Metal",
    "icon-fairy": "Fairy",
    "icon-colorless": "Colorless",
    "icon-none": "Colorless",  # 無色
    "icon-dragon": "Dragon",
}

# 訓練家子類型關鍵字 (日文 → 英文)
TRAINER_SUBTYPE_MAP = {
    "グッズ": "Item",
    "サポート": "Supporter",
    "スタジアム": "Stadium",
    "ポケモンのどうぐ": "Pokémon Tool",
    "ポケモンの道具": "Pokémon Tool",
    "ACE SPEC": "ACE SPEC",
}

# 進化階段關鍵字 (日文 → 英文)
EVOLUTION_STAGE_MAP = {
    "たね": "Basic",
    "1進化": "Stage 1",
    "2進化": "Stage 2",
}

# ==========================================
# 全域狀態 (供爬蟲 UI 讀取)
# ==========================================
JP_UPDATE_STATE = {
    'running': False,
    'progress': 0,
    'message': '就緒',
    'logs': [],
    'total_tasks': 0,
    'completed_tasks': 0,
}
jp_update_lock = threading.Lock()


def jp_log(msg: str):
    """寫入爬蟲日誌"""
    print(f"[JP Crawler] {msg}")
    with jp_update_lock:
        JP_UPDATE_STATE['message'] = msg
        JP_UPDATE_STATE['logs'].insert(0, msg)
        if len(JP_UPDATE_STATE['logs']) > 300:
            JP_UPDATE_STATE['logs'].pop()


# ==========================================
# Dataclass
# ==========================================
@dataclass
class JPCardData:
    card_id: int = 0
    name: str = ""
    card_type: str = "Pokémon"
    sub_type: str = "Basic"
    super_type: str = ""
    hp: int = 0
    element_type: str = ""
    skills: list[dict] = field(default_factory=list)
    weakness_type: str = ""
    weakness_value: str = ""
    resistance_type: str = ""
    resistance_value: str = ""
    retreat_cost: int = 0
    regulation_mark: str = ""
    set_number: str = ""       # 收藏編號 (如 "040")
    set_total: str = ""        # 總張數 (如 "081")
    rarity: str = ""
    pokedex_number: str = ""
    pokedex_category: str = ""
    height: str = ""
    weight: str = ""
    flavor_text: str = ""
    artist: str = ""
    evolves_from: str = ""
    set_code: str = ""         # 產品代碼 (從擴充包連結取得)
    set_name: str = ""         # 擴充包名稱
    image_url: str = ""
    description: str = ""      # 訓練家卡效果文字


# ==========================================
# HTTP Helpers
# ==========================================
def _fetch(url: str, max_retries: int = 3, timeout: int = 15, session=None, *, strict=False) -> Optional[BeautifulSoup]:
    """GET 頁面，回傳 BeautifulSoup。可傳入 requests.Session 重用連線。"""
    try:
        resp = update_http.request(url, session=session, headers=JP_HEADERS, timeout=timeout, attempts=max_retries)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        resp.encoding = 'utf-8'
        return BeautifulSoup(resp.text, 'lxml')
    except requests.RequestException as exc:
        if strict:
            raise
        logger.debug('Request failed: %s', exc)
        return None


def _download_image(url: str, save_path: str) -> bool:
    try:
        return images.download(urljoin(JP_BASE_URL, url), save_path, JP_HEADERS, ('www.pokemon-card.com', 'pokemon-card.com'))
    except Exception as exc:
        logger.warning('JP image unavailable: %s', exc)
        return False


def _text(el: Optional[Tag], strip: bool = True) -> str:
    """安全取得 Tag 文字"""
    if el is None:
        return ""
    return el.get_text(strip=strip)


def _extract_energy_from_class(class_str: str) -> str:
    """從 CSS class 字串提取屬性名"""
    if not class_str:
        return ""
    classes = class_str.split()
    for cls in classes:
        if cls in ENERGY_ICON_MAP:
            return ENERGY_ICON_MAP[cls]
    return ""


def _extract_energy_from_icon_tags(container: Optional[Tag]) -> list[str]:
    """從容器中提取所有能量圖示的屬性"""
    if not container:
        return []
    energies = []
    for span in container.select("span.icon, img"):
        cls = span.get("class", [])
        if isinstance(cls, list):
            cls = " ".join(cls)
        energy = _extract_energy_from_class(cls)
        if energy and energy != "Colorless":  # Colorless 通常不算技能費用
            energies.append(energy)
        elif energy == "Colorless":
            energies.append("Colorless")
    return energies


# ==========================================
# 核心解析
# ==========================================
def parse_detail_page(card_id: int, session=None) -> Optional[JPCardData]:
    """
    解析單張卡牌詳情頁。
    支援：寶可夢、訓練家（グッズ/サポート/スタジアム/ポケモンのどうぐ）、能量
    """
    url = JP_DETAIL_URL_TEMPLATE.format(card_id=card_id)
    soup = _fetch(url, session=session)
    if not soup:
        return None

    card = JPCardData(card_id=card_id)

    # ── 名稱 ──
    h1 = soup.select_one("h1.Heading1")
    if not h1:
        return None
    card.name = _text(h1)

    # ── 圖片 URL ──
    img_tag = soup.select_one(".LeftBox img.fit")
    if img_tag:
        card.image_url = img_tag.get("src", "")

    # ── 賽季標記 & 收藏編號 & 稀有度 ──
    subtext = soup.select_one(".subtext")
    if subtext:
        reg_img = subtext.select_one("img.img-regulation")
        if reg_img:
            alt = reg_img.get("alt", "")
            src = reg_img.get("src", "")
            # 從 alt 或 src 檔名取
            card.regulation_mark = alt or os.path.splitext(os.path.basename(src))[0]

        # 收藏編號：完整格式 "040/081"（與 TW 格式一致）
        subtext_text = _text(subtext)
        cn_match = re.search(r"(\d+)\s*/\s*(\d+)", subtext_text)
        if cn_match:
            card.set_number = f"{cn_match.group(1)}/{cn_match.group(2)}"
            card.set_total = cn_match.group(2)

        # 稀有度圖示
        rarity_img = subtext.select_one("img[src*='rarity']")
        if rarity_img:
            rarity_src = rarity_img.get("src", "")
            rarity_match = re.search(r"ic_rare_(\w+)\.", rarity_src)
            if rarity_match:
                card.rarity = rarity_match.group(1).upper()

    # ── TopInfo: 進化階段 / HP / 屬性 ──
    top_info = soup.select_one(".TopInfo")
    if top_info:
        # 進化階段
        type_span = top_info.select_one(".type")
        if type_span:
            stage_text = _text(type_span)
            # 標準化 "1 進化" → "1進化" (去除 nbsp 等空白)
            stage_text = re.sub(r'\s+', '', stage_text)
            card.sub_type = EVOLUTION_STAGE_MAP.get(stage_text, stage_text)

        # HP
        hp_num = top_info.select_one(".hp-num")
        if hp_num:
            try:
                card.hp = int(_text(hp_num))
            except ValueError:
                card.hp = 0

        # 屬性 (從 td-r 中的 icon-{type} 判斷)
        td_r = top_info.select_one(".td-r")
        if td_r:
            for span in td_r.select("span[class*='icon']"):
                cls = " ".join(span.get("class", []))
                energy = _extract_energy_from_class(cls)
                if energy:
                    card.element_type = energy
                    break

    # ── 卡片類型判斷 ──
    card.card_type = "Pokémon"  # 預設

    # 檢查右側內容區的 h2 標題
    right_box = soup.select_one(".RightBox-inner")
    trainer_type_detected = None
    energy_type_detected = None
    ability_section = False
    if right_box:
        h2_tags = right_box.select("h2")
        for h2 in h2_tags:
            h2_text = _text(h2)
            # 能量類型
            if "エネルギー" in h2_text:
                card.card_type = "Energy"
                card.sub_type = "Special" if "特殊" in h2_text else "Basic"
                card.element_type = ""
                energy_type_detected = card.sub_type
                break
            # 訓練家子類型
            for jp_kw, en_kw in TRAINER_SUBTYPE_MAP.items():
                if jp_kw in h2_text:
                    card.card_type = "Trainer"
                    card.sub_type = en_kw
                    trainer_type_detected = en_kw
                    break
            if trainer_type_detected:
                break
            # 特性 / ワザ
            if "ワザ" in h2_text:
                pass  # 正常寶可夢
            elif "特性" in h2_text:
                ability_section = True

    # ── 技能 / 招式 ──
    if right_box:
        # 找到 <h2>ワザ</h2> 後的技能
        skill_section_started = False
        ability_section_started = False
        current_skill: dict = {}
        desc_parts: list[str] = []

        for el in right_box.children:
            if not hasattr(el, 'name') or el.name is None:
                continue

            if el.name == 'h2':
                h2_text = _text(el)
                if 'ワザ' in h2_text:
                    skill_section_started = True
                    ability_section_started = False
                    # 結算上一個技能
                    if current_skill and current_skill.get('name'):
                        card.skills.append(current_skill)
                    current_skill = {}
                elif '特性' in h2_text:
                    ability_section_started = True
                    skill_section_started = False
                    if current_skill and current_skill.get('name'):
                        card.skills.append(current_skill)
                    current_skill = {}
                else:
                    skill_section_started = False
                    ability_section_started = False

            elif el.name == 'h4' and (skill_section_started or ability_section_started):
                # 上一個技能結算
                if current_skill and current_skill.get('name'):
                    card.skills.append(current_skill)

                current_skill = {"name": "", "cost": [], "damage": "", "effect": "", "type": "attack"}
                if ability_section_started:
                    current_skill["type"] = "ability"

                # 名稱
                name_span = el.select_one("span.skillName")
                if not name_span:
                    # 直接文字
                    skill_text = _text(el)
                    # 移除右側傷害文字
                    dmg_span = el.select_one("span.f_right, .skillDamage")
                    if dmg_span:
                        dmg = _text(dmg_span)
                        skill_text = skill_text.replace(dmg, "").strip()
                        current_skill["damage"] = dmg
                    current_skill["name"] = skill_text
                else:
                    current_skill["name"] = _text(name_span)
                    dmg_span = el.select_one("span.f_right, .skillDamage")
                    if dmg_span:
                        current_skill["damage"] = _text(dmg_span)

                # 能量費用圖示
                cost_icons = el.select("span.icon:not(.f_right)")
                if not cost_icons:
                    cost_icons = el.select("img")
                for icon in cost_icons:
                    cls = " ".join(icon.get("class", [])) if icon.name == "span" else ""
                    energy = _extract_energy_from_class(cls)
                    if energy:
                        current_skill["cost"].append(energy)

            elif el.name == 'p' and current_skill:
                # 技能效果
                effect = _text(el)
                if effect:
                    current_skill["effect"] = effect

        # 最後一個技能
        if current_skill and current_skill.get('name'):
            card.skills.append(current_skill)

        # ── 訓練家 / 能量描述 ──
        if card.card_type in ("Trainer", "Energy"):
            # 找 h2 之後的第一個 p（不屬於技能的效果文字）
            h2_found = False
            for el in right_box.children:
                if not hasattr(el, 'name') or el.name is None:
                    continue
                if el.name == 'h2':
                    h2_found = True
                    continue
                if h2_found and el.name == 'p':
                    desc = _text(el)
                    if desc and not card.description:
                        card.description = desc
                    break

    # ── 弱點・抵抗力・撤退 ──
    table = soup.select_one("table")
    if table:
        tds = table.select("td")
        if len(tds) >= 1:
            # 弱點
            weak_td = tds[0]
            for span in weak_td.select("span[class*='icon']"):
                cls = " ".join(span.get("class", []))
                energy = _extract_energy_from_class(cls)
                if energy:
                    card.weakness_type = energy
                    break
            weak_text = _text(weak_td)
            wm = re.search(r"[×x]([0-9]+)", weak_text)
            if wm:
                card.weakness_value = f"×{wm.group(1)}"

        if len(tds) >= 2:
            # 抵抗力
            resist_td = tds[1]
            for span in resist_td.select("span[class*='icon']"):
                cls = " ".join(span.get("class", []))
                energy = _extract_energy_from_class(cls)
                if energy:
                    card.resistance_type = energy
                    break
            resist_text = _text(resist_td)
            rm = re.search(r"[-−]([0-9]+)", resist_text)
            if rm:
                card.resistance_value = f"-{rm.group(1)}"

        if len(tds) >= 3:
            # 撤退
            escape_td = tds[2]
            card.retreat_cost = len(escape_td.select("span.icon") or escape_td.select("img"))

    # ── 圖鑑資訊 ──
    card_box = soup.select_one(".card")
    if card_box:
        h4 = card_box.select_one("h4")
        if h4:
            pk_text = _text(h4)
            # "No.056　ぶたざるポケモン"
            pk_num_match = re.search(r"No\.(\d+)", pk_text)
            if pk_num_match:
                card.pokedex_number = pk_num_match.group(1)
            pk_cat = re.sub(r"No\.\d+", "", pk_text).strip()
            if pk_cat:
                card.pokedex_category = pk_cat

        # 身高・體重 (第一個 p)
        ps = card_box.select("p")
        if ps:
            size_text = _text(ps[0])
            h_match = re.search(r"高さ[：:]\s*([\d.]+\s*m)", size_text)
            if h_match:
                card.height = h_match.group(1)
            w_match = re.search(r"重さ[：:]\s*([\d.]+\s*kg)", size_text)
            if w_match:
                card.weight = w_match.group(1)

        # 圖鑑描述 (hr 之後的 p)
        hr = card_box.select_one("hr")
        if hr:
            next_p = hr.find_next("p")
            if next_p:
                card.flavor_text = _text(next_p)

    # ── 繪師 ──
    author = soup.select_one(".author a")
    if author:
        card.artist = _text(author)

    # ── 擴充包資訊 ──
    sub_section = soup.select_one(".SubSection")
    if sub_section:
        exp_link = sub_section.select_one(".List_item a")
        if exp_link:
            card.set_name = _text(exp_link)
            href = exp_link.get("href", "")
            # /ex/m5/ → set_code = m5
            exp_match = re.search(r"/ex/([\w-]+)(?:/|[?#]|$)", href)
            if exp_match:
                card.set_code = exp_match.group(1).upper()

    # 部分詳情頁沒有 /ex/ 連結，沿用搜尋頁同一套卡圖 slug 解析。
    if not card.set_code:
        card.set_code = extract_set_slug_from_image_src(card.image_url)

    # ── 進化鏈 ──
    evo_section = soup.select_one(".evolution")
    if evo_section:
        # JP 站的進化鏈格式可能與 HK 不同，嘗試常見結構
        first_step = evo_section.select_one(".step.active a, .evolutionStep.first .step.active a")
        if first_step:
            card.evolves_from = _text(first_step)

    # ── 跳過無效頁面 ──
    if card.name == "カード検索" or "検索" in card.name:
        return None

    # ── 能量卡最終判定 ──
    # 條件：名含「エネルギー」或右側 h2 是エネルギー、且非訓練家、非寶可夢（無戰鬥數據）
    if card.card_type == "Pokémon" and card.hp == 0 and not card.element_type:
        name_and_skills = card.name + " " + " ".join([s.get("name", "") for s in card.skills])
        if "エネルギー" in name_and_skills or "Energy" in name_and_skills:
            card.card_type = "Energy"
            card.sub_type = "Special" if "特殊" in name_and_skills else "Basic"
            card.element_type = ""
            card.skills = []
        elif not soup.select_one("table"):
            card.card_type = "Energy"
            card.sub_type = "Basic"

    return card


# ==========================================
# 資料庫寫入
# ==========================================
def _regulation_flag_for_mark(mark) -> str:
    """依卡牌自己嘅賽季字母決定 regulation_flags，而非硬編成 'Standard'。

    優先重用 crawler.py 嘅同一套邏輯（讀 regulation_settings 表），
    讀唔到時用本地等價實作，確保 regulation_settings 為空都仲有 F-J fallback。
    """
    try:
        from services.crawler import crawler as _crawler
        return _crawler._regulation_flag_for_mark(None, mark)
    except Exception:
        m = (mark or '').strip().upper()
        if not m:
            return ''
        return 'Standard' if m in {'F', 'G', 'H', 'I', 'J'} else 'Expanded'


def converge_official(conn, row, identity):
    """Only a unique official owner may supersede an English fallback."""
    from services.card_identity.hub import legacy_at_pivot
    from services.card_identity.keys import make_jp_pivot_key
    pivot = make_jp_pivot_key(row.get('set_code'), row.get('set_number'))
    if not pivot:
        return
    owners = list(legacy_at_pivot(conn, 'jp_cards', row['set_code'], row['set_number']))
    if sum(c.get('source_system') == 'official_jp' for c in owners) != 1:
        return
    cur = conn.cursor()
    hub = CardIdentityHub(conn)
    for old in owners:
        if old.get('source_system') != 'limitless_jp':
            continue
        old_id = old['card_id']
        cur.execute("""INSERT INTO card_redirects(source_id,target_id,reason) VALUES(%s,%s,'official_jp')
            ON CONFLICT(source_id) DO UPDATE SET target_id=excluded.target_id""", (old_id, row['card_id']))
        cur.execute("""UPDATE limitless_deck_cards SET local_jp_card_id=%s
            WHERE language='jp' AND local_jp_card_id=%s""", (row['card_id'], old_id))
        cur.execute('''UPDATE external_card_aliases SET printing_id=%s,logical_card_key=%s
            WHERE printing_id=%s''', (identity['printing_id'], identity['logical_card_key'], 'jp:' + old_id))
        hub.bind_alias('limitless_jp', pivot, **identity, locale='ja', display_name=row['name'],
                       set_code=row['set_code'], set_number=row['set_number'])


def sync_official(conn, row, *, summary=None):
    from services.logic_extractor import adapter
    if not row or row.get('source_system') != 'official_jp':
        raise ValueError('Not an official JP card')
    key = row['card_id']
    hooks.enqueue(conn, 'jp', key, adapter.EXTRACTOR_VERSION + ':' + ledger.digest(row))
    try:
        with _db.savepoint(conn):
            result = upsert_gap_a_for_jp_card(conn, row)
    except Exception as exc:
        # The stale projection must disappear even if the extractor SQL itself failed.
        adapter.invalidate(conn, key)
        result = {'status': 'parse_failed', 'diagnostics': [str(exc)]}
    if summary is not None:
        for field in ('written', 'with_gap_a_predicates', 'skipped_empty'):
            summary[field] += result.get(field, 0)

    def project():
        if result['status'] == 'parse_failed':
            raise ValueError(str(result['diagnostics']))
        identity = CardIdentityHub(conn).upsert_card_record(
            {**row, 'processed_card_id': result.get('processed_card_id')}, region='jp', source_system='official_jp')
        converge_official(conn, row, identity)
    return hooks.deliver(conn, 'jp', key, project)


def save_card_to_db(card: JPCardData, skip_images=False, conn=None) -> bool:
    """A shared connection belongs to the caller. Standalone workers commit one pivot at a time."""
    if not card.name.strip() or card.card_id <= 0:
        raise ValueError('Invalid JP identity')
    key = f'jp{card.card_id:06d}'
    url = urljoin(JP_BASE_URL, card.image_url) if card.image_url else ''
    local = ''
    if url and not skip_images:
        name = images.filename(key)
        if _download_image(url, os.path.join(JP_IMAGE_DIR, name)):
            local = name
    row = {**vars(card), 'card_id': key, 'image_file': local, 'image_url': url,
           'image_status': 'ready' if local else 'skipped' if skip_images else 'failed',
           'regulation_flags': _regulation_flag_for_mark(card.regulation_mark)}

    def write(db):
        lock_jp_pivot(db, row)
        write_jp_row(db, row, source_system='official_jp')
        fresh = _db.one(db, 'SELECT * FROM jp_cards WHERE card_id=%s', key)
        if isinstance(db, sqlite3.Connection):  # Offline, pre-008 import tools.
            hooks.try_hub(db, lambda hub: hub.upsert_card_record(fresh, region='jp'))
        else:
            ledger.confirmed(db.cursor(), 'jp', row['set_code'], card.card_id, fresh)
            db.cursor().execute("DELETE FROM crawler_retries WHERE source='jp' AND scope='range' AND item_id=%s",
                                (str(card.card_id),))
            sync_official(db, fresh)
    try:
        if conn is None:
            with ledger.connection(write=True) as owned:
                write(owned)
        else:
            with _db.savepoint(conn):
                write(conn)
        return True
    except BaseException:
        if local:
            images.discard(JP_IMAGE_DIR, local)
        raise


def crawl_card_range(start_id: int, end_id: int, num_workers: int = 30,
                     skip_images: bool = False, request_delay: float = 0.0):
    start_id = jobs.integer(start_id, 'start_id', 1, 999999)
    end_id = jobs.integer(end_id, 'end_id', start_id, min(999999, start_id + 99999))
    ids = range(start_id, end_id + 1)
    have = ledger.existing('jp', ids, folder=None if skip_images else JP_IMAGE_DIR) if config.DATABASE_URL else set()
    missing = [key for key in ids if str(key) not in have]
    if not missing:
        return jobs.result(unchanged=len(have), parsed=0, failed_ids=[], errors=0, total=len(have))
    return _crawl_id_list(missing, num_workers, skip_images, request_delay, unchanged=len(have))


def crawl_all(workers: int = 30, skip_images: bool = False):
    """
    爬取所有已知 ID 範圍 (1 → 52000)。
    建議先用 test_crawl 測試少量 ID 再執行。
    """
    return crawl_card_range(1, 52000, num_workers=workers, skip_images=skip_images)


def test_crawl(count: int = 20, start_id: int = 50250):
    """測試爬取：少量 ID 以驗證解析邏輯"""
    jp_log(f"測試爬取 {count} 張卡牌，從 ID {start_id} 開始")
    return _crawl_id_list(range(start_id, start_id + jobs.integer(count, 'count', 1, 200)), 3, True, dry_run=True)


# ==========================================
# 擴充包列表抓取
# ==========================================
def fetch_jp_expansion_meta(persist: bool = True) -> list[dict]:
    """
    從 JP 搜尋頁的 JS 資料中提取擴充包列表。
    回傳: [{'code': '954', 'name': '拡張パック「アビスアイ」', 'series': ''}, ...]

    Args:
        persist: 若 True，將結果 UPSERT 進 jp_expansion_sets 表（每日自動更新所需）。
    """
    url = "https://www.pokemon-card.com/card-search/index.php"
    jp_log("正在同步 JP 擴充包列表...")
    try:
        resp = update_http.request(url, headers=JP_HEADERS, timeout=15)
        if resp.status_code != 200:
            jp_log(f"JP 搜尋頁回應異常: {resp.status_code}")
            return []
        html = resp.text
    except Exception as e:
        # 搜尋頁可能被擋 (403)，不影響卡牌詳情頁爬取
        logger.debug(f"JP search page fetch failed (non-critical): {e}")
        return []

    expansions = []
    # 匹配 JS 中的擴充包資料: { name: "pg", value: "954", label: "拡張パック「アビスアイ」" }
    # 也支援字母代碼如 "SV-P", "M-P"
    pattern = r'\{\s*name:\s*"pg",\s*value:\s*"([^"]+)",\s*(?:group:\s*"[^"]*",\s*)?label:\s*"([^"]+)"\s*\}'
    matches = re.findall(pattern, html)

    seen = set()
    for code, name in matches:
        if code and code not in seen and len(name) > 2:
            seen.add(code)
            expansions.append({'code': code, 'name': name, 'series': ''})

    if not expansions:
        # Fallback
        pattern2 = r'"name"\s*:\s*"pg"\s*,\s*"value"\s*:\s*"([^"]+)"\s*,\s*(?:"group"\s*:\s*"[^"]*"\s*,\s*)?"label"\s*:\s*"([^"]+)"'
        for code, name in re.findall(pattern2, html):
            if code and code not in seen and len(name) > 2:
                seen.add(code)
                expansions.append({'code': code, 'name': name, 'series': ''})

    jp_log(f"從 JP 搜尋頁找到 {len(expansions)} 個擴充包")

    if persist and not expansions:
        raise RuntimeError('No official JP pg entries')
    if persist and expansions:
        if _persist_jp_expansion_sets(expansions) != len(expansions):
            raise RuntimeError('Incomplete JP expansion persistence')

    return expansions


def _persist_jp_expansion_sets(expansions: list[dict]) -> int:
    """把 JP 擴充包列表 UPSERT 進 jp_expansion_sets 表。回傳寫入筆數。"""
    if not expansions:
        return 0
    conn = database.get_db_connection()
    if not conn:
        jp_log("JP 擴充包寫入失敗：無資料庫連線")
        return 0
    written = 0
    failed = {}
    try:
        cursor = conn.cursor()
        for idx, exp in sorted(enumerate(expansions), key=lambda pair: pair[1]['code']):
            code = str(exp.get('code') or '').strip()
            name = (exp.get('name') or '').strip()
            series = (exp.get('series') or '').strip()
            sort_order = exp.get('sort_order', idx)
            if not code:
                continue
            try:
                cursor.execute("SAVEPOINT jp_set")
                # 只在資料真正有變時刷新 last_updated，避免全部 JP 系列被標成同一時間。
                # set_code 仍係官方數字 pg（向後相容）；pg_id 明確記錄同一個值，
                # card_set_code（jp_cards slug）由 crawl_by_expansions / migration 回填，
                # 呢度唯有宣告式代碼（例如 "SV-P"、"M5"）先會直接當作 slug。
                card_set_code = (exp.get('card_set_code') or '').strip().upper()
                if not card_set_code and not code.isdigit():
                    card_set_code = code.upper()
                cursor.execute(
                    """INSERT INTO jp_expansion_sets (set_code, set_name, series, sort_order, last_updated,
                                                      pg_id, card_set_code,checked_at)
                       VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP, %s, NULLIF(%s, ''),CURRENT_TIMESTAMP)
                       ON CONFLICT (set_code) DO UPDATE
                       SET checked_at=CURRENT_TIMESTAMP,set_name = EXCLUDED.set_name,
                           series = EXCLUDED.series,
                           sort_order = EXCLUDED.sort_order,
                           pg_id = EXCLUDED.pg_id,
                           card_set_code = COALESCE(NULLIF(jp_expansion_sets.card_set_code, ''),
                                                    EXCLUDED.card_set_code),
                           last_updated = CASE
                               WHEN jp_expansion_sets.set_name IS DISTINCT FROM EXCLUDED.set_name
                                 OR jp_expansion_sets.series IS DISTINCT FROM EXCLUDED.series
                                 OR jp_expansion_sets.sort_order IS DISTINCT FROM EXCLUDED.sort_order
                               THEN CURRENT_TIMESTAMP
                               ELSE jp_expansion_sets.last_updated
                           END RETURNING set_code""",
                    (code, name, series, sort_order, code, card_set_code),
                )
                if not cursor.fetchone():
                    raise RuntimeError('No row returned')
                ledger.confirmed(cursor, 'meta', 'jp', code, exp)
                written += 1
            except Exception as e:
                failed[code] = str(e)
                jp_log(f"JP 擴充包寫入失敗 {code}: {e}")
                cursor.execute("ROLLBACK TO SAVEPOINT jp_set")
            cursor.execute("RELEASE SAVEPOINT jp_set")
        for code, error in failed.items():
            ledger.retry(cursor, 'meta', 'jp', code, error)
        ledger.observe(cursor, 'jp', expansions, str(failed) if failed else '')
        conn.commit()
    except Exception as exc:
        conn.rollback()
        ledger.failures('meta', 'jp', {e['code']: exc for e in expansions})
        raise
    finally:
        conn.close()
    if written:
        jp_log(f"已同步 {written} 個 JP 擴充包至資料庫")
    return written


def detect_new_jp_expansion_codes(max_new: int = 3) -> list[str]:
    with ledger.connection() as conn:
        cursor = conn.cursor()
        cursor.execute(build_detect_new_jp_expansions_sql(), (int(max_new),))
        return [r['set_code'] for r in cursor.fetchall()]


def build_detect_new_jp_expansions_sql():
    return ledger.due_sql('jp')


_JP_IMAGE_SET_SLUG_RE = re.compile(r"/card_images/(?:(?:large|small|middle)/)?([A-Za-z0-9][\w-]*)/\d{6}_")


def extract_set_slug_from_image_src(src: str) -> str:
    """從搜尋結果卡圖路徑拎擴充包 slug：
    /assets/images/card_images/large/M5/050220_P_TOROPIUSU.jpg → "M5"。冇就回傳 ''。
    """
    match = _JP_IMAGE_SET_SLUG_RE.search(src or "")
    if not match:
        return ""
    slug = match.group(1).upper()
    if slug in ("LARGE", "SMALL", "MIDDLE"):
        return ""
    return slug


def pick_card_set_code(slug_counts: dict) -> str:
    """取最多卡使用嘅 slug（同票時按字母排序取第一個，保證穩定）。"""
    if not slug_counts:
        return ""
    return sorted(slug_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _persist_jp_card_set_code(pg_code: str, card_set_code: str) -> bool:
    """記住 pg → jp_cards slug 對應，令之後 detect_new_jp_expansion_codes / data_health 對得上。"""
    pg_code = str(pg_code or "").strip()
    card_set_code = (card_set_code or "").strip().upper()
    if not pg_code or not card_set_code:
        return False
    conn = database.get_db_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute(
            """UPDATE jp_expansion_sets
               SET card_set_code = %s,
                   pg_id = COALESCE(NULLIF(pg_id, ''), set_code)
               WHERE COALESCE(NULLIF(pg_id, ''), set_code) = %s
                 AND (COALESCE(pg_id, '') = '' OR card_set_code IS DISTINCT FROM %s)""",
            (card_set_code, pg_code, card_set_code),
        )
        conn.commit()
        return True
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        jp_log(f"記錄 JP 系列 slug 失敗 {pg_code}→{card_set_code}: {e}")
        return False
    finally:
        conn.close()


def crawl_expansion_card_ids(expansion_code, max_pages=20, slug_counts=None, *, scan=None):
    """A 404, an unrecognised layout and repeated results are NOT end markers."""
    scan = scan or ledger.Scan('jp', expansion_code)
    start = scan.next_page
    try:
        for page in range(start, start + max_pages):
            url = (f'{JP_BASE_URL}/card-search/index.php?keyword=&se_ta=&regulation_sidebar_form=all'
                   f'&pg={expansion_code}&illust=&sm_and_keyword=true&page={page}')
            soup = _fetch(url, strict=True)
            if not soup:
                raise ValueError(f'No JP page {page}')
            area = soup.select_one('#SearchResultListArea') or soup.select_one('.SearchResultList-box')
            if not area:
                raise ValueError('Missing JP result list')
            label = _text(soup.select_one('.result-tag'))
            marker = re.search(r'(\d+)ページ中\s*(\d+)ページ目', label)
            if marker and int(marker[2]) != page:
                raise ValueError('Wrong JP result page')
            last = int(marker[1]) if marker else int(_text(soup.select_one('.AllNum')) or 0)
            ids = []
            for img in area.select('img[data-src], img[src]'):
                src = img.get('data-src') or img.get('src') or ''
                match = _JP_IMAGE_SET_SLUG_RE.search(src)
                if not match:
                    continue
                slug = extract_set_slug_from_image_src(src)
                raw = int(match[0][-7:-1])
                link = img.find_parent('a')
                detail = re.search(r'/card/(\d+)', link.get('href', '')) if link else None
                if not raw or not slug or (detail and int(detail[1]) != raw):
                    raise ValueError('Invalid JP card image identity')
                if slug_counts is not None:
                    slug_counts[slug] = slug_counts.get(slug, 0) + 1
                ids.append(raw)
            if not ids and page == 1 and not last and re.search(r'0件|該当.*(?:ない|ません)|見つかりません', soup.get_text()):
                scan.finish()
                break
            scan.add(page, ids)
            if last and page == last:
                scan.finish()
                break
        else:
            scan.state = 'truncated'
    except Exception as exc:
        scan.interrupt(exc)
    return [int(i) for i in scan.ids]


def crawl_by_expansions(expansion_codes, num_workers=30, skip_images=False, request_delay=0):
    num_workers = jobs.integer(num_workers, 'workers')
    if not expansion_codes or not 0 <= request_delay <= 30:
        raise ValueError('Invalid JP plan')
    with jp_update_lock:
        JP_UPDATE_STATE.update(running=True, progress=0, completed_tasks=0, total_tasks=0, logs=[])
    try:
        scans = []
        for code in dict.fromkeys(expansion_codes):
            jobs.checkpoint()
            scan = ledger.resume('jp', code)
            slugs = {}
            crawl_expansion_card_ids(code, slug_counts=slugs, scan=scan)
            slug = pick_card_set_code(slugs)
            if slug and scan.state == 'listed' and not _persist_jp_card_set_code(code, slug):
                scan.interrupt('Could not persist JP set slug')
            scans.append(scan)
        ids = sorted({i for scan in scans for i in scan.ids}, key=int)
        have = ledger.existing('jp', ids, folder=None if skip_images else JP_IMAGE_DIR)
        missing = [int(i) for i in ids if i not in have]
        stage = _crawl_id_list(missing, num_workers, skip_images, request_delay, nested=True) if missing else {}
        now = ledger.existing('jp', ids, folder=None if skip_images else JP_IMAGE_DIR)
        pages, states = {}, {}
        for scan in scans:
            states[scan.code] = scan.save(set(scan.ids) - now)
            if scan.state != 'listed':
                pages[scan.code] = {'page': scan.next_page, 'status': scan.state, 'error': scan.error}
        failed = sorted((set(ids) - now) | set(map(str, stage.get('failed_ids', []))))
        return jobs.result(updated=stage.get('parsed', 0), unchanged=len(have), failed=len(pages)+len(failed),
                           parsed=stage.get('parsed', 0), failed_ids=failed, failed_pages=pages, sets=states,
                           truncated=any(s.state == 'truncated' for s in scans),
                           errors=len(pages)+len(failed), pending=stage.get('pending_count', 0))
    finally:
        with jp_update_lock:
            JP_UPDATE_STATE.update(running=False, progress=100)


def _crawl_id_list(card_ids, num_workers=30, skip_images=False, request_delay=0, *, dry_run=False, nested=False, unchanged=0):
    num_workers = jobs.integer(num_workers, 'workers')
    if not 0 <= request_delay <= 30 or not card_ids:
        raise ValueError('Invalid delay or empty JP plan')
    tasks = queue.Queue()
    for key in dict.fromkeys(card_ids):
        tasks.put(key)
    total = tasks.qsize()
    with jp_update_lock:
        JP_UPDATE_STATE.update(completed_tasks=0, total_tasks=total)
        if not nested:
            JP_UPDATE_STATE.update(running=True, progress=0, logs=[])

    def worker(wid, tasks):
        failed, committed = {}, []
        with requests.Session() as session:
            while True:
                key = tasks.get(timeout=2)
                try:
                    if key is None:
                        break
                    jobs.checkpoint()
                    try:
                        card = parse_detail_page(key, session=session)
                        if not card or getattr(card, 'card_id', key) != key:
                            raise ValueError('Missing/wrong JP detail')
                        if not dry_run and not save_card_to_db(card, skip_images=skip_images):
                            raise RuntimeError('No JP commit confirmation')
                        committed.append(key)
                    except Exception as exc:
                        failed[key] = str(exc)
                        jp_log(f'JP #{key} failed: {exc}')
                    with jp_update_lock:
                        JP_UPDATE_STATE['completed_tasks'] += 1
                        JP_UPDATE_STATE['progress'] = min(99, JP_UPDATE_STATE['completed_tasks'] * 100 // total)
                    if request_delay:
                        time.sleep(request_delay)
                finally:
                    tasks.task_done()
        return failed, committed

    try:
        batches = jobs.drain(tasks, worker, num_workers)
        failed = {k: v for errors, _ in batches for k, v in errors.items()}
        committed = [k for _, keys in batches for k in keys]
        pending = []
        if not dry_run:
            ledger.failures('jp', 'range', failed)
            if committed:
                with ledger.connection() as conn:
                    cur = conn.cursor()
                    cur.execute("""SELECT entity_id FROM identity_outbox WHERE stage='jp' AND done_at IS NULL
                                   AND entity_id=ANY(%s)""", ([f'jp{k:06d}' for k in committed],))
                    pending = [row['entity_id'] for row in cur.fetchall()]
        parsed = len(committed)
        return jobs.result(updated=0 if dry_run else parsed, unchanged=parsed if dry_run else unchanged,
                           failed=len(failed), pending=len(pending), total=total, parsed=parsed,
                           errors=len(failed), failed_ids=sorted(failed), failures=failed,
                           pending_ids=pending, dry_run=dry_run, message=f'JP: {parsed}/{total}')
    finally:
        if not nested:
            with jp_update_lock:
                JP_UPDATE_STATE.update(running=False, progress=100)


def repair_ids(card_ids, num_workers=5, skip_images=True):
    return _crawl_id_list([jobs.integer(i, 'card_id', 1, 999999) for i in card_ids], num_workers, skip_images)


def detect_max_card_id(sample_step: int = 500) -> int:
    """
    二分搜尋最大有效 card ID。
    日站卡牌 ID 不是連續的，此為粗略估計。
    """
    low, high = 1, 60000
    while low < high:
        mid = (low + high) // 2
        url = JP_DETAIL_URL_TEMPLATE.format(card_id=mid)
        try:
            resp = update_http.request(url, headers=JP_HEADERS, timeout=10)
            if resp.status_code == 200 and "マンキー" not in resp.text[:200]:
                # 粗略判斷：200 OK 且有內容
                low = mid + 1
            else:
                high = mid
        except Exception:
            high = mid
        time.sleep(0.1)
    jp_log(f"估計最大 card ID: {low}")
    return low
