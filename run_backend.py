"""啟動後端伺服器。"""
import uvicorn
import config

if __name__ == "__main__":
    try:
        print(f"啟動後端 http://{config.BACKEND_HOST}:{config.BACKEND_PORT}")
        uvicorn.run(
            "backend.server:app",
            host=config.BACKEND_HOST,
            port=config.BACKEND_PORT,
            reload=False,
        )
    except:
        print("後端伺服器啟動失敗，請檢查是否有其他程式佔用該埠口。")

# 根據我給你那樣的LIST的結果，他輸出了 [{'tool': 'filter'}, "args": {"table_index": 0, "column": "證券商", "operator": "contains", "value"}]