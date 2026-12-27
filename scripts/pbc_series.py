"""Chinese central bank tables. Monetary values are returned in 亿元."""

import calendar
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from client_config import ClientError

BANKS = "中资全国性四家大型银行人民币信贷收支表"
ALL = "金融机构人民币信贷收支表"
CREDIT = {
    "loan_total": (ALL, "各项贷款", "各项贷款"),
    "loan_enterprise_total": (ALL, "企事业单位贷款", "对公企事业贷款"),
    "loan_enterprise_bill_financing": (ALL, "票据融资", "票据融资"),
    "loan_big4_bill_financing": (BANKS, "票据融资", "四大行票据融资"),
}
BILL = "未贴现银行承兑汇票"
SCALE = {"万亿元": "10000", "亿元": "1", "万元": "0.0001", "元": "0.00000001", "%": "1"}


def amount(v, unit):
    if unit not in SCALE or v is None or isinstance(v, bool):
        return None
    try:
        n = Decimal(str(v).replace(",", "")) * Decimal(SCALE[unit])
    except InvalidOperation:
        return None
    return float(n) if n.is_finite() else None


def metric(key, label, group, kind, unit="亿元"):
    return dict(id=key, label=label, group=group, kind=kind, unit=unit)


def put(rows, day, key, value, source):
    row = rows.setdefault(day, dict(date=day, source=source, values={}))
    if key in row["values"] and value != row["values"][key]:
        raise ClientError("AMBIGUOUS_SERIES", f"{day} 的 {key} 有多份不同的有效版本，请核对原表。")
    row["values"][key] = value


def finalize(metrics, rows, sources, warnings):
    for row in rows.values():
        for m in metrics:
            row["values"].setdefault(m["id"], None)
    return metrics, [rows[k] for k in sorted(rows)], list(sources.values()), warnings


def social_history(request, fixture, start, end, args, report):
    region = "全国" if report else args.region
    names = [BILL] if report else args.social_items
    series = ["增量", "存量"] if report else args.social_series
    if fixture:
        records = fixture["social"]
    else:
        records = request(
            "/social-financing", dict(mode="history", date_from=str(start), date_to=str(end), region=region)
        )["records"]
    specs, rows, sources, notes = {}, {}, {}, []
    for row in records:
        day, kind, unit = date.fromisoformat(row["period_end"]).isoformat(), row["series"], row["unit"]
        if not str(start) <= day <= str(end) or (series and kind not in series):
            continue
        if region not in ("全部", row["region"]):
            continue
        if report and row["frequency"] != "月":
            continue
        if unit not in SCALE or (kind == "存量增速") != (unit == "%"):
            notes.append(f"{day} {kind} 单位未识别，未换算。")
            continue
        prefix = row["region"] + " " if region == "全部" else ""
        for item, value in row["values"].items():
            if names and item not in names:
                continue
            label = prefix + item + " " + kind
            key = "social_" + label
            style = (
                "growth"
                if unit == "%"
                else "flow"
                if kind == "增量" and row["frequency"] == "月"
                else "stock"
            )
            specs[key] = metric(key, label, "social_" + kind, style, "%" if unit == "%" else "亿元")
            specs[key].update(region=row["region"], frequency=row["frequency"], source_unit=unit)
            put(
                rows,
                day,
                key,
                amount(value, unit),
                "合成测试数据" if fixture else "中国人民银行社会融资规模统计表",
            )
        sources[row["source_table"]] = {k: row.get(k) for k in ("source_table", "source_url", "checked_on")}
    if report:
        for kind in series:
            label = BILL + " " + kind
            key = "social_" + label
            specs.setdefault(key, metric(key, label, "social_" + kind, "flow" if kind == "增量" else "stock"))
    if names:
        for name in names:
            if not any(m["label"].startswith(name + " ") for m in specs.values()) and region != "全部":
                notes.append(f"{name} 没有匹配的社融记录。")
    if region != "全国":
        notes.append("分地区数据按原表累计期展示，不能跨期相加。")
    return finalize(list(specs.values()), rows, sources, notes)


def normalized_label(row):
    if not row:
        return ""
    raw = unicodedata.normalize("NFKC", str(row[0]))
    if raw.lstrip().startswith(("注", "说明")):
        return ""
    return re.sub(r"^[一二三四五六七八九十]+", "", "".join(re.findall(r"[\u4e00-\u9fff]", raw)))


def read_credit_table(doc, keys, start, end, rows, notes):
    for sheet in doc["sheets"]:
        if not sheet.get("month_columns"):
            continue
        if (sheet.get("unit_status"), sheet.get("currency")) != ("identified", "CNY") or sheet.get(
            "unit"
        ) not in SCALE:
            notes.append(f"{doc['title']}计价单位不明确，未采用。")
            continue
        for key in keys:
            target = CREDIT[key][1]
            matches = [r for r in sheet["rows"] if normalized_label(r) == target]
            if len(matches) != 1:
                notes.append(f"{doc['data_year']} 年{doc['title']}无法唯一定位{target}。")
                continue
            data = matches[0]
            for col in sheet["month_columns"]:
                first = date.fromisoformat(col["period"] + "-01")
                day = first.replace(day=calendar.monthrange(first.year, first.month)[1])
                if not start <= day <= end or first.year != doc["data_year"] or not col.get("has_number"):
                    continue
                pos = col["index"]
                if 0 < pos < len(data):
                    put(rows, str(day), key, amount(data[pos], sheet["unit"]), "中国人民银行人民币信贷收支表")


def credit_history(request, fixture, start, end, keys):
    keys = list(dict.fromkeys(keys))
    specs = [dict(metric(key, CREDIT[key][2], "credit", "stock"), source_table=CREDIT[key][0]) for key in keys]
    rows, sources, notes = {}, {}, []
    if fixture:
        for row in fixture["credit"]:
            if str(start) <= row["date"] <= str(end):
                for key in keys:
                    put(rows, row["date"], key, row["values"][key], "合成测试数据")
        return finalize(specs, rows, sources, notes)
    query = urlencode(dict(year_from=start.year, year_to=end.year, keyword="人民币信贷收支表"))
    for item in request("/pbc-statistics?" + query)["items"]:
        selected = [key for key in keys if CREDIT[key][0] == item["title"]]
        if not selected or item.get("issue"):
            continue
        doc = request("/pbc-statistics/" + str(int(item["id"])))
        if doc["title"] != item["title"] or doc["data_year"] != item["data_year"]:
            raise ClientError("API_CONTRACT_MISMATCH", "信贷原表与目录不一致。")
        read_credit_table(doc, selected, start, end, rows, notes)
        sources[item["id"]] = {k: doc.get(k) for k in ("title", "data_year", "url", "sha256", "checked_at")}
    return finalize(specs, rows, sources, notes)
