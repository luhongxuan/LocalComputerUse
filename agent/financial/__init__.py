"""金融資料查詢子模組。

負責股票市場別判斷、券商買賣資料查詢，以及對應的資料來源路由。
與既有的 Planner / AgentLoop / SummaryGenerator 是「餵資料進去」的關係，
不是取代它們：

- entity_resolver / market_table：純 Python、不依賴瀏覽器的判斷邏輯，
  負責把使用者輸入的股票名稱或代號解析成標準化實體 + 市場別。
- routing：查表決定一個金融查詢該去哪個網站（anchor_url）、
  用哪個 skill 處理，Browser Agent 收到任務時已經知道目的地，
  不需要自己搜尋。
- twse_client / tpex_client（尚未實作，待 click_element 執行路徑
  與 captcha_solver 位置確認後動工）：負責真正取得券商買賣資料，
  取得的表格會轉成與 browser/observation_provider.py 的
  `tables`（{"rows": [[...], ...]}）相同格式，直接餵給既有的
  SummaryGenerator（agent/summary_generator.py）產生回答，
  不需要新寫排序/篩選邏輯 —— page_data_analyzer.py 的 ToolExecutor
  已經有 filter/sort/aggregate/group_by。
"""
