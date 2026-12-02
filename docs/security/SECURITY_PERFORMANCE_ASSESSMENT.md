# Security performance assessment

The test sampled 36 successful authorized workspace reads against an in-process application with a temporary SQLite workspace and one synthetic case. It ran 12 sequential reads and 24 reads across three concurrent callers. All responses were 8,531 bytes and byte-identical within the test. All 36 prepared audit entries persisted.

| Sample | Median | p95 |
| --- | ---: | ---: |
| 12 sequential reads | 32.80 ms | 104.47 ms |
| 24 reads with three callers | 59.38 ms | 222.06 ms |

Audit payloads averaged 934 bytes and the SQLite file grew by 49,152 bytes. At an uninterrupted two-second cadence, one visible tab could generate 43,200 reads and roughly 40 MB of audit payload per day before database overhead. The actual frontend skips polling when the page is hidden, a refresh is in flight, or a command is pending. This estimate assumes unchanged response size and continuous polling, with no production traffic or retention assumptions.

The test shows repeated full projections can add database writes, audit storage and response traffic even when the case state stays unchanged. Existing authorization and auditing were retained. Conditional refresh behavior, PostgreSQL query timing, real workload capacity, large report exports and long-running worker performance remain unmeasured. [Raw aggregate measurements](evidence/layer10/polling-profile.json)
