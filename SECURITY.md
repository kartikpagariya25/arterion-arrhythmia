# Security and privacy

This is a research prototype, not a medical device and not a regulated system. It has been hardened and tested against the
common web risks below, but do not put real patient data on a public instance without your own review. To report a
vulnerability, open a private security advisory on GitHub (Security tab) or an issue without exploit details.

## Accounts and sessions
- **Passwords** need 10 characters, may not be a common password, a run of one or two characters, or your own email or name, and are
  hashed with scrypt (N=2^15). Older hashes are upgraded to the current cost the next time that person signs in.
- **Tokens** are HS256 JWTs (8 hours by default). Each one carries a fingerprint of the password it was issued for, so changing or
  resetting a password signs every other session out, deleting an account kills its tokens at once, and tokens without the
  fingerprint are never accepted. `JWT_SECRET` must be at least 32 characters or the API refuses to start; a generated secret and the
  database are created readable by the owner only.
- **Brute force:** failures are counted per email and per address, so five wrong passwords lock that address out for 15 minutes without
  letting a stranger lock you out of your own account, and 25 failures from anywhere lock the account for everyone. Unknown emails take
  the same time and give the same answer as wrong passwords. Sign-in, registration, uploads and predictions are also rate limited per
  address (`RATE_LIMIT_*_PER_MIN`).
- **Roles** come from the database on every request. Patients only see their own history; doctor endpoints return 403 to anyone else.
  Doctor registration needs `DOCTOR_INVITE_CODE`; if it is not set, nobody can register as a doctor.
- **Audit log:** sign-ins (successful, failed, locked out), registrations, password changes, account deletions and every time a doctor
  lists, opens, exports or reviews patient data are recorded with the time, actor and address, never with passwords or results. Read it with
  `python -m app.accounts.cli audit`; entries are kept for `AUDIT_RETENTION_DAYS` (365).
- Deleting an account deletes its saved analyses **and the files it uploaded**. Saved results keep the findings only: images, signals and
  other large arrays are not stored.

## Files and requests
- **No server-side request forgery.** The API reads only files uploaded through `/uploads`. Fetching a web address someone sends is off
  unless `ALLOW_REMOTE_URLS=1`; when on, only public http(s) addresses on ports 80 and 443 are allowed (every address a name resolves to is
  checked), redirects are not followed, there are no embedded credentials and downloads are size limited. Error messages never include
  what the server saw.
- **Uploads** keep an extension only for known media types and are otherwise stored as `.bin`, are streamed to disk with a hard size limit,
  and are always served as sandboxed attachments (`Content-Disposition: attachment`, `Content-Security-Policy: sandbox`, `nosniff`), so an
  uploaded page or image can never run script on the API's origin. File references are checked against a strict name pattern.
- **Hostile media:** videos are limited in frame count and frame size, images in pixel count (a small PNG that claims to be gigapixels
  is refused with a clear message), `.npz` studies by their declared decompressed size before they are loaded, and ECG files by length
  before they are parsed.
- **Requests** are cut off at 1 MiB (uploads: 200 MB) while they arrive, request fields are length limited, and validation errors never
  repeat what was submitted (no passwords in responses or logs).
- **Responses** carry `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` and `X-Request-Id`; anything
  that is not a plain GET and everything under `/auth`, `/history` and `/doctor` is `Cache-Control: no-store`; HSTS is sent over HTTPS.
  `DISABLE_DOCS=1` hides the interactive API docs. CORS is open (`*`) by default for local use; set `CORS_ORIGINS` to restrict it.
- **CSV exports** prefix any cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return with an apostrophe, so a hostile file
  name or note cannot run as a spreadsheet formula.
- Set `TRUST_PROXY=1` only when the API really is behind your own reverse proxy: then, and only then, `X-Forwarded-For` and
  `X-Forwarded-Proto` are believed (the last `TRUSTED_PROXY_HOPS` entry, never what a client claims).

## The site
- Pages carry a Content-Security-Policy: scripts only from this site, two pinned CDN paths and two inline snippets (by hash); no plugins,
  no `<base>`; connections only to the API (`scripts/set_api_base.py` keeps it in step with `window.API_BASE`).
- The GSAP, ScrollTrigger, Motion and icon-font files from CDNs are pinned with Subresource Integrity hashes, so a tampered CDN file is
  not run. (Google Fonts stylesheets cannot be pinned this way.)
- Values that come from the server are escaped or set as text before they are put into the page.

## Supply chain
- Model weights are downloaded from a pinned release tag and checked against `weights.sha256` before they are installed; nothing is
  installed when a hash does not match. Checkpoints are loaded with `weights_only=True`.
- Dependencies are pinned and checked with `pip-audit` in CI along with Bandit and Ruff; workflows have read-only permissions and use
  actions pinned to commit SHAs; Dependabot proposes grouped minor and patch updates monthly.
- The API image runs as an unprivileged user, compose drops all capabilities, forbids privilege escalation and publishes the ports on
  localhost only.

## What it does not give you
- **Not clinical-grade or regulated.** No email verification, no email-based password reset (use the `set-password` command), no
  multi-factor sign-in, and the SQLite file and uploads are not encrypted at rest.
- The site keeps the token in the browser's `localStorage`. The policy above makes injected script much harder, but a script that does run
  could read it. For a real deployment, serve over HTTPS and move to `httpOnly` cookies.
- Uploaded files are readable by anyone who has the link (`/static_uploads/...`, an unguessable name) until they are deleted; set
  `UPLOAD_TTL_HOURS`. Do not run a public instance with real patient data.
- Every doctor account can see every patient's analyses; there is no per-patient assignment. Access is audited, not restricted.
- Rate limits and lockouts are kept in memory by each API process: they reset on restart and are not shared between workers or replicas.
- If you turn on `ALLOW_REMOTE_URLS`, a hostile DNS server could still change its answer between the check and the download; leave it off
  unless you need it, or enforce egress rules at the network.
- The style rules in the page policy still allow inline styles (`style-src 'unsafe-inline'`).
- The container and web-server configuration has been reviewed and syntax checked, but was not run under Docker as part of these changes.
- Put the API behind a reverse proxy with TLS, its own request limits and, if you expose it, your own rate limiting. Set `JWT_SECRET`
  explicitly and keep `DOCTOR_INVITE_CODE` private; copy `.env.example` to `.env` (it is git-ignored) and fill them in.

Research prototype, not a medical device. Do not use for diagnosis or treatment decisions.
