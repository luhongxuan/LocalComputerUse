"""Browser Observation Provider

負責透過 WebSocket bridge 向 Extension 取得頁面觀察資料。

BrowserBridgeManager  — 管理 WebSocket 連線、收發命令。
BrowserObservationProvider — 發出 get_page_observation 命令，
                             將 Extension 回傳的原始資料正規化成
                             統一的 BrowserObservation schema。

設計原則：
- Python 後端不直接依賴 JS 內部 DOM 實作，只依賴統一的 observation schema。
- 每個命令都有 command_id，response 以 command_id 對應，避免混包。
- timeout 可設定；連線中斷時回傳明確的錯誤資訊，不讓 agent loop crash。
"""

import asyncio
import base64
import io
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from fastapi import WebSocket
from PIL import Image

import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Schema: 對外統一輸出的 BrowserObservation
# ---------------------------------------------------------------------------

@dataclass
class ElementBounds:
    x: float
    y: float
    width: float
    height: float


@dataclass
class InteractiveElement:
    element_id: str
    tag: str
    role: str
    text: str
    label: str
    aria_label: str
    placeholder: str
    title: str
    bounds: ElementBounds
    visible: bool
    enabled: bool
    clickable: bool
    inputtable: bool
    nearby_text: str
    focused: bool = False          # 第一版由 Extension 判斷，可後續補強
    occluded: bool = False
    value: str = ""                  # input/textarea 目前填入的值
    checked: Optional[bool] = None   # checkbox/radio 勾選狀態，None 表示不適用


@dataclass
class PageElements:
    """可互動元件資料（SubPlanner / Executor / Verifier 用）。"""
    page_url: str
    page_title: str
    viewport_width: int
    viewport_height: int
    elements: List[InteractiveElement]
    raw_elements_count: int
    timestamp: float = field(default_factory=time.time)
    error: Optional[str] = None


@dataclass
class PageText:
    """頁面完整文字與表格（Planner / SubPlanner Verifier / Summary 用）。"""
    text: str
    tables: List[Dict]
    url: str
    title: str
    #timestamp: float = field(default_factory=time.time)
    error: Optional[str] = None


@dataclass
class PageScreenshot:
    """頁面截圖（Executor / Verifier 用）。"""
    screenshot_base64: str
    screenshot_path: str
    screenshot_width: int
    screenshot_height: int
    device_scale_factor: float
    timestamp: float = field(default_factory=time.time)
    error: Optional[str] = None


# 向下相容的別名，之後移除
BrowserObservation = PageElements


def _parse_elements(raw: Dict[str, Any]) -> PageElements:
    """將 Extension 回傳的原始 JSON 解析成 PageElements。"""
    page = raw.get("page", {})
    viewport = raw.get("viewport", {})
    elements_raw: List[Dict] = raw.get("elements", [])

    elements: List[InteractiveElement] = []
    for el in elements_raw:
        bounds_raw = el.get("bounds", {})
        bounds = ElementBounds(
            x=float(bounds_raw.get("x", 0)),
            y=float(bounds_raw.get("y", 0)),
            width=float(bounds_raw.get("width", 0)),
            height=float(bounds_raw.get("height", 0)),
        )
        checked_raw = el.get("checked")
        elements.append(InteractiveElement(
            element_id=str(el.get("element_id", "")),
            tag=str(el.get("tag", "")),
            role=str(el.get("role", "")),
            text=str(el.get("text", ""))[:120],
            label=str(el.get("label", "")),
            aria_label=str(el.get("aria_label", "")),
            placeholder=str(el.get("placeholder", "")),
            title=str(el.get("title", "")),
            bounds=bounds,
            visible=bool(el.get("visible", True)),
            enabled=bool(el.get("enabled", True)),
            clickable=bool(el.get("clickable", False)),
            inputtable=bool(el.get("inputtable", False)),
            nearby_text=str(el.get("nearby_text", ""))[:80],
            occluded=bool(el.get("occluded", False)),
            value=str(el.get("value", ""))[:120],
            checked=bool(checked_raw) if checked_raw is not None else None,
        ))

    return PageElements(
        page_url=str(page.get("url", "")),
        page_title=str(page.get("title", "")),
        viewport_width=int(viewport.get("width", 0)),
        viewport_height=int(viewport.get("height", 0)),
        elements=elements,
        raw_elements_count=int(raw.get("raw_elements_count", len(elements_raw))),
    )


def _parse_screenshot(raw: Dict[str, Any], screenshot_dir: str) -> PageScreenshot:
    """將 Extension 回傳的截圖資料解析成 PageScreenshot。"""
    screenshot_b64_original: str = raw.get("screenshot_base64", "")
    screenshot_path = ""
    screenshot_b64_model = ""
    screenshot_width = 0
    screenshot_height = 0
    device_scale_factor = 1.0

    if screenshot_b64_original:
        try:
            img = Image.open(io.BytesIO(base64.b64decode(screenshot_b64_original))).convert("RGB")
            if img.width > config.MODEL_MAX_WIDTH:
                scale = config.MODEL_MAX_WIDTH / float(img.width)
                img_model = img.resize(
                    (config.MODEL_MAX_WIDTH, int(round(img.height * scale)))
                )
            else:
                img_model = img
            screenshot_width, screenshot_height = img_model.size
            os.makedirs(screenshot_dir, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            screenshot_path = os.path.join(screenshot_dir, f"browser_{ts}.png")
            buf = io.BytesIO()
            img_model.save(buf, format="PNG")
            screenshot_b64_model = base64.b64encode(buf.getvalue()).decode("utf-8")
        except Exception as exc:
            logger.warning("截圖處理失敗: %s", exc)

    return PageScreenshot(
        screenshot_base64=screenshot_b64_model,
        screenshot_path=screenshot_path,
        screenshot_width=screenshot_width,
        screenshot_height=screenshot_height,
        device_scale_factor=device_scale_factor,
    )


def _parse_text(raw: Dict[str, Any]) -> PageText:
    """將 Extension 回傳的文字資料解析成 PageText。"""
    return PageText(
        text=str(raw.get("text", "")),
        tables=raw.get("tables", []),
        url=str(raw.get("url", "")),
        title=str(raw.get("title", "")),
    )


# 向下相容
def _parse_observation(raw: Dict[str, Any], screenshot_dir: str) -> PageElements:
    return _parse_elements(raw)


# ---------------------------------------------------------------------------
# BrowserBridgeManager — WebSocket 連線管理與命令收發
# ---------------------------------------------------------------------------

class BrowserBridgeManager:
    """管理來自 Extension 的 WebSocket 連線。

    同一時間只允許一條連線（Extension 只會開一個 side panel）。
    命令以 command_id (UUID) 對應回覆，避免非同步混包。
    """

    def __init__(self):
        self._websocket: Optional[WebSocket] = None
        self._pending: Dict[str, asyncio.Future] = {}   # command_id → Future
        self._lock = asyncio.Lock()
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected and self._websocket is not None

    async def accept(self, websocket: WebSocket) -> None:
        """由 FastAPI WebSocket route 呼叫，接受 Extension 連線。"""
        await websocket.accept()
        async with self._lock:
            self._websocket = websocket
            self._connected = True
        logger.info("[Bridge] Extension 已連線")
        try:
            await self._receive_loop()
        finally:
            async with self._lock:
                self._connected = False
                self._websocket = None
            # 讓所有等待中的 Future 失敗，避免 agent loop 永久阻塞
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("Extension WebSocket 連線中斷"))
            self._pending.clear()
            logger.info("[Bridge] Extension 連線中斷")

    async def _receive_loop(self) -> None:
        """持續接收來自 Extension 的訊息，將回覆分發給對應的 Future。"""
        ws = self._websocket
        while True:
            try:
                text = await ws.receive_text()
            except Exception:
                break
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                logger.warning("[Bridge] 收到非 JSON 訊息: %s", text[:200])
                continue
            command_id = msg.get("command_id")
            if command_id and command_id in self._pending:
                fut = self._pending.pop(command_id)
                if not fut.done():
                    if msg.get("error"):
                        fut.set_exception(RuntimeError(msg["error"]))
                    else:
                        fut.set_result(msg.get("result", {}))
            else:
                logger.debug("[Bridge] 收到未對應訊息 command_id=%s", command_id)

    async def send_command(
        self,
        command_type: str,
        params: Optional[Dict[str, Any]] = None,
        timeout_sec: float = config.WS_COMMAND_TIMEOUT_SEC,
    ) -> Dict[str, Any]:
        """送出命令並等待 Extension 回傳 result。

        回傳 result dict；若連線不存在或逾時則拋出例外。
        """
        if not self.is_connected or self._websocket is None:
            raise ConnectionError("Extension WebSocket 尚未連線，請先開啟 Extension 側邊欄")

        command_id = uuid.uuid4().hex
        loop = asyncio.get_event_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[command_id] = fut

        payload = json.dumps({
            "command_id": command_id,
            "command_type": command_type,
            "params": params or {},
        })
        t_send = time.time()
        try:
            await self._websocket.send_text(payload)
            result = await asyncio.wait_for(fut, timeout=timeout_sec)
        except asyncio.TimeoutError:
            self._pending.pop(command_id, None)
            raise TimeoutError(
                f"[Bridge] command={command_type} command_id={command_id} "
                f"逾時 {timeout_sec}s"
            )
        except Exception:
            self._pending.pop(command_id, None)
            raise

        elapsed_ms = int((time.time() - t_send) * 1000)
        logger.debug(
            "[Bridge] command=%s command_id=%s elapsed=%dms",
            command_type, command_id, elapsed_ms,
        )
        return result


# ---------------------------------------------------------------------------
# BrowserObservationProvider — 高層封裝，取得 BrowserObservation
# ---------------------------------------------------------------------------

class BrowserObservationProvider:
    """發出 get_page_observation 命令，取得並正規化頁面觀察資料。"""

    def __init__(self, bridge: BrowserBridgeManager, screenshot_dir: str = config.SCREENSHOT_DIR):
        self.bridge = bridge
        self.screenshot_dir = screenshot_dir

    async def get_page_text(self) -> PageText:
        """取得頁面完整文字與表格（Planner / SubPlanner Verifier / Summary 用）。"""
        if not self.bridge.is_connected:
            return PageText(text="", tables=[], url="", title="",
                            error="Extension WebSocket 尚未連線")
        try:
            raw = await self.bridge.send_command("get_page_text")
            return _parse_text(raw)
        except Exception as exc:
            logger.error("[PageText] 失敗: %s", exc)
            return PageText(text="", tables=[], url="", title="", error=str(exc))

    async def get_page_elements(self) -> PageElements:
        """取得可互動元件，不含截圖（SubPlanner 用）。"""
        if not self.bridge.is_connected:
            return PageElements(page_url="", page_title="",
                                viewport_width=0, viewport_height=0,
                                elements=[], raw_elements_count=0,
                                error="Extension WebSocket 尚未連線")
        try:
            raw = await self.bridge.send_command("get_page_elements")
            result = _parse_elements(raw)
            logger.info("[PageElements] url=%s elements=%d", result.page_url, len(result.elements))
            return result
        except Exception as exc:
            logger.error("[PageElements] 失敗: %s", exc)
            return PageElements(page_url="", page_title="",
                                viewport_width=0, viewport_height=0,
                                elements=[], raw_elements_count=0,
                                error=str(exc))

    async def get_page_screenshot(self) -> PageScreenshot:
        """取得頁面截圖（Executor / Verifier 用）。"""
        if not self.bridge.is_connected:
            return PageScreenshot(screenshot_base64="", screenshot_path="",
                                  screenshot_width=0, screenshot_height=0,
                                  device_scale_factor=1.0,
                                  error="Extension WebSocket 尚未連線")
        try:
            raw = await self.bridge.send_command("get_page_screenshot")
            return _parse_screenshot(raw, self.screenshot_dir)
        except Exception as exc:
            logger.error("[PageScreenshot] 失敗: %s", exc)
            return PageScreenshot(screenshot_base64="", screenshot_path="",
                                  screenshot_width=0, screenshot_height=0,
                                  device_scale_factor=1.0, error=str(exc))

    async def get_observation(self) -> PageElements:
        """取得可互動元件 + 截圖（Executor / Verifier 用），並行抓取。"""
        if not self.bridge.is_connected:
            return PageElements(page_url="", page_title="",
                                viewport_width=0, viewport_height=0,
                                elements=[], raw_elements_count=0,
                                error="Extension WebSocket 尚未連線")
        try:
            raw = await self.bridge.send_command("get_page_observation")
            elements = _parse_elements(raw)
            screenshot = _parse_screenshot(raw, self.screenshot_dir)
            logger.info("[Observation] url=%s elements=%d", elements.page_url, len(elements.elements))
            # 把截圖資料附掛到 elements 上方便 agent_loop 取用
            elements._screenshot = screenshot
            return elements
        except Exception as exc:
            logger.error("[Observation] 失敗: %s", exc)
            return PageElements(page_url="", page_title="",
                                viewport_width=0, viewport_height=0,
                                elements=[], raw_elements_count=0,
                                error=str(exc))

# ---------------------------------------------------------------------------
# 元素格式化 — 各層共用的底層函式
# ---------------------------------------------------------------------------

def _base_element_line(el: InteractiveElement) -> str:
    """單一元素格式化成一行，含 value/checked。"""
    purpose = (el.title or el.nearby_text or el.aria_label or el.label or el.placeholder or "").strip()
    display_name = (el.text or "").replace("\n", "/").strip()[:30]
    flags = []
    if el.clickable:
        flags.append("可點擊")
    if el.inputtable:
        flags.append("可輸入")
    if el.occluded:
        flags.append("⚠被遮擋")
    if el.focused:
        flags.append("已聚焦")
    flag_str = " ".join(flags)

    # value / checked 欄位
    state_str = ""
    if el.checked is not None:
        state_str = f" | {'✓' if el.checked else '☐'}"
    elif el.inputtable and el.value:
        state_str = f" | 值:{el.value[:30]}"

    return f"{el.element_id} | {el.tag:8s} | 用途:{purpose:20s} | 內容:{display_name}{state_str} | 狀態:{flag_str}"


def _filter_and_sort(elements: List[InteractiveElement]) -> List[InteractiveElement]:
    """技術性過濾 + 位置排序（所有層共用）。"""
    filtered = [
        e for e in elements
        if e.tag in ("select", "input", "textarea", "button")
        or (e.tag == "a" and (e.aria_label or e.title or e.placeholder))
    ] or elements
    return sorted(filtered, key=lambda e: (e.bounds.y, e.bounds.x))


# ---------------------------------------------------------------------------
# 向下相容的舊函式（Executor 使用）
# ---------------------------------------------------------------------------

def format_elements_for_prompt(elements: List[InteractiveElement]) -> str:
    """將元素清單格式化成模型好讀的文字（Executor 使用，含 value/checked）。"""
    if not elements:
        return "(目前頁面無可互動元素)"
    sorted_els = _filter_and_sort(elements)
    print(len(sorted_els), "elements after filter and sort")
    return "\n".join(_base_element_line(el) for el in sorted_els)


# ---------------------------------------------------------------------------
# 各層專用格式化函式
# ---------------------------------------------------------------------------

def format_for_planner(page_text: str, tables: List[Dict], url: str, title: str) -> str:
    """Planner 用：完整頁面文字 + URL/title，不給元件清單。"""
    lines = [
        f"頁面 URL：{url}",
        f"頁面標題：{title}",
        "",
        "=== 頁面完整文字 ===",
        page_text[:5000] if page_text else "(無)",
    ]
    if tables:
        lines.append("\n=== 頁面表格 ===")
        for t in tables[:3]:  # 最多給 3 張表格
            lines.append(f"表格 {t.get('table_index', '')}：")
            for row in t.get("rows", [])[:20]:
                lines.append("  | " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(lines)


def format_for_subplanner(elements: List[InteractiveElement], url: str, title: str) -> str:
    """SubPlanner 用：可互動元件（含 value/nearby_text）+ URL/title。"""
    lines = [
        f"頁面 URL：{url}",
        f"頁面標題：{title}",
        "",
        "=== 可互動元件清單 ===",
    ]
    if not elements:
        lines.append("(目前頁面無可互動元素)")
        return "\n".join(lines)
    sorted_els = _filter_and_sort(elements)
    lines += [_base_element_line(el) for el in sorted_els]
    return "\n".join(lines)


def format_for_executor(elements: List[InteractiveElement]) -> str:
    """Executor 用：可互動元件完整屬性（同 format_elements_for_prompt）。"""
    return format_elements_for_prompt(elements)


def _element_fingerprint(el: InteractiveElement) -> str:
    """用元素語意特徵組成識別，不依賴 element_id。
    加入粗略位置（除以 20 取整）允許小幅位移仍能匹配。
    """
    return "|".join([
        el.tag,
        el.role,
        el.nearby_text[:30],
        el.aria_label[:30],
        el.placeholder[:30],
        el.title[:30],
        str(round(el.bounds.x / 50)),
        str(round(el.bounds.y / 50)),
    ])


def _element_changed(before: InteractiveElement, after: InteractiveElement) -> List[str]:
    """比對兩個元素的狀態欄位，回傳有變化的描述清單。"""
    changes = []
    if before.value != after.value:
        changes.append(f"value: {repr(before.value)} → {repr(after.value)}")
    if before.checked != after.checked:
        changes.append(f"checked: {before.checked} → {after.checked}")
    if before.enabled != after.enabled:
        changes.append(f"enabled: {before.enabled} → {after.enabled}")
    if before.focused != after.focused:
        changes.append(f"focused: {before.focused} → {after.focused}")
    return changes


def format_for_verifier_diff(
    elements_before: List[InteractiveElement],
    elements_after: List[InteractiveElement],
    url_before: str,
    url_after: str,
    page_text_after: str,
) -> str:
    """Executor Verifier 用：元件 before/after diff + 頁面新出現的短文字片段。

    用 fingerprint 比對元素（不依賴 element_id），
    用欄位比對（不依賴格式化字串）偵測狀態變化。
    """

    # URL 變化偵測
    if url_before and url_after and url_before != url_after:
        return (
            f"[頁面跳轉] {url_before}\n"
            f"         → {url_after}\n"
            f"新頁面元件數：{len(elements_after)}，element diff 不適用，請參考頁面文字。"
        )

    before_map = {_element_fingerprint(el): el for el in elements_before}
    after_map  = {_element_fingerprint(el): el for el in elements_after}

    total_before = len(before_map)
    total_after  = len(after_map)

    # 數量大幅增加（查詢結果出現）
    if total_before > 0 and (total_after - total_before) / total_before > 0.3:
        return (
            f"[元素大幅增加] {total_before} → {total_after} 個，"
            f"可能是查詢結果或新區塊出現，請參考頁面文字。"
        )

    # 數量大幅減少
    if total_before > 0 and (total_before - total_after) / total_before > 0.5:
        return (
            f"[元素大幅減少] {total_before} → {total_after} 個，"
            f"可能是頁面重置。"
        )

    # 比對同一個元素的狀態欄位變化
    changed_lines = []
    for fp, after_el in after_map.items():
        if fp not in before_map:
            continue
        field_changes = _element_changed(before_map[fp], after_el)
        if field_changes:
            purpose = (after_el.title or after_el.nearby_text or after_el.aria_label or after_el.placeholder or "").strip()
            changed_lines.append(
                f"[變化] {after_el.tag} 用途:{purpose} → " + ", ".join(field_changes)
            )

    added   = [el for fp, el in after_map.items() if fp not in before_map]
    removed = [el for fp, el in before_map.items() if fp not in after_map]

    # 大多數元素都不同 → 隱性跳轉
    matched = sum(1 for fp in after_map if fp in before_map)
    if total_after > 0 and matched / total_after < 0.4:
        return (
            f"[元素大量變化] 匹配率 {matched}/{total_after}，"
            f"可能是頁面跳轉或大幅更新，element diff 可信度低，請參考頁面文字。"
        )

    lines = [f"共 {len(changed_lines)} 個元素有狀態變化："]
    lines += changed_lines
    for el in added:
        lines.append(f"[新增] {_base_element_line(el)}")
    for el in removed:
        lines.append(f"[消失] {_base_element_line(el)}")

    if not any([changed_lines, added, removed]):
        lines = ["(元素無變化)"]

    if page_text_after:
        lines.append("\n=== 頁面文字摘要（前 500 字）===")
        lines.append(page_text_after[:500])

    return "\n".join(lines)


def format_for_subplanner_verifier(
    page_text: str,
    tables: List[Dict],
    elements_before: List[InteractiveElement],
    elements_after: List[InteractiveElement],
    url_before: str,
    url_after: str,
) -> str:
    """SubPlanner Verifier 用：完整頁面文字 + 元件 diff + URL 變化。"""
    lines = [
        f"URL 變化：{url_before} → {url_after}" if url_before != url_after else f"URL：{url_after}",
        "",
        "=== 頁面完整文字 ===",
        page_text[:4000] if page_text else "(無)",
        "",
        "=== 元件狀態變化 ===",
        format_for_verifier_diff(elements_before, elements_after, url_before, url_after, ""),
    ]
    if tables:
        lines.append("\n=== 頁面表格 ===")
        for t in tables[:3]:
            lines.append(f"表格 {t.get('table_index', '')}：")
            for row in t.get("rows", [])[:20]:
                lines.append("  | " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(lines)

