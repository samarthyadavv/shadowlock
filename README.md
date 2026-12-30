# Shadowlock

Coding agents write database migrations that look right, pass CI, and then freeze production, because
the test database has 40 rows and no traffic.

**[Play back a real rehearsal in your browser](https://samarthyadavv.github.io/shadowlock/)**

Shadowlock gives the agent a rehearsal. It runs the migration on a throwaway Postgres filled to
production size with fake rows, sends app traffic at it, and measures how long the app would freeze.
The agent gets a verdict, the reason, and a safer version that has been rehearsed too.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/freeze-dark.svg">
  <img src="docs/freeze-light.svg" alt="Two recorded rehearsals of the same ADD COLUMN behind a slow query. As written, the app gets no answers for 4.0 seconds. With a lock timeout, it recovers after 0.5 seconds.">
</picture>

What the agent sees, for a different migration:

```
UNSAFE  Do not ship this. App writes on public.invoices would wait
3.1 s (estimated at production size, judged with a 25% margin).
The limit is 1.0 s.

  public.invoices: 12,000,000 rows in production,
  1,000,000 rehearsed, ShareLock

This version was rehearsed too. Longest wait: under 20 ms.

CREATE INDEX CONCURRENTLY invoices_organization_id_idx
    ON invoices USING btree (organization_id);
```

## How it works

```mermaid
flowchart TD
    agent["Coding agent"] -- "SQL, over MCP" --> parse
    ci["CI on the pull request"] -- "the same SQL" --> parse
    parse["<b>parse_migration</b><br/>Which tables? One transaction or many?"]
    parse --> build["<b>build_shadow + fill_tables</b><br/>Real schema, fake rows shaped by your statistics"]
    build --> quiet["<b>rehearse_once</b><br/>Under normal app traffic"]
    build --> small["<b>rehearse_once</b><br/>At a quarter of the size, if the table is too big to copy in full"]
    build --> busy["<b>rehearse_once</b><br/>While a slow query is already reading the table"]
    quiet --> estimate["<b>estimate_freeze</b><br/>Project to production size"]
    small --> estimate
    estimate --> judge{"<b>judge</b><br/>Longest wait<br/>under your limit?"}
    busy --> judge
    judge -- yes --> safe(["safe"])
    judge -- no --> rewrite["<b>rewrite_safely</b><br/>Propose a safer version"]
    rewrite -- "rehearse the proposal too" --> verdict(["unsafe, with reasons, and the safer version if it passed"])
```

Each step is one file in `src/shadowlock/steps/` with one `run()`. Tests mirror the source.

## Why an instant change can freeze an app

`ADD COLUMN` takes milliseconds. The danger is the queue it joins:

```mermaid
sequenceDiagram
    participant S as Slow report
    participant T as organizations table
    participant M as Migration
    participant A as App queries
    S->>T: starts reading, holds a light lock
    A->>T: reads and writes work as normal
    M->>T: ADD COLUMN asks for an exclusive lock
    Note over M,T: Must wait for the slow report
    A--xT: every new query now waits behind the migration
    Note over A,T: The app is frozen, and nothing looks busy
    S->>T: finishes
    M->>T: gets the lock, finishes in milliseconds
    A->>T: all the waiting queries run at once
```

A test database has no slow report, so CI never sees this. With `SET lock_timeout`, the migration gives up
its place in the queue and the app carries on.

## What the agent can and can't touch

```mermaid
flowchart TD
    prod[("Production")]
    agent["Coding agent<br/><i>untrusted</i>"]
    files["<b>Set by people</b><br/>policy.json, profile.json, schema.sql"]
    subgraph throwaway["Throwaway Postgres"]
        role["Role without admin rights"] --> copy["Fresh copy, dropped after each run"]
    end
    prod -- "export: schema and sizes, no rows" --> files
    files --> copy
    agent -- "only input: SQL" --> role
    copy -- "verdict" --> agent
    prod x-. "no connection" .-x agent
```

## Try it

You need Python 3.11+ and Docker.

```bash
pip install -e ".[dev]"
docker compose up -d
shadowlock --dir examples/shop rehearse examples/migrations/01_add_column_behind_slow_query.sql
```

That first example has the shape of
[LLM Gateway's outage on 19 October 2026](https://llmgateway.io/blog/incident-report-october-19-2026):
an ordinary `ADD COLUMN` got stuck behind a slow query, and every query after it got stuck too. The
schema, sizes and timings are ours, not theirs.

| Example | What it shows |
|---|---|
| `01_add_column_behind_slow_query` | Instant on its own, freezes the app if a slow query is running |
| `02_change_column_type` | Rewrites the whole table. No automatic fix, so the agent gets instructions |
| `03_plain_index` | Blocks writes. The safer version doesn't |
| `04_not_null_on_missing_data` | Fails, because the statistics show empty values |
| `05_drop_column_in_use` | Breaks the app version that is still running |
| `06_not_null_and_foreign_key` | Needs six small steps, each committed on its own |

## Use it with your agent

1. Save your schema and statistics. This reads no rows, and it needs `pg_dump` installed.

   ```bash
   shadowlock export "postgresql://readonly@replica/app"
   ```

   Postgres statistics can contain real customer values. Shadowlock never selects those columns, and
   `test_export_never_contains_customer_values` checks it. Your schema can still hold sensitive names or
   defaults, so read `schema.sql` before you commit it.

2. Add a `shadowlock/policy.json` with your limits. `examples/shop/policy.json` has the defaults.

3. Connect the agent. For Claude Code:

   ```bash
   claude mcp add shadowlock -- shadowlock --dir "$PWD/shadowlock" mcp
   ```

4. Make CI rehearse it again with `examples/github-action.yml`. The agent's word is not proof.

The agent gets two tools: `list_tables` and `rehearse_migration`. Neither accepts a limit, so it can't
loosen the rules through them. It could still edit `policy.json` in its pull request, which is why the CI
example reads the limits from the base branch.

## How accurate is it?

`bench/accuracy.py` estimates an 8,000,000-row table from 250,000 and 1,000,000 rows, then runs the real
thing. In the 12 runs in [bench/RESULTS.md](bench/RESULTS.md), estimates were between 5% too low and 124%
too high. Short freezes were the least accurate. An earlier set of runs had one estimate 18% too low, so an
estimate has to clear the limit with 25% to spare.

That compares two sizes on one machine. It does not test how closely your laptop matches your production
server. Nobody has checked this against a real production migration yet.

## What it can't tell you

- **Whether real rows break a new rule.** Foreign key, unique and check rules depend on values it never
  sees. The report says so, and you should check with a query on production.
- **How your real traffic behaves.** It sends simple reads and updates by primary key, at a fixed rate.
- **How long a slow query will hold things up.** It uses a 4-second one. Yours may run for hours.
- **Anything about partitioned tables, triggers on fake data, or other databases.** Not supported yet.

## Design choices

| Choice | Why |
|---|---|
| Measure waits from when a query was due | A stuck worker sends one slow query, not the hundreds it should have sent. Timing only the sent one hides the freeze |
| Fake rows from statistics, not a production copy | An agent should never be near customer data |
| Wrap in one transaction by default | Most tools do. `NOT VALID` then `VALIDATE` in one transaction still freezes the table |
| Rehearse the suggested fix | An earlier version of our own rewrite failed for exactly that reason |
| Run migrations as an unprivileged role | The SQL comes from an agent, so treat it as untrusted |
| Stop if the test traffic itself fails | It once did, silently: updates to auto-generated ID columns were rejected. Drawing the chart above exposed it |
| Refuse servers that hold other databases | A wrong connection string should fail, not run |

## Common issues

| Message | What to do |
|---|---|
| `This server holds other databases` | Point `SHADOWLOCK_SERVER` at a throwaway Postgres, such as the one in `docker-compose.yml` |
| `Don't know how to fake public.x.y` | Add an SQL expression under `"overrides"` in `profile.json`, using `g` as the row number: `"public.x.y": "point(g, g)"` |
| `Fake rows for x broke a constraint` | Usually a check rule. Add an override that satisfies it, such as `"public.orders.status": "'paid'"` |
| `No size estimate for x` | Run `ANALYZE` on that database, then export again |
| Your tool wraps migrations in a transaction, but the safer version needs steps | Rails: `disable_ddl_transaction!`. Django: `atomic = False`. Alembic: `autocommit_block()` |
| You run statements one by one | Put `-- shadowlock: no-transaction` at the top of the file |
| Disk is filling up | `shadowlock clean` |

## Run the tests

```bash
SHADOWLOCK_SERVER=postgresql://postgres:shadow@127.0.0.1:5544/postgres pytest
```

To record and draw the chart again, run `python docs/draw_freeze.py`. To record the demo page again, run
`python demo/record.py`.

## License

[MIT](LICENSE)
