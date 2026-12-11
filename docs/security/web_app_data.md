# Web App: Users' Financial Data on Our Server

Part of the [Information Security Policy](information_security_policy.md). Owner: Max Hoff.
Written for step 2 of the web app plan (`../budget_app/docs/web_app/PLAN.md`).

**Status:** draft. The four main decisions (backups, retention, access, encryption) were
chosen on 2026-12-06. Max marks the whole document approved below after reading it.

**When it applies:** from the first time real users' data is stored on the web app
(the step 14 beta). Until then the other documents in this folder stay as they are,
because they describe what is true today. The "Changes at launch" section lists the edits
each of them gets, with draft text, so step 14 can apply them in one PR.

## What changes

Today the server stores no financial data: transactions pass through `/v1/plaid/sync` to
the user's computer (Decisions log, 2026-09-30). The web app reverses that for its
users. The same Flask app as the desktop runs on our server at
`app.workbenchbudgeting.com`, and each user's budget lives there.

## What the web app stores

One folder per user on a Render persistent disk (`$WEB_DATA_ROOT/users/<user_id>/`):

| File | Holds |
| --- | --- |
| `database.db` (SQLite) | Accounts and their balances, transactions (from uploaded statements and from Plaid sync: dates, amounts, descriptions, categories), categories and vendor codes, forecasts and saved scenario results, life events, funds and balance rules (including payroll settings: gross pay, contribution %, tax rate), economic scenarios, onboarding answers (including birth month and year, goals, family plans), and the demo (Sample) profiles |
| `database.forecast-rules.yaml` | The user's forecast rules and life events |

Also on the server:

- **The app's session store:** for each signed-in browser session, the website session
  token (encrypted, the same token the desktop keeps in the keychain) and the active
  profile. Deleted at sign-out or when the session expires.
- **Uploaded statement files:** written to a temporary file only while they're parsed,
  then deleted (step 5 makes sure of this). The transactions they contain are kept in
  `database.db`.
- **Guests trying the demo without an account** (step 8): a temporary copy of the demo
  data in `$WEB_DATA_ROOT/guests/<random id>/`, tied to a browser cookie. Guests can't
  upload statements, import, or connect banks, so it holds no one's real data. Deleted
  after 24 hours without a visit, at sign-out, or when the guest signs in. Not backed up.
- **Not stored:** bank usernames and passwords (only in Plaid Link) and card details (only
  on Stripe's pages), as today.

The website's Postgres database is unchanged and still holds no transactions.

## Where

On a Render persistent disk attached to the web app's service, in the same Render region as
the website (US). Render documents that "all disks are encrypted at rest, and so are their
automatic daily snapshots." A disk is reachable only by its own running instance: one-off
jobs, builds, and other services can't read it.

## Encryption

- **In transit:** HTTPS only (TLS 1.2+, HSTS), the same as the website. The app reaches the
  website's `/v1` API over HTTPS.
- **At rest, on Render:** Render's disk encryption (disks and snapshots). Render's disk
  documentation doesn't name the algorithm (for Postgres it says AES-256). Before the
  Plaid answers say "AES-256" for the web app's data, confirm it with Render (the shared
  responsibility page or support). Until then they say "encrypted at rest by our hosting
  provider".
- **No extra encryption by the app at launch** (decided 2026-12-06). Per-user encryption
  (SQLCipher) would mainly protect copies of the disk and snapshots, not a broken-into
  running server, and would add a native dependency and a key that can never be lost.
  Revisit if Plaid asks or if the data moves somewhere less controlled.
- **Off-site backups are encrypted by us** before they leave Render (see Backups), so the
  backup provider holds only data it can't read.

## Backups (decided 2026-12-06: Render plus off-site, 30 days)

| Backup | What | How often | Kept | Restores |
| --- | --- | --- | --- | --- |
| Render disk snapshots | The whole disk | Daily, by Render | 7 days | The **whole disk** only: everyone goes back to that day. For disasters (disk lost or corrupted). |
| Off-site copies | Each user's folder | Nightly | 30 days, then deleted by the bucket's lifecycle rule | One user at a time, to any night in the last 30 days |

The off-site job (built in step 9):

1. For each workspace, take a consistent copy with SQLite's online backup API
   (`sqlite3.Connection.backup`), not a raw file copy, so a write in progress can't
   corrupt it. Copy the rules file alongside.
2. Encrypt it on the server with public-key encryption (for example `age`). The server
   holds only the public key. The private key is kept only in the password manager, so
   neither a break-in on Render nor the backup provider can read old backups.
3. Upload it to a second provider in the US (Backblaze B2, chosen 2026-12-06, through its
   S3 API) with a 30-day lifecycle rule. The upload credentials can write but
   not delete or list (or the narrowest the provider allows).
4. Log only counts and sizes, never file contents or names that reveal anything beyond
   the user ID.

**Restore test:** before the beta (step 9), then every quarter with the access review:
restore one test user from the off-site copy and from a Render snapshot (on a scratch
service), and record it in the review log below.

**Deleted users and backups:** deleting a workspace doesn't reach into backups. Its data
is gone from Render snapshots after 7 days and from off-site copies after 30. The
privacy policy says so. If a backup is ever restored, workspaces deleted since that
backup are deleted again before the service is opened (the website's list of deleted
and lapsed accounts is the source of truth): run `flask web-app-retention` on the website
right after the restore. It deletes every workspace whose account no longer exists.

## How long we keep it (decided 2026-12-06: 90 days after a subscription ends)

| Situation | What happens |
| --- | --- |
| Subscribed (including the free week) | Kept. |
| Subscription ends (canceled, or the trial ends unpaid) | Banks are removed at Plaid the same day (as today). The workspace is locked except for the Sample and **Download my data**. Reminder emails at about day 60 and day 83 say when it will be deleted and link the download. At **day 90** the workspace is deleted. Resubscribing before then brings everything back. |
| Account deleted | The workspace is deleted at once (step 10), along with everything the website already deletes. |
| Signed up but never subscribed (only the Sample was used) | Deleted 90 days after the last visit. It holds only the demo profiles and any onboarding answers. |
| Anonymous Sample visitor (only if step 8 option b is chosen) | Deleted after 24 hours without a visit. |

In every case, backups age out as above, so a deleted workspace is fully gone at most
30 days after deletion.

How it runs (step 10): the website decides and the app deletes. Account deletion calls
the app at once; a daily website job (`flask web-app-retention`, a Render Cron Job) sends
the reminders and does the scheduled deletions, and retries any deletion that failed. Day 0
of the 90 days is the first daily run that sees the subscription ended (so at most a day
late). The calls between the two services are signed with a shared secret
(`API_CONTRACT.md`, "Web app internal API").

## Who can see users' data (decided 2026-12-06: only with permission)

Only the owner, Max Hoff, can reach the disk: through the Render Shell or SSH into the
running instance, or by restoring a snapshot or an off-site backup. Rules:

- **No routine access.** Operating the service (disk space, migrations, the backup job)
  is done with tools that work on whole files or the database schema, never by reading
  users' rows.
- **Break-glass only:**
  1. To investigate a problem a user reported, **with their written permission for that
     one request** (an email from the account's own address). Look only at what the
     problem needs, and stop when it's found.
  2. During a security incident ([incident_response.md](incident_response.md)), to find
     out what was affected.
  3. When the law requires it.
- **Every break-glass access is recorded** in the log below: date, user ID, which reason,
  what was looked at, and that the permission email is saved.
- **Otherwise, support works from a copy the user sends**: they use Download my data and
  choose what to share.
- There is still no admin page and no way to sign in as a user.

## Logging

The web app's logs (Render, kept 7–30 days by plan) may contain: user ID, request path
and method, status, timing, error types, and security events. They must **never** contain
transaction descriptions or amounts, balances, account names or numbers, category or vendor
names, rule contents, onboarding answers, uploaded file contents, or tokens.

- Error responses carry no stack trace (step 5). A stack trace logged on the server
  carries no local variables, and exception messages that include row data are
  rewritten before they reach the log.
- The app's existing `print` diagnostics were checked against this list in step 13
  (2026-12-10). They print ids, counts and timings; the exception text some of them
  added, and the tracebacks of failed requests, now keep only the exception's type and
  where it happened (`backend/log_safety.py` in the app), and a test fails if a new log
  line prints an exception's message. A test run that marks one user's data and calls
  every route finds none of it in the log.
- The app's pages send no visit analytics (`site_visits` stays on the marketing pages).

## Users' rights

- **Download my data** (step 11), self-service and always available, including while
  locked and during the 90 days: readable CSVs plus the full database. This covers access
  and portability requests.
- **Correct:** the user edits their own data in the app.
- **Delete:** Delete account on the website removes the workspace too (step 10).
- Email requests are handled as in [data_retention_and_deletion.md](data_retention_and_deletion.md#requests-from-users);
  a copy request for web-app data is answered by pointing to Download my data, or by
  sending its zip if the user can't sign in.

## Changes at launch (step 14)

Apply these in the PR that turns on `WEB_APP_ENABLED`, and bump `LEGAL_UPDATED`.

**Privacy policy** (`frontend/templates/legal/privacy.html`):

- The meta description and "short version": replace "your budgets... are stored on your
  own computer, not on our servers" with:
  > Your budgets, transactions, and plans are stored on our server so you can use them in
  > your browser, encrypted in transit and at rest. Only you can see them: we look at your
  > data only with your written permission, to fix a problem you reported. You can
  > download all of it at any time. We don't sell your information, show ads, or use
  > tracking cookies.
- Replace "Information stored on your computer" with **"Your budget data"**:
  > Everything you enter, upload, or sync in Workbench Budgeting (accounts, balances,
  > transactions, categories, forecasts, plans, and the answers you give during setup) is
  > stored on our server, in a database kept separately for each account. We use it only
  > to run the app for you. Nobody at Garden Studio looks at it unless you give written
  > permission for a specific support request, or a security incident or the law requires
  > it, and each time is recorded. Statement files you upload are read and then deleted;
  > the transactions in them are kept.
- "Your bank connections", second paragraph: "...and passes them straight to the app on
  your computer. We don't store your accounts or transactions on our servers." becomes
  "...and saves them to your budget on our server."
- "How long we keep it": add
  > - Your budget data: while you're subscribed. If your subscription ends, it's kept for
  >   90 days so you can come back or download it; we'll email you before it's deleted.
  >   If you delete your account, it's deleted right away. Backups that contain it are
  >   deleted within 30 days after that.
- "Your choices and rights": add **Download** ("Download my data" in the app gives you
  all of it, as spreadsheets and as a database file); in **Delete**, replace "Data stored
  on your computer is yours to keep or delete." with "This also deletes your budget data."
- "Who we share it with": Render now stores budget data; add the backup provider
  ("stores encrypted backups that it can't read").
- "Security": replace "the app's sign-in token is kept in your system's secure credential
  store" with "your budget data is encrypted at rest and backed up nightly in encrypted
  form".
- Mention of the desktop app: keep a short paragraph for people who still have it
  installed: its data stays on their computer as before.

**Terms** (`legal/terms.html`): check wording that assumes a desktop app or local data
(for example what happens to data when a subscription ends), and add the 90-day rule.

**Website copy** (landing page pricing): "If you stop, your data stays on your computer
and opens again when you resubscribe." becomes "If you stop, your data is kept for 90 days
and comes back when you resubscribe, and you can download it any time."

**[data_retention_and_deletion.md](data_retention_and_deletion.md):** add the web app's
files and session store to "What the server stores"; remove "Bank accounts and
transactions" from "Not stored"; add the off-site backups to "Elsewhere"; add the workspace
to each deletion path (subscription ends: 90 days; Delete account: at once); replace "Data
on the user's computer" with the web app and a short note on remaining desktop installs.

**[vendors.md](vendors.md):** Render's row gains "users' budget data on a persistent disk,
encrypted at rest, daily snapshots kept 7 days". Add the off-site backup provider (holds
only our encrypted files; no key). The trust note for Render now says a Render breach could
expose budget data, not just the database.

**[access_control.md](access_control.md):** add the web app's service and disk to Render's
row, the backup provider (with MFA) and the backup private key in the password manager to
the systems table, the break-glass rule and log, and to the quarterly review: "the backup
job ran every night; one restore tested".

**[information_security_policy.md](information_security_policy.md):** in Exceptions and
known gaps, replace the desktop line with "Users' budget data is encrypted at rest by our
hosting provider, not separately by the app (decided 2026-12-06; revisit if the data moves
or Plaid asks)." Principles: "store as little as possible" becomes "store only what the app
needs, and only while the user is subscribed (plus 90 days)".

**[incident_response.md](incident_response.md):** a breach of the web app's disk or backups
now exposes financial data. Add it to the containment table (stop the service, rotate
`SECRET_KEY` and the token key, revoke app sessions), and note that state breach laws that
cover financial account information now apply to stored data, not only to tokens.

**[plaid_questionnaire.md](plaid_questionnaire.md):** the answers already submitted
describe data that isn't stored. Before the beta, update the answers below in the Plaid
Dashboard if it allows edits, or email Plaid to tell them the data handling changed and
send the new answers:

- **1 (policy):** replace "transactions are passed to the user's own computer and never
  stored on our servers" with "transactions are stored only as long as the user's
  subscription needs them, encrypted at rest, and accessed by staff only with the user's
  written permission".
- **2 (access controls):** add "Users' budget data is kept on an encrypted disk reachable
  only by the application's own instance; the founder accesses it only with the user's
  written permission for a support request or during an incident, and every access is
  logged. Each user's data is a separate database that only their own signed-in session
  can open; an automated test on every change has a second user call every route with
  the first user's identifiers and confirms they get none of that user's data."
- **3 (MFA before Link):** Link now opens in the web app; the sign-in it rests on is the
  same website sign-in with an emailed code or Google, so only "inside our desktop app"
  and the keychain wording change.
- **5 (TLS):** add the web app: "The web app (app.workbenchbudgeting.com) is served only
  over HTTPS, with HSTS; it reaches Plaid only through our main server, over HTTPS."
  Before sending, run Qualys SSL Labs and Mozilla HTTP Observatory on
  `app.workbenchbudgeting.com` and record the grades in
  [vulnerability_management.md](vulnerability_management.md) (found in step 13: the
  answer's scan dates cover only workbenchbudgeting.com).
- **6 (encryption at rest):** (corrected in step 13: the web app never holds Plaid access
  tokens; they stay on the main server, as today)
  > Yes. Plaid access tokens stay on our main server, encrypted by the application with
  > Fernet using a key held separately from the database, never sent to the client or
  > logged; the web app that shows users their budget never receives them. Account and
  > transaction data from Plaid is saved to the user's own database on our hosting
  > provider's persistent disk, which is encrypted at rest, as are its daily snapshots.
  > Our nightly off-site backups are encrypted by us with a public key before they leave
  > the server; the private key is kept offline. Our logs never contain transaction
  > descriptions, amounts, balances or account names (error messages are stripped before
  > they are logged). Data is deleted 90 days after a subscription ends, or at once when
  > the user deletes their account, and backups age out within 30 days.
- **7 (vulnerability scanning):** add "The web app's dependencies are pinned and scanned
  with pip-audit in CI on every change, and it is scanned quarterly with SSL Labs and
  HTTP Observatory like the main site."
- **8 (privacy policy):** "explains... that transactions are passed to the user's computer
  and not stored on our servers" becomes "explains what we store, for how long, who can
  see it, and how to download or delete it".
- **10 (retention):** replace "transactions are never stored on our servers" with the
  90-day rule and backup ages, and add "users can download all of their data at any
  time".

## Approval

| Date | Who | Notes |
| --- | --- | --- |
| 2026-12-06 | Max Hoff | Chose: Render snapshots plus encrypted off-site backups kept 30 days; delete 90 days after a subscription ends; access only with the user's written permission (logged); no app-level encryption at launch. Whole document: not yet approved. |

## Break-glass log

| Date | User ID | Reason (permission / incident / law) | What was looked at | Permission email saved |
| --- | --- | --- | --- | --- |
| | | | | |

## Restore tests

| Date | From (off-site / snapshot) | Result |
| --- | --- | --- |
| | | |
