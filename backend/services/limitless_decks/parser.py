from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


BASE_URL = "https://limitlesstcg.com"


def absolute_url(href: str | None) -> str:
    return urljoin(BASE_URL, href or "")


def _source_id(href: str | None, prefix: str) -> str | None:
    url = urlparse(absolute_url(href))
    if url.netloc != urlparse(BASE_URL).netloc or url.scheme != 'https':
        return None
    match = re.fullmatch(prefix + r'/(jp/)?([0-9]+)/?', url.path)
    if match:
        return ('jp-' if match[1] else '') + match[2]
    return None


def tournament_id_from_url(href: str | None) -> str | None:
    return _source_id(href, '/tournaments')


def deck_id_from_url(href: str | None) -> str | None:
    return _source_id(href, '/decks/list')


def tournament_url_from_id(tournament_id: str) -> str:
    tid = str(tournament_id)
    if tid.startswith("jp-"):
        return absolute_url(f"/tournaments/jp/{tid[3:]}")
    return absolute_url(f"/tournaments/{tid}")


def deck_url_from_id(deck_id: str) -> str:
    did = str(deck_id)
    if did.startswith("jp-"):
        return absolute_url(f"/decks/list/jp/{did[3:]}")
    return absolute_url(f"/decks/list/{did}")


def _int_or_none(value) -> int | None:
    text = str(value or "")
    match = re.search(r"\d{1,3}(?:,\d{3})+|\d+", text)
    if not match:
        return None
    return int(match.group(0).replace(",", ""))


def _clean_text(value: str | None) -> str:
    return " ".join(str(value or "").split())


def _parse_date(value: str | None) -> str | None:
    value = _clean_text(value)
    if not value:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}$", value):
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return value
        except ValueError:
            return None
    value = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", value)
    for fmt in ("%d %B %Y", "%d %b %y", "%d %b %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_infobox(soup: BeautifulSoup) -> dict:
    title_el = soup.select_one(".infobox-heading")
    line_el = soup.select_one(".infobox-line")
    flag_el = title_el.select_one("img.flag[alt]") if title_el else None
    line = _clean_text(line_el.get_text(" ", strip=True) if line_el else "")
    # Never split on hyphens inside ISO dates (e.g. 2026-12-01 • 1,234 Players).
    parts = [p.strip() for p in re.split(r"\s*(?:\u2022|\u2027|\|)\s*|\s+-\s+", line) if p.strip()]
    players = None
    date_value = None
    location = flag_el.get("alt") if flag_el else None
    for part in parts:
        if re.search(r"\bplayers?\b", part, re.I):
            players = _int_or_none(part)
        elif not date_value and _parse_date(part):
            date_value = _parse_date(part)
        elif not location and not re.search(r"\b[A-Z0-9]{2,5}\s*-\s*[A-Z0-9]{2,5}\b", part):
            location = part
    return {
        "title": _clean_text(title_el.get_text(" ", strip=True) if title_el else ""),
        "date": date_value,
        "location": location,
        "players": players,
    }


def index_pagination(html: str, current_page: int) -> tuple[bool | None, int | None]:
    """Return (has_next, known_last). A redirected first page is not a short final page."""
    if not isinstance(html, (str, bytes)):
        return None, None
    soup = BeautifulSoup(html or '', 'html.parser')
    nav = soup.select_one(".pagination, nav[aria-label*='page' i]")
    if nav:
        active = nav.select_one('[aria-current="page"], .active')
        current = nav.get('data-current') or (active.get_text(strip=True) if active else None)
        if current is not None and (not current.isdecimal() or int(current) != current_page):
            raise ValueError(f'Unexpected pagination: requested page {current_page}, got {current}')
        last = nav.get('data-max')
        if last is not None:
            if not last.isdecimal() or not current_page <= int(last) <= 2147483647:
                raise ValueError(f'Invalid pagination upper bound for page {current_page}')
            return current_page < int(last), int(last)
    links = nav or soup
    if links.select_one('a[rel="next"], a.next'):
        return True, None
    nums = {int(m[1]) for link in links.select('a[href*="page="]')
            if (m := re.search(r'[?&]page=([0-9]+)', link['href']))}
    if nums or nav:
        return any(n > current_page for n in nums), None
    return None, None


def has_next_index_page(html: str, current_page: int) -> bool | None:
    return index_pagination(html, current_page)[0]


def _index_entry(row, *, jp: bool):
    link = row.select_one('a[href*="/tournaments/"]')
    tid = tournament_id_from_url(link.get('href') if link else None)
    date = _parse_date(row.get('data-date'))
    # Completed events cannot be later than today in the easternmost zone.
    latest = (datetime.now(timezone.utc) + timedelta(hours=14)).date().isoformat()
    if not tid or tid.startswith('jp-') != jp or not date or date > latest:
        raise ValueError('Invalid tournament index link, region or date')
    return tid, date


def parse_global_tournament_index(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    tournaments = []
    for row in soup.select('tr[data-date][data-name], table.completed-tournaments tr:has(td)'):
        tournament_id, date = _index_entry(row, jp=False)
        tournaments.append({
            "tournament_id": tournament_id,
            "source_region": "global",
            "title": row.get("data-name") or _clean_text(row.get_text(" ", strip=True)),
            "date": date,
            "location": row.get("data-country") or "",
            "format": row.get("data-format") or "",
            "players": _int_or_none(row.get("data-players")),
            "url": tournament_url_from_id(tournament_id),
        })
    return tournaments


def parse_jp_tournament_index(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    tournaments = []
    for row in soup.select('tr[data-date][data-shop], table.completed-tournaments tr:has(td)'):
        tournament_id, date = _index_entry(row, jp=True)
        city = row.get("data-city") or ""
        shop = row.get("data-shop") or ""
        title = f"City League {city}".strip()
        tournaments.append({
            "tournament_id": tournament_id,
            "source_region": "jp",
            "title": title,
            "date": date,
            "location": shop,
            "format": "standard-jp",
            "players": None,
            "url": tournament_url_from_id(tournament_id),
        })
    return tournaments


def parse_tournament_detail(html: str, url: str, source_region: str | None = None) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    tournament_id = tournament_id_from_url(url)
    source_region = source_region or ("jp" if str(tournament_id or "").startswith("jp-") else "global")
    info = _parse_infobox(soup)
    if soup.select_one('table.completed-tournaments'):
        raise ValueError('Received an index instead of a tournament')
    decks = []

    for row in soup.select("tr[data-rank]"):
        link = row.select_one('a[href^="/decks/list"], a[href*="/decks/list"]')
        deck_id = deck_id_from_url(link.get("href") if link else None)
        if not deck_id:
            continue
        tags = [img.get("alt") for img in row.select("img.pokemon") if img.get("alt")]
        decks.append({
            "deck_id": deck_id,
            "tournament_id": tournament_id,
            "player_name": row.get("data-name") or "",
            "placement": _int_or_none(row.get("data-rank")),
            "archetype": row.get("data-deck") or " ".join(tags),
            "title": row.get("data-deck") or "",
            "tags": tags,
            "deck_url": absolute_url(link.get("href")),
            "source_region": source_region,
        })

    if not decks:
        for row in soup.select("table.data-table tr"):
            cells = row.select("td")
            if len(cells) < 2:
                continue
            link = row.select_one('a[href*="/decks/list"]')
            deck_id = deck_id_from_url(link.get("href") if link else None)
            if not deck_id:
                continue
            tags = [img.get("alt") for img in row.select("img.pokemon") if img.get("alt")]
            player_cell = cells[1] if len(cells) > 1 else cells[0]
            player_link = player_cell.select_one("a")
            decks.append({
                "deck_id": deck_id,
                "tournament_id": tournament_id,
                "player_name": _clean_text(player_link.get_text(" ", strip=True) if player_link else player_cell.get_text(" ", strip=True)),
                "placement": _int_or_none(cells[0].get_text(" ", strip=True)),
                "archetype": " ".join(tags),
                "title": " ".join(tags),
                "tags": tags,
                "deck_url": absolute_url(link.get("href")),
                "source_region": source_region,
            })

    # Do not retire entries from a partially parsed result table.
    linked_rows = soup.select('tr:has(a[href*="/decks/list/"])')
    if len(linked_rows) != len(decks):
        raise ValueError('Unparsed tournament deck links')
    return {
        "tournament": {
            "tournament_id": tournament_id,
            "source_region": source_region,
            "title": info["title"],
            "date": info["date"],
            "location": info["location"],
            "format": None,
            "players": info["players"],
            "url": absolute_url(url),
        },
        "decks": decks,
    }


def _section_from_heading(text: str | None) -> str:
    value = _clean_text(text).split("(", 1)[0].strip().lower()
    if value.startswith("pok"):
        return "pokemon"
    if value.startswith("trainer"):
        return "trainer"
    if value.startswith("energy"):
        return "energy"
    return "unknown"


def _strip_price_from_title(text: str) -> str:
    text = re.sub(r"\s+\d[\d,]*(?:\.\d+)?(?:\$|\u20ac|\u00a3|\u00a5).*$", "", text or "")
    return _clean_text(text)


def _image_map_from_visual_cards(soup: BeautifulSoup) -> dict[tuple[str, str], str]:
    images = {}
    for img in soup.select("img.card-picture.card, img.card.card-picture"):
        parent_link = img.find_parent("a")
        href = parent_link.get("href") if parent_link else ""
        match = re.search(r"/cards/(?:jp|en)/([^/]+)/([^/?#]+)", href or "")
        if not match:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if src:
            images[(match.group(1), match.group(2))] = absolute_url(src)
    return images


def parse_decklist(html: str, language: str, mode: str) -> dict:
    if language not in ("jp", "en"):
        raise ValueError(f"Unsupported language: {language}")
    if mode not in ("normal", "bling"):
        raise ValueError(f"Unsupported mode: {mode}")

    soup = BeautifulSoup(html, "html.parser")
    selected_lang = soup.select_one('[data-query="lang"] option[selected]')
    selected_mode = soup.select_one('[data-query="mode"] option[selected]')
    if ((selected_lang and selected_lang.get('value') != language) or
            any(el['data-lang'] != language for el in soup.select('.decklist[data-lang], .decklist-card[data-lang]'))):
        raise ValueError('Decklist language mismatch')
    if selected_mode and selected_mode.get('value') not in (('regular', 'normal') if mode == 'normal' else ('bling',)):
        raise ValueError('Decklist mode mismatch')
    title_el = soup.select_one(".decklist-title")
    title = _strip_price_from_title(title_el.get_text(" ", strip=True) if title_el else "")
    image_map = _image_map_from_visual_cards(soup)
    cards = []
    line_order = 0

    for column in soup.select(".decklist-column"):
        heading = column.select_one(".decklist-column-heading")
        label = heading.get_text(' ', strip=True) if heading else ''
        section = _section_from_heading(label)
        expected = re.search(r'\(([0-9]+)\)', label)
        start = len(cards)
        links = column.select('a.card-link')
        wrappers = column.select('.decklist-card')
        if wrappers and len(wrappers) != len(links):
            raise ValueError('Incomplete decklist card links')
        for link in links:
            count_el = link.select_one(".card-count")
            name_el = link.select_one(".card-name")
            href = link.get("href") or ""
            url = urlparse(absolute_url(href))
            match = re.fullmatch(r"/cards/(jp|en)/([^/]+)/([^/]+)/?", url.path)
            if not match or url.netloc != urlparse(BASE_URL).netloc or url.scheme != 'https':
                raise ValueError('Invalid decklist card link')
            # Even an English page can contain an unreleased JP printing with
            # ?translate=en. Never publish that printing as an English one.
            if match[1] != language:
                raise ValueError(f"Decklist language mismatch: requested {language}, found /cards/{match[1]}/")
            quantity = count_el.get_text(strip=True) if count_el else ''
            if not re.fullmatch(r'[1-9][0-9]*', quantity):
                raise ValueError(f"Invalid or missing card count in {language}/{mode} decklist")
            count = int(quantity)
            card_name = _clean_text(name_el.get_text(" ", strip=True) if name_el else "")
            if not card_name:
                raise ValueError(f"Missing card name in {language}/{mode} decklist")

            set_code, set_number = match[2], match[3]
            line_order += 1
            cards.append({
                "language": language,
                "mode": mode,
                "section": section,
                "line_order": line_order,
                "count": count,
                "card_name": card_name,
                "set_code": set_code,
                "set_number": set_number,
                "limitless_card_url": absolute_url(href) if href else "",
                "limitless_image_url": image_map.get((set_code, set_number), ""),
            })

        if expected and int(expected[1]) != sum(c['count'] for c in cards[start:]):
            raise ValueError('Decklist section count mismatch')

    raw_text = build_raw_text(cards)
    raw_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest() if raw_text else ""
    return {
        "title": title,
        "language": language,
        "mode": mode,
        "cards": cards,
        "total_cards": sum(int(c["count"]) for c in cards),
        "raw_text": raw_text,
        "raw_hash": raw_hash,
    }


def build_raw_text(cards: list[dict]) -> str:
    labels = [("pokemon", "Pokemon"), ("trainer", "Trainer"), ("energy", "Energy")]
    lines = []
    for section, label in labels:
        section_cards = [c for c in cards if c.get("section") == section]
        if not section_cards:
            continue
        lines.append(f"{label}: {sum(int(c.get('count') or 0) for c in section_cards)}")
        for card in section_cards:
            lines.append(
                f"{card.get('count')} {card.get('card_name')} "
                f"{card.get('set_code')} {card.get('set_number')}".strip()
            )
    return "\n".join(lines)
