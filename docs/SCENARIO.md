# 公共档案扫描台的实时等待观测的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`find-scanner` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-scanner-profile` | `version` |
| 2 | `publish-scanner-profile` | `version`、`epoch` |
| 3 | `register-scanner-generation` | `generation`、`enabled` |
| 4 | `ingest-queue-observation` | `generation`、`sequence` |
| 5 | `register-scanner-generation` | `generation`、`enabled` |
| 6 | `ingest-queue-observation` | `generation`、`sequence` |
| 7 | `find-scanner` | `epoch`、`chosen` |
| 8 | `ingest-queue-observation` | HTTP 409 |
| 9 | `record-scan-outcome` | `key`、`version`、`outcome` |
| 10 | `review-attribution` | 业务成功 |
| 11 | `register-scanner-generation` | `enabled` |
| 12 | `ingest-queue-observation` | HTTP 409 |
| 13 | `find-scanner` | `chosen` |
| 14 | `review-cohorts` | 业务成功 |
