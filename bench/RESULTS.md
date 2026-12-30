# Estimate vs real run

8,000,000 rows, estimated from 250,000 and 1,000,000. 2 CPUs, Linux, Postgres 16.

| Migration | Run | Estimated freeze | Real freeze | Error |
|---|---|---|---|---|
| Change column type | 1 | 6.41 s | 6.50 s | -1% |
| Change column type | 2 | 9.36 s | 6.67 s | +40% |
| Change column type | 3 | 7.89 s | 6.39 s | +23% |
| Plain CREATE INDEX | 1 | 3.45 s | 2.59 s | +33% |
| Plain CREATE INDEX | 2 | 3.47 s | 3.04 s | +14% |
| Plain CREATE INDEX | 3 | 2.99 s | 3.15 s | -5% |
| SET NOT NULL | 1 | 0.86 s | 0.55 s | +55% |
| SET NOT NULL | 2 | 1.19 s | 0.53 s | +124% |
| SET NOT NULL | 3 | 1.18 s | 0.75 s | +57% |
| Add foreign key | 1 | 1.39 s | 1.02 s | +37% |
| Add foreign key | 2 | 1.77 s | 0.86 s | +106% |
| Add foreign key | 3 | 1.96 s | 0.90 s | +118% |
