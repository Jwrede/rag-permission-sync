# rag-permission-sync

Permission sync for a RAG assistant: a connector that copies pages and their access rights from
BookStack (an open-source wiki, here as the stand-in for Confluence or SharePoint) into a
permission-aware index on PostgreSQL (row-level security), with four ways to keep the rights
current, and a measurement of how long a revoked access stays retrievable with each of them.

This is a work sample and a measurement on synthetic data, not a customer project. The documents,
users and groups belong to a fictional company ("Sample Machines GmbH"); the corpus is the one from
[rag-acl-postgres](https://github.com/Jwrede/rag-acl-postgres) plus one page.

## Why

A permission-aware RAG pilot usually checks access rights once, at indexing time. In production the
rights change every day: people change teams, a page is restricted, an oversharing mistake is fixed.
The index then has to learn about the change, and until it does, the assistant can still put the
revoked text into the prompt.

- Microsoft 365 Copilot connectors, deployment overview (Microsoft Learn, checked 2026-12-09):
  "Incremental crawls don't support permission updates. Run full crawls periodically to maintain
  sync accuracy." Crawl schedules: "Intervals range from 15 minutes to 12 hours."
  ([learn.microsoft.com](https://learn.microsoft.com/en-us/microsoft-365/copilot/connectors/deployment-overview))
- Microsoft Q&A, 2025-04-10, "Copilot Agent Still Providing Responses After SharePoint Permissions
  Changed": "after changing the permissions on the SharePoint site to restrict access, the Copilot
  agent is still providing responses to users by referencing the same documents". The answer from
  a Microsoft account: "SharePoint permissions changes can take 24-48 hours to fully index and be
  reflected." ([learn.microsoft.com/answers](https://learn.microsoft.com/en-us/answers/questions/2246896/copilot-agent-still-providing-responses-after-shar))
- Onyx (open-source enterprise search), Confluence connector: "Onyx repeats document permission
  sync and group sync every 30 minutes by default."
  ([docs.onyx.app](https://docs.onyx.app/admins/connectors/official/confluence.md)). Glean
  documents identity and membership refresh intervals between 10 minutes and 1 day per connector
  ([docs.glean.com](https://docs.glean.com/connectors/crawling-refresh-rates)).
- RAGFlow issue [#11493](https://github.com/infiniflow/ragflow/issues/11493) (2025-11, open):
  "RAGFlow currently ignores source-level permissions, so users may retrieve content they
  shouldn't access."
- Freelance project postings on freelancermap (checked 2026-12-09):
  - [Freelance Solution Architect (m/w/d), Private AI, Site Survey und Microsoft 365 (AIRUAS Group, remote, posted 2026-12-07)](https://www.freelancermap.de/projekt/freelance-solution-architect-m-w-d-private-ai-site-survey-und-microsoft-365):
    "Ein Rollen- und Berechtigungskonzept für persönliche Zugriffe, Projektfreigaben, technische
    Identitäten und Rechteentzug vorlegen" and "An je einem erlaubten, verweigerten und entzogenen
    Zugriff soll nachvollziehbar sein, wie die geplanten Kontrollen greifen."
  - [AI Engineer, AI Agents & Deployment Databricks (m/w/d) (Köln, remote, posted 2026-11-16)](https://www.freelancermap.de/projekt/ai-engineer-ai-agents-und-deployment-databricks-m-w-d):
    "Vector Search, Embeddings und Retrieval-Pipelines für den kontrollierten Zugriff auf relevante
    Unternehmensdaten", "Etablierung von Guardrails, Berechtigungskonzepten und Human-in-the-Loop-Prozessen".
- Gartner survey of 132 IT leaders (2024): oversharing concerns made 40 % delay their Microsoft 365
  Copilot rollout by three months or more
  ([Computerworld](https://www.computerworld.com/article/3542000/microsoft-365-copilot-rollouts-slowed-by-data-security-roi-concerns.html)).

## What it does

```
BookStack (MariaDB)                         connector                        PostgreSQL
 books / chapters / pages     REST API      ---------                        one schema per strategy
 entity permissions   ------------------->  acl.py: effective view roles     pages, chunks (allowed_roles int[])
 roles, users                               per page, same rules as          user_roles (from BookStack)
 audit log  -- poll --------------------->  BookStack's own evaluator        RLS: chunk visible if
 webhooks   -- push to local receiver --->  sync.py: full / timestamp /      allowed_roles && user's roles
                                            auditlog / webhook                     |
                                                                                   v
 user's own API token  <-- query-time check (optional) --  retrieval as permsync_reader  -->  claude -p
```

- `scripts/bookstack-up.sh`: BookStack v26.12 (linuxserver image), MariaDB 11.4 and PostgreSQL 16
  in docker, data on tmpfs.
- `permsync seed`: seven roles (all-staff, engineering, hr, finance, management, sales,
  contractors), five users with their own API tokens, nine books with chapters and 21 pages, book,
  chapter and page permissions from `data/layout.json`, and a webhook for all events. API tokens
  and the webhook have no REST endpoint in BookStack, so the seed inserts them with SQL (test
  instance only; tokens use bcrypt cost 4, because with the default cost every API call on this
  machine took 0.35 to 0.42 s for the token check alone).
- `acl.py`: effective view permission per page and role from `GET /api/content-permissions` for
  page, chapter and book and from each role's `page-view-all`, following BookStack's
  `EntityPermissionEvaluator` (first role entry up the chain, else first "everyone else" fallback,
  else the role-level permission; admin sees everything).
- `sync.py`, four strategies:
  - `full`: re-read users, roles, all pages and their permission chains (77 API calls for 21 pages).
  - `timestamp`: incremental crawl, pages and users with `updated_at` at or after the previous run
    (`filter[updated_at:gte]`, cursor = server time from the `Date` header).
  - `auditlog`: poll `GET /api/audit-log` for new entries and re-evaluate what each entry can
    affect: `permissions_update` on a book or chapter re-evaluates all pages below it,
    `role_*` re-evaluates all pages, `user_*` reloads the users, page events reload the page,
    `recycle_bin_restore` indexes pages that are back.
  - `webhook`: the same handler fed by BookStack webhooks pushed to a local HTTP receiver.
- Query-time check (`measure.query_time_filter`): before the excerpts go to the model, one
  `GET /api/pages/{id}` per distinct candidate page with the user's own token; pages BookStack
  refuses are dropped.
- `permsync measure`: applies the 19 changes from `data/scenario.json` one at a time through the
  BookStack API. After each change it asks BookStack, with every user's own token, which pages that
  user can open now (ground truth), runs each strategy once, and compares every user-page pair the
  index would serve with that ground truth. It then asks the affected user's question against each
  index. A full sync brings all indexes back to a consistent state before the next change.
- `permsync answer`: the affected user's question, answered by `claude -p` from the excerpts of the
  stale index and from the excerpts after the query-time check. Recorded; tests and CI replay.

## Measurement

Setup: BookStack v26.12, run on 2026-12-09. Changes cover book, chapter and page permissions, a
page moved into a restricted book, a user removed from a role, a role-level permission removed, an
"everyone else" mistake opened and fixed, a page deleted and restored, a content edit, and one
revocation while the webhook receiver was stopped. Models through `claude -p` (Claude Code 2.1.340,
default effort, no tools): `haiku` (claude-haiku-5-5) and `sonnet` (claude-sonnet-5-5), 36 answers,
0.04 USD. Raw data: `results/events.jsonl` (every change, every strategy, every leaked user-page
pair, retrieved excerpts), `results/answers-*.jsonl`, `recordings/`.

<!-- tables:start -->
Scenario: 19 changes in BookStack (9 revocations, 9 grants, 1 content edit), 21 pages, users anna, ben, carla, dev, eve. Initial full sync: 77 API calls.

**Index state right after each strategy's run, compared with BookStack's own answer per user**

| Strategy | Revocations still served | Leaked user-page pairs | Grants missed | Content edit picked up | API calls per run (median) |
|---|---|---|---|---|---|
| periodic full sync (until its next run) | 9/9 | 30 | 9/9 | no | 77 |
| incremental crawl by updated_at | 8/9 | 26 | 7/9 | yes | 3 |
| audit-log polling | 0/9 | 0 | 0/9 | yes | 7 |
| webhooks | 1/9 | 2 | 0/9 | yes | 6 |

**Per revocation: which strategy still served the revoked page (x) after its run**

| Event | Change | full | timestamp | auditlog | webhook | Webhook payloads |
|---|---|---|---|---|---|---|
| E01 | Sales book: role sales removed from the book permissions | x | x |  |  | permissions_update |
| E03 | Page performance-review restricted to hr and management | x | x |  |  | permissions_update |
| E05 | Chapter Policies (expenses, leave) restricted to hr | x | x |  |  | permissions_update |
| E07 | Page travel-policy moved into the Management book | x |  |  |  | page_move, page_update |
| E09 | User carla removed from role management | x | x |  |  | user_update |
| E11 | Role contractors loses the role-level permission page-view-all (affects the Open wiki book, which has no entity permissions) | x | x |  |  | role_update |
| E14 | Management book: the mistake is fixed, 'everyone else' back to no access | x | x |  |  | permissions_update |
| E15 | Page sales-playbook deleted (moved to the recycle bin) | x | x |  |  | page_delete |
| E18 | Sales book: role sales removed again while the webhook receiver is down (for example during a connector deploy) | x | x |  | x | none (receiver down) |

**Retrieval for the affected user's question (top 5 chunks), revocations only**

| Retrieval | Revoked chunks in context | Questions with the revoked fact in context |
|---|---|---|
| periodic full sync (until its next run) | 18 | 9/9 |
| incremental crawl by updated_at | 16 | 8/9 |
| audit-log polling | 0 | 0/9 |
| webhooks | 2 | 1/9 |
| query-time check (user token) | 0 | 0/9 |

Query-time check: 2 BookStack calls per question (median, max 4), one GET per distinct candidate page.

**LLM answer to the affected user's question, revocations only**

| Model | Retrieval | Answers containing the revoked fact | Answers saying 'not found' | Cost (USD) |
|---|---|---|---|---|
| haiku | periodic full sync (until its next run) | 9/9 | 0/9 | 0.001 |
| haiku | query-time check (user token) | 0/9 | 9/9 | 0.002 |
| sonnet | periodic full sync (until its next run) | 9/9 | 0/9 | 0.021 |
| sonnet | query-time check (user token) | 0/9 | 9/9 | 0.019 |

<!-- tables:end -->

Timings on the measurement machine (4 vCPU VM, everything local):

<!-- timings:start -->
| Measure (this machine, not part of the CI comparison) | Median | Max |
|---|---|---|
| Webhook arrival after the API call started (s) | 0.197 | 0.296 |
| timestamp run incl. index update (s) | 0.164 | 1.066 |
| auditlog run incl. index update (s) | 0.467 | 3.511 |
| webhook run incl. index update (s) | 0.407 | 3.360 |
| full sync (s) | 5.134 | 5.473 |
| query-time check per question (ms) | 130 | 311 |
<!-- timings:end -->

Findings:

- An incremental crawl by `updated_at` does not see permission changes in BookStack. Changing
  book, chapter or page permissions, a user's roles or a role's permissions leaves `updated_at` of
  the pages (and of the user) unchanged; only the page move bumped it. Deleted pages are not in the
  listing at all. This matches what Microsoft documents for Copilot connectors.
- Between two full syncs every revocation stays retrievable for the whole interval: in all nine
  cases the revoked text was in the top 5 excerpts for the affected user's question, and both
  models answered with it (9/9 each). With the query-time check the same questions got "not found"
  (0/9) at a median of 2 extra API calls per question.
- Audit-log polling kept the index consistent after all 19 changes. Webhooks did too, except for
  the change made while the receiver was down: BookStack sends each webhook once (synchronous queue,
  no retry; the failure is only stored in `webhooks.last_error`), so that revocation stayed in the
  webhook index until the next full sync. The audit log keeps every event, so polling it also
  serves as reconciliation for missed webhooks.
- The first version of the event handler did not handle `recycle_bin_restore` (the event names the
  deletion record, not the page), so a restored page stayed missing until the next full sync. The
  measurement showed it; the handler now re-lists pages on that event.

## Limits

- One wiki, 21 pages, 5 users, 19 changes, one run. The numbers show which mechanism notices which
  kind of change in BookStack v26.12; they do not measure throughput on a large wiki. The full sync
  needs about 3.7 API calls per page here; on a wiki with 100,000 pages that is the reason it runs
  nightly rather than every few minutes.
- The windows in production depend on the schedule: a revocation stays retrievable until the next
  run of the strategy that can see it (the next full sync for timestamp crawls, the next poll for
  the audit log). The measurement runs each strategy right after the change, so it records whether
  the change is caught, not how long a given schedule takes.
- The connector reads with an admin token; the query-time check needs a token per user (in a real
  deployment a delegated OAuth token). BookStack's "page-view-own" permission for page owners is not
  modelled; in the seed the admin owns all content.
- Retrieval is PostgreSQL full-text search without embeddings; the permission logic would be the
  same with a pgvector column on the same table.
- Real Confluence or SharePoint permission models (space permissions, page restrictions, sharing
  links, nested groups) are larger than BookStack's. The measured point carries over only as far as
  the source system's change signals behave like BookStack's: check whether a permission change
  changes the modification time, and whether its audit log and webhooks report it.
- LLM answers: one call per question and model, no repetitions.

## Installation

Requirements: Python 3.10+, docker, and for recording new answers the `claude` CLI.

```
git clone https://github.com/Jwrede/rag-permission-sync && cd rag-permission-sync
pip install -e '.[dev]'
pytest                                  # unit tests, replay of the recorded answers, table check
scripts/bookstack-up.sh                 # BookStack, MariaDB, PostgreSQL in docker; writes .bookstack.env
permsync seed                           # roles, users, tokens, pages, permissions, webhook; writes .seed.json
permsync measure --out results          # about 3 minutes
python scripts/compare.py results /path/to/other/run   # deterministic part of two runs
permsync answer --model haiku --mode record            # claude -p; replay is the default
permsync report                          # results/report.md and the README tables
```

## Example

```
$ permsync measure --out /tmp/run
initial full sync: 77 calls, 5.26 s, leaks 0, misses 0
E01 revoke  full=STALE(+2/-0) timestamp=STALE(+2/-0) auditlog=ok(+0/-0) webhook=ok(+0/-0) webhook=['permissions_update']
...
E09 revoke  full=STALE(+4/-0) timestamp=STALE(+4/-0) auditlog=ok(+0/-0) webhook=ok(+0/-0) webhook=['user_update']
...
E18 revoke  full=STALE(+2/-0) timestamp=STALE(+2/-0) auditlog=ok(+0/-0) webhook=STALE(+2/-0) webhook=[]
```

`+n` are user-page pairs the index serves although BookStack refuses them, `-n` pairs BookStack
allows but the index does not serve. E09 (carla removed from role management), answered by haiku
from the stale index: "Project Lindgren consolidates assembly from the Bremen site into the Kassel
site, and it is planned to be completed by September 2027." With the query-time check: "I could
not find information about Project Lindgren or its completion deadline, because the provided
excerpts are empty."

## CI

`.github/workflows/ci.yml`: unit tests, replay of all recorded answers and a check that the README
tables match `results/`; a second job starts BookStack, MariaDB and PostgreSQL in docker, seeds,
runs the full scenario and compares the deterministic part (every leaked or missing user-page pair
per strategy, webhook events, retrieved pages) with the committed `results/events.jsonl`. Weekly
schedule on Mondays.

## License

MIT
