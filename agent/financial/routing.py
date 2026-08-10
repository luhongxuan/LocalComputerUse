"""金融查詢路由表：依「查詢意圖 + 市場別」決定要去哪個網站、用哪個 skill 處理。

這是設定資料，不是 agent —— Financial Data Agent 讀這張表來決定
anchor_url（固定入口，Browser Agent 直接 navigate 過去，跳過搜尋）
或 allowed_domains（開放式瀏覽，鎖定網域但不限定起點內的探索路徑，
用於 MOPS / TWSE 首頁這類「盡量撈」的查詢）。

使用者不需要指定要去哪個網站：市場別由 entity_resolver 判斷後，
這裡直接查表決定路由，Browser Agent 收到的任務永遠已經帶著目的地。

⚠️ anchor_url 標註「待確認」的欄位，是研究/推測得到、尚未實際驗證過
的網址，開始串接前務必先手動打開確認一次，不要直接信任。
"""

from dataclasses import dataclass
from enum import Enum
from typing import List, Optional, Tuple

from .market_table import MarketType


class QueryIntent(str, Enum):
    BROKER_RANKING = "broker_ranking"   # 券商買賣排名（漲停價買進排名等）
    MOPS_LOOKUP = "mops_lookup"          # 公開資訊觀測站：公司財報/公告/基本資料
    GENERAL_TWSE = "general_twse"        # 未分類的一般行情/首頁查詢


@dataclass
class RouteTarget:
    anchor_url: Optional[str] = None            # 固定入口，Browser Agent 直接 navigate 過去
    allowed_domains: Optional[List[str]] = None  # 開放式瀏覽的網域限制
    skill: Optional[str] = None                  # 對應要呼叫哪個金融 skill；None 表示走通用 Browser Agent


# (查詢意圖, 市場別) → 路由目標。市場別為 None 表示與市場別無關（MOPS / 首頁）。
_ROUTES = {
    # 來源：http://bsr.twse.com.tw/bshtm/bsMenu.aspx 是 TWSE 買賣日報表查詢系統
    # 的公開入口（透過搜尋確認，未經實際開啟驗證，建議先手動確認一次）。
    (QueryIntent.BROKER_RANKING, MarketType.TSE): RouteTarget(
        anchor_url="http://bsr.twse.com.tw/bshtm/bsMenu.aspx",
        skill="twse_broker_ranking_query",
    ),
    # ⚠️ 待確認：目前只確認了 TPEx 的資料 API（POST /www/zh-tw/afterTrading/brokerBS），
    # 沒有確認過「券商買賣證券日報表查詢系統」這個查詢頁本身的網址，
    # 這裡先留空，串接前要補上。
    (QueryIntent.BROKER_RANKING, MarketType.OTC): RouteTarget(
        anchor_url=None,  # TODO: 補上 TPEx 查詢頁實際網址
        skill="tpex_broker_ranking_query",
    ),
    (QueryIntent.MOPS_LOOKUP, None): RouteTarget(
        anchor_url="https://mops.twse.com.tw/mops/#/web/home",
        allowed_domains=["mops.twse.com.tw"],
    ),
    (QueryIntent.GENERAL_TWSE, None): RouteTarget(
        anchor_url="https://www.twse.com.tw/zh/",
        allowed_domains=["www.twse.com.tw"],
    ),
}


def resolve_route(intent: QueryIntent, market_type: Optional[MarketType] = None) -> Optional[RouteTarget]:
    """查表回傳路由目標。

    找不到明確組合時，退而嘗試「與市場別無關」的條目（None）；
    兩者都找不到就回傳 None，由呼叫端決定 fallback
    （例如退回不帶錨點的通用 Browser Agent，而不是硬湊一個網址）。
    """
    key = (intent, market_type)
    if key in _ROUTES:
        return _ROUTES[key]
    return _ROUTES.get((intent, None))
