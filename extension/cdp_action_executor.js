/**
 * content_observer.js
 *
 * 注入到目標頁面，負責：
 * 1. 收到 background.js 的 OBSERVE_PAGE 訊息 → 掃描 DOM 可互動元素 → 回傳 observation
 * 2. 收到 background.js 的執行命令 → 找到對應 element → 執行 click / type / key / scroll
 *
 * 不直接連 WebSocket；由 background.js 橋接 WebSocket ↔ content script。
 */

"use strict";

// ---------------------------------------------------------------------------
// 可互動元素選擇器
// ---------------------------------------------------------------------------
const INTERACTIVE_SELECTOR = [
  "a[href]",
  "button",
  "input:not([type=hidden])",
  "textarea",
  "select",
  "[role=button]",
  "[role=link]",
  "[role=tab]",
  "[role=menuitem]",
  "[role=textbox]",
  "[role=combobox]",
  "[role=listbox]",
  "[role=option]",
  "[role=checkbox]",
  "[role=radio]",
  "[contenteditable=true]",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

// 可輸入的 input type
const INPUTTABLE_INPUT_TYPES = new Set([
  "text", "email", "password", "search", "url", "tel", "number",
  "date", "time", "datetime-local", "month", "week", "color", "",
]);

/**
 * 取得元素最近的文字標籤
 * 優先順序：aria-labelledby → <label for> → 緊鄰前一個兄弟節點 → 父元素直接文字節點
 */
const LABEL_LIKE_TAGS = new Set(["span", "label", "td", "th", "p", "li", "dt", "legend", "caption"]);

function getNearbyText(el) {
  // 1. aria-labelledby
  const labelledBy = el.getAttribute("aria-labelledby");
  if (labelledBy) {
    const ref = document.getElementById(labelledBy);
    if (ref) return ref.innerText.trim().slice(0, 80);
  }
  // 2. <label for=...>
  if (el.id) {
    const lbl = document.querySelector(`label[for="${el.id}"]`);
    if (lbl) return lbl.innerText.trim().slice(0, 80);
  }
  // 3. 緊鄰的前一個兄弟節點（限標籤類型 + 長度 <= 30，避免抓到說明文字）
  const prev = el.previousElementSibling;
  if (prev && LABEL_LIKE_TAGS.has(prev.tagName.toLowerCase())) {
    const text = (prev.innerText || "").trim();
    if (text && text.length <= 30) return text.slice(0, 80);
  }
  // 4. 父元素的直接文字節點
  const parent = el.parentElement;
  if (parent) {
    const text = Array.from(parent.childNodes)
      .filter((n) => n.nodeType === Node.TEXT_NODE)
      .map((n) => n.textContent.trim())
      .filter(Boolean)
      .join(" ");
    if (text) return text.slice(0, 80);
  }
  return "";
}

/**
 * 遞迴收集所有 frame/iframe 的 document
 */
function collectDocuments(doc, docs = []) {
  docs.push(doc);
  doc.querySelectorAll("frame, iframe").forEach((f) => {
    try {
      if (f.contentDocument && f.contentDocument !== doc) {
        collectDocuments(f.contentDocument, docs);
      }
    } catch (_) {}
  });
  return docs;
}

/**
 * 掃描頁面可互動元素（含遞迴 frame），回傳正規化的 element 陣列
 * 新增：value（input 目前的值）、checked（checkbox/radio 狀態）
 */
let _elementRegistry = new Map();

function collectInteractiveElements() {
  const elements = [];
  let rawCount = 0;
  _elementRegistry.clear();

  const allDocs = collectDocuments(document);

  allDocs.forEach((doc) => {
    const candidates = doc.querySelectorAll(INTERACTIVE_SELECTOR); // ★ 用 doc 不是 document
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    candidates.forEach((el) => {
      rawCount++;
      const rect = el.getBoundingClientRect();

      // 技術性過濾：不可見 / 視窗外
      const isVisible =
        rect.width > 0 &&
        rect.height > 0 &&
        rect.bottom > 0 &&
        rect.right > 0 &&
        rect.top < vh &&
        rect.left < vw;
      if (!isVisible) return;

      const style = window.getComputedStyle(el);
      if (
        style.display === "none" ||
        style.visibility === "hidden" ||
        style.opacity === "0"
      )
        return;

      const tag = el.tagName.toLowerCase();
      const role =
        el.getAttribute("role") ||
        (tag === "input" ? el.type || "text" : "") ||
        (tag === "a" ? "link" : "") ||
        tag;

      const isInput =
        tag === "textarea" ||
        el.getAttribute("contenteditable") === "true" ||
        (tag === "input" && INPUTTABLE_INPUT_TYPES.has((el.type || "").toLowerCase()));

      const isClickable =
        tag === "button" ||
        tag === "a" ||
        el.onclick !== null ||
        el.getAttribute("role") !== null ||
        style.cursor === "pointer";

      // elementFromPoint 遮擋判斷
      const cx = Math.round(rect.left + rect.width / 2);
      const cy = Math.round(rect.top + rect.height / 2);
      let occluded = false;
      try {
        const topEl = doc.elementFromPoint(cx, cy); // ★ 用 doc
        occluded = topEl !== null && topEl !== el && !el.contains(topEl);
      } catch (_) {}

      // 元素顯示文字（按鈕、連結用）
      const text = (el.innerText || "").trim().slice(0, 120);

      // ★ 獨立的 value 欄位（input/textarea 目前填入的值）
      const value = (el.value ?? "").trim().slice(0, 120);

      // ★ checkbox / radio 的勾選狀態
      const isCheckable = tag === "input" && (el.type === "checkbox" || el.type === "radio");
      const checked = isCheckable ? el.checked : null;

      const id = `el_${elements.length}`;
      _elementRegistry.set(id, el);
      elements.push({
        element_id: id,
        tag,
        role,
        text,
        value,                                                        // ★ 新增
        checked,                                                      // ★ 新增（null 表示不適用）
        label: (el.getAttribute("aria-label") || "").slice(0, 80),
        aria_label: (el.getAttribute("aria-label") || "").slice(0, 80),
        placeholder: (el.getAttribute("placeholder") || "").slice(0, 80),
        title: (el.getAttribute("title") || "").slice(0, 80),
        bounds: {
          x: Math.round(rect.left),
          y: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
        },
        visible: true,
        enabled: !el.disabled,
        clickable: isClickable || !isInput,
        inputtable: isInput,
        nearby_text: getNearbyText(el),
        occluded,
        focused: el === doc.activeElement,                            // ★ 用 doc
      });
    });
  });

  return { elements, rawCount };
}

/**
 * 抓取所有 frame 的完整可見文字與表格（供 Planner / SubPlanner Verifier 使用）
 */
function collectPageText() {
  const MAX_CHARS = 8000;
  const allDocs = collectDocuments(document);
  let fullText = "";

  allDocs.forEach((doc, idx) => {
    try {
      const body = doc.body;
      if (!body) return;
      const frameLabel = idx === 0 ? "" : `\n[Frame ${idx}]\n`;
      fullText += frameLabel + (body.innerText || "").trim() + "\n";
    } catch (_) {}
  });

  if (fullText.length > MAX_CHARS) {
    fullText = fullText.slice(0, MAX_CHARS) + "\n...(截斷)";
  }

  // 表格結構化資料（所有 frame）
  const tables = [];
  allDocs.forEach((doc) => {
    try {
      doc.querySelectorAll("table").forEach((table, tIdx) => {
        const rows = [];
        table.querySelectorAll("tr").forEach((tr) => {
          const cells = Array.from(tr.querySelectorAll("th, td")).map(
            (td) => td.innerText.trim().replace(/\s+/g, " ")
          );
          if (cells.some((c) => c.length > 0)) rows.push(cells);
        });
        if (rows.length > 0) tables.push({ table_index: tIdx, rows });
      });
    } catch (_) {}
  });

  return { text: fullText, tables, url: location.href, title: document.title };
}

// ---------------------------------------------------------------------------
// 依 element_id 找 DOM 元素（在本次 observation 回傳的清單裡對應）
// ---------------------------------------------------------------------------
// let _lastElements = [];   // 保留最近一次 observation 的元素，供執行時索引

// function findDomElement(elementId) {
//   const idx = parseInt(elementId.replace("el_", ""), 10);
//   if (Number.isNaN(idx)) return null;
//   const candidates = document.querySelectorAll(INTERACTIVE_SELECTOR);
//   const visible = [];
//   candidates.forEach((el) => {
//     const rect = el.getBoundingClientRect();
//     if (rect.width > 0 && rect.height > 0) visible.push(el);
//   });
//   return visible[idx] || null;
// }

// ---------------------------------------------------------------------------
// Action 執行
// ---------------------------------------------------------------------------

function dispatchInputEvents(el) {
  ["input", "change"].forEach((type) => {
    el.dispatchEvent(new Event(type, { bubbles: true }));
  });
}

function executeClickElement(elementId) {
  const el = _elementRegistry.get(elementId);
  if (!el) return { ok: false, error: `找不到元素 element_id=${elementId}` };
  el.scrollIntoView({ behavior: "instant", block: "center" });
  el.focus();
  el.click();
  return { ok: true, tag: el.tagName.toLowerCase() };
}

function executeTypeText(text, elementId) {
  let el = elementId ? _elementRegistry.get(elementId) : document.activeElement;
  if (!el || el === document.body) return { ok: false, error: "找不到可輸入元素" };
  el.focus();
  if (el.tagName.toLowerCase() === "input" || el.tagName.toLowerCase() === "textarea") {
    el.value = (el.value || "") + text;
    dispatchInputEvents(el);
  } else if (el.getAttribute("contenteditable") === "true") {
    el.textContent = (el.textContent || "") + text;
    dispatchInputEvents(el);
  } else {
    return { ok: false, error: "目標元素不可輸入" };
  }
  return { ok: true, typed_length: text.length };
}

function executePressKey(key) {
  const target = document.activeElement || document.body;
  ["keydown", "keyup"].forEach((type) => {
    target.dispatchEvent(new KeyboardEvent(type, { key, bubbles: true, cancelable: true }));
  });
  return { ok: true, key };
}

function executeScroll(amount) {
  window.scrollBy({ top: -amount, behavior: "smooth" });
  return { ok: true, amount };
}

// ---------------------------------------------------------------------------
// 訊息監聽（來自 background.js）
// ---------------------------------------------------------------------------

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  const { command_type, params = {} } = msg;

  if (command_type === "get_page_elements") {
    // 只回傳可互動元件（SubPlanner 用）
    try {
      const { elements, rawCount } = collectInteractiveElements();
      sendResponse({
        ok: true,
        page: { url: location.href, title: document.title },
        viewport: {
          width: window.innerWidth,
          height: window.innerHeight,
          device_scale_factor: window.devicePixelRatio || 1,
        },
        elements,
        raw_elements_count: rawCount,
      });
    } catch (err) {
      sendResponse({ ok: false, error: String(err), elements: [] });
    }
    return true;
  }

  if (command_type === "get_page_text") {
    // 只回傳頁面文字 + 表格（Planner / SubPlanner Verifier / Summary 用）
    try {
      const result = collectPageText();
      sendResponse({ ok: true, ...result });
    } catch (err) {
      sendResponse({ ok: false, error: String(err), text: "", tables: [] });
    }
    return true;
  }

  if (command_type === "get_page_observation") {
    // 回傳可互動元件（截圖由 agent_bridge.js 另外抓，Executor / Verifier 用）
    try {
      const { elements, rawCount } = collectInteractiveElements();
      sendResponse({
        ok: true,
        page: { url: location.href, title: document.title },
        viewport: {
          width: window.innerWidth,
          height: window.innerHeight,
          device_scale_factor: window.devicePixelRatio || 1,
        },
        elements,
        raw_elements_count: rawCount,
      });
    } catch (err) {
      sendResponse({ ok: false, error: String(err), elements: [] });
    }
    return true;
  }

  // if (command_type === "get_element_screen_position") {
  //   const el = _elementRegistry.get(params.element_id);
  //   if (!el) return sendResponse({ ok: false, error: `找不到 ${params.element_id}` });
    
  //   const rect = el.getBoundingClientRect();
  //   const cx = Math.round(rect.left + rect.width / 2);
  //   const cy = Math.round(rect.top + rect.height / 2);
    
  //   // 轉換成螢幕絕對座標
  //   const borderX = Math.round((window.outerWidth - window.innerWidth) / 2);
  //   const toolbarH = Math.round(window.outerHeight - window.innerHeight - borderX);
    
  //   const screenX = Math.round(window.screenX + borderX + cx);
  //   const screenY = Math.round(window.screenY + toolbarH + cy);
    
  //   sendResponse({ ok: true, screen_x: screenX, screen_y: screenY, css_x: cx, css_y: cy });
  //   console.log({
  //     outerWidth: window.outerWidth,
  //     innerWidth: window.innerWidth,
  //     outerHeight: window.outerHeight,
  //     innerHeight: window.innerHeight,
  //     screenX: window.screenX,
  //     screenY: window.screenY,
  //     borderX: Math.round((window.outerWidth - window.innerWidth) / 2),
  //     toolbarH: Math.round(window.outerHeight - window.innerHeight - Math.round((window.outerWidth - window.innerWidth) / 2)),
  //   })
  //   return true;
  // }

  console.log(command_type);
  console.log(command_type === "select_element");

  // if (command_type === "click_element") {
  //   sendResponse(executeClickElement(params.element_id));
  //   return true;
  // }

  // if (command_type === "select_element") {
  //     const el = _elementRegistry.get(params.element_id);
  //     if (!el) return sendResponse({ ok: false, error: `找不到 ${params.element_id}` });
  //     if (el.tagName.toLowerCase() !== "select") 
  //         return sendResponse({ ok: false, error: `${params.element_id} 不是 select 元素` });
  //     //console.log("select_element", params.element_id, params.value, el);
  //         const options = Array.from(el.options);
  //     const option = options.find(o => o.text === params.value || o.value === params.value);
  //     if (!option) return sendResponse({ ok: false, error: `找不到選項 ${params.value}` });
      
  //     el.selectedIndex = option.index;
  //     el.dispatchEvent(new Event("change", { bubbles: true }));
  //     el.dispatchEvent(new Event("input", { bubbles: true }));
  //     sendResponse({ ok: true, selected: params.value });
  //     return true;
  // }

  // if (command_type === "type_text") {
  //   sendResponse(executeTypeText(params.text, params.element_id));
  //   return true;
  // }

  // if (command_type === "press_key") {
  //   sendResponse(executePressKey(params.key));
  //   return true;
  // }

  // if (command_type === "scroll") {
  //   sendResponse(executeScroll(params.amount));
  //   return true;
  // }

  const actionResult = window.__agentDispatch({ command_type, params });
  if (actionResult !== undefined) {
    sendResponse(actionResult);
    return true;
  }

  // 未知命令
  sendResponse({ ok: false, error: `cdp_action_executor 不支援 command_type=${command_type}` });
  return true;
});

window.__agentDispatch = function(msg) {
  const { command_type, params = {} } = msg;

  if (command_type === "click_element") {
    return executeClickElement(params.element_id);
  }

  if (command_type === "select_element") {
    const el = _elementRegistry.get(params.element_id);
    if (!el) return { ok: false, error: `找不到 ${params.element_id}` };
    if (el.tagName.toLowerCase() !== "select")
      return { ok: false, error: `${params.element_id} 不是 select 元素` };
    const options = Array.from(el.options);
    const option = options.find(o => o.text === params.value || o.value === params.value);
    if (!option) return { ok: false, error: `找不到選項 ${params.value}` };
    el.selectedIndex = option.index;
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("input", { bubbles: true }));
    return { ok: true, selected: params.value };
  }

  if (command_type === "type_text") {
    return executeTypeText(params.text, params.element_id);
  }

  if (command_type === "press_key") {
    return executePressKey(params.key);
  }

  if (command_type === "scroll") {
    return executeScroll(params.amount);
  }

  return { ok: false, error: `__agentDispatch 不支援 command_type=${command_type}` };
};