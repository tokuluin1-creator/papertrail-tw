#!/usr/bin/env python3
"""以裁切尺寸估算書籍版心與書末補白頁數。"""
import argparse
from decimal import Decimal, DecimalException


def number(raw):
    try:
        value = Decimal(raw)
        if value.is_finite() and value >= 0:
            return value
    except DecimalException:
        pass
    raise argparse.ArgumentTypeError("請輸入有限且非負的數值。")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--trim", type=number, required=True, nargs=2, metavar=("W", "H"))
    p.add_argument("--margins", type=number, required=True, nargs=4,
                   metavar=("TOP", "BOTTOM", "INNER", "OUTER"))
    for name, unit in (("font", "PT"), ("leading", "PT"), ("bleed", "MM")):
        p.add_argument("--" + name, type=number, required=True, metavar=unit)
    p.add_argument("--pages", type=int, metavar="N", help="含前置頁與章間空白頁的內頁總數")
    p.add_argument("--multiple", type=int, metavar="N", help="印刷廠要求的頁數倍數")
    a = p.parse_args()
    w, h = a.trim
    top, bottom, inner, outer = a.margins
    if min(w, h, a.font, a.leading) <= 0:
        p.error("裁切寬高、字級及行距都須大於零。")
    if (a.pages is None) != (a.multiple is None):
        p.error("--pages 和 --multiple 須一起指定。")
    if a.pages is not None and min(a.pages, a.multiple) <= 0:
        p.error("頁數及倍數都須為正整數。")

    try:
        width, height = w - inner - outer, h - top - bottom
        full_w, full_h = w + 2 * a.bleed, h + 2 * a.bleed
        inch = Decimal("25.4")
        chars = int((width * 72) // (a.font * inch))
        rows = int((height * 72) // (a.leading * inch))
        if min(chars, rows) < 1 or height * 72 < a.font * inch:
            p.error("版心放不下一個全形字或一個完整行框，請檢查尺寸與邊界。")
    except DecimalException:
        p.error("尺寸或字級超出可計算範圍。")

    status = "符合建議" if 25 <= chars <= 35 else "超出建議範圍"
    if chars > 40:
        status = "行長超過 40 字，過長"
    print(f"裁切尺寸 {w} × {h} mm，版心 {width} × {height} mm。")
    print(f"含出血尺寸 {full_w} × {full_h} mm（不含裁切標記）。")
    print(f"每行約 {chars} 個全形字，每頁可排 {rows} 個完整行框。")
    print(f"行長{status}（建議每行 25 至 35 字）。")
    print("以上字數及行數為估值，實際排版須考量縮排、標點、標題、圖表與註腳。")
    if a.pages is not None:
        extra = (-a.pages) % a.multiple
        print(f"原有 {a.pages} 頁，應已含前置頁及章間空白頁。"
              f"書末補 {extra} 頁空白，合計 {a.pages + extra} 頁。")


if __name__ == "__main__":
    main()
