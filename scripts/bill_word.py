"""Native Word reports. Reuse XlsxWriter for editable charts, no Office installation required."""

from io import BytesIO
from math import floor, log10
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from runtime import ACCENT, BENCHMARK, NOTICE, line_axis, number

OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
DRAW = "http://schemas.openxmlformats.org/drawingml/2006"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MIME = "application/vnd.openxmlformats-officedocument."
FONT = "Times New Roman"
COLORS = ("#185F82", "#CF7028", "#138673", "#82558F")
# Column widths in twentieths of a point. The available line width is 6.5 inches.
WIDTHS = {
    "期限": (920, 1220, 1220, 1350, 1220, 1220, 1220, 990),
    "利差": (3900, 1820, 1820, 1820),
    "业务": (820, 1580, 1580, 1480, 1330, 1330, 1240),
    "指标": (3040, 1140, 1770, 1770, 1640),
    "票据期限": (1550, 2100, 2100, 1750, 1860),
    "业务类型": (1340, 1770, 1770, 1540, 1470, 1470),
    "截至日": (1270, 920, 1000, 1110, 910, 1110, 910, 1200, 930),
}


def clean(value):
    """Source labels and warnings can contain characters disallowed in XML 1.0."""
    return escape(re.sub(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(value)))


def relationships(entries):
    return f'<Relationships xmlns="{PACKAGE}/relationships">' + "".join(
        f'<Relationship Id="{key}" Type="{OFFICE}/{kind}" Target="{path}"/>'
        for key, kind, path in entries
    ) + "</Relationships>"


def styles():
    specs = [
        # id, English style name, half points, before, after, bold, keep with next, color
        ("Normal", "Normal", 24, 0, 120, False, False, "172D3D"),
        ("Title", "Title", 38, 0, 110, True, True, "000000"),
        ("Heading1", "heading 1", 30, 225, 110, True, True, "000000"),
        ("Highlight", "Summary", 24, 0, 110, True, False, "0C605B"),
        ("Benchmark", "Benchmark summary", 24, 0, 110, True, False, "993811"),
        ("Focus", "Benchmark rate", 20, 0, 0, True, False, "993811"),
        ("Note", "Source note", 20, 0, 65, False, False, "405769"),
        ("Caption", "Caption", 21, 125, 45, True, True, "284D65"),
        ("Cell", "Table cell", 20, 0, 0, False, False, "173647"),
        ("Head", "Column header", 20, 0, 0, True, True, "FFFFFF"),
    ]
    xml = []
    for key, name, size, before, after, bold, keep, color in specs:
        normal = ' w:default="1"' if key == "Normal" else ""
        xml.append(
            f'<w:style w:type="paragraph" w:styleId="{key}"{normal}><w:name w:val="{name}"/>'
            '<w:pPr>' + ('<w:keepNext/>' if keep else '') + '<w:keepLines/>'
            f'<w:spacing w:before="{before}" w:after="{after}" w:line="264" w:lineRule="auto"/>'
            + ('<w:outlineLvl w:val="0"/>' if key == "Heading1" else '')
            + f'</w:pPr><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:eastAsia="宋体"/>'
            + ('<w:b/>' if bold else '')
            + f'<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:lang w:eastAsia="zh-CN"/>'
            '</w:rPr></w:style>'
        )
    return f'<w:styles xmlns:w="{WORD}">' + "".join(xml) + "</w:styles>"


def paragraph(text, style="Normal", align="left", *, keep_next=False, new_page=False):
    lines = "</w:t><w:br/><w:t>".join(clean(line) for line in str(text).split("\n"))
    keep = "<w:keepNext/>" if keep_next else ""
    if new_page:
        keep += "<w:pageBreakBefore/>"
    return (
        f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{keep}<w:jc w:val="{align}"/></w:pPr>'
        f'<w:r><w:t xml:space="preserve">{lines}</w:t></w:r></w:p>'
    )


def chart_parts(categories, series, unit, source, bars, benchmark):
    """The same workbook supplies chart caches and Word's embedded Edit Data sheet."""
    import xlsxwriter

    buffer = BytesIO()
    with xlsxwriter.Workbook(buffer, {"in_memory": True}) as book:
        sheet = book.add_worksheet("Data")
        font = {"font_name": FONT, "font_size": 11}
        plain = book.add_format(font)
        head = book.add_format({**font, "bold": True, "align": "center"})
        marked = book.add_format({**font, "bold": True, "font_color": ACCENT, "bg_color": "#FFF0D9"})
        sheet.set_column(0, 0, 36 if bars else 16, plain)
        sheet.set_column(1, len(series), 25, plain)
        dates = all(re.fullmatch(r"\d{4}-\d\d-\d\d", x) for x in categories)
        axis_name = "指标" if bars else "月日" if dates else "期限"
        sheet.write_string(0, 0, f"{axis_name}（{unit}）", head)
        if dates:
            sheet.write_string(0, len(series) + 1, "完整日期", head)
            sheet.set_column(len(series) + 1, len(series) + 1, 17, plain)
        n = len(categories)
        # Word and LibreOffice use different automatic tick intervals. Thin
        # only the labels, keeping all dates and observations in the sheet.
        ticks = set(range(1, n + 1)) if n <= 10 else {1 + round(i * (n - 1) / 7) for i in range(8)}
        for r, label in enumerate(categories, 1):
            if not dates or r in ticks:
                tick = f"{int(label[5:7])}/{int(label[8:])}" if dates else label
                sheet.write_string(r, 0, tick, marked if tick == "6M" else plain)
            if dates:
                sheet.write_string(r, len(series) + 1, label)
        sheet.write_string(n + 2, 0, source)
        chart = book.add_chart({"type": "bar" if bars else "line"})
        transparent = {"border": {"none": True}, "fill": {"none": True}}
        chart.set_chartarea(transparent)
        chart.set_plotarea(transparent)
        chart_font = {"name": FONT, "size": 10, "color": "#20394C"}
        chart.set_legend({"none": True} if len(series) == 1 else {"position": "bottom", "font": chart_font})
        axis = {"num_font": chart_font, "label_position": "low", "major_tick_mark": "none"}
        category = {**axis, "interval_unit": 1}
        values = {**axis, "major_gridlines": {"visible": True, "line": {"color": "#DBE5EA"}}}
        if bars:
            # Limit long amount labels to about five intervals including zero.
            amounts = [0, *series[0][1]]
            spacing = (max(amounts) - min(amounts)) / 5
            if spacing > 0:
                base = 10 ** floor(log10(spacing))
                values["major_unit"] = next(i * base for i in (1, 2, 5, 10) if i * base >= spacing)
            chart.set_x_axis(values)
            chart.set_y_axis({**category, "reverse": True})
        else:
            low, high, step, digits = line_axis((v for _, data in series for v in data), rate=unit == "%")
            fmt = "0" if unit == "%" else "#,##0"
            values.update(min=low, max=high, major_unit=step, num_format=fmt + ("." + "0" * digits if digits else ""))
            chart.set_size({"width": 640, "height": 345})
            chart.set_x_axis(category)
            chart.set_y_axis(values)
        for col, (name, data) in enumerate(series, 1):
            focus = col - 1 == benchmark
            sheet.write_string(0, col, name, marked if focus else head)
            for row, value in enumerate(data, 1):
                if number(value):
                    sheet.write_number(row, col, value, marked if focus or categories[row - 1] == "6M" else plain)
            color = ACCENT if focus else COLORS[(col - 1) % len(COLORS)]
            opts = {"name": ["Data", 0, col], "categories": ["Data", 1, 0, n, 0],
                    "values": ["Data", 1, col, n, col]}
            if bars:
                opts["points"] = [{"fill": {"color": "#138673" if val >= 0 else "#C05B2A"}} for val in data]
            else:
                opts["line"] = {"color": color, "width": 3 if focus else 1.6}
                # A lone quote or volume next to missing days has no line segment.
                isolated = any(
                    number(v) and (i == 0 or not number(data[i - 1]))
                    and (i == n - 1 or not number(data[i + 1]))
                    for i, v in enumerate(data)
                )
                if n <= 10 or isolated:
                    opts["marker"] = {"type": "circle", "size": 4 if n <= 10 else 3 if n <= 60 else 2,
                                      "fill": {"color": color},
                                      "border": {"color": color}}
                if not dates and "6M" in categories:
                    opts["points"] = [
                        {"fill": {"color": color}, "border": {"color": ACCENT, "width": 1.5}}
                        if label == "6M" else None for label in categories
                    ]
            chart.add_series(opts)
        sheet.insert_chart("G2", chart)
    with ZipFile(buffer) as xlsx:
        xml = xlsx.read("xl/charts/chart1.xml").decode()
    # Word charts use an embedded package relationship instead of Excel print settings.
    xml = xml.partition("<c:printSettings>")[0].removesuffix("</c:chartSpace>")
    xml = xml.replace("<c:chart>", '<c:roundedCorners val="0"/><c:chart>', 1)
    # Some readers interpolate curves when the smooth flag is absent.
    if not bars and "<c:smooth" not in xml:
        xml = xml.replace("</c:ser>", '<c:smooth val="0"/></c:ser>')
    if "<c:dispBlanksAs" not in xml:
        xml = xml.replace("</c:chart>", '<c:dispBlanksAs val="gap"/></c:chart>')
    xml += '<c:externalData r:id="book"><c:autoUpdate val="0"/></c:externalData></c:chartSpace>'
    return xml, buffer.getvalue()


class WordReport:
    """Receives the same unescaped values and table rows as the HTML/Markdown views."""

    def __init__(self, title, tag):
        self.tag = tag
        self.body = [paragraph(title + ("（合成测试）" if "合成" in tag else ""), "Title")]
        self.notes = False
        self.charts = []

    def text(self, value, lead=False, focus=False):
        if lead:
            value = value.replace("。SHIBOR", "。\nSHIBOR")
        self.body.append(paragraph(value, "Benchmark" if focus else "Note" if self.notes else "Highlight" if lead else "Normal"))

    def heading(self, name, *, new_page=False):
        self.body.append(paragraph(name, "Heading1", new_page=new_page))

    def table(self, columns, rows, focus, focus_columns=()):
        if columns[0] == "月份":
            count = len(columns) - 1
            widths = (9360 - (8000 // count) * count,) + (8000 // count,) * count
        else:
            widths = WIDTHS[columns[0]]
        borders = "".join(
            f'<w:{edge} w:val="single" w:sz="4" w:color="D9D9D9"/>'
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        padding = 40 if columns[0] in ("利差", "业务") else 60
        if columns[0] in ("月份", "截至日", "业务类型", "票据期限"):
            padding = 30
        if columns[0] == "月份" and len(rows) >= 10:
            padding = 16
        margins = "".join(f'<w:{side} w:w="{size}" w:type="dxa"/>' for side, size in (
            ("top", padding), ("left", 60), ("bottom", padding), ("right", 60)
        ))
        self.body.append(
            '<w:tbl><w:tblPr><w:tblW w:w="9360" w:type="dxa"/>'
            f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
            f'<w:tblCellMar>{margins}</w:tblCellMar></w:tblPr><w:tblGrid>'
            + "".join(f'<w:gridCol w:w="{width}"/>' for width in widths) + "</w:tblGrid>"
        )
        for i, row in enumerate([columns, *rows]):
            header = "<w:tblHeader/>" if i == 0 else ""
            self.body.append(f"<w:tr><w:trPr><w:cantSplit/>{header}</w:trPr>")
            for col, (value, width) in enumerate(zip(row, widths, strict=True)):
                mark = i - 1 in focus or col in focus_columns
                bg = "FFF0D9" if mark else "205269" if not i else "F0F5F7" if i % 2 == 0 else "FFFFFF"
                align = "left" if not col or columns[col] == "口径" else "right"
                cell = paragraph(value, "Focus" if mark else "Cell" if i else "Head", align, keep_next=i < len(rows))
                self.body.append(
                    f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/><w:shd w:fill="{bg}"/>'
                    f'<w:vAlign w:val="center"/></w:tcPr>{cell}</w:tc>'
                )
            self.body.append("</w:tr>")
        self.body.append("</w:tbl>")

    def plot(self, name, metrics, rows, chart):
        unit = metrics[0]["unit"]
        benchmark = None
        if chart == "curve":
            categories = [m["id"].split("_")[-1].upper() for m in metrics]
            series = [(r["date"], [r["values"].get(m["id"]) for m in metrics]) for r in rows]
        else:
            categories = [r["date"] for r in rows]
            benchmark = next((i for i, m in enumerate(metrics) if m["id"] == BENCHMARK), None)
            series = [(m["label"], [r["values"].get(m["id"]) for r in rows]) for m in metrics]
        if not name.endswith(f"（{unit}）"):
            name += f"（{unit}）"
        self._chart(name, categories, series, unit, benchmark=benchmark, keep_next=chart == "curve")

    def changes(self, items):
        self._chart("央行指标较前期增减（亿元）", [item["label"] for item in items],
                    [("增减", [item["change"] for item in items])], "亿元", bars=True)

    def _chart(self, title, labels, series, unit, bars=False, benchmark=None, keep_next=False):
        source = self.tag if "合成" in self.tag else NOTICE
        self.charts.append(chart_parts(labels, series, unit, source, bars, benchmark))
        idx = len(self.charts)
        self.body.append(paragraph(title, "Caption"))
        keep = "<w:keepNext/>" if keep_next else ""
        self.body.append(
            f'<w:p><w:pPr>{keep}<w:spacing w:before="0" w:after="0"/></w:pPr><w:r><w:drawing><wp:inline>'
            '<wp:extent cx="5943600" cy="2082800"/>'
            f'<wp:docPr id="{idx}" name="Chart {idx}"/><a:graphic><a:graphicData uri="{DRAW}/chart">'
            f'<c:chart r:id="chart{idx}"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
        )

    def save(self, path):
        doc = (
            f'<w:document xmlns:w="{WORD}" xmlns:r="{OFFICE}" xmlns:wp="{DRAW}/wordprocessingDrawing" '
            f'xmlns:a="{DRAW}/main" xmlns:c="{DRAW}/chart"><w:body>' + "".join(self.body)
            + '<w:sectPr><w:footerReference w:type="default" r:id="footer"/>'
            '<w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1080" w:bottom="1080" '
            'w:left="1440" w:right="1440" w:header="540" w:footer="540" w:gutter="0"/>'
            '</w:sectPr></w:body></w:document>'
        )
        footer = (
            f'<w:ftr xmlns:w="{WORD}"><w:p><w:pPr><w:pStyle w:val="Note"/><w:jc w:val="center"/>'
            f'</w:pPr><w:r><w:t>{clean(self.tag)}　　第</w:t></w:r>'
            '<w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple>'
            '<w:r><w:t>页</w:t></w:r></w:p></w:ftr>'
        )
        parts = {"document.xml": "wordprocessingml.document.main", "styles.xml": "wordprocessingml.styles",
                 "footer.xml": "wordprocessingml.footer"}
        links = [("styles", "styles", "styles.xml"), ("footer", "footer", "footer.xml")]
        with ZipFile(path, "w", ZIP_DEFLATED) as package:
            package.writestr("_rels/.rels", relationships([("main", "officeDocument", "word/document.xml")]))
            package.writestr("word/document.xml", doc)
            package.writestr("word/styles.xml", styles())
            package.writestr("word/footer.xml", footer)
            for i, (chart, workbook) in enumerate(self.charts, 1):
                key = f"chart{i}"
                parts[f"charts/{key}.xml"] = "drawingml.chart"
                links.append((key, "chart", f"charts/{key}.xml"))
                package.writestr(f"word/charts/{key}.xml", chart)
                package.writestr(f"word/embeddings/{key}.xlsx", workbook)
                package.writestr(f"word/charts/_rels/{key}.xml.rels", relationships(
                    [("book", "package", f"../embeddings/{key}.xlsx")]))
            package.writestr("word/_rels/document.xml.rels", relationships(links))
            package.writestr("[Content_Types].xml",
                f'<Types xmlns="{PACKAGE}/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'<Default Extension="xlsx" ContentType="{MIME}spreadsheetml.sheet"/>'
                + "".join(f'<Override PartName="/word/{p}" ContentType="{MIME}{t}+xml"/>' for p, t in parts.items())
                + "</Types>")
