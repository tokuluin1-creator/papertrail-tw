"""Typeset a copy of a single-section manuscript without flattening fields and notes."""
import math
import re
import unicodedata
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH as Align, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor


def _node(parent, tag, **attrs):
    item = OxmlElement("w:" + tag)
    for key, value in attrs.items():
        item.set(qn("w:" + key), str(value))
    parent.append(item)
    return item


def _styles(doc, size, leading, drop):
    def make(name, pt, line, heading=False, before=0, after=0, alignment=Align.LEFT):
        st = (doc.styles[name] if name in doc.styles else
              doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH))
        st.font.name, st.font.size = "Liberation Serif", Pt(pt)
        st.font.bold, st.font.italic, st.font.underline = heading, False, False
        st.font.color.rgb = RGBColor(0, 0, 0)
        fonts = st.element.get_or_add_rPr().rFonts
        for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme"):
            fonts.attrib.pop(qn("w:" + key), None)
        fonts.set(qn("w:eastAsia"), "Noto Sans CJK TC" if heading else "Noto Serif CJK TC")
        fmt = st.paragraph_format
        fmt.line_spacing = Pt(line)
        fmt.space_before, fmt.space_after = Pt(before), Pt(after)
        fmt.first_line_indent = Pt(0)
        fmt.alignment = alignment
        fmt.keep_with_next = fmt.keep_together = heading
        fmt.widow_control = True
        props = st.element.get_or_add_pPr()
        for border in props.xpath("./w:pBdr"):
            props.remove(border)
        for key in ("kinsoku", "autoSpaceDE", "autoSpaceDN"):
            if props.find(qn("w:" + key)) is None:
                _node(props, key)
        return st

    body = make("Normal", size, leading, alignment=Align.JUSTIFY)
    body.paragraph_format.first_line_indent = Pt(2 * size)
    make("Title", 24, 34, True, drop, 24, Align.CENTER)
    make("Heading 1", 24, 34, True, drop, 18)
    for n, pt in enumerate((18, 15, 12.5), 2):
        make("Heading " + str(n), pt, pt * 1.5, True, pt, pt / 2)
    make("Caption", size - 1, leading * .85, False, 4, 4)
    make("Footnote Text", size - 1.5, leading * .75)
    make("Book Cell", size - 1, leading * .8, False, 2, 2)
    make("Book Running", 8.5, 12).font.color.rgb = RGBColor(96, 96, 96)
    make("Book Page", 8.5, 12)
    make("Book Figure", size, leading, False, 6, 3, Align.CENTER)
    make("Book Contents", size, leading)
    make("Book Contents Title", 18, 28, True, 0, 18)
    make("Quote", size - .5, leading).paragraph_format.left_indent = Pt(size * 2)


def _folio(section, front, chapter, title, start=False):
    props = section._sectPr
    for item in props.xpath("./w:pgNumType"):
        props.remove(item)
    number = _node(props, "pgNumType", fmt="lowerRoman" if front else "decimal")
    if start:
        number.set(qn("w:start"), "1")
    props.insert_element_before(number, "w:cols", "w:docGrid")
    section.different_first_page_header_footer = True
    for area, alignment, text in (
        (section.header, Align.RIGHT, chapter), (section.even_page_header, Align.LEFT, title),
        (section.first_page_header, Align.RIGHT, ""),
        (section.footer, Align.RIGHT, None), (section.even_page_footer, Align.LEFT, None),
        (section.first_page_footer, Align.RIGHT, "" if front else None),
    ):
        area.is_linked_to_previous = False
        p = area.paragraphs[0]
        p.clear()
        p.style = "Book Page" if text is None else "Book Running"
        p.alignment = alignment
        if text is None:
            _node(p._p, "fldSimple", instr="PAGE")
        elif text:
            p.add_run(text)


def _contents(anchor, chapters, width, doc):
    """Use native bookmark references, retaining headings in non-updating viewers."""
    anchor.insert_paragraph_before("目錄", "Book Contents Title").paragraph_format.page_break_before = True
    tabs = doc.styles["Book Contents"].paragraph_format.tab_stops
    tabs.add_tab_stop(Mm(width), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
    highest = max((int(v) for v in doc.element.xpath("//w:bookmarkStart/@w:id")), default=0)
    for i, chapter in enumerate(chapters, highest + 1):
        key = "BookRef" + str(i)
        bookmark = _node(chapter._p, "bookmarkStart", id=i, name=key)
        chapter._p.insert(1, bookmark)
        _node(chapter._p, "bookmarkEnd", id=i)
        row = anchor.insert_paragraph_before(chapter.text + "\t", "Book Contents")
        _node(row._p, "fldSimple", instr="PAGEREF " + key)
    if doc.settings.element.find(qn("w:updateFields")) is None:
        _node(doc.settings.element, "updateFields", val="true")


def _table(table, width):
    table.style = "Normal Table"
    table.autofit = False
    columns = [col.width or 1 for col in table.columns]
    widths = [Mm(width * w / sum(columns)) for w in columns]
    for col, w in zip(table.columns, widths):
        col.width = w
    props = table._tbl.tblPr
    for item in props.xpath("./w:tblBorders"):
        props.remove(item)
    borders = _node(props, "tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        rule = side in ("top", "bottom")
        _node(borders, side, val="single" if rule else "nil", sz=6, color="000000")
    for n, row in enumerate(table.rows):
        rprops = row._tr.get_or_add_trPr()
        if not n and rprops.find(qn("w:tblHeader")) is None:
            _node(rprops, "tblHeader")
        if rprops.find(qn("w:cantSplit")) is None:
            _node(rprops, "cantSplit")
        offset = getattr(row, "grid_cols_before", 0)
        for cell in row._tr.tc_lst:
            span = cell.grid_span
            cell.width = sum(widths[offset:offset + span])
            offset += span
            props = cell.get_or_add_tcPr()
            for item in props.xpath("./w:tcBorders"):
                props.remove(item)
            if not n:
                _node(_node(props, "tcBorders"), "bottom", val="single", sz=4, color="000000")
        for cell in row.cells:
            for p in cell.paragraphs:
                p.style = "Book Cell"
                numeric = re.fullmatch(r"[+−–\-]?[0-9０-９][0-9０-９,.，%％]*", p.text.strip())
                p.alignment = Align.RIGHT if numeric else Align.LEFT
                p.paragraph_format.keep_with_next = not n


def format_book(source, dest, spec):
    """Create an editable proof. Reject pre-sectioned manuscripts for manual layout."""
    if Path(source).resolve() == Path(dest).resolve() or Path(dest).exists():
        raise ValueError("請另指定空白輸出路徑，保留原稿與歷次校樣。")
    doc = Document(source)
    if len(doc.sections) != 1:
        raise ValueError("原稿已有多節，請逐節核對原有分頁與頁碼後排版。")
    width, height = spec["trim_mm"]
    top, bottom, inner, outer = spec["margins_mm"]
    body_w, body_h = width - inner - outer, height - top - bottom
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(width), Mm(height)
    sec.top_margin, sec.bottom_margin = Mm(top), Mm(bottom)
    sec.left_margin, sec.right_margin = Mm(inner), Mm(outer)
    sec.header_distance, sec.footer_distance = Mm(top / 2), Mm(bottom / 2)
    doc.settings.odd_and_even_pages_header_footer = True
    if doc.settings.element.find(qn("w:mirrorMargins")) is None:
        _node(doc.settings.element, "mirrorMargins")
    _styles(doc, spec["font_pt"], spec["leading_pt"], Mm(max(0, height * .24 - top)).pt)
    messages = ["逐章核對章首左右頁、目錄頁碼、圖表章號、圖說、註腳及孤行。",
                "核對轉檔後的章首頁，尤其是補白頁之後，若出現重複章名頁眉須移除。"]
    pars = doc.paragraphs
    title = next((p.text for p in pars if p.style.name == "Title"), doc.core_properties.title)
    heads = [p for p in pars if p.style.name == "Heading 1" and p.text.strip()]
    chapters = list(heads)
    while chapters and chapters[0].text.strip() in ("摘要", "序", "自序", "推薦序", "目錄", "版權頁", "作者序"):
        chapters.pop(0).paragraph_format.page_break_before = True
    if chapters:
        front = chapters[0]._p.getprevious() is not None
        if front:
            _folio(sec, True, title, title, True)
            if not any(p.text.strip() == "目錄" for p in pars) and not doc.element.xpath(
                    '//w:instrText[contains(., "TOC")] | //w:fldSimple[contains(@w:instr, "TOC")]'):
                anchor = next((p for p in heads if p.text.strip() != "版權頁"), chapters[0])
                _contents(anchor, chapters, body_w, doc)
        for n, p in enumerate(chapters):
            p.paragraph_format.page_break_before = False
            if front or n:
                sec = doc.add_section(WD_SECTION_START.ODD_PAGE)
                marker = doc.element.body[-2]
                p._p.addprevious(marker)
                prev = marker.getprevious()
                if prev is not None and prev.tag == qn("w:p"):
                    prev.get_or_add_pPr().append(marker.pPr.sectPr)
                    marker.getparent().remove(marker)
            _folio(sec, False, p.text, title, not n)
    else:
        _folio(sec, False, title, title, True)
        messages.append("未辨識到第一級章名，請確認 Heading 1、章首及前置頁。")
    for p in pars:
        if p.style.name in ("Title", "Heading 1", "Heading 2", "Heading 3", "Heading 4"):
            size = p.style.font.size.pt
            units = sum(1 if unicodedata.east_asian_width(c) in "WFA" else .55 for c in p.text)
            if 0 < units - int(Mm(body_w).pt / size) <= 2:
                inset = max(0, Mm(body_w).pt - (math.ceil(units / 2) + .5) * (size + 1))
                if p.style.name == "Title":
                    p.paragraph_format.left_indent = Pt(inset / 2)
                    inset /= 2
                p.paragraph_format.right_indent = Pt(inset)
                for run in p.runs:
                    run.font.size = Pt(size + 1)
        if p._p.xpath(".//wp:inline") and not p.text.strip():
            p.style = "Book Figure"
            p.paragraph_format.line_spacing = 1.0
            p.paragraph_format.first_line_indent = Pt(0)
            p.paragraph_format.keep_with_next = True
            p.alignment = Align.CENTER
            p.paragraph_format.left_indent = p.paragraph_format.right_indent = Pt(0)
        if p.style.name == "Caption" and p.text.startswith("表"):
            p.paragraph_format.keep_with_next = True
    for image in doc.inline_shapes:
        image._inline.set("distL", "0")
        image._inline.set("distR", "0")
        if image.width and image.height:
            factor = min(Mm(body_w) / image.width, Mm(body_h * .8) / image.height, 1)
            image.width, image.height = int(image.width * factor), int(image.height * factor)
    for table in doc.tables:
        _table(table, body_w)
    if doc.tables:
        messages.append("依各表實際跨頁位置核對重複表頭，續頁補上原表題與「（續）」。")
    if doc.element.xpath("//wp:anchor"):
        messages.append("浮動圖形須逐張核對錨點與裁切距離。")
    messages.append("核對書名頁、版權頁、序、附錄與索引是否齊備，沿用原文及既有註號。")
    doc.save(dest)
    return messages


def stabilize_folios(source, dest, pdf):
    """Pin page starts in an export-only copy to avoid Writer's odd-page header bug."""
    import pymupdf
    if Path(dest).exists():
        raise ValueError("請指定新的轉檔暫存檔。")
    doc = Document(source)
    chapters = [sec for sec in doc.sections if sec._sectPr.xpath('./w:pgNumType[@w:fmt="decimal"]')]
    if len(chapters) < 2:
        return False
    with pymupdf.open(pdf) as proof:
        entries = [(title, page) for level, title, page in proof.get_toc() if level == 1][-len(chapters):]
    if [name for name, _ in entries] != [s.header.paragraphs[0].text for s in chapters]:
        return False
    pages = [page for _, page in entries]
    if pages != sorted(set(pages)) or any(page < 1 or page % 2 == 0 for page in pages):
        return False
    for sec, page in zip(chapters, pages):
        sec._sectPr.find(qn("w:pgNumType")).set(qn("w:start"), str(page - pages[0] + 1))
    doc.save(dest)
    return True
