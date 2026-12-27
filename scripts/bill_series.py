"""Read the live, bounded market contracts or an explicitly selected test fixture."""

import hashlib
import json
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from client_config import ClientError
from runtime import analyze, export_excel, number, output_amounts, rate_rows
from pbc_series import CREDIT, credit_history, social_history

SHANGHAI = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
VOLUMES = ("acceptance_volume", "discount_volume", "rediscount_volume")
BILL_GROUPS = ("bill_rate", *VOLUMES)
MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}


def shift_month(first, n):
    year, month = divmod(first.year * 12 + first.month - 1 + n, 12)
    return date(year, month + 1, 1)


def periods(template, anchor):
    """Exact report and previous calendar periods. Anchor is an inclusive cutoff."""
    if template == "daily":
        return anchor, anchor, None, None
    if template == "weekly":
        start = anchor - timedelta(days=anchor.weekday())
        return start, anchor, start - timedelta(days=7), start - DAY
    months = MONTHS[template]
    start = anchor.replace(month=1 + (anchor.month - 1) // months * months, day=1)
    return start, anchor, shift_month(start, -months), start - DAY


def period_end(template, start):
    if template == "daily":
        return start
    if template == "weekly":
        return start + 6 * DAY
    return shift_month(start, MONTHS[template]) - DAY


def infer_template(start, end):
    if start.year != end.year:
        return "yearly"
    return "monthly" if start.month != end.month else "weekly"


@lru_cache(maxsize=1)
def workday_overrides():
    snapshot = Path(__file__).resolve().parents[1] / "references" / "workdays.json"
    return json.loads(snapshot.read_text(encoding="utf-8")) if snapshot.is_file() else {}


def is_workday(day):
    return workday_overrides().get(str(day), day.weekday() < 5)


def prior_workday(today, catalog):
    calendar = catalog.get("report_calendar") or {}
    if calendar.get("as_of") == str(today) and calendar.get("previous_workday"):
        workday = date.fromisoformat(calendar["previous_workday"])
        contract(workday < today, "营业日历返回的工作日无效。")
        return workday
    # The standalone package also works with older servers and offline fixtures.
    day = today - DAY
    while not is_workday(day):
        day -= DAY
    return day


def report_window(template, start, end, today, catalog):
    """Select the layout independently of the requested inclusive boundaries."""
    if start and end:
        if start > end or (template == "daily" and start != end):
            raise ClientError("REPORT_RANGE", "起止日期顺序无效，或日报指定了多个日期。")
        if template == "daily":
            return periods(template, end)
        if start.day == 1 and end.day == monthrange(end.year, end.month)[1]:
            months = (end.year - start.year) * 12 + end.month - start.month + 1
            prior = shift_month(start, -months)
        else:
            prior = start - (end - start) - DAY
        return start, end, prior, start - DAY
    anchor = end or start
    if not anchor:
        if template == "daily":
            anchor = prior_workday(today, catalog)
        elif template == "yearly":
            anchor = today
        else:
            anchor = periods(template, today)[0] - DAY
    first, last, prior, prior_end = periods(template, anchor)
    if template == "yearly":
        prior_end = last.replace(year=last.year - 1, day=min(last.day, monthrange(last.year - 1, last.month)[1]))
    return first, last, prior, prior_end


def contract(ok, message="市场数据响应与请求不一致，已停止合并。"):
    if not ok:
        raise ClientError("API_CONTRACT_MISMATCH", message)


def market_history(request, catalog, ids, start, end, grain):
    available = {m["id"]: m for m in catalog["metrics"] if m.get(grain)}
    unknown = set(ids) - available.keys()
    if unknown:
        raise ClientError("UNSUPPORTED_METRIC", "所选频率没有指标：" + "、".join(sorted(unknown)))
    by_date, snapshots, warnings = {}, [], []
    cursor = start
    while cursor <= end:
        limit = min(end, cursor + timedelta(days=min(1096, (end - cursor).days)))
        if grain == "monthly" and limit < end:
            limit = limit.replace(day=1) - DAY
        expected_dates = None
        for offset in range(0, len(ids), 16):
            part = ids[offset : offset + 16]
            query = dict(
                metric_ids=part,
                start_date=str(cursor),
                end_date=str(limit),
                granularity=grain,
                data_mode="live",
            )
            try:
                result = request("/query", query)
            except ClientError as exc:
                if exc.code != "DATA_NOT_AVAILABLE":
                    raise
                contract(expected_dates is None)
                warnings.append(f"{cursor} 至 {limit} 没有市场记录")
                break
            contract(
                result.get("schema_version") == "market/1"
                and result.get("data_mode") == "live"
                and result.get("complete") is True
                and result.get("query") == query
                and result["row_count"] == len(result["rows"])
                and [(m["id"], m["unit"]) for m in result["metrics"]]
                == [(key, available[key]["unit"]) for key in part]
            )
            snapshots.append(result["snapshot_id"])
            # Batch-level missing counts are ambiguous after joining indicators.
            warnings.extend(w for w in result.get("warnings", []) if not w.startswith("所选数据中有 "))
            dates = [row["date"] for row in result["rows"]]
            contract(dates == sorted(set(dates)) and (expected_dates is None or expected_dates == dates))
            expected_dates = dates
            for row in result["rows"]:
                contract(
                    str(cursor) <= row["date"] <= str(limit)
                    and date.fromisoformat(row["date"]).isoformat() == row["date"]
                    and set(row["values"]) == set(part)
                    and all(v is None or number(v) for v in row["values"].values())
                )
                merged = by_date.setdefault(row["date"], {**row, "values": {}})
                contract(
                    merged.get("source") == row.get("source")
                    and merged.get("source_updated_at") == row.get("source_updated_at")
                )
                merged["values"].update(row["values"])
        if limit == end:
            break
        cursor = limit + DAY
    missing = sum(v is None for row in by_date.values() for v in row["values"].values())
    if missing:
        warnings.append(f"合并后的 {len(by_date)} 条记录中共 {missing} 个指标值缺失，计算时按指标剔除。")
    return [available[key] for key in ids], list(by_date.values()), snapshots, warnings


def dataset(name, grain, start, end, metrics, rows, sources, warnings, synthetic):
    if not rows:
        warnings.append("指定范围暂无记录。")
    missing = [m["label"] for m in metrics if not any(number(r["values"].get(m["id"])) for r in rows)]
    if missing and rows:
        warnings.append("区间无有效值：" + "、".join(missing))
    if synthetic:
        warnings.insert(0, "合成测试数据，不代表真实市场。")
    core = dict(
        name=name,
        metrics=metrics,
        rows=rows,
        sources=sources,
        data_mode="synthetic" if synthetic else "live",
        query=dict(start_date=str(start), end_date=str(end), granularity=grain),
    )
    digest = hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
    core.update(
        snapshot_id=digest,
        generated_at=datetime.now(SHANGHAI).isoformat(),
        row_count=len(rows),
        warnings=list(dict.fromkeys(warnings)),
        coverage={"start": rows[0]["date"] if rows else None, "end": rows[-1]["date"] if rows else None},
    )
    return output_amounts(core, {"stats": []})[0]


def offline(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ClientError("FIXTURE_INVALID", "无法读取离线测试文件。") from exc
    contract(
        value.get("data_mode") == "synthetic" and value.get("version") == 1,
        "离线文件必须是明确标记的合成测试数据。",
    )
    return value


def fixture_history(fixture, ids, start, end, grain):
    if grain != "daily":
        raise ClientError("FIXTURE_GRAIN", "离线市场样本仅提供日数据，月度汇总请使用本机市场 API。")
    specs = {m["id"]: m for m in fixture["metrics"]}
    contract(set(ids) <= specs.keys(), "测试文件缺少指定指标。")
    rows = [
        dict(date=r["date"], source="合成测试数据", values={k: r["values"][k] for k in ids})
        for r in fixture["rows"]
        if start <= date.fromisoformat(r["date"]) <= end
    ]
    return [specs[k] for k in ids], rows, ["synthetic"], []


def collect(args, request, today):
    fixture = offline(args.fixture) if args.fixture else None
    report = args.mode == "report" and not args.data_only
    metrics = [k for k in args.metrics or [] if k not in CREDIT]
    credit_items = list(dict.fromkeys([*(args.credit_items or []), *(k for k in args.metrics or [] if k in CREDIT)]))
    selected = set(args.sources or [])
    template = args.template or (infer_template(args.start, args.end) if args.start and args.end else "weekly")
    if report:
        if args.granularity != "daily":
            raise ClientError("REPORT_GRAIN", "预置报告由日数据计算，使用 --end 指定报告截至日。")
        selected = {"bills", "shibor"}
        if template in MONTHS:
            selected.update(("social", "credit"))
    else:
        if args.social_items or args.social_series or args.region != "全国":
            selected.add("social")
        if credit_items:
            selected.add("credit")
        if not selected and not args.metrics:
            selected.add("bills")
    market = bool(selected & {"bills", "shibor"} or metrics)
    catalog = None
    if market:
        catalog = fixture if fixture else request("/catalog")
        contract(
            catalog.get("data_mode") == ("synthetic" if fixture else "live")
            and isinstance(catalog.get("metrics"), list)
        )
    if report:
        start, end, prev, prev_end = report_window(template, args.start, args.end, today, catalog)
        fetch_start = prev or max(date.min, start - timedelta(days=min(90, start.toordinal() - 1)))
    else:
        end = args.end or today
        start = args.start or end.replace(month=1, day=1)
        if start > end:
            raise ClientError("INVALID_WINDOW", "开始日期不能晚于结束日期。")
        prev = prev_end = None
        fetch_start = start
    sets = {}
    if market:
        grain = args.granularity
        market_start = fetch_start
        if report and template != "daily":
            # Only market history needs the full month preceding the first report month.
            market_start = min(fetch_start, shift_month(start.replace(day=1), -1))
        if grain == "monthly":
            market_start = market_start.replace(day=1)
        groups = set()
        if "bills" in selected:
            groups.update(BILL_GROUPS)
        if "shibor" in selected:
            groups.add("shibor")
        ids = [] if report else metrics
        ids += [m["id"] for m in catalog["metrics"] if m.get(grain) and m["group"] in groups]
        ids = list(dict.fromkeys(ids))
        contract(ids, "没有匹配的市场指标。")
        if fixture:
            result = fixture_history(fixture, ids, market_start, end, grain)
        else:
            result = market_history(request, catalog, ids, market_start, end, grain)
        sets["market"] = dataset(
            "票据市场与资金" if "shibor" in selected else "市场数据",
            grain,
            market_start,
            end,
            *result,
            bool(fixture),
        )
        if report and template == "daily":
            ds = sets["market"]
            available = [r for r in rate_rows(ds["rows"], ds["metrics"]) if r["date"] < str(start)]
            prev = prev_end = date.fromisoformat(available[-1]["date"]) if available else None
    if "social" in selected:
        result = social_history(request, fixture, fetch_start, end, args, report)
        sets["social"] = dataset(
            "社会融资规模",
            "monthly" if report or args.region == "全国" else "regional",
            fetch_start,
            end,
            *result,
            bool(fixture),
        )
    if "credit" in selected:
        result = credit_history(
            request, fixture, fetch_start, end, list(CREDIT) if report else credit_items or list(CREDIT)
        )
        sets["credit"] = dataset("人民币信贷收支", "monthly", fetch_start, end, *result, bool(fixture))
    return dict(
        mode="report" if report else "query",
        data_mode="synthetic" if fixture else "live",
        template=template if report else None,
        start=str(start),
        end=str(end),
        previous_start=str(prev) if prev else None,
        previous_end=str(prev_end) if prev_end else None,
        period_end=str(end if args.start and args.end else period_end(template, start)) if report else None,
        datasets=sets,
    )


def run(args, request):
    from bill_report import render

    try:
        bundle = collect(args, request, datetime.now(SHANGHAI).date())
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ClientError("INVALID_DATA", "日期或接口记录无效，未生成报告。") from exc
    folder = (
        args.output.expanduser().resolve()
        / f"market-{bundle['template'] or 'query'}-{bundle['end']}-{uuid4().hex[:8]}"
    )
    folder.mkdir(parents=True)
    if not args.data_only and args.mode != "analysis":
        try:
            import xlsxwriter  # noqa: F401
        except ImportError as exc:
            raise ClientError(
                "DEPENDENCY_MISSING", "图表与工作簿输出需要安装 requirements.txt，纯数据可用 --data-only。"
            ) from exc
        render(bundle, folder, not args.no_chart, args.chart)
        for key, data in bundle["datasets"].items():
            if data["rows"] and data["metrics"]:
                export = data
                if bundle["template"]:
                    export = {
                        **data,
                        "benchmark_summary": bundle["statistics"]["benchmark_summary"] if key == "market" else None,
                        "warnings": [
                            "工作簿含回看数据，区间汇总覆盖全部明细。报告期统计请看 report.docx 或 report.html。",
                            *data["warnings"],
                        ],
                    }
                (folder / (key + ".xlsx")).write_bytes(export_excel(export, analyze(data)))
    (folder / "data.json").write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    files = [str(p) for p in sorted(folder.iterdir())]
    # Retain the audit inventory for existing clients. Hosts present only deliverables by default.
    result = {k: bundle[k] for k in ("data_mode", "mode", "template", "start", "end")}
    result["coverage"] = {key: ds["coverage"] for key, ds in bundle["datasets"].items()}
    if bundle["template"]:
        result["deliverables"] = [str(folder / name) for name in ("report.docx", "report.html")]
    result["files"] = files
    return result
