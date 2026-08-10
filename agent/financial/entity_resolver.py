"""stock_entity_resolver：把使用者輸入的股票名稱或代號解析成標準化實體。

設計原則：
- 市場別判斷來源（目前是本地對照表）與比對邏輯分開：之後要換成公司
  內部 API，只需要替換 build_default_resolver() 怎麼取得 MarketTable，
  StockEntityResolver.resolve() 完全不用改。
- 這裡不做任何「猜測」：找不到、或多個候選同時符合時，一律回傳
  candidates，由上層（Financial Data Agent）決定要不要反問使用者，
  不在這一層硬選一個 —— 呼應先前討論：LLM 猜測只能當最後備援，
  不能是主判斷。
"""

import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .market_table import MarketTable, StockRecord, load_market_table

logger = logging.getLogger(__name__)


@dataclass
class EntityResolution:
    query: str
    matched: Optional[StockRecord] = None       # 唯一且高信心命中時才有值
    candidates: List[StockRecord] = field(default_factory=list)  # 命中多筆時使用
    confidence: float = 0.0
    source: str = "local_table"                  # 之後接內部 API 時改成 "internal_api"
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.matched is not None

    @property
    def needs_disambiguation(self) -> bool:
        return self.matched is None and len(self.candidates) > 0


class StockEntityResolver:
    """代號/名稱 → 標準化股票實體。目前唯一實作：本地對照表。"""

    def __init__(self, table: MarketTable):
        self.table = table

    def resolve(self, query: str) -> EntityResolution:
        q = query.strip()
        if not q:
            return EntityResolution(query=query, error="查詢字串為空")

        # 1. 純數字 → 視為股票代號，精確比對
        if q.isdigit():
            record = self.table.by_code(q)
            if record:
                return EntityResolution(query=query, matched=record, confidence=1.0)
            return EntityResolution(query=query, error=f"找不到股票代號 {q}")

        # 2. 名稱精確比對
        record = self.table.by_exact_name(q)
        if record:
            return EntityResolution(query=query, matched=record, confidence=1.0)

        # 3. 名稱模糊比對（子字串）：只有一筆才視為高信心命中，多筆一律交給上層反問
        candidates = self.table.search_name(q, limit=5)
        if len(candidates) == 1:
            return EntityResolution(query=query, matched=candidates[0], confidence=0.8)
        if len(candidates) > 1:
            return EntityResolution(query=query, candidates=candidates, confidence=0.0)

        return EntityResolution(query=query, error=f"找不到符合「{q}」的股票")


def build_default_resolver() -> Tuple[bool, str, Optional[StockEntityResolver]]:
    """建立預設 resolver（讀本地對照表）。回傳 (是否成功, 訊息, resolver 或 None)。"""
    ok, msg, table = load_market_table()
    if not ok:
        return False, msg, None
    return True, "ok", StockEntityResolver(table)
