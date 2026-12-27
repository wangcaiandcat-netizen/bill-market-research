"""Standalone Skill client. Credentials stay in environment, artifacts stay local."""

import argparse
import json
import random
from email.utils import parsedate_to_datetime
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from client_config import ClientError, resolve_connection, trusted_account_url
from runtime import VERSION, output_amounts, analyze, export_excel, export_html, report_markdown, svg_chart


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 16384


def retry_delay(headers):
    value = headers.get("Retry-After") if headers else None
    try:
        if value and value.isdigit() and len(value) < 10:
            return max(1, int(value))
        if value:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo:
                return max(1, int((parsed - datetime.now(timezone.utc)).total_seconds()) + 1)
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def fetch(base, suffix, key, payload=None, *, account_origin=""):
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"DeepFin-Market-Skill/{VERSION}"}
    if key:
        headers["x-api-key"] = key
    req = urllib.request.Request(base+suffix, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
    opener = urllib.request.build_opener(NoRedirect)
    for attempt in range(3):
        try:
            with opener.open(req, timeout=20) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ClientError("API_RESPONSE_TOO_LARGE", "The response exceeds the client limit; narrow the requested interval.")
            return json.loads(body)
        except urllib.error.HTTPError as exc:
            delay = retry_delay(exc.headers)
            try:
                body = exc.read(MAX_ERROR_BYTES + 1)
                result = json.loads(body) if len(body) <= MAX_ERROR_BYTES else {}
            except (ValueError, OSError, TypeError):
                result = {}
            finally:
                exc.close()
            detail = result.get("error", result.get("detail", {})) if isinstance(result, dict) else {}
            detail = detail if isinstance(detail, dict) else {}
            server_code = detail.get("code")
            # Never retry authentication or rate limiting. Only short temporary
            # failures retry, with jitter; a long Retry-After ends this run.
            if exc.code in {502, 503, 504} and server_code != "QUERY_TIMEOUT" and attempt < 2 and (delay is None or delay <= 5):
                time.sleep(max(delay or 0, 1 + attempt) + random.uniform(0.1, 0.5))
                continue
            fields = {}
            if delay is not None:
                fields["retry_after_seconds"] = delay
            if exc.code == 401:
                for name in ("register_url", "login_url"):
                    value = trusted_account_url(detail.get(name), base, account_origin, key)
                    if value:
                        fields[name] = value
                if server_code == "AUTH_REQUIRED":
                    raise ClientError("AUTH_REQUIRED", "匿名试用已结束，请注册或登录，获取 API Key 并配置 DEEPFIN_MARKET_API_KEY 后重试原查询。", **fields) from None
                raise ClientError("API_KEY_INVALID", "API Key 无效或已过期，请登录检查并更新凭证。", **fields) from None
            if exc.code == 404 and server_code == "DATA_NOT_AVAILABLE":
                raise ClientError("DATA_NOT_AVAILABLE", "指定区间暂无市场记录。") from None
            if exc.code == 429:
                raise ClientError("RATE_LIMITED", "查询过于频繁，请按等待时间稍后重试；不要循环调用。", **fields) from None
            if exc.code == 503 and server_code == "QUERY_TIMEOUT":
                raise ClientError("QUERY_TIMEOUT", "查询超时，请缩小日期范围后重试。", **fields) from None
            hints = {403: "The API key requires market:read permission or the account is unavailable.",
                     404: "Check the API route and available data coverage.", 422: "Check metric IDs, frequency and dates.",
                     413: "Reduce the request size.", 503: "The service is busy; retry later."}
            raise ClientError("API_HTTP_ERROR", f"Market API returned HTTP {exc.code}. " + hints.get(exc.code, "Check service availability; redirects are not followed."), **fields) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ClientError("API_UNREACHABLE", "Cannot reach the configured API. Check service address, network permission and TLS certificate; no alternate endpoint was contacted.") from None
        except ValueError:
            raise ClientError("API_RESPONSE_INVALID", "The API did not return valid JSON.") from None
    raise ClientError("API_UNREACHABLE", "Market API temporarily unavailable")


def require_xlsxwriter():
    try:
        import xlsxwriter
    except ImportError:
        raise ClientError("DEPENDENCY_MISSING", "Install the Skill requirements.txt into the same host-approved Python environment used to run this script (XlsxWriter is required).") from None
    return xlsxwriter


def main():
    parser=argparse.ArgumentParser(description="Independent market API client; computes and exports locally.")
    parser.add_argument("--config",type=Path,help="Non-secret JSON connection file; alternatively DEEPFIN_MARKET_CONFIG")
    parser.add_argument("--api-base",help="API base URL; alternatively DEEPFIN_MARKET_API_BASE")
    parser.add_argument("--account-origin", help="Trusted HTTPS website origin for account links when different from the API host")
    auth=parser.add_mutually_exclusive_group()
    auth.add_argument("--auth-mode",choices=["auto","api_key","none"])
    auth.add_argument("--demo",action="store_true",help="Compatibility alias for --auth-mode none; loopback testing only")
    parser.add_argument("--data-mode",choices=["live","demo"])
    parser.add_argument("--fixture",type=Path,help="Explicit synthetic data file for offline tests")
    parser.add_argument("--sources",nargs="+",choices=["bills","shibor","social","credit"])
    parser.add_argument("--region",default="全国")
    parser.add_argument("--social-items",nargs="+")
    parser.add_argument("--social-series",nargs="+",choices=["增量","存量","存量增速"])
    parser.add_argument("--credit-items",nargs="+",choices=["loan_total","loan_enterprise_total",
                        "loan_enterprise_bill_financing","loan_big4_bill_financing"])
    parser.add_argument("--no-chart",action="store_true")
    parser.add_argument("--data-only",action="store_true",help="Structured data for host-defined outputs")
    inspection=parser.add_mutually_exclusive_group()
    inspection.add_argument("--check",action="store_true",help="Check API, Python, XLSX dependency and data coverage")
    inspection.add_argument("--catalog",action="store_true",help="Return the metric catalog for intent planning")
    parser.add_argument("--metrics",nargs="+")
    parser.add_argument("--start",type=date.fromisoformat)
    parser.add_argument("--end",type=date.fromisoformat)
    parser.add_argument("--granularity",choices=["daily","monthly"],default="daily")
    parser.add_argument("--mode",choices=["query","analysis","report"])
    parser.add_argument("--template",choices=["daily","weekly","monthly","quarterly","yearly"])
    parser.add_argument("--chart",choices=["trend","heatmap","curve"],default="trend")
    parser.add_argument("--output",type=Path,default=Path("output"))
    args=parser.parse_args()
    if not args.mode:
        query_options = (args.metrics, args.sources, args.social_items, args.social_series, args.credit_items,
                         args.region != "全国", args.granularity == "monthly", args.chart != "trend", args.data_only)
        args.mode = "report" if args.template or (args.start and args.end and not any(query_options)) else "query"
    from bill_series import run
    if args.fixture:
        if args.demo or args.data_mode or args.api_base or args.config or args.check or args.catalog:
            parser.error("离线测试文件不能与联网配置或检查命令同时使用")
        print(json.dumps(run(args, None), ensure_ascii=False))
        return
    connection=resolve_connection(args)
    base,key=connection.api_base,connection.api_key
    if not (args.check or args.catalog):
        if connection.data_mode == "live":
            # Preserve burst capacity for interactive queries. A multi-year
            # credit query can require two original PBC workbooks per year.
            started = time.monotonic()
            sent = 0

            def request(path, payload=None):
                nonlocal sent
                delay = started + (sent - 3) - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                sent += 1
                return fetch(base, path, key, payload, account_origin=connection.account_origin)

            print(json.dumps(run(args, request), ensure_ascii=False))
            return
        args.template = args.template or "weekly"
        if not (args.metrics and args.start and args.end) or args.template not in ("daily", "weekly"):
            parser.error("旧版 Demo 仅支持显式指定指标、起止日期及日周模板")
    if args.mode=="report" and args.granularity!="daily":
        parser.error("Daily and weekly report demos require daily data.")
    if not args.catalog:
        require_xlsxwriter()
    catalog=fetch(base,"/catalog",key,account_origin=connection.account_origin)
    if not isinstance(catalog,dict) or catalog.get("data_mode")!=connection.data_mode or not isinstance(catalog.get("metrics"),list):
        raise ClientError("API_CONTRACT_MISMATCH", "The catalog does not match the configured data mode or supported API contract.")
    if args.catalog:
        print(json.dumps(catalog,ensure_ascii=False,indent=2))
        return
    if args.check:
        import platform
        xlsxwriter=require_xlsxwriter()
        # China's current civil time is UTC+8; this works without an OS tz database on Windows.
        today=datetime.now(timezone(timedelta(hours=8))).date()
        yesterday=today-timedelta(days=1)
        print(json.dumps({"ok":True,"python":platform.python_version(),"xlsxwriter":xlsxwriter.__version__,
                          "python_executable":sys.executable,"api_base":base,"auth_mode":connection.auth_mode,
                          "data_mode":catalog.get("data_mode"),"metric_count":len(catalog["metrics"]),
                          "today_shanghai":str(today),"yesterday_shanghai":str(yesterday),"coverage":catalog["coverage"],
                          "suggested_query":{"start_date":str(today.replace(month=1,day=1)),"end_date":str(today)}},ensure_ascii=False,indent=2))
        return
    available={m["id"] for m in catalog["metrics"] if m[args.granularity]}
    if any(m not in available for m in args.metrics):
        parser.error("A selected metric is absent or does not support this frequency.")
    query={"metric_ids":args.metrics,"granularity":args.granularity,"start_date":str(args.start),"end_date":str(args.end),"data_mode":connection.data_mode}
    dataset=fetch(base,"/query",key,query,account_origin=connection.account_origin)
    if not isinstance(dataset,dict) or not isinstance(dataset.get("rows"),list) or dataset.get("complete") is not True or dataset.get("row_count")!=len(dataset["rows"]) or dataset.get("data_mode")!=connection.data_mode:
        raise ClientError("API_CONTRACT_MISMATCH", "Incomplete or unexpected dataset; refusing to label export complete.")
    facts=analyze(dataset)
    dataset,facts=output_amounts(dataset,facts)
    report=report_markdown(dataset,facts,args.template) if args.mode=="report" else None
    output=args.output.expanduser().resolve()/f"market-{args.end}-{uuid.uuid4().hex[:8]}"
    output.mkdir(parents=True,exist_ok=False)
    files=[]
    for name,content in [("data.json",json.dumps({"dataset":dataset,"analysis":facts},ensure_ascii=False,indent=2).encode()),("market.xlsx",export_excel(dataset,facts))]:
        (output/name).write_bytes(content)
        files.append(str(output/name))
    if args.mode in {"analysis","report"}:
        (output/"report.html").write_text(export_html(dataset,facts,report,args.chart),encoding="utf-8")
        files.append(str(output/"report.html"))
    if report:
        (output/"report.md").write_text(report,encoding="utf-8")
        files.append(str(output/"report.md"))
    if args.chart!="trend":
        chart_name=args.chart+".svg"
        (output/chart_name).write_text(svg_chart(dataset,args.chart),encoding="utf-8")
        files.append(str(output/chart_name))
    print(json.dumps({"data_mode":dataset["data_mode"],"snapshot_id":dataset["snapshot_id"],"row_count":dataset["row_count"],"files":files},ensure_ascii=False,indent=2))


if __name__=="__main__":
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,"reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        if sys.version_info < (3,10):
            raise ClientError("PYTHON_VERSION", "Use a host-approved Python 3.10 or newer runtime.")
        main()
    except ClientError as exc:
        print(json.dumps({"ok":False,"error":exc.as_dict()},ensure_ascii=False),file=sys.stderr)
        raise SystemExit(1)
