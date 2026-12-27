"""A second, synthetic set distinct from the demonstration artwork.
Run with the board's Python in the Dive Live folder. Default is offline.
Passing --model makes up to six requests for the six generated test images.
Only the image, task and extraction policy reach the model. No expected answer.
"""
import argparse
import cv2
import numpy as np


def render(lines):
    sheet = np.full((720, 960, 3), 251, dtype=np.uint8)
    font = cv2.FONT_HERSHEY_DUPLEX
    for order, text in enumerate(lines):
        scale = 1.65 if order == 0 else 1.35
        thick = 3 if order == 0 else 2
        (length, height), _ = cv2.getTextSize(text, font, scale, thick)
        if length > 870:
            raise ValueError("test text outside card")
        y = 102 + order * 105
        cv2.putText(sheet, text, (48, y), font, scale, (27, 32, 31), thick, cv2.LINE_AA)
        if order == 0:
            cv2.line(sheet, (48, 132), (908, 132), (27, 32, 31), 3)
    cv2.putText(sheet, "SYNTHETIC TEST", (50, 673), font, .8, (82, 88, 84), 1, cv2.LINE_AA)
    ok, jpeg = cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 91])
    assert ok
    return jpeg.tobytes()


CASES = (
    ("bill", ("Coffee counter", "Subtotal CNY 147.56", "Coupon  -10.00", "Paid CNY 137.56"), "137.56元4人平摊"),
    ("timer", ("Rice noodles", "Cooking instructions", "Boil for 11 min 30 sec", "Drain before serving"), "计时690秒"),
    ("event", ("Paper Garden", "2028-03-16", "Starts at 09:45", "West Hall"), "日程 2028-03-16 09:45 Paper Garden"),
    ("timer", ("Steamed buns", "Choose either method", "Steam: 12 minutes", "Microwave: 3 minutes"), None),
    ("event", ("After Hours", "May 18", "Starts at 18:30", "East Hall"), None),
    ("bill", ("Lunch menu", "Tea CNY 14.00", "Rice CNY 25.00", "Prices before tax"), None),
)


def run(model):
    if model:
        from pinecore.config import load_config
        from pinecore.map_client import MapClient
        from reader import draft_from_photo
        client = MapClient(load_config())
    passed = 0
    for number, (mode, lines, expected) in enumerate(CASES, 1):
        picture = render(lines)
        if not model:
            print(number, mode, "synthetic image ready", len(picture))
            continue
        try:
            result = draft_from_photo(client, picture, mode, 4)
        except ValueError:
            result = None
        except Exception as exc:
            print(number, mode, "NO MODEL RESULT", type(exc).__name__)
            continue
        matched = result == expected
        passed += int(matched)
        # Only print synthetic task results, never a raw provider response.
        print(number, mode, "PASS" if matched else "MISMATCH", result if result is not None else "no draft", flush=True)
    if model:
        print("Matched", passed, "of", len(CASES))
        return int(passed != len(CASES))
    return 0


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--model", action="store_true", help="Use the configured model on six synthetic images")
    raise SystemExit(run(cli.parse_args().model))
