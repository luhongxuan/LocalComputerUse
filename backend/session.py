"""Session — 單一任務生命週期管理。

整合 V1 的 RunLogger / TaskState / safety 與 v4 的 browser 模式。
每個 Session 有一個獨立的 RunLogger，logs/ 目錄下每次執行一個 .jsonl 檔。
"""

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

import config
from agent.agent_loop import AgentLoop, OBSERVATION_MODE_BROWSER, OBSERVATION_MODE_SCREENSHOT
from agent.logger import RunLogger
from agent.model_client import OllamaClient
from agent.safety import scan_task_risk
from agent.screen import ScreenManager
from agent.state import TaskState
from agent.tools import ToolExecutor
from browser.action_executor import BrowserActionExecutor
from browser.observation_provider import BrowserBridgeManager, BrowserObservationProvider

module_logger = logging.getLogger(__name__)

# 第一版假資料 plan（Planner 接入前用）
MOCK_THSR_PLAN = {
  "task_summary": "查詢台鐵從臺北到花蓮，2026/07/16 18:00 到 20:00 之間出發的一張自強(3000)單程車票。",
  "safety_check": {
    "is_safe": True,
    "risk_level": "low",
    "reason": "此任務只涉及查詢公開車次資訊與填寫查詢條件，不包含付款、訂票確認、交易送出或敏感密碼操作。"
  },
  "plan": [
    {
      "step": 1,
      "goal": "觀察頁面，確認目前已進入台鐵訂票或查詢頁面。",
      "expected_action_type": "screenshot",
      "success_checks": "畫面顯示台鐵查詢表單，且可以看到身分證輸入欄位、出發站、抵達站、日期、時段、車種與查詢按鈕。"
    },
    {
      "step": 2,
      "goal": "點擊身分證字號的框框。",
      "expected_action_type": "click",
      "success_checks": "身分證字號欄位已取得焦點，游標在輸入框內。"
    },
    {
      "step": 3,
      "goal": "輸入身分證字號 A123456789。",
      "expected_action_type": "type_text",
      "success_checks": "身分證字號欄位已填入 A123456789。"
    },
    {
      "step": 4,
      "goal": "點擊出發站的框框。",
      "expected_action_type": "click",
      "success_checks": "出發站欄位已取得焦點，出發站的欄位周圍有紅色的虛線框，游標在出發站的框框內。"
    },
    {
      "step": 5,
      "goal": "輸入出發站為 1000-臺北。",
      "expected_action_type": "type_text",
      "success_checks": "出發站欄位已顯示或選定為 1000-臺北。"
    },
    {
      "step": 6,
      "goal": "點擊抵達站的框框。",
      "expected_action_type": "click",
      "success_checks": "抵達站欄位已取得焦點，抵達站的欄位周圍有紅色的虛線框，游標在抵達站的框框內。"
    },
    {
      "step": 7,
      "goal": "輸入抵達站為 7000-花蓮。",
      "expected_action_type": "type_text",
      "success_checks": "抵達站欄位已顯示或選定為 7000-花蓮。"
    },
    {
      "step": 8,
      "goal": "點擊搭乘日期欄位。", 
      "expected_action_type": "click",
      "success_checks": "搭乘日期欄位已取得焦點。"
    },
    {
      "step": 9,
      "goal": "全選搭乘日期欄位內容。",
      "expected_action_type": "hotkey",
      "success_checks": "搭乘日期欄位中的原日期文字已被選取，準備覆蓋輸入。"
    },
    {
      "step": 10,
      "goal": "輸入搭乘日期 2026/07/16。",
      "expected_action_type": "type_text",
      "success_checks": "搭乘日期欄位已顯示 2026/07/16。"
    },
    {
      "step": 11,
      "goal": "點擊查詢起始時間欄位。",
      "expected_action_type": "click",
      "success_checks": "起始時間欄位已取得焦點或下拉選單已展開。"
    },
    {
      "step": 12,
      "goal": "輸入或選擇起始時間 18:00。",
      "expected_action_type": "type_text",
      "success_checks": "查詢起始時間欄位已顯示或選定為 18:00。"
    },
    {
      "step": 13,
      "goal": "按 Enter 確認起始時間。",
      "expected_action_type": "press_key",
      "success_checks": "起始時間已確認為 18:00。"
    },
    {
      "step": 14,
      "goal": "點擊查詢結束時間欄位。",
      "expected_action_type": "click",
      "success_checks": "結束時間欄位已取得焦點或下拉選單已展開。"
    },
    {
      "step": 15,
      "goal": "輸入或選擇結束時間 20:00。",
      "expected_action_type": "type_text",
      "success_checks": "查詢結束時間欄位已顯示或選定為 20:00。"
    },
    {
      "step": 16,
      "goal": "按 Enter 確認結束時間。",
      "expected_action_type": "press_key",
      "success_checks": "結束時間已確認為 20:00。"
    },
    {
      "step": 17,
      "goal": "確認一般座票數為 1 張。",
      "expected_action_type": "screenshot",
      "success_checks": "一般座票數顯示為 1，且沒有需要額外調整票數。"
    },
    {
      "step": 18,
      "goal": "點擊車種中的自強(3000)。",
      "expected_action_type": "click",
      "success_checks": "自強(3000) 車種按鈕已被選取，畫面上該按鈕呈現選取狀態。"
    },
    {
      "step": 19,
      "goal": "點擊查詢按鈕，送出車次查詢。",
      "expected_action_type": "click",
      "success_checks": "查詢按鈕已被點擊，畫面開始載入查詢結果或進入查詢結果頁面。"
    },
    {
      "step": 20,
      "goal": "等待查詢結果載入。",
      "expected_action_type": "wait",
      "success_checks": "查詢結果頁面或結果列表已開始顯示。"
    },
    {
      "step": 21,
      "goal": "觀察查詢結果頁面，確認是否顯示符合條件的車次。",
      "expected_action_type": "screenshot",
      "success_checks": "畫面顯示查詢結果，且結果條件符合臺北到花蓮、2026/07/16、18:00 到 20:00、自強(3000)。"
    },
    {
      "step": 22,
      "goal": "如果畫面已顯示符合條件的車次資訊，結束任務。",
      "expected_action_type": "finish_task",
      "success_checks": "任務已完成，畫面上已能看到符合條件的車次查詢結果。"
    }
  ]
}

class Session:
    """單一任務狀態容器。"""

    def __init__(self, task: str = "", use_mock_plan: bool = True):
        self.session_id: str = uuid.uuid4().hex[:12]
        self.task: str = task
        self.state: str = TaskState.IDLE.value
        self.plan: Optional[Dict] = None
        self.use_mock_plan: bool = use_mock_plan
        self.result: Optional[Dict] = None
        self.events: List[Dict] = []
        # 每個 Session 獨立一個 logger（logs/run_{ts}.jsonl）
        self.run_logger: RunLogger = RunLogger(config.LOG_DIR)
        self._created_at: float = time.time()

    def emit(self, kind: str, **fields: Any) -> None:
        record = {
            "seq": len(self.events),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            **fields,
        }
        self.events.append(record)
        self.run_logger.log(kind, **fields)   # 同步寫進 JSONL

    def snapshot(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "task": self.task,
            "state": self.state,
            "plan": self.plan,
            "result": self.result,
            "log_path": self.run_logger.path,
            "event_count": len(self.events),
        }

    def events_since(self, seq: int) -> List[Dict]:
        return [e for e in self.events if e["seq"] >= seq]

    def close(self) -> None:
        self.run_logger.close()


class SessionRunner:
    """協調 Session 生命週期，建立 AgentLoop 並執行。"""

    def __init__(self, session: Session, bridge: BrowserBridgeManager):
        self.session = session
        self.bridge = bridge
        self._screen = ScreenManager(
            model_max_width=config.MODEL_MAX_WIDTH,
            screenshot_dir=config.SCREENSHOT_DIR,
        )

    async def plan_task(self, task: str) -> Dict[str, Any]:
        """產生計畫（第一版用假資料，後續換 Planner）。"""
        s = self.session
        s.task = task
        s.state = TaskState.PLANNING.value
        s.emit("state", state=s.state)

        # 關鍵字安全掃描（來自 V1 safety）
        risk = scan_task_risk(task)
        s.run_logger.log("safety_scan", task=task, **risk)

        if s.use_mock_plan:
            plan = MOCK_THSR_PLAN
        else:
            # TODO: 接真正的 Ollama Planner
            plan = MOCK_THSR_PLAN

        # 若關鍵字掃描發現高風險，疊加到 plan 的 safety_check
        if not risk["is_safe"]:
            plan["safety_check"]["is_safe"] = False
            plan["safety_check"]["risk_level"] = "high"
            plan["safety_check"]["reason"] = (
                plan["safety_check"]["reason"] + f" | 系統掃描：{risk['reason']}"
            ).strip(" |")

        s.plan = plan
        s.state = TaskState.AWAITING_USER_APPROVAL.value
        s.emit("plan_ready", plan=plan, safety=risk)
        return plan

    async def execute_approved_plan(
        self, observation_mode: str = OBSERVATION_MODE_BROWSER
    ) -> Dict[str, Any]:
        """使用者 approve 後，建立 AgentLoop 並執行。"""
        s = self.session
        if not s.plan:
            return {"state": "failed", "reason": "尚無計畫"}

        s.state = TaskState.EXECUTING.value
        s.emit("state", state=s.state, observation_mode=observation_mode)

        client = OllamaClient(
            host=config.OLLAMA_HOST,
            timeout=config.REQUEST_TIMEOUT,
            temperature=config.MODEL_TEMPERATURE,
        )

        if observation_mode == OBSERVATION_MODE_BROWSER:
            obs_provider = BrowserObservationProvider(
                bridge=self.bridge,
                screenshot_dir=config.SCREENSHOT_DIR,
            )
            # act_executor = BrowserActionExecutor(
            #     bridge=self.bridge,
            #     logger=s.run_logger,
            #     action_delay=config.ACTION_DELAY,
            # )
        else:
            obs_provider = None
            act_executor = None

        tool_executor = ToolExecutor(
            screen_manager=self._screen,
            action_delay=config.ACTION_DELAY,
        )

        def confirm_fn(message: str) -> bool:
            """非同步環境下的 confirm：記錄到 log，預設拒絕（Extension 版需另接前端確認）。"""
            s.emit("await_confirmation", message=message)
            module_logger.warning("[Session %s] 需要確認：%s（自動拒絕）", s.session_id, message)
            return False

        loop = AgentLoop(
            client=client,
            screen_manager=self._screen,
            tool_executor=tool_executor,
            model=config.EXECUTOR_MODEL,
            run_logger=s.run_logger,
            cfg=config,
            confirm_fn=confirm_fn,
            observation_provider=obs_provider,
            action_executor=tool_executor,
            observation_mode=observation_mode,
        )
        import json
        from dataclasses import asdict

        result = await obs_provider.get_page_text()
        with open("page_text_debug.json", "w", encoding="utf-8") as f:
            json.dump(asdict(result), f, ensure_ascii=False, indent=2)
        result = await loop.run(s.task, s.plan)
        
        outcome = {
            "state": result.state.value,
            "reason": result.reason,
            "steps": result.steps,
            "log_path": s.run_logger.path,
        }
        s.result = outcome
        s.state = result.state.value
        s.emit("done", **outcome)

        # 若有 summary，額外送一個 summary event 供前端顯示
        if getattr(result, "summary", ""):
            s.emit("summary", content=result.summary)

        s.close()
        return outcome

    def run_screenshot_test(self) -> Dict[str, Any]:
        """保留原有截圖測試端點的相容方法。"""
        info = self._screen.capture_screen()
        return {
            "image_base64": info["image_base64"],
            "path": info["path"],
            "scale": info["scale"],
            "phash": info["phash"],
        }
