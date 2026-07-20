"""
元素標注工具

流程：
1. 用 screen.py 截全螢幕
2. 把截圖 + 使用者描述送給 LLM
3. LLM 純靠視覺找出目標位置，回傳 bounding box
4. 用 Pillow 把框畫在截圖上存檔，並換算真實螢幕座標
"""

import os
import sys
import time

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config
from agent.screen import ScreenManager
from agent.model_client import OllamaClient

COLORS = [
    "#FF4444", "#FF8800", "#FFCC00", "#44BB44", "#4488FF",
    "#AA44FF", "#FF44AA", "#00BBBB", "#FF6644", "#88AA00",
]

SYSTEM = """你是一個網頁元素定位助手。
你會收到一張截圖和一段描述，說明使用者想點擊的目標。
請純粹根據截圖的視覺內容找出該目標的位置，回傳 bounding box。

輸出格式（只輸出 JSON）：
{
  "label": "你找到的元素名稱",
  "x": 左上角 x 像素,
  "y": 左上角 y 像素,
  "w": 寬度像素,
  "h": 高度像素,
  "found": true 或 false,
  "reason": "簡短說明為什麼這是目標"
}

規則：
- 座標是截圖上的像素座標，左上角為 (0, 0)。
- 找不到目標時 found 設為 false，x/y/w/h 填 0。
- 只輸出 JSON。"""


def build_user_prompt(target: str, width: int, height: int) -> str:
    return f"""截圖尺寸：{width} x {height} 像素

請在截圖中找出：「{target}」

回傳它的 bounding box。"""


def draw_annotation(image_path: str, result: dict, target: str, output_path: str):
    img = Image.open(image_path).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    try:
        font_small = ImageFont.truetype("arial.ttf", 13)
    except Exception:
        font_small = ImageFont.load_default()

    if not result.get("found"):
        print("LLM 說找不到目標")
        img.save(output_path)
        return img

    color = "#FF4444"
    x, y, w, h = result["x"], result["y"], result["w"], result["h"]

    draw.rectangle([x, y, x + w, y + h], fill=color + "40", outline=color, width=3)

    label = f"{target} → {result.get('label', '')}"
    bbox = draw.textbbox((0, 0), label, font=font_small)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    label_y = max(0, y - text_h - 4)
    draw.rectangle([x, label_y, x + text_w + 6, label_y + text_h + 4], fill=color)
    draw.text((x + 3, label_y + 2), label, fill="white", font=font_small)

    img.save(output_path)
    print(f"已儲存標注圖：{output_path}")
    return img


def find(target: str):
    """
    target: 使用者用自然語言描述想點的東西，例如「抵達站輸入框」、「查詢按鈕」
    """
    screen = ScreenManager(
        model_max_width=config.MODEL_MAX_WIDTH,
        screenshot_dir=config.SCREENSHOT_DIR,
    )
    client = OllamaClient(
        host=config.OLLAMA_HOST,
        timeout=config.REQUEST_TIMEOUT,
        temperature=0.1,
    )

    print("截圖中...")
    shot = screen.capture_screen()
    w, h = shot["model_size"]
    print(f"截圖尺寸：{w} x {h}，scale={shot['scale']:.3f}")

    user_prompt = build_user_prompt(target, w, h)
    print(f"送給 LLM 尋找：「{target}」")
    parsed, raw = client.chat_json(
        model=config.EXECUTOR_MODEL,
        system=SYSTEM,
        user=user_prompt,
        image_b64=shot["image_base64"],
    )

    if parsed is None:
        print(f"LLM 回傳解析失敗：{raw[:300]}")
        return None

    os.makedirs(config.SCREENSHOT_DIR, exist_ok=True)
    safe_name = target.replace(" ", "_").replace("/", "_")[:30]
    output_path = os.path.join(config.SCREENSHOT_DIR, f"annotated_{safe_name}.png")
    draw_annotation(shot["path"], parsed, target, output_path)

    if parsed.get("found"):
        cx = parsed["x"] + parsed["w"] // 2
        cy = parsed["y"] + parsed["h"] // 2
        screen_x, screen_y = screen.to_real_coordinates(cx, cy, shot["scale"])
        parsed["screen_x"] = screen_x
        parsed["screen_y"] = screen_y
        print(f"✅ 找到：{parsed.get('label')} | 截圖座標:({cx},{cy}) | 螢幕座標:({screen_x},{screen_y})")
        print(f"   原因：{parsed.get('reason')}")
    else:
        print(f"❌ 找不到：{target}")

    return parsed


if __name__ == "__main__":
    # 直接改這裡測試
    find("抵達站")