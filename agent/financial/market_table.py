"""上市 / 上櫃股票對照表：本地查表，不即時打網站。

背景：
- 上市/上櫃是低頻變動的分類資料，不需要每次查詢都即時打 API 或網頁。
- 本模組只負責「讀取本地檔案 + 查表」；實際下載/更新表格的邏輯
  在專案根目錄的 refresh_market_table.py（獨立腳本，手動或排程執行，
  不在即時查詢路徑上）。
- 之後若要換成公司內部 API，只需要在 entity_resolver.py 替換
  market_type 的判斷來源，本檔案的 MarketTable/StockRecord 結構
  可以繼續沿用（內部 API 回傳的欄位對應過來即可）。

本地檔案格式：JSON 陣列，一筆一個物件，欄位見 StockRecord。
"""

import json
import logging
import os
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_TABLE_PATH = os.path.join("data", "stock_market_table.json")


class MarketType(str, Enum):
    TSE = "TSE"              # 上市（臺灣證券交易所）
    OTC = "OTC"               # 上櫃（證券櫃檯買賣中心）
    EMERGING = "EMERGING"     # 興櫃
    UNKNOWN = "UNKNOWN"


@dataclass
class StockRecord:
    code: str
    name: str
    market_type: MarketType
    industry: str = ""
    isin: str = ""
    listed_date: str = ""

    def to_dict(self) -> Dict[str, str]:
        d = asdict(self)
        d["market_type"] = self.market_type.value
        return d

    @staticmethod
    def from_dict(d: Dict[str, str]) -> "StockRecord":
        return StockRecord(
            code=str(d.get("code", "")).strip(),
            name=str(d.get("name", "")).strip(),
            market_type=MarketType(d.get("market_type", MarketType.UNKNOWN.value)),
            industry=str(d.get("industry", "")).strip(),
            isin=str(d.get("isin", "")).strip(),
            listed_date=str(d.get("listed_date", "")).strip(),
        )


class MarketTable:
    """本地股票對照表，載入後常駐記憶體查詢（全台上市櫃約數千筆，全載入沒有負擔）。"""

    def __init__(self, records: List[StockRecord]):
        self._records = records
        self._by_code: Dict[str, StockRecord] = {}
        self._by_name: Dict[str, StockRecord] = {}
        for r in records:
            if r.code:
                self._by_code[r.code] = r
            if r.name:
                self._by_name[r.name] = r

    def __len__(self) -> int:
        return len(self._records)

    def by_code(self, code: str) -> Optional[StockRecord]:
        return self._by_code.get(code.strip())

    def by_exact_name(self, name: str) -> Optional[StockRecord]:
        return self._by_name.get(name.strip())

    def search_name(self, query: str, limit: int = 5) -> List[StockRecord]:
        """名稱模糊比對（子字串），用於使用者輸入非精確名稱時列出候選。

        呼叫端（entity_resolver）負責決定：只有一筆命中就直接用，
        多筆命中就回傳 candidates 讓上層反問使用者 —— 這裡不做猜測。
        """
        q = query.strip()
        if not q:
            return []
        hits = [r for r in self._records if q in r.name]
        return hits[:limit]


def load_market_table(path: str = DEFAULT_TABLE_PATH) -> Tuple[bool, str, Optional[MarketTable]]:
    """讀取本地對照表檔案。回傳 (是否成功, 訊息, MarketTable 或 None)。

    找不到檔案時不拋例外 —— 呼叫端要能明確處理「本地表不存在」這個狀態，
    而不是讓整個查詢流程當掉（呼應 schemas.py validate_* 的 Tuple 回傳慣例）。
    """
    if not os.path.exists(path):
        return False, f"找不到本地股票對照表：{path}，請先執行 refresh_market_table.py", None

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"讀取本地股票對照表失敗：{exc}", None

    records = [StockRecord.from_dict(d) for d in raw]
    table = MarketTable(records)
    logger.info("[MarketTable] 載入 %d 筆股票資料（%s）", len(table), path)
    return True, "ok", table


def save_market_table(records: List[StockRecord], path: str = DEFAULT_TABLE_PATH) -> None:
    """寫入本地對照表檔案（給 refresh_market_table.py 呼叫，不在查詢路徑上使用）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in records], f, ensure_ascii=False, indent=2)
