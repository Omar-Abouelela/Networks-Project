#!/usr/bin/env python3
"""Rebuild docs/design-document.pdf from docs/design-document.md.

Usage (from the project root):
    pip install reportlab
    python tools/build_design_pdf.py

Markdown rules understood (the same ones the design document uses):
  * a line "---" separates parts (text flows, no forced page break)
  * "# Title"      page title (the line after the first title is the subtitle)
  * "## Heading"   section heading
  * "- text"       bullet; **bold** and `code` are supported inside
  * a line that is only `code`   shaded code box
  * "| a | b |"    table (the second line is the separator row)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    BaseDocTemplate, Frame, KeepTogether, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle,
)

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "design-document.md"
OUT = ROOT / "docs" / "design-document.pdf"

NAVY = colors.HexColor("#18314A")
TEAL = colors.HexColor("#0E6A5F")
TEXT = colors.HexColor("#222B33")
MUTED = colors.HexColor("#5C7A78")
CODE_BG = colors.HexColor("#E9F2F0")
RULE = colors.HexColor("#C9DBD9")
HEAD_BG = colors.HexColor("#EEF3F2")

LEFT = 51
PAGE_W, PAGE_H = A4

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=11.0, leading=13.5,
                      textColor=TEXT, alignment=TA_LEFT, leftIndent=13, bulletIndent=1,
                      spaceAfter=3.8, bulletFontName="ZapfDingbats", bulletFontSize=6.5,
                      bulletColor=TEAL)
TITLE = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=19, leading=23,
                       textColor=NAVY, spaceBefore=10, spaceAfter=5, keepWithNext=1)
SUBTITLE = ParagraphStyle("sub", fontName="Helvetica", fontSize=11.0, leading=13.5,
                          textColor=MUTED, spaceAfter=8)
HEADING = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.0, leading=14.8,
                         textColor=TEAL, spaceBefore=7, spaceAfter=5, keepWithNext=1)
CODEBOX = ParagraphStyle("code", fontName="Courier", fontSize=11.0, leading=13.2,
                         textColor=NAVY, backColor=CODE_BG, borderPadding=(5, 6, 5, 6),
                         leftIndent=13, rightIndent=0, spaceBefore=5, spaceAfter=9)
CELL = ParagraphStyle("cell", fontName="Helvetica", fontSize=11.0, leading=13.0, textColor=TEXT)
CELLB = ParagraphStyle("cellb", parent=CELL, fontName="Helvetica-Bold")


def inline(text: str) -> str:
    """Escape XML, then turn **bold** and `code` into ReportLab markup."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"`([^`]+)`", r'<font name="Courier" size="11" color="#18314A">\1</font>', text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    return text


def build_table(rows: list[list[str]]) -> Table:
    data = [[Paragraph(inline(c), CELLB if r == 0 else CELL) for c in row]
            for r, row in enumerate(rows)]
    width = PAGE_W - 2 * LEFT - 13
    ncols = len(rows[0])
    first = width * 0.52
    other = (width - first) / (ncols - 1)
    table = Table(data, colWidths=[first] + [other] * (ncols - 1), hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
    ]))
    return table


def parse(md: str) -> list:
    flow: list = []
    lines = md.splitlines()
    first_title = True
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
        elif line.strip() == "---":
            flow.append(Spacer(1, 6))  # "---" separates parts; text flows so the 11 pt body fits 3 pages
            i += 1
        elif line.startswith("# "):
            flow.append(Paragraph(inline(line[2:]), TITLE))
            if first_title:  # the next non-empty line is the subtitle
                j = i + 1
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if j < len(lines) and not lines[j].startswith(("#", "-", "|", "`")):
                    flow.append(Paragraph(inline(lines[j]), SUBTITLE))
                    i = j
                first_title = False
            i += 1
        elif line.startswith("## "):
            flow.append(Paragraph(inline(line[3:]), HEADING))
            i += 1
        elif line.startswith("- "):
            flow.append(Paragraph(inline(line[2:]), BODY, bulletText="u"))
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            flow.append(KeepTogether([build_table(rows), Spacer(1, 9)]))
        elif re.fullmatch(r"`[^`]+`", line.strip()):
            flow.append(Paragraph(line.strip()[1:-1].replace("&", "&amp;").replace("<", "&lt;"), CODEBOX))
            i += 1
        else:
            flow.append(Paragraph(inline(line), BODY.clone("plain", leftIndent=0)))
            i += 1
    return flow


class NumberedCanvas(canvas.Canvas):
    """Draws the header and a 'n / total' footer on every page."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved: list[dict] = []

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total: int) -> None:
        self.setFillColor(TEAL)
        self.setFont("Helvetica-Bold", 7.8)
        self.drawString(LEFT, PAGE_H - 52, "RELAY  /  CSEN 503 COMPUTER NETWORKS")
        self.setStrokeColor(RULE)
        self.setLineWidth(0.6)
        self.line(LEFT, 76, PAGE_W - LEFT, 76)
        self.setFillColor(MUTED)
        self.setFont("Helvetica", 7.4)
        self.drawString(LEFT, 62, "DESIGN DOCUMENT  /  WINTER 2026")
        self.drawRightString(PAGE_W - LEFT, 62, f"{self._pageNumber} / {total}")


def main() -> int:
    flow = parse(SRC.read_text(encoding="utf-8"))
    doc = BaseDocTemplate(str(OUT), pagesize=A4, leftMargin=LEFT, rightMargin=LEFT,
                          topMargin=62, bottomMargin=88,
                          title="Relay | CSEN 503 Design Document",
                          author="CSEN 503 Relay Project Team")
    frame = Frame(LEFT, 88, PAGE_W - 2 * LEFT, PAGE_H - 62 - 88, id="body",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="p", frames=[frame])])
    doc.build(flow, canvasmaker=NumberedCanvas)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
