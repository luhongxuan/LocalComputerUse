"""執行迴圈 — mss 截圖 + pyautogui 執行 + Executor/Verifier 兩階段流程控制。

基底：agent_loop_origin.py（mss 截圖、pyautogui 執行、prompts_complete）
加入：agent_loop.py 的 Verifier 機制
"""

import json
import logging
from typing import Callable, Dict, List, Optional

from . import prompts_complete, safety, schemas
from .logger import RunLogger, step_banner
from .state import TaskState, can_transition
from .summary_generator import SummaryGenerator
from browser.observation_provider import format_for_executor, format_for_verifier_diff
from browser.observation_provider import PageText

logger = logging.getLogger(__name__)

OBSERVATION_MODE_BROWSER = "browser"
OBSERVATION_MODE_SCREENSHOT = "screenshot"


class ExecutionResult:
    def __init__(self, state: TaskState, reason: str, steps: int):
        self.state = state
        self.reason = reason
        self.steps = steps
        self.summary: str = ""  # 由 _finish() 填入


class AgentLoop:
    def __init__(
        self,
        client,
        screen_manager,
        tool_executor,
        model: str,
        run_logger: RunLogger,
        cfg,
        confirm_fn: Callable[[str], bool],
        observation_provider=None,
        action_executor=None,
        observation_mode: str = OBSERVATION_MODE_SCREENSHOT,
    ):
        self.client = client
        self.model = model
        self.logger = run_logger
        self.cfg = cfg
        self.confirm_fn = confirm_fn
        self.observation_mode = observation_mode
        self.state = TaskState.IDLE
        self.history: List[Dict] = []
        self.screen = screen_manager
        self.tools = tool_executor
        self.observation_provider = observation_provider
        self.action_executor = action_executor

    def _set_state(self, dst: TaskState) -> None:
        if self.state != dst and not can_transition(self.state, dst):
            self.logger.log("illegal_transition", src=self.state.value, dst=dst.value)
        self.state = dst

    def _history_text(self) -> str:
        recent = self.history[-self.cfg.HISTORY_WINDOW:]
        lines = []
        for h in recent:
            a = h["action"]
            name = a.get("action", "")
            detail = a.get("element_id", "") or f"({a.get('x','')},{a.get('y','')})" if name in ("click_element","click","click_coordinate") else ""
            lines.append(
                f"- {name} {detail} reason={str(a.get('reason',''))[:40]} "
                f"result={'ok' if h['result'].get('ok') else 'fail'}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # ★ Verifier
    # ------------------------------------------------------------------

    async def _call_verifier(
        self,
        task: str,
        plan_steps: List[Dict],
        current_plan_step: int,
        image_b64: str,
        image_source: str,
        obs_before,
        obs_after,
        page_text: str,
    ) -> str:
        """回傳 'task_completed' | 'advance_step' | 'continue' | 'task_failed'。"""
        if current_plan_step >= len(plan_steps):
            return "task_completed"

        # 用各層專用格式化函式產生 diff 文字
        verifier_diff = format_for_verifier_diff(
            elements_before=obs_before.elements if obs_before else [],
            elements_after=obs_after.elements if obs_after else [],
            url_before=obs_before.page_url if obs_before else "",
            url_after=obs_after.page_url if obs_after else "",
            page_text_after=page_text,
        )

        step_info = plan_steps[current_plan_step]
        verify_user = prompts_complete.build_verify_user(
            task=task,
            step_info=step_info,
            history_text=self._history_text(),
            page_url=obs_after.page_url if obs_after else "",
            page_title=obs_after.page_title if obs_after else "",
            elements_before=format_for_executor(obs_before.elements if obs_before else []),
            elements_after=format_for_executor(obs_after.elements if obs_after else []),
            page_text=verifier_diff,
            current_step=current_plan_step,
            total_steps=len(plan_steps),
        )
        parsed, raw = self.client.chat_json(
            self.model, prompts_complete.VERIFY_SYSTEM, verify_user, image_b64=image_b64
        )
        self.logger.log(
            "verifier_response",
            plan_step=current_plan_step,
            raw=raw[:1000],
            parsed=parsed,
        )

        if parsed is None:
            return "continue"

        result = parsed.get("action", "continue")
        print(
            f"  [Verifier] step={current_plan_step}/{len(plan_steps)} "
            f"observation={parsed.get('observation','')} "
            f"action={result} reason={parsed.get('reason','')} "
            f"image_source={image_source}"
        )
        if result == "task_completed":
            return "task_completed"
        if result == "advance_step":
            return "advance_step"
        if result == "task_failed":
            return "task_failed"
        return "continue"

    async def _generate_summary(
        self,
        task: str,
        state: TaskState,
        steps: int,
        plan_steps: List[Dict],
        page_text: str,
        tables: list,
    ) -> str:
        """呼叫 SummaryGenerator，回傳自然語言摘要。"""
        try:
            generator = SummaryGenerator(client=self.client, model=self.model)
            summary = generator.generate(
                task=task,
                state=state.value,
                steps=steps,
                plan=plan_steps,
                page_text=page_text,
                tables=tables,
            )
            return summary
        except Exception as exc:
            self.logger.log("summary_error", error=str(exc))
            return ""

    # ------------------------------------------------------------------
    # 主迴圈
    # ------------------------------------------------------------------

    async def run(self, task: str, plan: Dict) -> ExecutionResult:
        self._set_state(TaskState.EXECUTING)
        guard = safety.LoopGuard(self.cfg.MAX_SAME_ACTION_REPEAT, self.cfg.MAX_NO_CHANGE)
        plan_steps = plan.get("plan", [])
        consecutive_parse_fail = 0

        # ★ 追蹤目前在 plan 的哪一步（由 Verifier 決定何時推進）
        current_plan_step = 0

        for step in range(1, self.cfg.MAX_STEPS + 1):
            step_banner(step, self.state.value)
            print(f"  [Plan] plan step {current_plan_step + 1}/{len(plan_steps)}: "
                  f"{plan_steps[current_plan_step]['goal'] if current_plan_step < len(plan_steps) else '完成'}")

            # ---- 觀察（mss 截圖 + CDP 元素）----
            obs_result = await self._observe_browser(step)
            if obs_result is not None:
                return obs_result
            obs = self._last_obs

            shot = self._last_screenshot
            mw = shot.screenshot_width if shot else 0
            mh = shot.screenshot_height if shot else 0
            image_b64 = shot.screenshot_base64 if shot else ""
            print(f"Step {step}: screenshot size={mw}x{mh}")

            elements_text = format_for_executor(obs.elements)

            # ---- Executor prompt ----
            system_prompt = prompts_complete.EXECUTION_SYSTEM
            user_prompt = prompts_complete.build_execution_user(
                task=task,
                plan=plan_steps,
                current_step=current_plan_step,
                history_text=self._history_text(),
                page_url=obs.page_url,
                page_title=obs.page_title,
                elements_text=elements_text,
                screenshot_width=mw,
                screenshot_height=mh,
            )

            self.logger.log(
                "browser_observation",
                step=step,
                plan_step=current_plan_step,
                url=obs.page_url,
                page_title=obs.page_title,
                elements_count=len(obs.elements),
                screenshot_path=shot.screenshot_path if shot else "",
                observation=[vars(e) | {"bounds": vars(e.bounds)} for e in obs.elements],
            )

            # ---- 模型推論 ----
            parsed, raw = self.client.chat_json(
                self.model, system_prompt, user_prompt, image_b64=image_b64
            )
            self.logger.log(
                "model_response",
                step=step,
                plan_step=current_plan_step,
                state=self.state.value,
                raw=raw[:2000],
                parsed_ok=parsed is not None,
            )

            if parsed is None:
                consecutive_parse_fail += 1
                print(f"[!] JSON 解析失敗（連續 {consecutive_parse_fail} 次）")
                if consecutive_parse_fail >= 2:
                    self._set_state(TaskState.FAILED)
                    self.logger.log("stop", step=step, reason="JSON 連續解析失敗")
                    return await self._finish(task, TaskState.FAILED, "JSON 連續解析失敗", step, plan_steps)
                continue
            consecutive_parse_fail = 0

            # ---- Schema 驗證 ----
            ok, err, action = schemas.validate_action(parsed)
            self.logger.log("action_validation", step=step, ok=ok, error=err, action=action)
            if not ok:
                print(f"[!] 非法 action：{err}")
                self.history.append({"action": {"action": "invalid", "reason": err},
                                     "result": {"ok": False, "error": err}})
                print(f"[!] 原始輸出：{raw[:300]}")
                continue

            print(f"[action] {action['action']}  reason={action.get('reason', '')}")

            # ---- 終止型（只保留 fail_task，finish_task 交由 Verifier 判斷）----
            if action["action"] == "fail_task":
                self._set_state(TaskState.FAILED)
                self.logger.log("fail", step=step, reason=action.get("reason", ""))
                return await self._finish(task, TaskState.FAILED, action.get("reason", "模型放棄"), step, plan_steps)

            # ---- 安全檢查 ----
            verdict, sreason = safety.check_action_safety(action)
            self.logger.log("action_safety", step=step, verdict=verdict, reason=sreason)
            if verdict == "block":
                print(f"[SAFETY] 已封鎖：{sreason}")
                self.history.append({"action": action, "result": {"ok": False, "error": sreason}})
                continue
            if verdict == "confirm":
                self._set_state(TaskState.PAUSED)
                approved = self.confirm_fn(sreason or "此動作需要確認")
                self.logger.log("user_confirm", step=step, approved=approved, reason=sreason)
                if not approved:
                    self._set_state(TaskState.CANCELLED)
                    return await self._finish(task, TaskState.CANCELLED, "使用者拒絕高風險動作", step, plan_steps)
                self._set_state(TaskState.EXECUTING)
                if action["action"] == "request_user_confirmation":
                    self.history.append({"action": action, "result": {"ok": True, "confirmed": True}})
                    continue

            if action["action"] == "screenshot":
                self.history.append({"action": action, "result": {"ok": True, "noop": "screenshot"}})
                continue

            # ---- 執行（pyautogui）----
            result = self.tools.execute(action, 1.0)
            self.logger.log("action_result", step=step, plan_step=current_plan_step, action=action, result=result)
            print(f"[result] {'ok' if result.get('ok') else 'FAIL: ' + str(result.get('error'))}")
            self.history.append({"action": action, "result": result})

            # ---- ★ 執行後呼叫 Verifier（含 before/after diff + 頁面文字）----
            obs_after_result = await self._observe_browser(step)
            if obs_after_result is not None:
                return obs_after_result
            obs_after = self._last_obs

            shot_after = getattr(self, "_last_screenshot", None)
            image_b64_after = shot_after.screenshot_base64 if shot_after else ""
            image_source_after = shot_after.screenshot_path if shot_after else ""

            # 抓頁面文字（Verifier 用）
            page_text_result = await self.observation_provider.get_page_text()
            page_text = page_text_result.get("text", "")

            self.logger.log(
                "browser_observation_verify",
                step=step,
                plan_step=current_plan_step,
                url=obs_after.page_url,
                page_title=obs_after.page_title,
                elements_count=len(obs_after.elements),
                screenshot_path=shot_after.screenshot_path if shot_after else "",
                observation=[vars(e) | {"bounds": vars(e.bounds)} for e in obs_after.elements],
            )

            verify_result = await self._call_verifier(
                task=task,
                plan_steps=plan_steps,
                current_plan_step=current_plan_step,
                image_b64=image_b64_after,
                image_source=image_source_after,
                obs_before=obs,
                obs_after=obs_after,
                page_text=page_text,
            )

            if verify_result == "task_completed":
                self._set_state(TaskState.COMPLETED)
                self.logger.log("finish", step=step, reason="Verifier 判斷任務完成")
                return await self._finish(task, TaskState.COMPLETED, "Verifier 判斷任務完成", step, plan_steps)
            elif verify_result == "advance_step":
                current_plan_step += 1
                print(f"  [Plan] ✓ 推進到 plan step {current_plan_step + 1}/{len(plan_steps)}")
                if current_plan_step >= len(plan_steps):
                    self._set_state(TaskState.COMPLETED)
                    self.logger.log("finish", step=step, reason="所有 plan step 完成")
                    return await self._finish(task, TaskState.COMPLETED, "所有 plan step 完成", step, plan_steps)
            elif verify_result == "task_failed":
                self._set_state(TaskState.FAILED)
                return await self._finish(task, TaskState.FAILED, "Verifier 判斷任務失敗", step, plan_steps)
            # continue → Executor 繼續重試同一個 plan step

        self._set_state(TaskState.FAILED)
        self.logger.log("stop", reason=f"達到 max_steps={self.cfg.MAX_STEPS}")
        return await self._finish(
            task, TaskState.FAILED, f"達到最大步數 {self.cfg.MAX_STEPS}", self.cfg.MAX_STEPS, plan_steps
        )

    async def _finish(
        self,
        task: str,
        state: TaskState,
        reason: str,
        steps: int,
        plan_steps: List[Dict],
    ) -> ExecutionResult:
        """統一的任務結束點：抓頁面文字、生成 summary、回傳 ExecutionResult。"""
        self._set_state(state)

        # 抓最終頁面文字供 summary 使用
        #page_text_result = await self.observation_provider.get_page_text()
        with open("C:\\Users\\luhon\\LocalComputerUse_updated_7\\page_text_debug.json", "r", encoding="utf-8") as f:
            data = json.load(f)

        page_text_result = PageText(**data)
        page_text = page_text_result.text
        tables = page_text_result.tables

        # 生成 summary
        summary = await self._generate_summary(
            task=task,
            state=state,
            steps=steps,
            plan_steps=plan_steps,
            page_text=page_text,
            tables=tables,
        )
        self.logger.log("summary", state=state.value, steps=steps, content=summary)

        result = ExecutionResult(state, reason, steps)
        result.summary = summary  # 附加 summary 供 session 取用
        return result

    async def _observe_browser(self, step: int) -> Optional[ExecutionResult]:
        obs = await self.observation_provider.get_observation()
        if obs.error:
            self._set_state(TaskState.FAILED)
            self.logger.log("stop", step=step, reason=f"觀察失敗: {obs.error}")
            return ExecutionResult(self.state, f"取得頁面觀察失敗: {obs.error}", step)
        self._last_obs = obs
        self._last_screenshot = getattr(obs, "_screenshot", None)
        return None