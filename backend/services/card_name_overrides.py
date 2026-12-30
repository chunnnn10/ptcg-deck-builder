"""
JP / EN → 繁體中文（TW）卡名覆寫表：單一真相源（Phase 1）。

之前 `deck_importer/card_resolver.py` 同 `limitless_decks/repository.py` 各自維護一份
JP_TW_NAME_MAP / ENERGY_NAME_MAP，而且互相打架：
    card_resolver.py : "ポケモンセンターのお姉さん" → "寶可夢中心的大姐姐"
    repository.py    : "ポケモンセンターのお姉さん" → "寶可夢中心的姐姐"
ENERGY_NAME_MAP 亦係 24 筆 vs 48 筆兩套。

現在兩邊都 import 呢個模組。

正名決定：
- 「ポケモンセンターのお姉さん / Pokémon Center Lady」繁中官方卡名為「寶可夢中心的姐姐」
  （backend/eval/fixtures/real_cards.json 快照未收錄此卡；以官方繁中卡名為準）。
  舊譯「寶可夢中心的大姐姐」保留做 alias，`tw_name_candidates()` 會一併回傳，
  令 DB 無論存邊個寫法都對得上（向後相容，唔會令既有配對斷鏈）。
"""
from __future__ import annotations

POKEMON_CENTER_LADY_TW = "寶可夢中心的姐姐"

# ── 基本能量：JP / EN / TW 各種寫法 → 繁中官名 ──
_BASIC_ENERGY_SPECS = (
    # (JP 元素字, EN 元素, TW 元素字)
    ("草", "Grass", "草"),
    ("炎", "Fire", "火"),
    ("水", "Water", "水"),
    ("雷", "Lightning", "雷"),
    ("超", "Psychic", "超"),
    ("闘", "Fighting", "鬥"),
    ("悪", "Darkness", "惡"),
    ("鋼", "Metal", "鋼"),
    ("妖", "Fairy", "妖"),
)


def _build_energy_name_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for jp, en, tw in _BASIC_ENERGY_SPECS:
        target = f"基本{tw}能量"
        for alias in (
            f"基本{jp}エネルギー",
            f"{jp}エネルギー",
            f"{en} Energy",
            f"Basic {en} Energy",
            target,
            f"{tw}能量",
        ):
            mapping.setdefault(alias, target)
    return mapping


ENERGY_NAME_MAP: dict[str, str] = _build_energy_name_map()

# ── 訓練家 / 其他卡：set code 對唔上時用嘅 JP / EN → 繁中官名 ──
TRAINER_NAME_MAP: dict[str, str] = {
    "ポケモンセンターのお姉さん": POKEMON_CENTER_LADY_TW,
    "Pokémon Center Lady": POKEMON_CENTER_LADY_TW,
    "Pokemon Center Lady": POKEMON_CENTER_LADY_TW,
    "寶可夢中心的大姐姐": POKEMON_CENTER_LADY_TW,
    POKEMON_CENTER_LADY_TW: POKEMON_CENTER_LADY_TW,
    "クラッシュハンマー": "粉碎之錘",
    "Crushing Hammer": "粉碎之錘",
    "粉碎之錘": "粉碎之錘",
    "アンフェアスタンプ": "不公印章",
    "Unfair Stamp": "不公印章",
    "不公印章": "不公印章",
    "不公平印章": "不公印章",
    "危ない廃墟": "險惡廢墟",
    "Risky Ruins": "險惡廢墟",
    "險惡廢墟": "險惡廢墟",
    "危険な廃墟": "險惡廢墟",
    "特殊レッドカード": "特殊紅牌",
    "Special Red Card": "特殊紅牌",
    "Ace Spec Red Card": "特殊紅牌",
}

# 合併表（card_resolver 舊 JP_TW_NAME_MAP 亦包含基本能量與「基本エネルギー」）
JP_TW_NAME_MAP: dict[str, str] = {
    **TRAINER_NAME_MAP,
    **{k: v for k, v in ENERGY_NAME_MAP.items() if k.endswith("エネルギー")},
    "基本エネルギー": "基本能量",
}

# 繁中正名 → 歷史／其他寫法（DB 可能存咗舊寫法，查詢時一併納入）
TW_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    POKEMON_CENTER_LADY_TW: ("寶可夢中心的大姐姐",),
    "不公印章": ("不公平印章",),
}


def lookup_tw_name(name: str | None) -> str | None:
    """JP / EN / 舊繁中寫法 → 繁中正名；查唔到回傳 None。"""
    key = str(name or "").strip()
    if not key:
        return None
    return JP_TW_NAME_MAP.get(key) or ENERGY_NAME_MAP.get(key)


def lookup_energy_name(name: str | None) -> str | None:
    key = str(name or "").strip()
    if not key:
        return None
    return ENERGY_NAME_MAP.get(key)


def tw_name_candidates(*names) -> list[str]:
    """回傳去重後嘅候選繁中名：原名、正名、以及正名嘅歷史寫法（保持次序）。"""
    out: list[str] = []

    def _add(value):
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)

    for name in names:
        _add(name)
        canonical = lookup_tw_name(name)
        _add(canonical)
        for alias in TW_NAME_ALIASES.get(canonical or str(name or "").strip(), ()):
            _add(alias)
    return out
