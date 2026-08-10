"""手動 / 排程執行：從證交所 ISIN 對照網頁下載最新上市/上櫃股票清單，
寫入本地對照表（agent/financial/market_table.py 在查詢時讀取的檔案）。

資料來源（皆為公開靜態頁面，非即時查詢系統，不需要驗證碼）：
    上市：https://isin.twse.com.tw/isin/C_public.jsp?strMode=2
    上櫃：https://isin.twse.com.tw/isin/C_public.jsp?strMode=4
    興櫃：https://isin.twse.com.tw/isin/C_public.jsp?strMode=5

用法：
    python refresh_market_table.py

需要 beautifulsoup4（requirements.txt 目前沒有，需另外安裝一次）：
    pip install beautifulsoup4

上市/上櫃是低頻變動資料，這支腳本不需要每次查詢都執行 —— 建議每天
或每週排程跑一次即可，不要放進即時查詢的 request 路徑裡。
"""

import sys

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    print("需要 beautifulsoup4，請先執行：pip install beautifulsoup4")
    sys.exit(1)

from agent.financial.market_table import MarketType, StockRecord, save_market_table

_SOURCES = {
    MarketType.TSE: "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2",
    MarketType.OTC: "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4",
    MarketType.EMERGING: "https://isin.twse.com.tw/isin/C_public.jsp?strMode=5",
}


def _fetch_one(market_type: MarketType, url: str) -> list:
    """抓取單一市場別的 ISIN 對照頁面，回傳 StockRecord 清單。

    頁面是靜態 HTML table（class="h4"），代號與名稱用全形空白（\u3000）
    合併在同一欄，格式類似「1101　台泥」，欄位順序：
    代號+名稱 | ISIN | 上市日 | 市場別 | 產業別 | CFICode | 備註
    """
    resp = requests.get(url, timeout=30)
    resp.encoding = "big5"
    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.find("table", {"class": "h4"})
    if table is None:
        print(f"[警告] {market_type.value}：找不到資料表格，頁面結構可能已變動：{url}")
        return []

    records = []
    rows = table.find_all("tr")[1:]  # 跳過表頭
    for row in rows:
        cells = row.find_all("td")
        if len(cells) < 6:
            continue
        code_name = cells[0].get_text(strip=True)
        if "\u3000" not in code_name:
            continue  # 分類標題列（例如「股票」「ETF」小節標題）沒有全形空白，跳過
        code, name = code_name.split("\u3000", 1)
        code, name = code.strip(), name.strip()
        if not code:
            continue
        records.append(StockRecord(
            code=code,
            name=name,
            market_type=market_type,
            isin=cells[1].get_text(strip=True) if len(cells) > 1 else "",
            listed_date=cells[2].get_text(strip=True) if len(cells) > 2 else "",
            industry=cells[4].get_text(strip=True) if len(cells) > 4 else "",
        ))
    return records


def main() -> None:
    all_records = []
    for market_type, url in _SOURCES.items():
        print(f"抓取 {market_type.value}：{url}")
        records = _fetch_one(market_type, url)
        print(f"  取得 {len(records)} 筆")
        all_records.extend(records)

    if not all_records:
        print("[錯誤] 沒有任何資料，不覆寫本地對照表，請檢查網路連線或頁面結構是否變動")
        sys.exit(1)

    save_market_table(all_records)
    print(f"完成，共寫入 {len(all_records)} 筆到本地對照表")


if __name__ == "__main__":
    main()
