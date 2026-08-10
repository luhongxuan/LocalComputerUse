
import json
from browser.observation_provider import PageText

with open("C:\\Users\\luhon\\LocalComputerUse_updated_7\\page_text_debug.json", "r", encoding="utf-8") as f:
    data = json.load(f)

page_text_result = PageText(**data)
print(page_text_result.tables[5])