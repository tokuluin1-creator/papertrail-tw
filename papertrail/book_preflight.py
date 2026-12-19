#!/usr/bin/env python3
"""唯讀初檢書籍 PDF 的尺寸、出血、頁數、字型及點陣圖。無法認證 PDF/X。"""
import argparse
from collections import Counter
from math import hypot, isfinite
from pathlib import Path
import os
import re
import subprocess
import sys


def parameters():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--trim", required=True, nargs=2, type=float, metavar=("W", "H"))
    parser.add_argument("--bleed", required=True, type=float, help="每邊出血 mm")
    parser.add_argument("--multiple", type=int, help="內頁總頁數須為此數的倍數")
    parser.add_argument("--photo-ppi", type=float, required=True, help="一般圖片最低解析度")
    parser.add_argument("--line-ppi", type=float, required=True, help="點陣線稿最低解析度")
    args = parser.parse_args()
    if not args.pdf.is_file():
        parser.error("找不到 PDF。")
    if not all(isfinite(x) and x > 0 for x in (*args.trim, args.photo_ppi, args.line_ppi)):
        parser.error("裁切尺寸與解析度須為有限正數。")
    if not isfinite(args.bleed) or args.bleed < 0 or (args.multiple is not None and args.multiple < 1):
        parser.error("出血須為有限非負數，裝訂倍數須為正整數。")
    return args


def fonts(path, warn):
    try:
        result = subprocess.run(["pdffonts", str(path.resolve())], capture_output=True,
                                text=True, errors="replace", env=dict(os.environ, LC_ALL="C"),
                                timeout=180, check=True)
    except (OSError, subprocess.SubprocessError):
        warn("全檔", "無法執行 pdffonts，字型嵌入狀態未查證。")
        return
    if result.stderr.strip():
        warn("全檔", "pdffonts 發出警告，請重新檢視原始輸出。")
    rows = result.stdout.splitlines()[2:]
    if not rows:
        warn("全檔", "未列出字型。確認是否為轉外框或純影像頁，無法據此認定已嵌入。")
        return
    embedded = 0
    for row in rows:
        match = re.search(r"\s(yes|no)\s+(?:yes|no)\s+(?:yes|no)\s+\d+\s+\d+\s*$", row)
        if not match:
            warn("全檔", "字型紀錄無法判讀：" + row)
        elif match[1] == "no":
            warn("全檔", "未嵌入字型：" + row[:match.start()].strip())
        else:
            embedded += 1
    print(f"pdffonts 列出 {len(rows)} 筆字型紀錄，其中 {embedded} 筆標示已嵌入。")


def geometry(page, n, args, warn):
    scale = float(page.user_unit) * 25.4 / 72

    def box(rect):
        return tuple(float(x) * scale for x in rect)

    # 先確認明示欄位，避免自動回退到 CropBox 後把缺項當成已設定。
    explicit_trim = "/TrimBox" in page
    explicit_bleed = "/BleedBox" in page
    media, trim, bleed = map(box, (page.mediabox, page.trimbox, page.bleedbox))
    if not explicit_trim:
        warn(n, "缺少明示 TrimBox，請核對實際裁切位置。")
    if not explicit_bleed and args.bleed:
        warn(n, "缺少明示 BleedBox，請核對出血範圍。")
    size = (trim[2] - trim[0], trim[3] - trim[1])
    if page.rotation % 180:
        size = size[::-1]
    measured = tuple(round(x, 2) for x in size)
    if measured != tuple(round(x, 2) for x in args.trim):
        warn(n, f"裁切尺寸讀值 {measured[0]} × {measured[1]} mm，與指定值不同。")
    gaps = tuple(round((t - b) * sign, 2) for t, b, sign in zip(trim, bleed, (1, 1, -1, -1)))
    if any(g != round(args.bleed, 2) for g in gaps):
        warn(n, f"未旋轉座標的出血讀值（左、下、右、上）為 {gaps} mm，請核對。")
    if any(round((b - m) * sign, 2) < 0 for b, m, sign in zip(bleed, media, (1, 1, -1, -1))):
        warn(n, "BleedBox 超出 MediaBox。")
    return measured, gaps


def images(page, n, args, counts, warn):
    for i, im in enumerate(page.get_image_info(), 1):
        color = im.get("cs-name") or "色域待查"
        counts[color] += 1
        a, b, c, d, _, _ = im["transform"]
        w, h = hypot(a, b), hypot(c, d)
        if not w or not h:
            warn(n, f"影像 {i} 無法計算置入尺寸。")
            continue
        px, py = im["width"] * 72 / w, im["height"] * 72 / h
        ppi = min(px, py)
        kind = []
        if ppi + 1e-6 < args.photo_ppi:
            kind.append("一般圖")
        if ppi + 1e-6 < args.line_ppi:
            kind.append("線稿")
        if kind:
            warn(n, f"影像 {i}（{color}）{px:.2f} × {py:.2f} ppi，低於{'及'.join(kind)}門檻，核對圖種。")
        if "RGB" in color.upper():
            warn(n, f"影像 {i} 為 {color}，依印刷廠色彩要求複核。")


def main():
    args = parameters()
    from pypdf import PdfReader
    import pymupdf
    reader = PdfReader(str(args.pdf))
    if reader.is_encrypted:
        raise ValueError("加密檔案未檢查。")
    total = len(reader.pages)
    issues = 0

    def warn(page, detail):
        nonlocal issues
        issues += 1
        print(f"[{page}] {detail}")

    print(f"共 {total} 個實體頁面。以下方括號中的數字為 PDF 頁序，從 1 起算。")
    if not total:
        raise ValueError("檔案沒有頁面。")
    if args.multiple is None:
        print("未檢查裝訂倍數。")
    elif total % args.multiple:
        warn("全檔", f"總頁數未滿 {args.multiple} 的倍數，尚差 {(-total) % args.multiple} 頁。")
    else:
        print(f"總頁數符合 {args.multiple} 的倍數。")
    fonts(args.pdf, warn)
    sizes, counts = Counter(), Counter()
    with pymupdf.open(str(args.pdf)) as doc:
        if not doc.is_pdf or len(doc) != total:
            raise ValueError("兩種工具辨識的格式或頁數不同。")
        for n, page in enumerate(reader.pages, 1):
            sizes[geometry(page, n, args, warn)] += 1
            images(doc[n-1], n, args, counts, warn)
    for (size, gaps), count in sizes.items():
        print(f"{count} 頁裁切讀值 {size[0]} × {size[1]} mm，出血讀值（左、下、右、上）{gaps} mm。")
    print("點陣圖置入次數依色彩空間統計", dict(counts) if counts else "未偵測到點陣圖。")
    print(f"共 {issues} 項提示。另查實際出血內容、安全距離、色版、PDF/X、圖種和版面。")
    return int(issues > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"初檢未完成：{exc}", file=sys.stderr)
        sys.exit(2)
