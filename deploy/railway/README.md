# JustCreate on Railway

Prepared locally on 31 December 2026. This profile uses hosted Haiku for enquiries and media kit introductions, Claude Sonnet for Reel scripting, and OpenAI as the scripting fallback. It does not run Ollama or download Qwen. Production approval and sharing rules remain enforced by the app.

## Services to configure after purchase approval

| Setting | App | OCR |
| :--- | :--- | :--- |
| Service name | app | ocr |
| Dockerfile | deploy/railway/Dockerfile | deploy/vps/Dockerfile.ocr |
| Repository build context | Repository root | Repository root |
| Replicas | 1 | 1 |
| Sleep | Disabled | Disabled |
| Memory limit used in capacity validation | 2.5 GiB | 512 MiB |
| CPU limit used in capacity validation | 1 CPU through 100 creators, 2 CPUs for 500 | 0.5 CPU |
| Health path | /healthz | /healthz |
| Startup health timeout | 120 seconds | 60 seconds |
| Restart policy | On failure, 10 retries | On failure, 10 retries |
| Volume | One 5 GB volume at /persist | None |
| Public domain | App only | None |

Keep both services in the same Railway environment and region. The tested resource limits must be configured on Railway as well; Dockerfile declarations do not set platform memory or CPU limits. A persistent SQLite volume requires one app replica. Deployments may briefly interrupt availability.

The Docker image supplies the app's nonsecret defaults. Set APP_MODE=live, APP_BASE_URL to the stable HTTPS domain, and APP_WORKERS_ENABLED=false during migration. Transfer APP_SECRET, ADMIN_PASSWORD, ANTHROPIC_API_KEY, OPENAI_API_KEY and the existing integration configuration through Railway's private variable settings. Preserve the existing APP_SECRET to retain access to encrypted connections. Never put real secrets in this repository. The entrypoint requires ENQUIRY_AI_PROVIDER=haiku and fixed sibling paths under /persist.

For OCR, set OCR_HOST=:: and PORT=8050. The server supports IPv6 and IPv4. The app permits only the explicitly configured ocr.railway.internal private hostname. Do not give OCR a public domain. Railway's private environment is the network boundary; unlike the local internal Docker network, this profile does not prove outbound network isolation on Railway.

Use Railway service settings or current Infrastructure as Code tooling to apply these settings. New services must not rely on deprecated railway.json configuration files. See [Railway Infrastructure as Code](https://docs.railway.com/infrastructure-as-code) and [private networking](https://docs.railway.com/networking/private-networking).

## Persistent storage and backup

The entrypoint initializes /persist/workspace and /persist/backups, rejects symlinks and special files, fixes ownership within this dedicated volume, then drops root privileges before starting the app. The app runs as uid 10001 with no effective capabilities. Storage initialization must run as root, so do not override the container user to another UID. No arbitrary environment path is recursively changed.

Daily consistent SQLite snapshots start after a 60 second startup delay and are checked hourly while workers are enabled. Snapshots retain seven completed days. An exclusive lock prevents simultaneous manual and scheduled snapshots. Storage checks reserve 256 MiB for the app plus twice the source size before starting, and recheck the reserve while copying. A failure retains the last good snapshot and reports a sanitized error in service logs.

Snapshots share the app volume and do not protect against volume loss. Before moving production data, configure a separate backup destination or Railway volume backups and verify retention and pricing. The forecast includes an explicit backup storage allowance, not a purchased backup service. Alert on backup errors, disk usage and service health.

Copy existing workspace contents into /persist/workspace while both copies' sending workers are stopped. Test restored counts and decryption using the existing secret before enabling APP_WORKERS_ENABLED=true. Never run the old and new copies' sending workers simultaneously.

The healthcheck hostname is allowed only on GET or HEAD /healthz. It cannot access login, session, data or mutation endpoints. Public routes still require the configured app hostname, and authenticated writes retain their CSRF checks.

## Local validation

Use deploy/linux-audit/compose.railway.yaml with synthetic data only. The app and OCR are real; hosted AI transport is simulated for resource measurement. The full regression suite tests provider selection, retry limits, fallback and approval gates without sending data to external models.

```sh
docker compose -f deploy/linux-audit/compose.railway.yaml build
docker compose -f deploy/linux-audit/compose.railway.yaml run --rm app python /app/audit_workload.py seed
docker compose -f deploy/linux-audit/compose.railway.yaml up -d
python3 deploy/linux-audit/measure.py --railway --output data/railway-validation-20261231 --soak-seconds 300
```

Archive the result directory before repeating a measurement. Run the full suite in its own container and finish it before measuring resources, so test execution does not contend with the benchmark.

```sh
docker build --build-arg APP_IMAGE=justcreate-railway-audit:app -f deploy/linux-audit/Dockerfile.tests -t justcreate-railway-audit:tests .
docker run --rm --network=none justcreate-railway-audit:tests
docker compose -f deploy/linux-audit/compose.railway.yaml down
```

This is a locally tested deployment profile, not a paid Railway deployment. Real Railway volume behavior, continuous health checks, public DNS, webhook delivery and billed usage still need verification during the eventual cutover.

## Connected creator capacity

The [latest worker scheduling audit](../../data/capacity-scheduler-20261231/report.md) passes 100 creators on one CPU and 500 on two CPUs. Use twenty shared scheduled worker threads, the existing sixteen AI worker limit and eight web request threads. Database probes run every thirty seconds; health fails for failed, missing, cancelled or sixty second stale probes and checks worker liveness and progress directly.

| Tested cohort | App CPU limit | App memory ceiling tested | Modeled monthly hosting with margin and illustrative tax | Planning budget |
| :--- | :--- | :--- | :--- | :--- |
| 20 | 1 | 2.5 GiB | $8.11 | $10 |
| 100 | 1 | 2.5 GiB | $13.27 to $14.15 | $15 |
| 500 | 2 | 2.5 GiB | $36.59 to $37.14 | $40 |

The model includes the documented OCR, volume, egress and backup allowances and 25 percent margin. AI API usage, domains and paid support are separate. The 18 percent tax illustration is not a determination of the actual bill. Limits are ceilings; the model uses measured consumption, including file cache, rather than billing the full allocation. The 500 creator case peaked around 1.06 GB raw app memory. A smaller app memory ceiling has not been validated at that tier.

The older single workspace smoke profile in compose.railway.yaml uses 512 MiB for the app. It is not the configuration used for these capacity runs. Configure the capacity limits above when reproducing the passing tiers. Keep one app replica because workspace databases and sending coordination remain local to the process and persistent volume.

The passing runs kept every approval gate, persisted every acknowledged comment, completed all ten queued recovery replies and recorded no duplicate sends. Restart health recovered in 10.50 seconds at 100 and 29.09 seconds at 500. All twenty scripts at 100 and fifty at 500 saved and rejected unapproved export. One explicitly approved version per case remained approved after restart.

A single CPU is insufficient for the tested 500 creator burst. An initial two CPU run also had six closed connections during the initial surge. The test ingress backlog was raised from five to 128, and the full fresh run passed; the exact original connection failure cause remains unproven. Both failed runs remain in the report. Quiet creator reply queue p95 was about 49 seconds during the 500 creator burst, despite fast webhook acknowledgment. The full viral backlog was not observed across the next hourly allowance.

The full Linux suite passes with 2,291 passed and 21 macOS specific skips. These are local simulations, not a Railway uptime commitment. Validate actual billing, public ingress, real provider quotas, backup restoration and a sustained deployed workload before expanding the cohort. The production provider choices, signup cap and deployment remain unchanged; no hosting was purchased.
