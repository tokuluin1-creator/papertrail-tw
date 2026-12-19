"""稿證專書校樣。用 book.py INPUT --spec book.json --out output，原稿一律唯讀。

book.json 必填 scope（chapter 或 book）、printer（none 表示確認無廠規，
provided 表示已取得）、trim_mm（寬、高）、binding、ink（灰階或 CMYK）、
paper。有廠規時另填 margins_mm（上、下、內、外）、font_pt、leading_pt、
bleed_mm、safe_mm、photo_ppi、line_ppi 和全書的 multiple。未知值保留空白。
crop_marks、pdf_x 與 spine_mm 依印刷廠回覆登錄。程式不估書脊或認證 PDF/X。
"""
import argparse
import hashlib
import json
import math
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
DEFAULTS = dict(margins_mm=[22, 26, 22, 18], font_pt=10.5, leading_pt=18,
                bleed_mm=3, safe_mm=5, photo_ppi=300, line_ppi=600)
FIELDS = dict(scope="單章或全書", printer="印刷廠規格表", trim_mm="裁切寬高",
              binding="裝訂方式", ink="灰階或 CMYK", paper="用紙", margins_mm="上下內外邊界",
              font_pt="字級", leading_pt="行距", bleed_mm="各邊出血", safe_mm="安全距離",
              photo_ppi="圖片解析度", line_ppi="線稿解析度")


def resolve(raw):
    if not isinstance(raw, dict):
        raise ValueError("book 應為 JSON 物件。")
    spec = dict(raw)
    if spec.get("printer") == "none":
        for key, value in DEFAULTS.items():
            spec.setdefault(key, value)
        binding = spec.get("binding")
        if isinstance(binding, str):
            spec.setdefault("multiple", {"膠裝": 2, "騎馬釘": 4}.get(binding))
    missing = []
    for key, label in FIELDS.items():
        value = spec.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(label)
        elif key in {"scope", "printer", "ink"}:
            allowed = {"scope": ("chapter", "book"), "printer": ("none", "provided"),
                       "ink": ("灰階", "CMYK")}[key]
            if value not in allowed:
                raise ValueError(f"{key} 請使用 {' 或 '.join(allowed)}。")
        elif key in {"binding", "paper"}:
            if not isinstance(value, str):
                raise ValueError(f"{key} 請填文字。")
        else:
            count = {"trim_mm": 2, "margins_mm": 4}.get(key, 1)
            values = [value] if count == 1 else value
            if not isinstance(values, list) or len(values) != count or not all(
                    type(x) in (int, float) and math.isfinite(x) and
                    (x >= 0 if key in {"bleed_mm", "safe_mm", "margins_mm"} else x > 0)
                    for x in values):
                raise ValueError(f"{label} 格式或數值不符。")
    m = spec.get("multiple")
    if m is not None and (type(m) is not int or m < 1):
        raise ValueError("裝訂頁數倍數須為正整數。")
    if spec.get("scope") == "book" and m is None:
        missing.append("全書裝訂頁數倍數")
    if not missing:
        w, h = spec["trim_mm"]
        t, b, i, o = spec["margins_mm"]
        if w <= i + o or h <= t + b or spec["font_pt"] <= 2:
            raise ValueError("版心或註腳字級不足，請確認廠規。")
    return spec, missing


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run_tool(name, args):
    result = subprocess.run([sys.executable, str(HERE / name), *map(str, args)],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    text = (result.stdout + result.stderr).strip()
    if result.returncode not in (0, 1) or (name == "book_layout.py" and result.returncode):
        raise ValueError(f"{name} 未完成。{text[-600:]}")
    return text, result.returncode


def render(word, out, spec, notes):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import RectangleObject
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        raise ValueError("缺少 LibreOffice，請將 Word 校樣匯出為單頁 PDF 後重新檢查。")
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        flags = 'pdf:writer_pdf_Export:' + json.dumps({
            key: {"type": "boolean", "value": "false"}
            for key in ("IsSkipEmptyPages", "ReduceImageResolution", "UseTaggedPDF")
        } | {"UseLosslessCompression": {"type": "boolean", "value": "true"}})

        def convert(doc):
            subprocess.run([office, "-env:UserInstallation=" + (work / "profile").as_uri(),
                            "--headless", "--convert-to", flags, "--outdir", str(work), str(doc.resolve())],
                           capture_output=True, timeout=240, check=True)
            result = work / (doc.stem + ".pdf")
            if not result.exists():
                raise ValueError("未產生 PDF，請檢查 LibreOffice 及字型。")
            return result

        raw = convert(word)
        if __package__:
            from . import book_word
        else:
            import book_word
        second = work / "folios.docx"
        if book_word.stabilize_folios(word, second, raw):
            revised = convert(second)
            if len(PdfReader(str(raw)).pages) == len(PdfReader(str(revised)).pages):
                raw = revised
                notes.append("依首次轉檔的章首頁校正 PDF 頁碼及頁眉，Word 保留自動編號。")
            else:
                notes.append("兩次轉檔頁數不一致，保留初稿，請逐章核對。")
        if spec["ink"] == "灰階" and shutil.which("gs"):
            gray = work / "gray.pdf"
            subprocess.run(["gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                            "-sColorConversionStrategy=Gray", "-dAutoRotatePages=/None",
                            "-dDownsampleGrayImages=false", "-dDownsampleColorImages=false",
                            "-sOutputFile=" + str(gray), str(raw)], check=True, timeout=240,
                           capture_output=True)
            raw = gray
            notes.append("已執行灰階轉換，仍須核對分色與圖像細節。")
        else:
            notes.append("尚未完成指定色彩轉換。請依廠方條件轉換、核對文字單黑及色版。")
        reader = PdfReader(str(raw))
        writer = PdfWriter(clone_from=reader)
        if not writer.pages:
            raise ValueError("PDF 沒有頁面。")
        width, height = [x * 72 / 25.4 for x in spec["trim_mm"]]
        multiple = spec["multiple"] if spec["scope"] == "book" else 1
        extra = (-len(writer.pages)) % multiple
        if spec["scope"] == "book":
            notes.append(f"原有 {len(writer.pages)} 個實體頁，書末補 {extra} 個空白頁。")
        else:
            notes.append("單章校樣，未套用全書裝訂倍數。")
        for _ in range(extra):
            writer.add_blank_page(width=width, height=height)
        bleed = spec["bleed_mm"] * 72 / 25.4
        for page in writer.pages:
            if page.rotation or abs(float(page.mediabox.width) - width) > .25 or abs(
                    float(page.mediabox.height) - height) > .25:
                raise ValueError("轉檔後的紙張方向或尺寸不符，請檢查原稿的節與紙張設定。")
            frame = (-bleed, -bleed, width + bleed, height + bleed)
            page.mediabox = RectangleObject(frame)
            page.cropbox = RectangleObject(frame)
            page.bleedbox = RectangleObject(frame)
            page.trimbox = RectangleObject((0, 0, width, height))
        writer.write(out)
        notes.append("已設定裁切框與出血框，未延伸滿版圖像，未加裁切標記。")


def chapter_checks(pdf, spec):
    """Cross-check simple printed TOC rows with outlines and Arabic folios."""
    import pymupdf
    front = {"序", "摘要", "目錄", "自序", "推薦序", "版權頁", "作者序"}
    rows = ["## 章首頁與目錄初核"]
    with pymupdf.open(pdf) as doc:
        starts = [(t.strip(), n) for level, t, n in doc.get_toc()
                  if level == 1 and t.strip() not in front and 1 <= n <= len(doc)]
        if not starts:
            return rows + ["未辨識到章節書籤，請依實際目錄逐章核對。"]
        first = starts[0][1]
        toc = {}
        for n in range(first - 1):
            for line in doc[n].get_text().splitlines():
                item = re.fullmatch(r"(.+?)[.．…·]{2,}\s*([0-9]+)", line.strip())
                if item:
                    toc.setdefault(item[1].strip(), []).append(item[2])
        rows += ["| 章名 | PDF 頁序 | 目錄頁碼 | 頁尾讀值 | 初核 |", "|---|---:|---:|---:|---|"]
        for title, n in starts:
            page = doc[n-1]
            lines = page.get_text("blocks")
            nums = [b[4].strip() for b in lines if b[1] > page.rect.height * .8 and
                    re.fullmatch("[0-9]+", b[4].strip())]
            header = any(b[1] < page.rect.height * .11 and b[4].strip() == title for b in lines)
            folio = nums[0] if len(nums) == 1 else "待查"
            refs = toc.get(title, [])
            printed = refs[0] if len(refs) == 1 else "待查"
            flags = []
            if n % 2 == 0:
                flags.append("左頁")
            if header:
                flags.append("疑有章名頁眉")
            if spec["scope"] == "book" and (folio != printed or folio != str(n - first + 1)):
                flags.append("查頁碼")
            cell = title.replace("|", "｜").replace("\n", " ")
            result = "、".join(flags) or ("單章" if spec["scope"] == "chapter" else "頁碼相符")
            rows.append(f"| {cell} | {n} | {printed} | {folio} | {result} |")
    return rows[:1] + ["\n".join(rows[1:])]


def process(source, dest, raw):
    """Run in a fresh private output directory. Never update the supplied manuscript."""
    source, dest = Path(source), Path(dest)
    if source.suffix.lower() not in (".docx", ".pdf") or not source.is_file():
        raise ValueError("請提供 DOCX 或 PDF 原稿。")
    spec, missing = resolve(raw)
    checksum = digest(source)
    notes = ["# 稿證專書排版與印前檢核", "本次為校樣。證據審查、目視驗版與印刷合規須分別核實。",
             "原稿 SHA-256　" + checksum]
    (dest / "book-spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if missing:
        notes.append("待確認　" + "、".join(missing) + "。尚未套用版面或判定送印條件。")
    else:
        try:
            layout, _ = run_tool("book_layout.py", ["--trim", *spec["trim_mm"], "--margins",
                                 *spec["margins_mm"], "--font", spec["font_pt"], "--leading",
                                 spec["leading_pt"], "--bleed", spec["bleed_mm"]])
            notes.extend(["## 版心估算", layout])
            pdf = source
            if source.suffix.lower() == ".docx":
                if __package__:
                    from .book_word import format_book
                else:
                    from book_word import format_book
                word, pdf = dest / "book.docx", dest / "book-proof.pdf"
                notes.extend(format_book(source, word, spec))
                render(word, pdf, spec, notes)
            flags = [pdf, "--trim", *spec["trim_mm"], "--bleed", spec["bleed_mm"],
                     "--photo-ppi", spec["photo_ppi"], "--line-ppi", spec["line_ppi"]]
            if spec["scope"] == "book":
                flags.extend(["--multiple", spec["multiple"]])
            pdf_hash = digest(pdf)
            detail, rc = run_tool("book_preflight.py", flags)
            chapters = chapter_checks(pdf, spec)
            if pdf_hash != digest(pdf):
                raise ValueError("檢查期間 PDF 已變動，請重驗。")
            notes.extend(["## PDF 初檢", "校樣 SHA-256　" + pdf_hash, "有提示，逐項複核。" if rc
                          else "程式未列出提示。仍須完成下方驗收。", "```text\n" + detail + "\n```", *chapters])
        except (OSError, ImportError, ValueError, subprocess.SubprocessError) as exc:
            notes.append("**未完成，須另行處理**　" + str(exc))
    if digest(source) != checksum:
        raise ValueError("檢查期間原稿已變更，請重新執行。")
    notes += ["## 待逐項驗收", "逐項填寫結果、實查頁碼與處理方式。尚未核定的規格請向印刷廠確認。",
              "- [ ] 證據與引註審查紀錄已核對，待查項目另列。\n"
              "- [ ] 對頁基線、灰度、章首末頁、空白頁、孤行及標題。\n"
              "- [ ] 目錄與實際頁序、註腳、圖表編號、跨頁表頭及續表。\n"
              "- [ ] 字型嵌入、圖片 400% 目視、線稿與照片實際解析度。\n"
              "- [ ] 裁切線、安全距離、滿版出血、色版、單黑與指定 PDF/X。\n"
              "- [ ] 合稿後複驗裝訂頁數、封面另檔、用紙與廠方核定書脊。"]
    (dest / "book-review.md").write_text("\n\n".join(notes) + "\n", encoding="utf-8")


def standalone(source, config, out):
    raw = json.loads(Path(config).read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict) and "book" in raw:
        if raw.get("journal"):
            raise ValueError("專書版與期刊版請分別輸出。")
        raw = raw["book"]
    parent = Path(out).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    final = parent / ("book-" + uuid.uuid4().hex[:12])
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp) / "proof"
        stage.mkdir()
        process(source, stage, raw)
        stage.rename(final)
    return final


def configure(parser):
    parser.add_argument("source", type=Path, help="待排 DOCX 或待檢 PDF")
    parser.add_argument("--spec", required=True, type=Path, help="書籍規格 JSON 或含 book 的 project.json")
    parser.add_argument("-o", "--out", type=Path, default=Path("output"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    configure(parser)
    args = parser.parse_args()
    try:
        print(standalone(args.source, args.spec, args.out))
    except (ValueError, OSError) as error:
        parser.error(str(error))
