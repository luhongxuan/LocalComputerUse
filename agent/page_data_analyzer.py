"""PageDataAnalyzer — 頁面資料識別與工具執行。

職責：
  1. 分析頁面資料的結構（有無表格、隱含結構、分頁等）
  2. 提供工具集供模型呼叫
  3. 執行模型決定的工具序列，回傳處理後的結果
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 資料結構
# ---------------------------------------------------------------------------

@dataclass
class StructuredTable:
    """統一的結構化表格，不論原始來源是 <table> 還是解析自純文字。"""
    headers: List[str]
    rows: List[List[str]]
    source: str = "table"   # "table" | "text_parsed"
    table_index: int = 0

    def to_dict_rows(self) -> List[Dict[str, str]]:
        """把每行轉成 {header: value} 的 dict。"""
        return [
            {self.headers[i]: row[i] if i < len(row) else ""
             for i in range(len(self.headers))}
            for row in self.rows
        ]


@dataclass
class PageDataOverview:
    """模型看到的資料概要，不含原始資料本身。"""
    tables: List[Dict]          # [{index, headers, row_count, sample_rows(前3行)}]
    text_blocks: List[str]      # 頁面文字切成段落，每段前100字
    has_pagination: bool        # 是否有分頁
    total_text_length: int      # 原始文字總長度


@dataclass
class ToolResult:
    """工具執行結果。"""
    tool: str
    args: Dict
    ok: bool
    data: Any           # 執行結果（通常是 List[Dict] 或 str）
    error: str = ""


# ---------------------------------------------------------------------------
# 資料識別輔助函式
# ---------------------------------------------------------------------------

def _table_content_hash(rows: List[List[str]]) -> str:
    """用表格內容產生 hash，用於去重。"""
    import hashlib
    return hashlib.md5(str(rows).encode()).hexdigest()


def _is_key_value_table(rows: List[List[str]]) -> bool:
    """判斷是否為 key-value 型表格（每行欄位數不一致）。"""
    if len(rows) < 1:
        return False
    col_counts = [len(row) for row in rows]
    return len(set(col_counts)) > 1


def _parse_key_value_table(rows: List[List[str]]) -> Dict[str, str]:
    """把 key-value 型表格轉成 dict，每兩個 cell 一組。"""
    result = {}
    for row in rows:
        for i in range(0, len(row) - 1, 2):
            key = row[i].strip()
            val = row[i + 1].strip()
            if key:
                result[key] = val
    return result


def _normalize_headers(headers: List[str]) -> tuple:
    """normalize headers 用於合併比對。"""
    return tuple(h.strip().replace(" ", "") for h in headers)


def _merge_same_structure_tables(tables: List[StructuredTable]) -> List[StructuredTable]:
    """合併 headers 相同的表格（處理分頁資料）。"""
    merged: Dict[tuple, StructuredTable] = {}
    for table in tables:
        key = _normalize_headers(table.headers)
        if key in merged:
            merged[key].rows.extend(table.rows)
        else:
            merged[key] = table
    return list(merged.values())


# ---------------------------------------------------------------------------
# 資料識別
# ---------------------------------------------------------------------------

def analyze_page_data(
    text: str,
    tables: List[Dict],
) -> Tuple[List[StructuredTable], List[Dict[str, str]], PageDataOverview]:
    """分析頁面資料，回傳：
    - structured_tables：一般資料表格（已去重、合併）
    - kv_tables：key-value 型表格（已轉成 dict，例如摘要資訊）
    - overview：資料概要
    """
    raw_tables: List[StructuredTable] = []
    kv_tables: List[Dict[str, str]] = []
    seen_hashes: set = set()

    for t in tables:
        rows = t.get("rows", [])
        if len(rows) < 1:
            continue

        # 1. 識別 key-value 型表格（每行欄位數不一致）
        if _is_key_value_table(rows):
            kv = _parse_key_value_table(rows)
            kv_hash = str(sorted(kv.items()))
            if kv_hash not in seen_hashes:
                seen_hashes.add(kv_hash)
                kv_tables.append(kv)
            continue

        # 2. 一般資料表格：至少 2 行、2 欄
        if len(rows) < 2 or len(rows[0]) < 2:
            continue

        headers = [str(c).strip() for c in rows[0]]
        data_rows = [[str(c).strip() for c in row] for row in rows[1:]]

        # 3. 內容去重
        content_hash = _table_content_hash(data_rows)
        if content_hash in seen_hashes:
            continue
        seen_hashes.add(content_hash)

        raw_tables.append(StructuredTable(
            headers=headers,
            rows=data_rows,
            source="table",
            table_index=t.get("table_index", 0),
        ))

    # 4. 合併 headers 相同的表格（分頁資料）
    structured_tables = _merge_same_structure_tables(raw_tables)

    # 5. 如果沒有任何結構化表格，嘗試從純文字解析
    if not structured_tables and text:
        parsed = _try_parse_text_structure(text)
        if parsed:
            structured_tables.append(parsed)

    # 6. 分頁偵測
    PAGINATION_KEYWORDS = ["下一頁", "next", "›", "»", "第.*頁"]
    has_pagination = any(
        re.search(kw, text, re.IGNORECASE)
        for kw in PAGINATION_KEYWORDS
    )

    # 7. 文字切成段落
    text_blocks = [
        block.strip()[:100]
        for block in re.split(r'\n{2,}', text)
        if block.strip()
    ][:10]

    # 8. 建立資料概要（包含一般表格和 kv 表格）
    overview = PageDataOverview(
        tables=[
            {
                "index": i,
                "headers": t.headers,
                "row_count": len(t.rows),
                "sample_rows": t.rows[:3],
                "kv_data": None,
            }
            for i, t in enumerate(structured_tables)
        ] + [
            {
                "index": len(structured_tables) + i,
                "headers": list(kv.keys()),
                "row_count": 1,
                "sample_rows": [],
                "kv_data": kv,
            }
            for i, kv in enumerate(kv_tables)
        ],
        text_blocks=text_blocks,
        has_pagination=has_pagination,
        total_text_length=len(text),
    )

    return structured_tables, kv_tables, overview


def _try_parse_text_structure(text: str) -> Optional[StructuredTable]:
    """嘗試把有隱含結構的純文字解析成表格。
    
    例如每行格式相似、有數字規律的文字。
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 3:
        return None

    # 找出分隔符號（tab、多空格、｜）
    delimiters = ["\t", "  ", "｜", "|"]
    best_delimiter = None
    best_col_count = 0

    for delim in delimiters:
        col_counts = [len(re.split(re.escape(delim) + r'+', l)) for l in lines[:10]]
        # 大多數行的欄位數一致才算有結構
        most_common = max(set(col_counts), key=col_counts.count)
        if most_common >= 2 and col_counts.count(most_common) >= len(lines[:10]) * 0.6:
            if most_common > best_col_count:
                best_col_count = most_common
                best_delimiter = delim

    if best_delimiter is None:
        return None

    split_pattern = re.escape(best_delimiter) + r'+'
    all_rows = [re.split(split_pattern, l) for l in lines]
    # 過濾欄位數不符的行
    all_rows = [r for r in all_rows if len(r) == best_col_count]

    if len(all_rows) < 2:
        return None

    # 第一行當 header
    headers = [c.strip() for c in all_rows[0]]
    data_rows = [[c.strip() for c in row] for row in all_rows[1:]]

    logger.info("[PageDataAnalyzer] 從純文字解析出 %d 行 %d 欄的隱含表格", len(data_rows), len(headers))
    return StructuredTable(
        headers=headers,
        rows=data_rows,
        source="text_parsed",
    )


# ---------------------------------------------------------------------------
# 工具執行
# ---------------------------------------------------------------------------

class ToolExecutor:
    """執行模型決定的工具序列。"""

    def __init__(
        self,
        tables: List[StructuredTable],
        text: str,
        kv_tables: Optional[List[Dict[str, str]]] = None,
    ):
        self.tables = tables
        self.text = text
        self.kv_tables: List[Dict[str, str]] = kv_tables or []
        # 工作用的資料（list of dict，不依賴 pandas）
        self._working_data: Dict[int, List[Dict[str, str]]] = {
            i: t.to_dict_rows() for i, t in enumerate(tables)
        }

    def execute_sequence(self, tool_calls: List[Dict]) -> List[ToolResult]:
        """依序執行工具呼叫，回傳每步的結果。"""
        results = []
        for call in tool_calls:
            tool = call.get("tool", "")
            args = call.get("args", {})
            result = self._execute_one(tool, args)
            results.append(result)
            if not result.ok:
                logger.warning("[ToolExecutor] 工具 %s 執行失敗: %s", tool, result.error)
                break
        return results

    def _execute_one(self, tool: str, args: Dict) -> ToolResult:
        handlers = {
            "filter": self._filter,
            "sort": self._sort,
            "limit": self._limit,
            "aggregate": self._aggregate,
            "group_by": self._group_by,
            "search_text": self._search_text,
            "extract_numbers": self._extract_numbers,
            "get_data_overview": self._get_data_overview,
            "parse_text_to_table": self._parse_text_to_table,
            "get_kv": self._get_kv,
        }
        handler = handlers.get(tool)
        if handler is None:
            return ToolResult(tool=tool, args=args, ok=False, data=None,
                              error=f"未知工具：{tool}")
        try:
            data = handler(**args)
            return ToolResult(tool=tool, args=args, ok=True, data=data)
        except Exception as exc:
            return ToolResult(tool=tool, args=args, ok=False, data=None, error=str(exc))

    def _get_table(self, table_index: int) -> List[Dict[str, str]]:
        if table_index not in self._working_data:
            raise ValueError(f"表格索引 {table_index} 不存在")
        return self._working_data[table_index]

    def _to_number(self, value: str) -> float:
        """把帶逗號或單位的數字字串轉成 float。"""
        cleaned = re.sub(r'[,，\s]', '', str(value))
        cleaned = re.sub(r'[^\d.\-]', '', cleaned)
        return float(cleaned) if cleaned else 0.0

    # ---- 表格工具 ----

    def _filter(self, table_index: int, column: str, operator: str, value: Any) -> List[Dict]:
        rows = self._get_table(table_index)
        if not rows:
            return []

        # 支援 "max" / "min" 作為特殊值
        if value == "max":
            value = max(self._to_number(r.get(column, "0")) for r in rows)
            operator = "=="
        elif value == "min":
            value = min(self._to_number(r.get(column, "0")) for r in rows)
            operator = "=="

        ops = {
            "==": lambda a, b: a == b,
            "!=": lambda a, b: a != b,
            ">":  lambda a, b: a > b,
            ">=": lambda a, b: a >= b,
            "<":  lambda a, b: a < b,
            "<=": lambda a, b: a <= b,
            "contains": lambda a, b: str(b).lower() in str(a).lower(),
        }
        op_fn = ops.get(operator)
        if op_fn is None:
            raise ValueError(f"不支援的運算子：{operator}")

        filtered = []
        for row in rows:
            cell = row.get(column, "")
            try:
                cell_val = self._to_number(cell)
                cmp_val = float(value) if not isinstance(value, str) else self._to_number(str(value))
                if op_fn(cell_val, cmp_val):
                    filtered.append(row)
            except (ValueError, TypeError):
                if op_fn(str(cell).lower(), str(value).lower()):
                    filtered.append(row)

        # 更新 working data
        self._working_data[table_index] = filtered
        return filtered

    def _sort(self, table_index: int, column: str, order: str = "desc") -> List[Dict]:
        rows = self._get_table(table_index)
        reverse = order.lower() == "desc"
        try:
            sorted_rows = sorted(rows, key=lambda r: self._to_number(r.get(column, "0")), reverse=reverse)
        except Exception:
            sorted_rows = sorted(rows, key=lambda r: str(r.get(column, "")), reverse=reverse)
        self._working_data[table_index] = sorted_rows
        return sorted_rows

    def _limit(self, table_index: int, n: int) -> List[Dict]:
        rows = self._get_table(table_index)
        limited = rows[:n]
        self._working_data[table_index] = limited
        return limited

    def _aggregate(self, table_index: int, column: str, operation: str) -> Dict:
        rows = self._get_table(table_index)
        values = []
        for r in rows:
            try:
                values.append(self._to_number(r.get(column, "0")))
            except Exception:
                pass
        if not values:
            return {"operation": operation, "column": column, "result": None}

        ops = {
            "sum": sum,
            "max": max,
            "min": min,
            "avg": lambda v: sum(v) / len(v),
            "count": len,
        }
        fn = ops.get(operation.lower())
        if fn is None:
            raise ValueError(f"不支援的聚合操作：{operation}")

        result = fn(values) if operation != "count" else fn(values)
        return {"operation": operation, "column": column, "result": result}

    def _group_by(self, table_index: int, group_col: str, agg_col: str, operation: str) -> List[Dict]:
        rows = self._get_table(table_index)
        groups: Dict[str, List[float]] = {}
        for r in rows:
            key = str(r.get(group_col, ""))
            try:
                val = self._to_number(r.get(agg_col, "0"))
                groups.setdefault(key, []).append(val)
            except Exception:
                pass

        ops = {
            "sum": sum,
            "max": max,
            "min": min,
            "avg": lambda v: sum(v) / len(v),
            "count": len,
        }
        fn = ops.get(operation.lower())
        if fn is None:
            raise ValueError(f"不支援的聚合操作：{operation}")

        result = [
            {group_col: k, f"{operation}_{agg_col}": fn(v)}
            for k, v in groups.items()
        ]
        self._working_data[table_index] = result
        return result

    # ---- 文字工具 ----

    def _search_text(self, keyword: str, context_chars: int = 100) -> List[str]:
        """在頁面文字裡找關鍵字，回傳關鍵字前後的文字片段。"""
        results = []
        text = self.text
        pattern = re.compile(re.escape(keyword), re.IGNORECASE)
        for m in pattern.finditer(text):
            start = max(0, m.start() - context_chars)
            end = min(len(text), m.end() + context_chars)
            results.append(text[start:end].strip())
        return results[:10]  # 最多 10 筆

    def _extract_numbers(self, pattern: str = "") -> List[Dict]:
        """從頁面文字裡抽取數字，可指定 regex pattern。"""
        search_pattern = pattern or r'\d[\d,，.]*'
        matches = re.findall(search_pattern, self.text)
        return [{"value": m, "numeric": self._to_number(m)} for m in matches[:50]]

    def _parse_text_to_table(self, table_index: int = 0) -> List[Dict]:
        """嘗試把純文字解析成結構化表格（已在 analyze_page_data 做過，這裡是補充呼叫）。"""
        parsed = _try_parse_text_structure(self.text)
        if parsed is None:
            return []
        rows = parsed.to_dict_rows()
        self._working_data[table_index] = rows
        return rows

    def _get_kv(self, index: int = 0) -> Dict[str, str]:
        """取得 key-value 型摘要資料（例如交易日期、收盤價等）。"""
        if index >= len(self.kv_tables):
            raise ValueError(f"kv 資料索引 {index} 不存在，共有 {len(self.kv_tables)} 筆")
        return self.kv_tables[index]

    def _get_data_overview(self) -> Dict:
        """回傳資料概要，讓模型看完再決定下一步。"""
        return {
            "tables": [
                {
                    "index": i,
                    "headers": self.tables[i].headers if i < len(self.tables) else [],
                    "row_count": len(rows),
                    "sample": rows[:3],
                }
                for i, rows in self._working_data.items()
            ],
            "text_length": len(self.text),
            "text_preview": self.text[:300],
        }


# ---------------------------------------------------------------------------
# 格式化工具結果供模型使用
# ---------------------------------------------------------------------------

def format_tool_results(results: List[ToolResult]) -> str:
    """把工具執行結果格式化成模型可讀的文字。"""
    lines = []
    for r in results:
        if not r.ok:
            lines.append(f"[{r.tool}] 失敗：{r.error}")
            continue
        if isinstance(r.data, list):
            lines.append(f"[{r.tool}] 結果（{len(r.data)} 筆）：")
            for row in r.data[:20]:  # 最多顯示 20 筆
                lines.append(f"  {row}")
        elif isinstance(r.data, dict):
            lines.append(f"[{r.tool}] 結果：{r.data}")
        else:
            lines.append(f"[{r.tool}] 結果：{r.data}")
    return "\n".join(lines)


def format_overview_for_model(overview: PageDataOverview) -> str:
    """把資料概要格式化成模型可讀的文字。"""
    lines = []
    if overview.tables:
        data_tables = [t for t in overview.tables if not t.get("kv_data")]
        kv_items = [t for t in overview.tables if t.get("kv_data")]

        if kv_items:
            lines.append("摘要資訊（可用 get_kv 工具取得）：")
            for t in kv_items:
                lines.append(f"  區塊 {t['index']}：")
                for k, v in t["kv_data"].items():
                    lines.append(f"    {k}：{v}")

        if data_tables:
            lines.append(f"\n資料表格（共 {len(data_tables)} 張）：")
            for t in data_tables:
                lines.append(
                    f"  表格 {t['index']}：欄位={t['headers']}，共 {t['row_count']} 筆"
                )
                if t.get("sample_rows"):
                    lines.append(f"  前幾筆：{t['sample_rows'][:2]}")
    else:
        lines.append("頁面無結構化資料。")

    if overview.text_blocks:
        lines.append(f"\n頁面文字（共 {overview.total_text_length} 字）：")
        for block in overview.text_blocks[:3]:
            lines.append(f"  {block}")

    if overview.has_pagination:
        lines.append("\n⚠ 偵測到分頁，資料可能不完整。")

    return "\n".join(lines)
