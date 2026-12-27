# 票据市场分析助手

查询中国票据市场利率、承兑、贴现和转贴现业务量，支持 SHIBOR、人民银行社融及人民币信贷数据。预置日报、周报、月报、季报和年报同时生成 Word 和 HTML。文件在本机生成。

## 安装

从 [GitHub Releases](https://github.com/wangcaiandcat-netizen/bill-market-research/releases/latest) 下载对应的 SkillHub 或 WorkBuddy ZIP，使用宿主的本地技能导入功能。手动安装时，将压缩包解压到名为 `bill-market-research` 的技能目录，让 `SKILL.md` 位于该目录根部。使用 Python 3.10 或更高版本，在宿主允许的环境中安装依赖。

```bash
python -m pip install -r requirements.txt
python scripts/run_task.py --check
```

默认连接 `https://deepfin.vip/api/v1/external/market`。未设置密钥时匿名请求。安装包不含密钥，服务要求授权时请参阅[连接说明](references/workbuddy.md)。纯数据查询仅需 Python 标准库，生成报告和运行环境检查需要 XlsxWriter。

## 使用

- “画出今年各期限票据利率走势。”默认仅查票据市场日数据。明确指定后才会在按需查询中加入资金、社融和信贷指标。
- “生成票据市场日报。”按上一工作日出报，统一展示近 10 个工作日的趋势、票据利率和业务量的移动均值及环比。
- “生成上季度票据市场报告。”周报及以上增加票据利率月均值环比，月报及以上增加社融与信贷对比。

在技能目录下也可直接运行以下命令。

```bash
python scripts/run_task.py --mode query --metrics bill_rate_6m --start 2026-08-01 --end 2026-08-31
python scripts/run_task.py --mode report --template monthly --end 2026-08-31
python scripts/run_task.py --mode report --template daily
```

预置报告的 JSON 输出在 `deliverables` 中列出 Word 和 HTML 路径。自定义分析可用 `--data-only` 向宿主提供数据。更多用法见 [SKILL.md](SKILL.md)、[指标说明](references/api.md)和[统计方法](references/analysis.md)。

## 数据覆盖

先用 `--check` 核对服务当前覆盖区间。日表有记录时，部分指标仍可能缺失。票据月表与按日表汇总的月报分别取数。超出覆盖范围时报告会保留请求日期并提示缺失，不将旧行情当作最新报价，不用模拟样本补缺。

数据来源：人民银行和上海票交所。由公开互联网渠道获得，仅供参考，不构成投资建议
