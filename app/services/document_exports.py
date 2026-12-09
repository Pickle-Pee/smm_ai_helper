"""Render saved Markdown to downloadable documents without fetching remote resources."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

from bs4 import BeautifulSoup, NavigableString, Tag
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from markdown_it import MarkdownIt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, TableStyle

MEDIA_TYPES = {
    "markdown": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
HEADINGS = {f"h{n}": n for n in range(1, 7)}
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
PDF_LOCK = Lock()


def safe_link(node):
    if node.name != "a":
        return None
    href = node.get("href", "")
    try:
        parts = urlsplit(href)
        return href if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None else None
    except ValueError:
        return None


def blocks(container, depth=0):
    """Project Markdown into paragraphs and tables with stable list indentation."""
    for node in container.children:
        if not isinstance(node, Tag):
            continue
        if node.name in {"ol", "ul"}:
            ordered = node.name == "ol"
            start = int(node.get("start", "1")) if ordered else 1
            for index, item in enumerate(node.find_all("li", recursive=False), start):
                nested = [child.extract() for child in item.find_all(["ol", "ul"], recursive=False)]
                yield "list", item, depth, f"{index}." if ordered else "•"
                for child in nested:
                    wrapper = BeautifulSoup("", "html.parser")
                    wrapper.append(child)
                    yield from blocks(wrapper, depth + 1)
        elif node.name == "blockquote":
            yield from blocks(node, depth + 1)
        elif node.name in HEADINGS or node.name in {"p", "pre", "table", "hr"}:
            yield node.name, node, depth, ""


def pdf_inline(node):
    if isinstance(node, NavigableString):
        return escape(str(node)).replace("\n", " ")
    if node.name == "br":
        return "<br/>"
    if node.name == "img":
        return escape(node.get("alt", ""))
    content = "".join(pdf_inline(child) for child in node.children)
    if node.name in {"strong", "em"}:
        tag = "b" if node.name == "strong" else "i"
        return f"<{tag}>{content}</{tag}>"
    if href := safe_link(node):
        return f"<a href={quoteattr(href)} color='#164C75'>{content}</a>"
    return content


def docx_inline(paragraph, node, *, bold=False, italic=False):
    if isinstance(node, NavigableString):
        run = paragraph.add_run(str(node).replace("\n", " "))
        run.bold, run.italic = bold, italic
    elif node.name == "br":
        paragraph.add_run().add_break()
    elif node.name == "img":
        paragraph.add_run(node.get("alt", ""))
    elif href := safe_link(node):
        hyperlink = OxmlElement("w:hyperlink")
        hyperlink.set(qn("r:id"), paragraph.part.relate_to(href, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
        run = paragraph.add_run(node.get_text())
        run.style = "Default Paragraph Font"
        run.underline = True
        hyperlink.append(run._r)
        paragraph._p.append(hyperlink)
    else:
        for index, child in enumerate(node.children):
            if index and isinstance(child, Tag) and child.name == "p":
                paragraph.add_run().add_break()
            docx_inline(paragraph, child, bold=bold or node.name == "strong", italic=italic or node.name == "em")


def cells(table):
    return [row.find_all(["th", "td"], recursive=False) for row in table.find_all("tr")]


def write_docx(title, elements):
    output = BytesIO()
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(22)
    for name in ("Normal", "Title", "List Bullet", *(f"Heading {n}" for n in range(1, 7))):
        style = doc.styles[name]
        style.font.name = "Times New Roman"
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{attr}"), None)
    normal = doc.styles["Normal"]
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = 1.1
    normal.paragraph_format.space_after = Pt(6)
    for border in doc.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    doc.core_properties.title = title
    doc.core_properties.author = "Brenvio"
    doc.add_heading(title, 0)
    for kind, node, depth, marker in elements:
        if kind == "table":
            rows = cells(node)
            table = doc.add_table(rows=0, cols=max(map(len, rows)), style="Light Shading Accent 1")
            for index, row in enumerate(rows):
                word_row = table.add_row()
                if index == 0:
                    word_row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, target in zip(row, word_row.cells):
                    docx_inline(target.paragraphs[0], cell, bold=cell.name == "th")
        elif kind == "pre":
            doc.add_paragraph(node.get_text().rstrip("\n"))
        elif kind != "hr":
            paragraph = doc.add_heading(level=HEADINGS[kind]) if kind in HEADINGS else doc.add_paragraph()
            if marker == "•":
                paragraph.style = "List Bullet"
            elif marker:
                paragraph.add_run(marker + " ")
            if depth:
                paragraph.paragraph_format.left_indent = Mm(min(depth, 8) * 5)
            docx_inline(paragraph, node)
    doc.save(output)
    return output.getvalue()


@lru_cache(maxsize=1)
def register_pdf_fonts():
    variants = {"Brenvio": "", "BrenvioBold": "-Bold", "BrenvioItalic": "-Oblique",
                "BrenvioBoldItalic": "-BoldOblique"}
    for name, suffix in variants.items():
        pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f"DejaVuSans{suffix}.ttf")))
    pdfmetrics.registerFontFamily("Brenvio", normal="Brenvio", bold="BrenvioBold", italic="BrenvioItalic",
                                  boldItalic="BrenvioBoldItalic")


def write_pdf(title, elements):
    register_pdf_fonts()
    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=56, rightMargin=56, topMargin=54,
                                 bottomMargin=54, title=title, author="Brenvio")
    body = ParagraphStyle("Body", fontName="Brenvio", fontSize=10.5, leading=15, spaceAfter=7)
    heading = ParagraphStyle("Heading", parent=body, fontName="BrenvioBold", fontSize=14, leading=19, keepWithNext=True)
    table_text = ParagraphStyle("Cell", parent=body, fontSize=9, leading=13)
    table_heading = ParagraphStyle("HeadingCell", parent=table_text, fontName="BrenvioBold")
    flow = [Paragraph(escape(title), ParagraphStyle("Title", parent=heading, fontSize=20, leading=26, spaceAfter=15))]
    for kind, node, depth, marker in elements:
        if kind == "table":
            rows = cells(node)
            width = max(map(len, rows))
            style = TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E9EEF4")),
                                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CDD4DE")),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")])
            # Put wide tables into consecutive groups at a readable column width.
            for start in range(0, width, 6):
                size = min(6, width - start)
                group = [row[start:start + size] for row in rows]
                values = [[Paragraph(pdf_inline(cell), table_heading if cell.name == "th" else table_text)
                           for cell in row] + [""] * (size - len(row)) for row in group]
                column_width = (document.width - 12) / size
                repeat = all(cell == "" or cell.wrap(column_width - 12, document.height)[1] < document.height / 2
                             for cell in values[0])
                flow.append(LongTable(values, colWidths=[column_width] * size, style=style,
                                      splitInRow=1, repeatRows=int(repeat), spaceAfter=9))
        elif kind != "hr":
            content = (escape(node.get_text().rstrip("\n")).replace("\n", "<br/>")
                       if kind == "pre" else pdf_inline(node))
            style = heading if kind in HEADINGS else body
            if depth or marker:
                style = ParagraphStyle("Indented", parent=style, leftIndent=min(depth, 8) * 13 + (14 if marker else 0))
            flow.append(Paragraph(content, style, bulletText=escape(marker) if marker else None))
    document.build(flow)
    return output.getvalue()


def render(title, markdown, format):
    if format == "markdown":
        return markdown.encode()
    html = MarkdownIt("commonmark", {"html": False, "maxNesting": 20}).enable("table").render(markdown)
    elements = blocks(BeautifulSoup(html, "html.parser"))
    if format == "docx":
        return write_docx(title, elements)
    with PDF_LOCK:
        return write_pdf(title, elements)
