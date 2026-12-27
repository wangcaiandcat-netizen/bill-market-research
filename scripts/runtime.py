"""Portable, deterministic market calculations and file outputs. No DeepFin imports."""

import copy
import html
import io
import math
import re
import statistics
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

COLORS = ["#4578ed", "#13b6a2", "#ba83ef", "#f3ad54", "#ed748c", "#7b9cac"]
VERSION = "1.5.0"
BENCHMARK = "bill_rate_6m"
ACCENT = "#B64418"
NOTICE = "数据来源：人民银行和上海票交所。由公开互联网渠道获得，仅供参考，不构成投资建议"
YUAN_PER_YI = Decimal("100000000")


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def rate_rows(rows, metrics):
    """A holiday can have bill volumes but no quotes. Keep partial quote days."""
    keys = [m["id"] for m in metrics if m["kind"] == "rate"]
    return [row for row in rows if any(number(row["values"].get(k)) for k in keys)]


def line_axis(values, *, rate):
    """Use identical limits and tick precision in SVG and editable Word line charts."""
    values = [v for v in values if number(v)]
    bottom, top = Decimal(str(min(values))), Decimal(str(max(values)))
    span = top - bottom
    # Give a flat rate 1 bp of headroom. Scale a flat amount to its magnitude.
    pad = span * Decimal("0.08")
    if not span:
        pad = Decimal("0.01") if rate else max(abs(top) * Decimal("0.05"), Decimal("0.01"))
    target = (span + 2 * pad) / 6
    base = Decimal(10) ** target.adjusted()
    step = min((base * i for i in (1, 2, Decimal("2.5"), 5, 10)), key=lambda s: abs(s - target))
    lo = ((bottom - pad) / step).to_integral_value(rounding=ROUND_FLOOR) * step
    hi = ((top + pad) / step).to_integral_value(rounding=ROUND_CEILING) * step
    if bottom >= 0:
        lo = max(lo, Decimal(0))
    digits = max(1 if rate else 0, -step.normalize().as_tuple().exponent)
    return float(lo), float(hi), float(step), digits


def delta(a, b, scale=1):
    return float((Decimal(str(a)) - Decimal(str(b))) * scale)


def output_amounts(dataset, analysis):
    """Convert export values to 亿元 without mutating API data or scaling twice.

    snapshot_id continues to identify the source API response. source_unit on
    converted metadata preserves its original unit for reconciliation.
    """
    output, facts = copy.deepcopy(dataset), copy.deepcopy(analysis)
    money_ids = {m["id"] for m in dataset["metrics"] if m["unit"] == "元"}

    def convert(value):
        return float(Decimal(str(value)) / YUAN_PER_YI) if number(value) else value

    for metric in output["metrics"]:
        if metric["id"] in money_ids:
            metric.update(unit="亿元", source_unit="元")
    for row in output["rows"]:
        for metric_id in money_ids:
            if metric_id in row["values"]:
                row["values"][metric_id] = convert(row["values"][metric_id])
    money_stats = {s["id"] for s in analysis["stats"] if s["unit"] == "元"}
    for stat in facts["stats"]:
        if stat["id"] in money_stats:
            stat.update(unit="亿元", source_unit="元")
            if stat.get("change_unit") == "元":
                stat["change_unit"] = "亿元"
            for name in ("first", "last", "change", "mean", "median", "min", "max", "total"):
                if name in stat:
                    stat[name] = convert(stat[name])
    units = {s["id"]: s["unit"] for s in facts["stats"]}
    for share in facts.get("shares", []):
        if share["id"] in money_stats:
            share["total"] = convert(share["total"])
        share["total_unit"] = units[share["id"]]
    return output, facts


def fmt(value, unit="", signed=False):
    if not number(value):
        return "暂无数据"
    sign = "+" if signed and value > 0 else ""
    if unit in {"元", "亿元"}:
        amount = Decimal(str(value)) / YUAN_PER_YI if unit == "元" else Decimal(str(value))
        return f"{sign}{amount:,.2f} 亿元"
    return f"{sign}{value:,.4f}".rstrip("0").rstrip(".") + (f" {unit}" if unit else "")


def analyze(dataset):
    rows = dataset["rows"]
    quoted = rate_rows(rows, dataset["metrics"])
    stats, observations, shares = [], [], []
    for metric in dataset["metrics"]:
        points = [(r["date"], r["values"].get(metric["id"])) for r in rows if number(r["values"].get(metric["id"]))]
        if not points:
            stats.append({**metric, "count": 0, "missing": len(rows), "first": None, "last": None, "change": None})
            continue
        values = [p[1] for p in points]
        scale = 100 if metric["kind"] == "rate" else 1
        change = delta(values[-1], values[0], scale) if len(values) > 1 else None
        lower = sum(x < values[-1] for x in values)
        tied = sum(x == values[-1] for x in values)
        diffs = [delta(values[i], values[i - 1], 100) for i in range(1, len(values))] if metric["kind"] == "rate" and len(points) == len(quoted) else []
        s = {**metric, "count": len(values), "missing": len(rows) - len(values), "first": values[0], "last": values[-1],
             "first_date": points[0][0], "last_date": points[-1][0], "change": change,
             "change_unit": "bp" if scale == 100 else metric["unit"], "mean": statistics.mean(values),
             "median": statistics.median(values), "min": min(values), "max": max(values),
             "min_date": points[values.index(min(values))][0], "max_date": points[values.index(max(values))][0],
             "total": float(sum(Decimal(str(v)) for v in values)) if metric["kind"] == "flow" else None,
             "percentile": (lower + tied * 0.5) / len(values) * 100,
             "volatility_bp": statistics.stdev(diffs[-20:]) if metric["kind"] == "rate" and len(diffs) >= 20 else None}
        stats.append(s)
        if len(observations) < 4:
            if metric["kind"] == "rate":
                observations.append(f"{metric['label']}在 {s['last_date']} 为 {fmt(s['last'], '%')}，较 {s['first_date']} 变化 {fmt(change, 'bp', True)}，区间范围 {fmt(s['min'], '%')} 至 {fmt(s['max'], '%')}。")
            elif metric["kind"] == "flow":
                observations.append(f"{metric['label']}在 {len(values)} 个有效记录期内合计 {fmt(s['total'], s['unit'])}，每个有效记录期均值 {fmt(s['mean'], s['unit'])}。")
            else:
                observations.append(f"{metric['label']}期末为 {fmt(s['last'], s['unit'])}，较区间首期变化 {fmt(change, s['unit'], True)}；余额不跨期加总。")
    by_id = {s["id"]: s for s in stats}
    for group in ("acceptance_volume", "discount_volume", "rediscount_volume"):
        total = by_id.get(group + "_total")
        if not total or not total.get("total"):
            continue
        for suffix in ("bank", "finance", "commercial"):
            part = by_id.get(group + "_" + suffix)
            if part and part.get("total") is not None and part["count"] == total["count"] and part["missing"] == 0:
                shares.append({"id": part["id"], "label": part["label"], "value": part["total"] / total["total"] * 100, "total": part["total"]})
    spread = None
    if "bill_rate_6m" in by_id and "bill_rate_3m" in by_id:
        points = [{"date": r["date"], "value": delta(r["values"]["bill_rate_6m"], r["values"]["bill_rate_3m"], 100)} for r in rows if number(r["values"].get("bill_rate_6m")) and number(r["values"].get("bill_rate_3m"))]
        if points:
            spread = {"label": "6M − 3M 期限利差", "last": points[-1]["value"], "date": points[-1]["date"], "points": points}
    correlation = None
    rate_metrics = [s for s in stats if s["kind"] == "rate" and s["count"]]
    if len(rate_metrics) >= 2:
        left, right = rate_metrics[:2]
        pairs = []
        for prev, cur in zip(quoted, quoted[1:]):
            vals = [prev["values"].get(left["id"]), cur["values"].get(left["id"]), prev["values"].get(right["id"]), cur["values"].get(right["id"])]
            if all(number(x) for x in vals):
                pairs.append((delta(vals[1], vals[0], 100), delta(vals[3], vals[2], 100)))
        if len(pairs) >= 30 and statistics.pstdev(p[0] for p in pairs) and statistics.pstdev(p[1] for p in pairs):
            correlation = {"label": f"{left['label']} / {right['label']}", "value": statistics.correlation([p[0] for p in pairs], [p[1] for p in pairs]), "n": len(pairs)}
    return {"version": VERSION, "stats": stats, "observations": observations, "shares": shares, "spread": spread, "correlation": correlation,
            "method_notes": ["历史位置仅指本次查询区间，非全历史分位；不足 60 个观测仅供描述。", "滚动波动为最近 20 个相邻记录期 bp 变动的样本标准差，缺数时不计算，未年化。", "相关性使用相邻记录期变动且至少 30 组样本，仅为统计关联。", "利率变化以 bp 表达；所有导出金额统一为亿元，API 原始金额为元，换算比例为 1 亿元 = 100000000 元。"]}


def svg_chart(dataset, kind="trend"):
    """Offline SVG with escaped labels; null values break line segments."""
    rows, metrics = dataset["rows"], dataset["metrics"]
    if (not dataset.get("fixed_dates") and dataset.get("data_mode") in {"live", "synthetic"}
            and metrics and all(m["kind"] == "rate" for m in metrics)):
        rows = rate_rows(rows, metrics)
        if not rows:
            return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 110"><text x="30" y="60">期间无报价。</text></svg>'
    if kind == "curve":
        order = ["1d", "7d", "1m", "2m", "3m", "4m", "5m", "6m"]
        tenors = [m for tenor in order for m in metrics if m["id"] == "bill_rate_" + tenor]
        if len(tenors) < 2:
            return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 110"><text x="30" y="60">期限曲线需要至少两个票据期限。</text></svg>'
        endpoints = [rows[0], rows[-1]]
        rows = [{"date": m["id"].removeprefix("bill_rate_").upper(), "values": {f"curve{i}": r["values"].get(m["id"]) for i, r in enumerate(endpoints)}} for m in tenors]
        metrics = [{"id": f"curve{i}", "label": r["date"], "unit": "%", "kind": "rate"} for i, r in enumerate(endpoints)]
    rate_metrics = [m for m in metrics if m["kind"] == "rate"]
    if kind == "heatmap" and not rate_metrics:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 110"><text x="30" y="60">期限热力图需要至少一个利率指标。</text></svg>'
    rate_line = kind != "heatmap" and metrics and metrics[0]["kind"] == "rate"
    volume_line = kind == "trend" and metrics and metrics[0].get("group") in {
        "acceptance_volume", "discount_volume", "rediscount_volume"
    } and metrics[0]["unit"] == "亿元"
    height = 426 if rate_line or volume_line else 330
    plot_height = height - 138
    label_y = height - 58
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 {height}" role="img" aria-label="市场数据图表">',
             f'<rect width="900" height="{height}" rx="12" fill="#f6f8fc"/>']
    if kind == "heatmap" and rate_metrics:
        metrics = rate_metrics[:8]
        visible = rows[-24:]
        for y, metric in enumerate(metrics):
            focus = metric["id"] == BENCHMARK
            color, weight = (ACCENT, "bold") if focus else ("#43506a", "normal")
            parts.append(f'<text x="12" y="{62+y*27}" fill="{color}" font-weight="{weight}" font-size="12">{html.escape(metric["label"])}</text>')
            for x, row in enumerate(visible):
                value = row["values"].get(metric["id"])
                light = max(35, min(92, 92 - float(value or 0)*22))
                fill = f"hsl(222 76% {light}%)" if number(value) else "#e2e7ef"
                parts.append(f'<rect x="{165+x*28}" y="{45+y*27}" width="25" height="24" rx="3" fill="{fill}"><title>{row["date"]}: {html.escape(fmt(value, "%"))}</title></rect>')
        parts.append(f'<text x="165" y="290" font-size="12" fill="#52617a">{visible[0]["date"]} — {visible[-1]["date"]} · 利率水平（%），灰色为缺失</text>')
    else:
        metrics = [m for m in metrics if m["unit"] == metrics[0]["unit"]][:4]
        values = [r["values"].get(m["id"]) for r in rows for m in metrics if number(r["values"].get(m["id"]))]
        if not values:
            parts.append('<text x="60" y="150">没有可绘制的数值</text>')
        else:
            if rate_line or volume_line:
                low, high, step, digits = line_axis(values, rate=rate_line)
                intervals = round((high - low) / step)
            else:
                low, high = min(values), max(values)
                pad = (high-low)*0.15 or max(abs(high)*0.05, 0.01)
                low, high = low-pad, high+pad
                intervals = 4
            left = 140 if metrics[0]["unit"] == "亿元" else 100
            for i in range(intervals + 1):
                y = 50 + i * plot_height / intervals
                v = high - (high-low)*i/intervals
                if rate_line or volume_line:
                    unit = "%" if rate_line else " 亿元"
                    label = f"{round(v, digits) or 0:,.{digits}f}{unit}"
                else:
                    label = fmt(v, metrics[0]["unit"])
                parts.append(f'<line x1="{left}" y1="{y}" x2="855" y2="{y}" stroke="#dfe5ef"/><text x="{left-9}" y="{y+4}" text-anchor="end" font-size="13" fill="#506779">{html.escape(label)}</text>')
            for j, metric in enumerate(metrics):
                focus = metric["id"] == BENCHMARK
                color = ACCENT if focus else COLORS[j]
                width = 4.5 if focus else 2.5
                segments, current = [], []
                for i, row in enumerate(rows):
                    value = row["values"].get(metric["id"])
                    if number(value):
                        current.append(f'{left+(855-left)*i/max(1,len(rows)-1):.2f},{50+plot_height*(high-value)/(high-low):.2f}')
                    elif current:
                        segments.append(current)
                        current = []
                if current:
                    segments.append(current)
                for segment in segments:
                    if len(segment) == 1:
                        x, y = segment[0].split(',')
                        parts.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{color}"/>')
                    else:
                        parts.append(f'<polyline points="{" ".join(segment)}" fill="none" stroke="{color}" stroke-width="{width}"/>')
                if kind == "curve" and rows[-1]["date"] == "6M":
                    v = rows[-1]["values"].get(metric["id"])
                    if number(v):
                        parts.append(f'<circle cx="855" cy="{50+plot_height*(high-v)/(high-low):.2f}" r="6" fill="{color}" stroke="{ACCENT}" stroke-width="2"/>')
                name = metric["label"]
                display = name if kind == "curve" or len(name) <= 15 else name[:14]+"…"
                weight = "bold" if focus else "normal"
                spacing = 400 if kind == "curve" else 219
                parts.append(f'<text x="{25+j*spacing}" y="24" font-size="14" font-weight="{weight}" fill="{color}"><title>{html.escape(name)}</title>{html.escape(display)}</text>')
            # Keep dates legible and aligned across the three ten-day plots.
            n = len(rows)
            show_all = kind == "curve" or (dataset.get("fixed_dates") and n <= 10)
            ticks = range(n) if show_all or n <= 5 else sorted({round((n - 1) * p / 4) for p in range(5)})
            for idx in ticks:
                label = rows[idx]["date"]
                x = left + (855 - left) * idx / max(1, n - 1)
                focus = kind == "curve" and label == "6M"
                color = ACCENT if focus else "#60708a"
                size = 14 if focus else 12 if n == 10 and show_all else 13
                weight = "bold" if focus else "normal"
                parts.append(f'<text x="{x:.2f}" y="{label_y}" text-anchor="middle" font-size="{size}" font-weight="{weight}" fill="{color}">{html.escape(label)}</text>')
            if len(metrics) < len(dataset["metrics"]) and kind != "curve":
                parts.append(f'<text x="75" y="{height-36}" font-size="11" fill="#60708a">走势仅展示前四条同单位序列；Excel 与 JSON 保留全部指标。</text>')
    tag = "业务库数据" if dataset.get("data_mode") == "live" else "合成测试数据"
    if dataset.get("scope"):
        parts.append(f'<text x="22" y="{height-16}" font-size="13" fill="#415c6e">{html.escape(dataset["scope"])}</text>')
    parts.append(f'<text x="855" y="{height-16}" text-anchor="end" font-size="11" fill="#8d5d31">{tag}</text></svg>')
    return "".join(parts)


def report_markdown(dataset, analysis, template="weekly"):
    anchor = date.fromisoformat(dataset["query"]["end_date"])
    start = anchor if template == "daily" else anchor-timedelta(days=anchor.weekday())
    period_rows = [r for r in dataset["rows"] if str(start) <= r["date"] <= str(anchor)]
    label = "日报" if template == "daily" else "周报"
    title = f"票据市场{label} · {start} 至 {anchor}" if template == "weekly" else f"票据市场日报 · {anchor}"
    lines = [f"# {title}", "", "**合成测试数据，不代表真实市场行情。**", "", f"查询回看区间：{dataset['coverage']['start']} 至 {dataset['coverage']['end']}。数据快照：{dataset['snapshot_id']}。", ""]
    if not period_rows:
        return "\n".join(lines + ["## 数据状态", "", "所选报告期间尚无记录，未使用其他日期冒充报告期间的行情。", "", NOTICE])
    previous = [r for r in dataset["rows"] if r["date"] < str(start)]
    subset = {**dataset, "rows": period_rows}
    stats = analyze(subset)["stats"]
    lines.extend(["## 市场概览", "", f"报告期间有 {len(period_rows)} 个模拟记录日，实际覆盖 {period_rows[0]['date']} 至 {period_rows[-1]['date']}。"])
    if template == "weekly" and anchor.weekday() < 6:
        lines.append("本周尚未完结，当前为阶段性周报；期间发生额不直接与完整周总额比较。")
    if date.fromisoformat(dataset["query"]["start_date"]) > start:
        lines.append("查询起点晚于报告期起点，报告仅覆盖已查询的部分；如需完整周报，请扩大回看区间。")
    lines.extend(["", f"| 指标 | {start} 至 {anchor} 最新记录 | 较 {start} 之前最近报价变化 |", "| --- | --- | --- |"])
    for s in stats:
        base = next((r["values"].get(s["id"]) for r in reversed(previous) if number(r["values"].get(s["id"]))), None)
        change = delta(s["last"], base, 100 if s["kind"] == "rate" else 1) if number(s.get("last")) and number(base) else None
        lines.append(f"| {s['label']} | {fmt(s.get('last'), s['unit'])} | {fmt(change, 'bp' if s['kind']=='rate' else s['unit'], True)} |")
    lines.extend(["", "## 期间观察", ""])
    for s in stats:
        if not s["count"]:
            lines.append(f"- {s['label']}：报告期间没有有效数值。")
        elif s["kind"] == "flow":
            lines.append(f"- {s['label']}合计 {fmt(s['total'], s['unit'])}，每个有效记录日均值 {fmt(s['mean'], s['unit'])}。")
        elif s["kind"] == "rate":
            lines.append(f"- {s['label']}期间均值 {fmt(s['mean'], '%')}，范围 {fmt(s['min'], '%')} 至 {fmt(s['max'], '%')}。")
        else:
            lines.append(f"- {s['label']}期末 {fmt(s['last'], s['unit'])}，余额未跨期合计。")
    lines.extend(["", NOTICE])
    return "\n".join(lines)


def render_fixed_markdown(markdown):
    """Render the limited headings/lists/tables emitted by our report template."""
    output, table, listing = [], False, False
    for raw in markdown.splitlines():
        line = html.escape(raw)
        line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        is_table, is_list = line.startswith("|"), line.startswith("- ")
        if table and not is_table:
            output.append("</tbody></table>"); table = False
        if listing and not is_list:
            output.append("</ul>"); listing = False
        if is_table:
            cells = [x.strip() for x in line.strip("|").split("|")]
            if all(re.fullmatch(r"[-: ]+", c) for c in cells):
                continue
            if not table:
                output.append("<table><thead><tr>" + "".join(f"<th>{c}</th>" for c in cells) + "</tr></thead><tbody>"); table = True
            else:
                output.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        elif is_list:
            if not listing: output.append("<ul>"); listing = True
            output.append(f"<li>{line[2:]}</li>")
        elif line.startswith("## "):
            output.append(f"<h2>{line[3:]}</h2>")
        elif line.startswith("# "):
            output.append(f"<h2>{line[2:]}</h2>")
        elif line.strip():
            output.append(f"<p>{line}</p>")
    if table: output.append("</tbody></table>")
    if listing: output.append("</ul>")
    return "".join(output)


def export_html(dataset, analysis, report=None, chart="trend"):
    # Fixed rendering, never interpret arbitrary input as HTML or JavaScript.
    title = "票据市场研究报告" if report else "票据市场区间分析"
    body = "".join(f"<p>{html.escape(x)}</p>" for x in analysis["observations"])
    if report:
        body = '<div class="report">' + render_fixed_markdown(report) + '</div>'
    body = '<style>h2{font-size:20px;margin-top:30px}table{width:100%;border-collapse:collapse;margin:18px 0;font-size:13px}th{background:#edf2fa;text-align:left}th,td{border-bottom:1px solid #dde5f0;padding:12px}td:not(:first-child){text-align:right}.report{overflow-x:auto}</style>' + body
    cards = "".join(f'<article><span>{html.escape(s["label"])}</span><strong>{html.escape(fmt(s.get("last"),s["unit"]))}</strong><small>回看区间变化 {html.escape(fmt(s.get("change"),s.get("change_unit",""),True))}</small></article>' for s in analysis["stats"][:4])
    chart_svg = svg_chart(dataset, chart)
    warnings = "".join(f"<li>{html.escape(w)}</li>" for w in dataset["warnings"])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>
body{{margin:0;background:#edf1f7;color:#1e2e48;font:15px/1.8 system-ui,"Microsoft YaHei",sans-serif}}main{{max-width:1050px;margin:32px auto;background:white;padding:48px;border-radius:18px}}header{{border-bottom:1px solid #dce4ef;margin-bottom:28px}}.brand{{color:#4578ed;letter-spacing:3px;font-size:13px}}h1{{font-size:30px;margin:12px 0}}.badge{{color:#955e23;background:#fff3d9;padding:5px 10px;border-radius:5px}}.cards{{display:flex;gap:14px;flex-wrap:wrap;margin:24px 0}}article{{flex:1;min-width:170px;background:#f5f7fb;padding:20px;border-radius:12px}}article span,article small{{display:block;color:#6b7890;font-size:12px}}article strong{{display:block;font-size:26px;margin:7px 0}}svg{{width:100%;height:auto}}.report{{white-space:pre-wrap;font:inherit}}footer{{font-size:12px;color:#708099;border-top:1px solid #e0e5ec;padding-top:18px}}@media(max-width:600px){{main{{margin:0;padding:20px;border-radius:0}}}}@media print{{body{{background:white}}main{{margin:0;padding:10px}}article{{break-inside:avoid}}}}
</style><main><header><div class="brand">票据市场研究</div><h1>{title}</h1><p><span class="badge">合成测试数据</span>　{dataset['coverage']['start']} — {dataset['coverage']['end']}</p></header><div class="cards">{cards}</div>{chart_svg}<section>{body}</section><footer><ul>{warnings}</ul>{NOTICE}</footer></main></html>'''


def export_excel(dataset, analysis):
    dataset, analysis = output_amounts(dataset, analysis)
    import xlsxwriter
    from xlsxwriter.utility import xl_col_to_name
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
    notice = (NOTICE if dataset.get("data_mode") == "live"
              else "合成测试数据 · 不代表真实市场行情")
    book.set_properties({"title": "票据市场数据", "comments": notice})
    title = book.add_format({"font_name": "Microsoft YaHei", "font_size": 19, "bold": True, "font_color": "#FFFFFF", "bg_color": "#172D50", "valign": "vcenter"})
    header = book.add_format({"font_name": "Microsoft YaHei", "bold": True, "bg_color": "#EAF0FA", "font_color": "#274877", "bottom": 1, "bottom_color": "#CDD9EA", "text_wrap": True, "valign": "vcenter"})
    text = book.add_format({"font_name": "Microsoft YaHei", "font_size": 10, "font_color": "#334762", "valign": "vcenter"})
    wrap = book.add_format({"font_name": "Microsoft YaHei", "font_size": 10, "text_wrap": True, "valign": "top", "font_color": "#63718A"})
    numeric = book.add_format({"font_name": "Microsoft YaHei", "num_format": "#,##0.0000;[Red]-#,##0.0000", "font_color": "#274877"})
    amount_format = book.add_format({"font_name": "Microsoft YaHei", "num_format": "#,##0.00;[Red]-#,##0.00", "font_color": "#274877"})
    date_style = book.add_format({"font_name": "Microsoft YaHei", "num_format": "yyyy-mm-dd", "font_color": "#334762"})
    emphasis = {"bold": True, "font_name": "Microsoft YaHei", "font_color": ACCENT,
                "bg_color": "#FFF0D9", "valign": "vcenter"}
    highlight = book.add_format({**emphasis, "text_wrap": True})
    highlight_num = book.add_format({**emphasis, "num_format": "#,##0.0000"})
    outputs = book.add_worksheet("分析结果")
    raw = book.add_worksheet("原始数据")
    definitions = book.add_worksheet("口径与质量")
    for sheet, heading, width in [(outputs,"票据市场区间分析",10),(raw,"市场原始数据",len(dataset["metrics"])+2),(definitions,"查询口径与数据质量",5)]:
        sheet.hide_gridlines(2)
        sheet.set_default_row(23)
        sheet.merge_range(0,0,1,width-1,heading,title)
        sheet.set_row(0,24)
        sheet.set_row(1,18)
        sheet.merge_range(2,0,2,width-1,notice,wrap)
        sheet.freeze_panes(6,1)
        sheet.set_landscape()
        sheet.fit_to_pages(1,0)
    outputs.set_column(0,0,31)
    outputs.set_column(1,9,19)
    outputs.merge_range(3,0,3,7,f"{dataset['coverage']['start']} 至 {dataset['coverage']['end']} · {dataset['row_count']} 条记录",text)
    benchmark = next((s for s in analysis["stats"] if s["id"] == BENCHMARK), None)
    if benchmark:
        summary = "6M 票据利率暂无有效报价"
        if benchmark["count"]:
            summary = f"{benchmark['last_date']}，6M 票据利率为 {benchmark['last']:.4f}%"
            if benchmark["count"] > 1:
                summary += f"，较 {benchmark['first_date']} 变动 {benchmark['change']:+.2f} BP"
        outputs.merge_range(4,0,4,9,dataset.get("benchmark_summary") or summary,highlight)
        outputs.set_row(4,34)
    headings = ["指标", "起始日数值", "截至日数值", "区间变化", "均值", "最低", "最高", "合计（仅发生额）", "有效起始日", "有效截至日"]
    outputs.write_row(5,0,headings,header)
    outputs.set_row(5,35)
    raw_headers = ["日期"] + [f"{m['label']}（{m['unit']}）" for m in dataset["metrics"]] + ["数据来源"]
    raw.write_row(5,0,raw_headers,header)
    for j, m in enumerate(dataset["metrics"],1):
        if m["id"] == BENCHMARK:
            raw.write_string(5, j, raw_headers[j], highlight)
    raw.set_row(5,44)
    raw.set_column(0,0,14)
    raw.set_column(1,len(dataset["metrics"]),23)
    raw.set_column(len(dataset["metrics"])+1,len(dataset["metrics"])+1,30)
    raw.merge_range(3,0,3,len(raw_headers)-1,"利率数值 1.50 表示 1.50%，金额单位为亿元。空白为缺失，不是零。",wrap)
    for i, row in enumerate(dataset["rows"],6):
        raw.write_datetime(i,0,datetime.fromisoformat(row["date"]),date_style)
        for j, metric in enumerate(dataset["metrics"],1):
            value = row["values"].get(metric["id"])
            style = highlight_num if metric["id"] == BENCHMARK else amount_format if metric["unit"] == "亿元" else numeric
            if number(value):
                raw.write_number(i,j,value,style)
            else:
                raw.write_blank(i,j,None,style)
        raw.write_string(i,len(raw_headers)-1,row["source"] or "来源未提供",text)
    raw.autofilter(5,0,len(dataset["rows"])+5,len(raw_headers)-1)
    for i, s in enumerate(analysis["stats"],6):
        focus = s["id"] == BENCHMARK
        cell = highlight if focus else text
        outputs.write_string(i,0,s["label"] + ("（变化 bp）" if s["kind"]=="rate" else f"（{s['unit']}）"),cell)
        valid_indices = [n+7 for n,r in enumerate(dataset["rows"]) if number(r["values"].get(s["id"]))]
        if not valid_indices:
            outputs.write(i,1,"缺失",cell)
            continue
        outputs.write_string(i,8,s["first_date"],cell)
        outputs.write_string(i,9,s["last_date"],cell)
        col = xl_col_to_name(i-5)
        rng = f"'原始数据'!{col}7:{col}{len(dataset['rows'])+6}"
        formulas = [(f"='原始数据'!{col}{valid_indices[0]}",s["first"]),(f"='原始数据'!{col}{valid_indices[-1]}",s["last"]),
                    (f"=(C{i+1}-B{i+1})"+("*100" if s["kind"]=="rate" else ""),s.get("change")),
                    (f"=AVERAGE({rng})",s["mean"]),(f"=MIN({rng})",s["min"]),(f"=MAX({rng})",s["max"])]
        if s["kind"]=="flow":
            formulas.append((f"=SUM({rng})",s["total"]))
        for j,(formula,value) in enumerate(formulas,1):
            if number(value):
                outputs.write_formula(i,j,formula,highlight_num if focus else amount_format if s["unit"] == "亿元" else numeric,value)
            else:
                outputs.write_blank(i,j,None,numeric)
    outputs.merge_range(len(analysis["stats"])+8,0,len(analysis["stats"])+10,9,"利率单位为 %，变化为 BP，金额单位为亿元。各指标按有效起止日计算变化，利率跳过无报价日，余额不跨期求和。",wrap)
    definitions.set_column(0,0,31)
    definitions.set_column(1,1,25)
    definitions.set_column(2,4,22)
    definitions.write_row(5,0,["项目", "内容", "", "", ""],header)
    notes = [("数据快照",dataset["snapshot_id"]),("生成时间",dataset["generated_at"]),("请求区间",f"{dataset['query']['start_date']} — {dataset['query']['end_date']}"),("统计粒度",dataset["query"]["granularity"])]
    notes += [("金额单位", "亿元；1 亿元 = 100000000 元。数值已换算，汇总公式直接引用亿元明细；快照标识对应 API 原始响应。") ]
    notes += [(m["label"], f"{m['unit']}；{m['kind']}；{m.get('description') or ''}") for m in dataset["metrics"]]
    notes += [("质量说明",w) for w in dataset["warnings"]]
    notes += [("数据口径", NOTICE)]
    for i,(label,value) in enumerate(notes,6):
        definitions.write_string(i,0,label,highlight if any(m["id"] == BENCHMARK and m["label"] == label for m in dataset["metrics"]) else text)
        definitions.merge_range(i,1,i,4,value,wrap)
        definitions.set_row(i,36)
    book.close()
    return buffer.getvalue()
