import asyncio
import json
from agent.agent_loop import AgentLoop, ExecutionResult
from agent.state import TaskState
from browser.observation_provider import PageText
from agent.model_client import OllamaClient
import config
from agent.logger import RunLogger

async def test_summary():
    client = OllamaClient(
        host=config.OLLAMA_HOST,
        timeout=config.REQUEST_TIMEOUT,
        temperature=config.MODEL_TEMPERATURE,
    )

    run_logger = RunLogger(log_dir=config.LOG_DIR)  # 初始化 RunLogger

    loop = AgentLoop(
            client=client,
            screen_manager=None,
            tool_executor=None,
            model=config.EXECUTOR_MODEL,
            run_logger=run_logger,
            cfg=config,
            confirm_fn=None,
            observation_provider=None,
            action_executor=None,
            observation_mode=None,
        )  # 你原本初始化 AgentLoop 的方式
    result = await loop._finish(
        task="查詢2330的股票並告訴我買進股數最多的前五名券商",
        state=TaskState.COMPLETED,
        reason="測試",
        steps=5,
        plan_steps=[],
    )
    print(result.summary)

asyncio.run(test_summary())