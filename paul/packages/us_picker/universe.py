"""Curated high-liquidity US equity universe grouped by Wall Street / hardware-AI themes.

Each theme also maps to Taiwan supply-chain concepts so the 06:30 morning US card immediately
highlights which Taiwan themes may resonate at 09:00 open.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

# Theme -> (Taiwan supply-chain hint, list of US tickers)
US_THEME_UNIVERSE: Dict[str, Tuple[str, List[str]]] = {
    "AI晶片與晶圓": (
        "台積電/CoWoS/先進封裝/ASIC",
        ["NVDA", "AVGO", "AMD", "TSM", "ARM", "MRVL", "QCOM", "INTC", "TXN", "ADI", "ON", "MCHP"],
    ),
    "AI伺服器與光通訊": (
        "AI伺服器/水冷散熱/矽光子CPO/PCB",
        ["SMCI", "DELL", "HPE", "VRT", "ANET", "COHR", "LITE", "ALAB", "CRDO", "FN", "CLS", "CIEN"],
    ),
    "半導體設備與EDA": (
        "半導體設備/檢測/矽晶圓",
        ["ASML", "AMAT", "LRCX", "KLAC", "SNPS", "CDNS", "TER", "ONTO", "ACLS", "CAMT"],
    ),
    "記憶體與儲存": (
        "記憶體/NAND控制IC/模組",
        ["MU", "WDC", "STX", "PSTG", "SNDK"],
    ),
    "電力能源與核電": (
        "重電/電網/儲能/BBU",
        ["GEV", "VST", "CEG", "NRG", "OKLO", "SMR", "ETN", "PWR", "NEE", "FSLR", "ENPH", "EOSE"],
    ),
    "大型科技權值": (
        "蘋概/雲端CSP資本支出",
        ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "ORCL", "NFLX", "IBM"],
    ),
    "AI雲端與資安軟體": (
        "資服/軟體/雲端應用",
        ["PLTR", "APP", "CRWD", "PANW", "NET", "SNOW", "DDOG", "NOW", "CRM", "MDB", "ZS", "FTNT", "AI"],
    ),
    "航太軍工與太空": (
        "低軌衛星/軍工/無人機",
        ["RKLB", "ASTS", "LMT", "RTX", "NOC", "GD", "LHX", "AVAV", "KTOS", "BA", "GE", "AXON"],
    ),
    "金融與加密算力": (
        "金融/區塊鏈概念",
        ["JPM", "GS", "MS", "COIN", "HOOD", "MSTR", "MARA", "IREN", "CORZ", "NBIS"],
    ),
    "生技與機器人": (
        "生技/醫療/機器人自動化",
        ["LLY", "NVO", "ISRG", "SYM", "TEM", "HIMS", "VKTX", "REGN"],
    ),
}


def build_us_symbol_meta(extra_symbols: List[str] | None = None) -> Dict[str, Dict[str, str]]:
    """Return {symbol: {'theme': str, 'tw_hint': str}}."""
    meta: Dict[str, Dict[str, str]] = {}
    for theme, (tw_hint, syms) in US_THEME_UNIVERSE.items():
        for s in syms:
            code = str(s).strip().upper()
            if code and code not in meta:
                meta[code] = {"theme": theme, "tw_hint": tw_hint}
    for s in extra_symbols or []:
        code = str(s).strip().upper()
        if code and code not in meta:
            meta[code] = {"theme": "自選美股", "tw_hint": "自訂追蹤"}
    return meta
