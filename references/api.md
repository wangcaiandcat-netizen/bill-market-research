# 市场数据与指标

通过市场只读 API 工作，不访问后台管理路由或数据库连接串。

- GET /catalog 返回可查询的日月指标定义和覆盖。POST /query 接受 metric_ids、granularity、start_date、end_date、data_mode。正式通道为 live，接口版本 market/1。每批最多 16 个指标，日期差不超过 1096 天，客户端分批并校验日期、来源与单位。完整响应只表示接口返回完毕。
- 票据利率为 bill_rate_1d、bill_rate_7d 及 bill_rate_1m 至 bill_rate_6m。SHIBOR 为 shibor_on、shibor_1w、shibor_2w、shibor_1m、shibor_3m、shibor_6m、shibor_9m、shibor_1y。
- 承兑、贴现和转贴现发生额分别使用 acceptance_volume、discount_volume 和 rediscount_volume 前缀。各自拼接 _total、_bank、_finance、_commercial，依次为总计、银票、财票、商票。转贴现与央行再贴现要区分。合计与明细不可重复相加。
- POST /social-financing 读取所选期间的央行社融主表，增量、存量、存量增速分别取数。按用户要求筛选主表指标，区域表保留原始累计频率。
- GET /pbc-statistics 和 GET /pbc-statistics/{id} 仅精确匹配《金融机构人民币信贷收支表》和《中资全国性四家大型银行人民币信贷收支表》，按当前版本的月列、币种、单位及原始行名读取。空列不补零，不从票据月表取信贷数。

结果 data.json 包含请求期间、实际覆盖、数据通道及 datasets。市场日月表用 market，社融用 social，信贷用 credit，各自保留 metrics、rows、sources、warnings 和 snapshot_id。rows 以 date 为键，数值在 values 中，按 metrics 的 id 读取。正式库数据不代表第三方核验。预置报告的 statistics 是报告期内计算结果。查询工作簿的明细和区间汇总包括回看基期，不应直接作为报告期汇总。
