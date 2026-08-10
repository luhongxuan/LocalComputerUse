"""SummaryGenerator — 任務結束後生成自然語言摘要。

流程：
  1. 分析頁面資料結構（PageDataAnalyzer）
  2. 模型先看頁面文字，判斷是否足夠直接回答
     - 足夠 → 直接生成回答
     - 不夠 → 走工具流程（最多 MAX_TOOL_ROUNDS 輪）
  3. 模型根據工具結果生成自然語言回答
"""

import logging
from typing import Dict, List

from . import prompts_complete
from .page_data_analyzer import (
    ToolExecutor,
    analyze_page_data,
    format_overview_for_model,
    format_tool_results,
)

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 3


class SummaryGenerator:
    def __init__(self, client, model: str):
        self.client = client
        self.model = model

    def generate(
        self,
        task: str,
        state: str,
        steps: int,
        plan: List[Dict],
        page_text: str,
        tables: List[Dict],
    ) -> str:
        """回傳自然語言摘要字串。"""
        try:
            # 1. 分析頁面資料
            structured_tables, kv_tables, overview = analyze_page_data(page_text, tables)
            executor = ToolExecutor(structured_tables, page_text, kv_tables=kv_tables)
            overview_text = format_overview_for_model(overview)

            # 2. 模型判斷頁面文字是否足夠，決定是否需要工具
            tool_history = ""
            for round_idx in range(MAX_TOOL_ROUNDS):
                use_tools, tool_calls = self._decide_tools(
                    task=task,
                    overview_text=overview_text,
                    tool_history=tool_history,
                    page_text_preview=page_text,
                )

                # 頁面文字已足夠或不需要工具
                if not use_tools or not tool_calls:
                    break

                # 3. Python 執行工具
                results = executor.execute_sequence(tool_calls)
                tool_history += f"\n--- 第 {round_idx + 1} 輪 ---\n"
                tool_history += format_tool_results(results)

                if any(not r.ok for r in results):
                    break

            # 4. 生成自然語言回答
            return self._generate_answer(
                task=task,
                state=state,
                steps=steps,
                tool_results_text=tool_history,
                page_text_preview=page_text,
            )

        except Exception as exc:
            logger.error("[Summary] 生成失敗: %s", exc)
            return self._fallback(state, task)

    def _decide_tools(
        self,
        task: str,
        overview_text: str,
        tool_history: str,
        page_text_preview: str,
    ) -> tuple:
        """讓模型判斷頁面文字是否足夠，決定工具序列。
        回傳 (use_tools: bool, tool_calls: list)。
        """
        user_prompt = prompts_complete.build_summary_tool_decision_user(
            task=task,
            overview_text=overview_text,
            tool_history=tool_history,
            page_text_preview=page_text_preview,
        )
        parsed, raw = self.client.chat_json(
            self.model,
            prompts_complete.SUMMARY_TOOL_DECISION_SYSTEM,
            user_prompt,
            image_b64=None,
        )
        if parsed is None:
            logger.warning("[Summary] 工具決策解析失敗: %s", raw[:200])
            return False, []

        use_tools = parsed.get("use_tools", False)
        tool_calls = parsed.get("tool_calls", []) if use_tools else []
        logger.info(
            "[Summary] use_tools=%s reasoning=%s tool_calls=%s",
            use_tools,
            parsed.get("reasoning", "")[:100],
            tool_calls,
        )
        return use_tools, tool_calls

    def _generate_answer(
        self,
        task: str,
        state: str,
        steps: int,
        tool_results_text: str,
        page_text_preview: str,
    ) -> str:
        """根據工具執行結果（或頁面文字）生成自然語言回答。"""
        user_prompt = prompts_complete.build_summary_answer_user(
            task=task,
            state=state,
            steps=steps,
            tool_results=tool_results_text,
            page_text_preview=page_text_preview[:2000],
        )
        try:
            response = self.client.chat_text(
                self.model,
                prompts_complete.SUMMARY_ANSWER_SYSTEM,
                user_prompt,
            )
            return response.strip() if response else self._fallback(state, task)
        except Exception as exc:
            logger.error("[Summary] 生成回答失敗: %s", exc)
            return self._fallback(state, task)

    def _fallback(self, state: str, task: str) -> str:
        label = {"completed": "已完成", "failed": "執行失敗", "cancelled": "已取消"}.get(state, state)
        return f"任務「{task}」{label}。"
