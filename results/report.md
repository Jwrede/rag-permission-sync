# Measurement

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


| Measure (this machine, not part of the CI comparison) | Median | Max |
|---|---|---|
| Webhook arrival after the API call started (s) | 0.197 | 0.296 |
| timestamp run incl. index update (s) | 0.164 | 1.066 |
| auditlog run incl. index update (s) | 0.467 | 3.511 |
| webhook run incl. index update (s) | 0.407 | 3.360 |
| full sync (s) | 5.134 | 5.473 |
| query-time check per question (ms) | 130 | 311 |
