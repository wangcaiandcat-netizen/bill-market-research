"""Local presentation of verified records. Custom analysis stays with the host."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from statistics import mean

from bill_averages import DAILY_WORKDAYS, monthly_averages, moving_averages
from bill_series import is_workday, prior_workday, workday_overrides
from runtime import BENCHMARK, NOTICE, delta, number, rate_rows, svg_chart

TITLES = dict(daily="日报", weekly="周报", monthly="月报", quarterly="季报", yearly="年报")
VOLUME = {"acceptance_volume": "承兑", "discount_volume": "贴现", "rediscount_volume": "转贴现"}
CSS = """
*{box-sizing:border-box}body{margin:0;background:#eef3f5;color:#18384c;font:16px/1.65 Arial,"Microsoft YaHei",sans-serif}
main{max-width:1032px;padding:36px 48px;margin:22px auto;background:white}
header{font-weight:700;font-size:21px;color:#08786f;border-bottom:2px solid #183c55;padding-bottom:10px}
h1{font-size:36px;margin:20px 0 5px}h2{font-size:21px;margin:26px 0 9px}p{margin:6px 0 12px}
strong{color:#a54f16}.lead{background:#e9f6f3;border-left:4px solid #08786f;padding:15px 20px;margin:14px 0}
.benchmark td,.benchmark{font-weight:bold;background:#fff0d9;color:#933714}
p.benchmark{padding:14px 18px;border-left:4px solid #b64418}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}
td,th{font-variant-numeric:tabular-nums;text-align:right;padding:8px 10px;border-bottom:1px solid #dae5e8;font-size:14px}
th{background:#e8f0f3;color:#31536a}td:first-child,th:first-child{text-align:left}td:nth-child(2){font-weight:bold}
figure{margin:12px 0 18px;break-inside:avoid}figcaption{font-size:14px;margin-bottom:6px;color:#466274}
svg{width:100%;display:block}footer{font-size:13px;color:#506d7e;overflow-wrap:anywhere;border-top:1px solid #bccdd1;margin-top:24px}
@media(max-width:720px){main{margin:0;padding:20px 14px}h1{font-size:26px}td,th{font-size:13px;padding:6px}}
@media print{body{background:white}main{margin:0;padding:0}h2{break-after:avoid}.scroll{overflow:visible}tr,svg{break-inside:avoid}td,th{padding:4px;font-size:10px}}
"""


def rounded_decimal(value, digits=2):
    return Decimal(str(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def show(value, digits=2, signed=False):
    if not number(value):
        return "—"
    n = rounded_decimal(value, digits)
    return ("+" if n > 0 and signed else "") + f"{n if n else abs(n):,.{digits}f}"


def diff(a, b, factor=1):
    return delta(a, b, factor) if number(a) and number(b) else None


def points(rows, key):
    return [r["values"][key] for r in rows if number(r["values"].get(key))]


def end_value(rows, key):
    return rows[-1]["values"].get(key) if rows else None


def total(values):
    return float(sum(Decimal(str(x)) for x in values)) if values else None


def pair(rows, doc):
    def select(a, b):
        return [r for r in rows if a and a <= r["date"] <= b]

    return select(doc["start"], doc["end"]), select(doc["previous_start"], doc["previous_end"])


def daily_trends(rows, end):
    """Anchor all daily plots to the same calendar, independent of which feeds have arrived."""
    by_day = {row["date"]: row for row in rows}
    day = date.fromisoformat(end)
    calendar, working = [], []
    while len(working) < 2 * DAILY_WORKDAYS:
        open_day = is_workday(day)
        if open_day or working:
            key = day.isoformat()
            # An absent record is a gap in the plot only. Do not add it to the source or totals.
            row = by_day.get(key, {"date": key, "values": {}})
            if len(working) < DAILY_WORKDAYS:
                calendar.append(row)
            if open_day:
                working.append(row)
        day -= timedelta(days=1)
    return calendar[::-1], working[::-1]


def rate_stats(metrics, current, previous, window):
    result = []
    for m in metrics:
        key = m["id"]
        v, p = end_value(current, key), end_value(previous, key)
        values = points(window, key)
        result.append(
            dict(
                id=key,
                label=m["label"],
                last=v,
                previous=p,
                last_date=current[-1]["date"] if current else None,
                previous_date=previous[-1]["date"] if previous else None,
                change_bp=diff(v, p, 100),
                mean=mean(values) if values else None,
                low=min(values, default=None),
                high=max(values, default=None),
                count=len(values),
            )
        )
    return result


def volume_stats(metrics, current, previous, partial):
    results = []
    for m in metrics:
        key = m["id"]
        cur, pre = points(current, key), points(previous, key)
        x, y = total(cur), total(pre)
        comparable = not partial and len(cur) == len(current) and len(pre) == len(previous)
        results.append(
            dict(
                id=key,
                label=m["label"],
                total=x,
                previous=y,
                change=diff(x, y) if comparable else None,
                count=len(cur),
                previous_count=len(pre),
                average=mean(cur) if cur else None,
                previous_average=mean(pre) if pre else None,
            )
        )
    return results


def central_stats(doc):
    """Only full months contribute flows. Stock observations must be in range."""
    def month_end(cutoff):
        day = date.fromisoformat(cutoff)
        return day if (day + timedelta(days=1)).day == 1 else day.replace(day=1) - timedelta(days=1)

    def measure(data, spec, begin, finish):
        if not begin or finish < begin:
            return None, 0, None
        a, b = date.fromisoformat(begin), date.fromisoformat(finish)
        if spec["kind"] == "flow" and a.day != 1:
            a = (a.replace(day=28) + timedelta(days=4)).replace(day=1)
        if a > b:
            return None, 0, None
        rows = [r for r in data if str(a) <= r["date"] <= finish]
        values = points(rows, spec["id"])
        if spec["kind"] == "flow":
            expected = (b.year - a.year) * 12 + b.month - a.month + 1
            return (total(values) if len(values) == expected else None), len(values), str(a)
        return (end_value(rows, spec["id"]) if rows and rows[-1]["date"] == finish else None), len(values), finish

    end = month_end(doc["end"])
    prev_end = month_end(doc["previous_end"])
    if doc["template"] == "yearly" and doc["end"] < doc["period_end"]:
        # A YTD report compares like-for-like published months, never December
        # of the previous year against an incomplete current year.
        dates = [
            {r["date"] for r in doc["datasets"][k]["rows"] if doc["start"] <= r["date"] <= str(end)}
            for k in ("social", "credit")
        ]
        shared = dates[0] & dates[1]
        if shared:
            end = date.fromisoformat(max(shared))
        prev_end = end.replace(year=end.year - 1, day=1)
        prev_end = (prev_end.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    results = []
    for name in ("social", "credit"):
        ds = doc["datasets"][name]
        for m in ds["metrics"]:
            a, n, start = measure(ds["rows"], m, doc["start"], str(end))
            b, k, prior = measure(ds["rows"], m, doc["previous_start"], str(prev_end))
            results.append(dict(
                id=m["id"], label=m["label"], kind=m["kind"], value=a, previous=b, change=diff(a, b),
                count=n, previous_count=k, start=start, end=str(end) if start else None,
                previous_start=prior, previous_end=str(prev_end) if prior else None,
            ))
    return results


class Page:
    def __init__(self, doc, folder, charts):
        self.doc, self.folder, self.charts = doc, folder, charts
        self.synthetic = doc["data_mode"] == "synthetic"
        self.title = "票据市场" + TITLES.get(doc["template"], "数据查询")
        self.tag = "合成测试数据，不能作为真实行情" if self.synthetic else "票据市场统计"
        self.word = None
        if self.doc["template"]:
            from bill_word import WordReport

            self.word = WordReport(self.title, self.tag)
        self.html = [f"<header>{self.tag}</header><h1>{self.title}</h1>"]
        self.md = [f"# {self.title}", f"**{self.tag}**"]
        self.serial = 0
        self.volume_note = False

    def text(self, value, lead=False, focus=False):
        if self.word:
            self.word.text(value, lead, focus)
        self.html.append(
            ('<p class="benchmark">' if focus else '<p class="lead">' if lead else '<p>') + escape(value) + "</p>"
        )
        self.md.append(f"**{escape(value)}**" if focus else escape(value))

    def heading(self, name, *, new_page=False):
        if self.word:
            self.word.heading(name, new_page=new_page and self.charts)
        self.html.append("<h2>" + escape(name) + "</h2>")
        self.md.append("## " + escape(name))

    def table(self, columns, rows, focus=(), focus_columns=()):
        focus = set(focus)
        if self.word:
            self.word.table(columns, rows, focus, focus_columns)

        def cells(values, tag, mark=False):
            tr = '<tr class="benchmark">' if mark else '<tr>'
            result = []
            for j, v in enumerate(values):
                style = ' class="benchmark"' if j in focus_columns else ""
                result.append(f"<{tag}{style}>{escape(str(v))}</{tag}>")
            return tr + "".join(result) + "</tr>"

        def md(values):
            return (
                "| "
                + " | ".join(escape(str(v)).replace("|", r"\|").replace("\n", " ") for v in values)
                + " |"
            )

        self.html.append(
            '<div class="scroll"><table><thead>'
            + cells(columns, "th")
            + "</thead><tbody>"
            + "".join(cells(row, "td", i in focus) for i, row in enumerate(rows))
            + "</tbody></table></div>"
        )
        body = [md([f"**{v}**" if i in focus or j in focus_columns else v for j, v in enumerate(row)])
                for i, row in enumerate(rows)]
        self.md.append("\n".join([md(columns), md(["---"] + ["---:"] * (len(columns) - 1)), *body]))

    def comparison_chart(self, central):
        valid = [m for m in central if number(m["change"])]
        if not valid:
            return
        if self.word:
            self.word.changes(valid)
        scale = max(abs(m["change"]) for m in valid) or 1
        base = 490
        height = 42 * len(valid) + 46
        svg = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 {height}">',
            f'<rect width="900" height="{height}" fill="#f1f6f7" rx="10"/>',
            f'<path d="M{base},5 V{height - 29}" stroke="#9faeb8"/>',
        ]
        for i, m in enumerate(valid):
            y = 26 + i * 42
            width = 255 * m["change"] / scale
            color = "#147a70" if width >= 0 else "#bd622c"
            svg.extend(
                [
                    f'<text x="15" y="{y}" font-size="15" fill="#18384c">{escape(m["label"])}</text>',
                    f'<rect x="{min(base, base + width)}" y="{y - 13}" width="{abs(width)}" height="16" fill="{color}"/>',
                    f'<text x="882" y="{y}" text-anchor="end" fill="{color}">{show(m["change"], 2, True)}</text>',
                ]
            )
        svg.append(f'<text x="15" y="{height - 11}" font-size="13" fill="#536875">{self.tag}</text></svg>')
        self.write_chart("央行指标较前期增减（亿元）", "".join(svg))

    def write_chart(self, name, svg):
        self.serial += 1
        filename = f"chart-{self.serial:02d}.svg"
        (self.folder / filename).write_text(svg, encoding="utf-8")
        self.html.append("<figure><figcaption>" + escape(name) + "</figcaption>" + svg + "</figure>")
        self.md.append(f"![{escape(name)}]({filename})")

    def plot(self, name, metrics, rows, chart="trend"):
        if not self.charts or not rows:
            return
        if self.doc["template"] != "daily" and metrics and all(m["kind"] == "rate" for m in metrics):
            rows = rate_rows(rows, metrics)
        metrics = [m for m in metrics if points(rows, m["id"])]
        if not metrics:
            return
        if chart == "curve" and len(metrics) < 2:
            return
        if (chart == "trend" and all(m["group"] in VOLUME for m in metrics)
                and self.doc["datasets"]["market"]["query"]["granularity"] == "daily"):
            self.volume_plots(name, metrics, rows)
        else:
            self.draw(name, metrics, rows, chart)

    def volume_plots(self, name, metrics, rows):
        # Only the second plot is filtered. Statistics, exports and comparisons keep every record.
        working = [r for r in rows if is_workday(date.fromisoformat(r["date"]))]
        if not self.volume_note:
            span = display_range(rows[0]["date"], rows[-1]["date"])
            note = f"图示区间为 {span}。全日期图含周末和节假日，工作日图跳过休息日，保留调休上班日。"
            if self.doc["template"]:
                note += "合计与日均按全日期有效记录计算。"
            years = {d[:4] for d in workday_overrides()}
            if any(r["date"][:4] not in years for r in rows):
                note += "未收录节假日安排的年份按周一至周五估算工作日。"
            self.text(note)
            self.volume_note = True

        unit = metrics[0]["unit"]
        title = name.removesuffix(f"（{unit}）")
        for label, sample, note in [
            ("全日期", rows, "含周末和节假日"),
            ("工作日", working, "剔除休息日，保留调休上班日"),
        ]:
            active = [m for m in metrics if points(sample, m["id"])]
            if not active:
                self.text(f"{title}在图示区间内无工作日数据，未绘制工作日图。")
                continue
            caption = f"{title}　{label} {len(sample)} 天（{unit}）"
            self.draw(caption, active, sample, "trend", f"{label} {len(sample)} 天，{note}")

    def draw(self, name, metrics, rows, chart, scope=None):
        if self.word:
            self.word.plot(name, metrics, rows, chart)
        svg = svg_chart(dict(metrics=metrics, rows=rows, data_mode=self.doc["data_mode"], scope=scope,
                             fixed_dates=self.doc["template"] == "daily"), chart)
        self.write_chart(name, svg)

    def groups(self, ds, rows, choice="trend"):
        groups = defaultdict(list)
        for m in ds["metrics"]:
            if points(rows, m["id"]):
                groups[m["group"], m["unit"]].append(m)
        for (group, unit), specs in groups.items():
            title = {"bill_rate": "票据利率", "shibor": "SHIBOR", "credit": "信贷余额", **VOLUME}.get(
                group, group.replace("social_", "社融")
            )
            kind = "heatmap" if choice == "heatmap" and specs[0]["kind"] == "rate" else "trend"
            if choice == "curve" and group == "bill_rate" and len(specs) > 1:
                self.plot("票据期限曲线", specs, rows, "curve")
                continue
            step = 8 if kind == "heatmap" else 4
            for offset in range(0, len(specs), step):
                self.plot(f"{title}（{unit}）", specs[offset : offset + step], rows, kind)

    def finish(self):
        self.html.append("<footer>")
        if self.word:
            self.word.notes = True
        self.text(NOTICE)
        self.html.append("</footer>")
        base = self.folder / ("report" if self.doc["template"] else "query")
        if self.word:
            self.word.save(base.with_suffix(".docx"))
        base.with_suffix(".md").write_text("\n\n".join(self.md) + "\n", encoding="utf-8")
        base.with_suffix(".html").write_text(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>'
            + self.title
            + "</title><style>"
            + CSS
            + "</style><main>"
            + "".join(self.html)
            + "</main></html>",
            encoding="utf-8",
        )


def query_page(page, chart):
    market = page.doc["datasets"].get("market")
    if market and any(m["id"] == BENCHMARK for m in market["metrics"]):
        quoted = [r for r in market["rows"] if number(r["values"].get(BENCHMARK))]
        if quoted:
            first, last = quoted[0], quoted[-1]
            msg = f"{last['date']}，6M 票据利率为 {show(last['values'][BENCHMARK], 4)}%"
            if first != last:
                change = diff(last["values"][BENCHMARK], first["values"][BENCHMARK], 100)
                msg += f"，较 {first['date']} 变动 {show(change, 2, True)} BP"
            page.text(msg + "。", focus=True)
        else:
            page.text("查询期间无有效的 6M 票据利率。", focus=True)
    for ds in page.doc["datasets"].values():
        rows = ds["rows"]
        page.heading(ds["name"])
        if not rows:
            page.text("指定区间没有记录。")
            continue
        table = []
        for m in ds["metrics"]:
            present = [r for r in rows if number(r["values"].get(m["id"]))]
            digits = 4 if m["kind"] == "rate" else 2
            table.append(
                [
                    m["label"],
                    m["unit"],
                    present[-1]["date"] if present else "—",
                    show(end_value(present, m["id"]), digits),
                    len(present),
                ]
            )
        page.table(["指标", "单位", "最近有效日期", "当日数值", "有效数"], table,
                   [i for i, m in enumerate(ds["metrics"]) if m["id"] == BENCHMARK])
        page.groups(ds, rows, chart)


def display_range(first, last):
    if not first:
        return "无对比记录"
    return first if first == last else f"{first} 至 {last}"


def benchmark_summary(stats, daily):
    rate = next((m for m in stats if m["id"] == BENCHMARK), None)
    if not rate or not number(rate["last"]):
        return "6M 票据利率在报告期内无有效报价，无法计算变动。"
    value = f"{rate['last_date']}，6M 票据利率为 {show(rate['last'], 4)}%"
    change = rate["change_bp"]
    if number(change):
        move = ("上行" if change > 0 else "下行") + f" {show(abs(change))} BP" if change else "持平"
        value += f"，较 {rate['previous_date']} {move}"
    else:
        value += "，对比期无可比报价"
    if rate["count"] > 1 and rate["low"] == rate["high"]:
        scope = f"近 {DAILY_WORKDAYS} 个工作日内" if daily else "报告期内"
        value += f"。{scope} {rate['count']} 个报价日均为 {show(rate['mean'], 4)}%，期间未发生变化"
    elif rate["count"] > 1:
        scope = f"近 {DAILY_WORKDAYS} 个工作日的有效报价" if daily else "报告期"
        value += f"。{scope}均值为 {show(rate['mean'], 4)}%，区间为 {show(rate['low'], 4)}% 至 {show(rate['high'], 4)}%"
    return value + "。"


def average_summary(period, label):
    rates = period["bill_rate"]
    six = next((m for m in rates if m["id"] == BENCHMARK), None)
    if not six or six["mean"] is None:
        return f"{period['end']}，6M 票据利率{label}样本不足，无法计算环比。"
    message = f"{period['end']}，6M 票据利率{label}为 {show(six['mean'], 4)}%"
    bp = six["change_bp"]
    if bp is None:
        return message + "，对比期样本不足。"
    direction = "持平" if not rounded_decimal(bp) else ("上行" if bp > 0 else "下行") + f" {show(abs(bp))} BP"
    return message + f"，较 {period['previous_end']} {direction}。"


def rates_table(page, period):
    rates = period["bill_rate"]
    page.table(
        ["票据期限", period["end"], period["previous_end"], "环比 BP", "样本数"],
        [[m["tenor"], show(m["mean"], 4), show(m["previous_mean"], 4),
          show(m["change_bp"], 2, True), f"{m['count']} / {m['previous_count']}"] for m in rates],
        [i for i, m in enumerate(rates) if m["id"] == BENCHMARK],
    )


def moving_section(page, series):
    latest = series[-1]
    page.heading("票据利率与业务量 · 10 个工作日移动平均", new_page=True)
    page.text(average_summary(latest, "移动均值"), focus=True)
    page.text(f"本次取 {latest['start']} 至 {latest['end']}，对比 {latest['previous_start']} 至 {latest['previous_end']}。"
              "各项须有 10 个有效工作日，样本数依次为本次和上次。")
    page.heading("票据利率移动均值（%）")
    rates_table(page, latest)
    page.heading("业务量移动均值（亿元）")
    amounts = latest["volumes"]
    names = [VOLUME[m["id"].removesuffix("_total")] for m in amounts]
    moves = []
    for name, m in zip(names, amounts):
        pct = m["change_pct"]
        if pct is not None:
            move = "持平" if not rounded_decimal(pct) else ("增加" if pct > 0 else "减少") + show(abs(pct)) + "%"
        elif m["previous_mean"] == 0:
            move = "对比均值为零"
        else:
            move = "样本不足"
        moves.append(name + move)
    page.text("与上一工作日的移动均值相比，" + "，".join(moves) + "。")
    page.table(
        ["业务类型", latest["end"], latest["previous_end"], "增减", "环比 %", "样本数"],
        [[name, show(m["mean"]), show(m["previous_mean"]), show(m["change"], 2, True),
          show(m["change_pct"], 2, True), f"{m['count']} / {m['previous_count']}"]
         for name, m in zip(names, amounts)],
    )
    page.heading("近 10 个工作日的移动均值与环比")
    table = []
    for point in series:
        rate = next((m for m in point["bill_rate"] if m["id"] == BENCHMARK), {})
        row = [point["end"], show(rate.get("mean"), 4), show(rate.get("change_bp"), 2, True)]
        for m in point["volumes"]:
            row.extend([show(m["mean"]), show(m["change_pct"], 2, True)])
        table.append(row)
    page.table(["截至日", "6M %", "环比 BP", "承兑", "环比 %", "贴现", "环比 %", "转贴现", "环比 %"],
               table, focus_columns=(1, 2))
    page.text("业务量单位为亿元。环比按未舍入的移动均值计算。")


def monthly_section(page, months):
    for offset in range(0, len(months), 12):
        block = months[offset:offset + 12]
        latest = block[-1]
        rates = latest["bill_rate"]
        page.heading("票据利率月均值与环比", new_page=True)
        page.text(average_summary(latest, "月内均值" if latest["partial"] else "月均值"), focus=True)
        span = display_range(latest["start"], latest["end"])
        prior = display_range(latest["previous_start"], latest["previous_end"])
        page.text(f"按自然月内各期限有效报价取平均。{span} 与 {prior} 比较。"
                  + ("未满月按月初至截止日与上月同期比较。" if latest["partial"] else ""))
        if len(block) == 1:
            page.heading("各期限平均利率（%）")
            rates_table(page, latest)
            page.text("列头为统计截止日，样本数依次为本月与上月的有效报价天数。")
        elif rates:
            columns = ["月份"] + [m["tenor"] for m in rates]
            focus = [i + 1 for i, rate in enumerate(rates) if rate["id"] == BENCHMARK]
            levels = [[block[0]["previous_start"][:7]] + [show(m["previous_mean"], 4) for m in block[0]["bill_rate"]]]
            changes = []
            for month in block:
                if month["partial"]:
                    levels.append([month["previous_end"] + "*"] + [show(m["previous_mean"], 4) for m in month["bill_rate"]])
                label = month["end"] + "*" if month["partial"] else month["end"][:7]
                levels.append([label] + [show(m["mean"], 4) for m in month["bill_rate"]])
                changes.append([label] + [show(m["change_bp"], 2, True) for m in month["bill_rate"]])
            page.heading("各期限月均利率（%）")
            page.table(columns, levels, focus_columns=focus)
            page.heading("较上月变动（BP）")
            page.table(columns, changes, focus_columns=focus)
            if latest["partial"]:
                page.text("带 * 的日期表示从当月 1 日至该日的均值。")
        valid = [m for m in rates if m["change_bp"] is not None]
        if valid:
            rounded = [rounded_decimal(m["change_bp"]) for m in valid]
            up = sum(v > 0 for v in rounded)
            down = sum(v < 0 for v in rounded)
            line = f"{latest['end'][:7]}，{up} 个期限上行，{down} 个下行，{len(valid) - up - down} 个持平。"
            if up or down:
                biggest = max(valid, key=lambda m: abs(m["change_bp"]))
                line += f"{biggest['tenor']} 变动最大（{show(biggest['change_bp'], 2, True)} BP）。"
            page.text(line)
            if len(block) <= 4 and len(valid) >= 2:
                ids = {m["id"] for m in valid}
                specs = [m for m in page.doc["datasets"]["market"]["metrics"] if m["id"] in ids]
                page.plot("各期限月均利率对比（%）", specs, [
                    {"date": prior, "values": {m["id"]: m["previous_mean"] for m in valid}},
                    {"date": span, "values": {m["id"]: m["mean"] for m in valid}},
                ], "curve")


def report_page(page):
    doc = page.doc
    market = doc["datasets"]["market"]
    rows = market["rows"]
    cur, pre = pair(rows, doc)
    daily = doc["template"] == "daily"
    partial = doc["end"] < doc["period_end"] and doc["template"] != "yearly"
    groups = defaultdict(list)
    for m in market["metrics"]:
        groups[m["group"]].append(m)
    stats = doc["statistics"] = {}
    volume_window, history_days = daily_trends(rows, doc["end"]) if daily and cur else (cur, [])
    working = history_days[-DAILY_WORKDAYS:]
    if working:
        stats["trend_window"] = {
            "start": working[0]["date"], "end": working[-1]["date"],
            "workdays": [r["date"] for r in working],
        }
    samples = {}
    for group in ("bill_rate", "shibor"):
        specs = groups[group]
        current = rate_rows(cur, specs)
        previous = rate_rows(pre, specs)
        if daily:
            previous = [r for r in rate_rows(rows, specs) if r["date"] < doc["start"]][-1:]
        elif not previous and doc["template"] == "weekly":
            # Extra monthly context must not turn a stale quote into the weekly comparison.
            day = str(prior_workday(date.fromisoformat(doc["start"]), {}))
            previous = rate_rows([r for r in rows if r["date"] == day], specs)
        window = working if daily else current
        samples[group] = current, previous, window
        stats[group] = rate_stats(specs, current, previous, window)

    stats["benchmark_summary"] = benchmark_summary(stats["bill_rate"], daily)
    page.text(stats["benchmark_summary"], focus=True)
    baseline = display_range(doc["previous_start"], doc["previous_end"])
    page.text(f"对比期为 {baseline}。报告期有 {len(cur)} 条市场记录，对比期有 {len(pre)} 条。")
    if partial:
        page.text("仅统计截至日已有记录，不比较未结束期间与完整对比期的业务总量。")
    if not cur:
        page.text("报告期内没有市场日记录，未借用其他日期的行情。")
    elif daily:
        span = display_range(working[0]["date"], working[-1]["date"])
        page.text(f"趋势图与利率统计覆盖近 {len(working)} 个工作日（{span}）。缺值留空，仅统计有效数据。")
    for group, heading, keys in [
        ("bill_rate", "票据利率", ("bill_rate_1m", "bill_rate_3m", "bill_rate_6m")),
        ("shibor", "SHIBOR 资金利率", ("shibor_on", "shibor_1w", "shibor_3m", "shibor_6m")),
    ]:
        current, previous, window = samples[group]
        page.heading(heading + "（%）")
        specs = groups[group]
        if not current and not previous:
            page.text("报告期及对比期暂无有效报价。")
            continue
        current_day = current[-1]["date"] if current else "无报价"
        previous_day = previous[-1]["date"] if previous else "无报价"
        page.table(
            ["期限", current_day, previous_day, "变动 BP", "均值", "最低", "最高", "样本"],
            [
                [
                    x["id"].split("_")[-1].upper(),
                    show(x["last"], 4),
                    show(x["previous"], 4),
                    show(x["change_bp"], 2, True),
                    show(x["mean"], 4),
                    show(x["low"], 4),
                    show(x["high"], 4),
                    x["count"],
                ]
                for x in stats[group]
            ],
            [i for i, m in enumerate(specs) if m["id"] == BENCHMARK],
        )
        page.plot(heading + "走势", [s for s in specs if s["id"] in keys], window)
        if group == "bill_rate" and previous and current:
            page.plot(f"票据期限曲线　{previous_day} 与 {current_day}", specs, [previous[-1], current[-1]], "curve")
    page.heading("期限及资金利差（BP）")
    current, previous, _ = samples["bill_rate"]
    spreads = []
    for a, b, label in [
        ("bill_rate_6m", "bill_rate_3m", "票据 6M - 3M"),
        ("bill_rate_6m", "bill_rate_1m", "票据 6M - 1M"),
        ("bill_rate_3m", "shibor_3m", "票据 3M - SHIBOR 3M"),
        ("bill_rate_6m", "shibor_6m", "票据 6M - SHIBOR 6M"),
    ]:
        x, y = [diff(end_value(sample, a), end_value(sample, b), 100) for sample in (current, previous)]
        spreads.append(dict(label=label, current=x, previous=y, change=diff(x, y)))
    stats["spreads"] = spreads
    page.table(
        ["利差", current[-1]["date"] if current else "无报价",
         previous[-1]["date"] if previous else "无报价", "变动"],
        [[s["label"], show(s["current"]), show(s["previous"]), show(s["change"], 2, True)] for s in spreads],
        [i for i, s in enumerate(spreads) if s["label"].startswith("票据 6M")],
    )
    page.heading("承兑、贴现及转贴现业务量")
    totals = [m for key in VOLUME for m in groups[key] if m["id"].endswith("_total")]
    volumes = stats["volumes"] = volume_stats(totals, cur, pre, partial)
    if not any(x["count"] for x in volumes):
        page.text("单位为亿元。本期暂无三类业务量合计数据。样本列为本期和对比期有效记录数。")
    else:
        page.text("单位为亿元。按各自有效记录汇总，样本列依次列出本期和前期记录数。")
    page.table(
        ["业务", "本期合计", "前期合计", "增减", "本期日均", "前期日均", "样本"],
        [
            [
                VOLUME[x["id"].removesuffix("_total")],
                show(x["total"]),
                show(x["previous"]),
                show(x["change"], 2, True),
                show(x["average"]),
                show(x["previous_average"]),
                f"{x['count']} / {x['previous_count']}",
            ]
            for x in volumes
        ],
    )
    page.plot("业务量走势（亿元）", totals, volume_window)
    if "social" in doc["datasets"]:
        page.heading("央行社融与人民币信贷")
        central = stats["central"] = central_stats(doc)
        flow = next((m for m in central if m["kind"] == "flow"), None)
        balance = next((m for m in central if m["kind"] == "stock"), None)
        page.text("单位为亿元。四大行票据融资已计入金融机构票据融资。")
        if flow and flow["start"]:
            span = display_range(flow["start"], flow["end"])
            prior = display_range(flow["previous_start"], flow["previous_end"])
            page.text(f"增量按完整月份汇总，统计期为 {span}，对比期为 {prior}。")
        else:
            page.text("报告期未覆盖完整月份，未折算月度增量。")
        if not (balance and balance["end"]):
            page.text("报告期内无月末余额数据。")
        page.table(
            ["指标", "口径", balance["end"] if balance and balance["end"] else "无月末",
             balance["previous_end"] if balance and balance["previous_end"] else "无月末", "增减"],
            [
                [
                    m["label"],
                    "期间增量" if m["kind"] == "flow" else "期末余额",
                    show(m["value"]),
                    show(m["previous"]),
                    show(m["change"], 2, True),
                ]
                for m in central
            ],
        )
        if page.charts:
            page.comparison_chart(central)

    if daily:
        series = stats["moving_averages"] = moving_averages(history_days, groups["bill_rate"], totals)
        if series:
            moving_section(page, series)
    else:
        months = stats["monthly_averages"] = monthly_averages(rows, groups["bill_rate"], doc["start"], doc["end"])
        monthly_section(page, months)


def render(doc, folder, charts=True, chart="trend"):
    page = Page(doc, folder, charts)
    page.text(display_range(doc["start"], doc["end"]))
    if doc["template"]:
        report_page(page)
    else:
        query_page(page, chart)
    page.finish()
