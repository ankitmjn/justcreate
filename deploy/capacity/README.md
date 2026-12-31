# JustCreate capacity audit

This audit uses synthetic connected creators, confirmed deals and reviewed English or Hinglish briefs. It does not read the local environment file or contact real providers. Production signup capacity, provider selection and approval requirements are unchanged.

## Workload and acceptance targets

Each case runs the current Linux application with one CPU, 2.5 GiB memory ceiling, no swap, eight Waitress request threads and all normal per creator workers. An idle owner workspace is additional to the named creator count. The same generous memory ceiling makes measured use comparable without hiding an architecture problem behind an arbitrary small cap.

1. Create 20, 100 or 500 connected creator workspaces. The test fixture bypasses the production signup limit only in a disposable database. Registration password hashing is not benchmarked.
2. Measure startup and 60 seconds idle, then two individual script requests.
3. Send 1,000 distinct comments on one viral Reel and one comment for every other creator. Shuffle deterministically, then replay 50 duplicate deliveries. Use 20 concurrent webhook senders, individual signed HTTP requests, a 30 second request timeout and a 240 second offering deadline.
4. At the same time generate 20 scripts for the 20 and 100 creator cases, or 50 scripts for the 500 creator case. Scripts alternate English and Hinglish. Every fifth brief causes two simulated transient primary failures and exercises the real OpenAI fallback. Each provider attempt takes five seconds, close to the earlier observed primary p95. This is not a new provider quality or uptime test.
5. Save generated versions and check that unapproved export returns 409. Review and approve one script explicitly, then verify export succeeds without sharing.
6. Allow 45 seconds to drain. Enqueue one uncertain reply and ten replies behind it on a quiet creator. Kill the complete process after the simulated provider durably records acceptance but before it confirms. Restart with the same disk, wait the actual 120 second sending lease plus margin, replay the uncertain and a prior comment, and inspect the ledger and databases.

Targets recorded for interpretation: all offered and acknowledged comments persist; zero duplicate sends; the uncertain reply is held for manual review; all ten queued recovery replies complete; saved versions and approval persist. Desired webhook p95 is at most two seconds, healthy probe p95 at most one second, script p95 at most 30 seconds, all scripts valid with successful saves and approval gates. Startup and restart should each reach health within 60 seconds after fixtures exist. These are test targets, not a promised service level.

The production allowance of 600 attempts per account per hour stays enabled. A viral Reel can therefore leave replies waiting intentionally. A durable deferred reply is not lost, but its delay still matters to the creator. The isolated provider ledger records every call without deduplication so duplicate sends remain visible.

## Isolation and measurement

Application and provider containers have only an internal Docker network. A separate ingress proxy exposes fixed upstreams on localhost for the host driver. No real keys or customer content are copied. Provider and ingress resource use is excluded from app hosting estimates. The app also rejects external socket connections. The normal Railway entrypoint initializes the dedicated volume and drops to uid 10001.

Resource samples come from Docker cgroup counters every two seconds. Health probes also run every two seconds, including under load; this diagnostic overhead is included. Seed preparation is separate from the app startup time in its log. Startup memory includes fixture creation until the runtime starts. Backups remain enabled. OCR jobs, Gmail imports, real provider quotas, regional network latency and multi day reliability are outside this workload.

Run from the repository root after building the normal Railway app image:

```sh
docker build -f deploy/railway/Dockerfile -t justcreate-railway-audit:app .
docker build -f deploy/capacity/Dockerfile -t justcreate-capacity:20261231 .
.venv-live/bin/python deploy/capacity/run.py --creators 20 100 500
```

Use a fresh `--tag` for a rerun so its persistent volume and results are separate. The driver removes its case containers, preserving synthetic volumes and artifacts for inspection. Stop and remove `jc-capacity-ingress` after all cases. Do not run unrelated benchmarks concurrently.

The completed audit also ran a five creator control after twenty creators failed. It used the same viral burst with five concurrent script requests. All cases used the same application image and resource ceilings. See the [capacity report](../../data/capacity-validation-20261231/report.md) for outcomes and blocked coverage at larger counts.

Results live under `data/capacity-validation-20261231`. Preserve failed attempts and label harness issues separately from application capacity failures. A successful local Linux test is not proof of Railway availability or an unlimited public launch capacity.


## Repeat after the quota and request handling fixes

Keep the original image and results intact. The updated driver accepts a separate image, output directory and volume prefix:

```sh
docker build -f deploy/capacity/Dockerfile -t justcreate-capacity:optimized-20261231 .
JC_CAPACITY_IMAGE=justcreate-capacity:optimized-20261231 \
JC_CAPACITY_OUTPUT="$PWD/data/capacity-optimized-20261231" \
JC_CAPACITY_PREFIX=optimized- \
.venv-live/bin/python deploy/capacity/run.py --creators 20 100 500
JC_CAPACITY_OUTPUT="$PWD/data/capacity-optimized-20261231" \
.venv-live/bin/python deploy/capacity/analyze.py --cases optimized-20 optimized-100 optimized-500
```

AI requests now return a job identifier. The driver polls that job and measures the entire interval from submission to the completed suggestion, including queueing, provider retries and polling delay. Submission time is recorded separately. The workload, provider delays, approval checks, sending allowance and restart drill remain the same. A quick submission alone does not count as successful generation.

The application keeps one process with per creator stores and workers. Shared quota metadata and webhook ownership are populated before any sending worker starts. This profile is not suitable for multiple app replicas sharing a volume or external processes modifying a running workspace database.

The [updated results](../../data/capacity-optimized-20261231/report.md) passed the 20 creator tier, failed health and restart targets at 100, and remained blocked at startup at 500. Read the recorded limitations before using the budget estimate.


## Worker scheduling and health reruns

The [latest audit](../../data/capacity-scheduler-20261231/report.md) contains 20 and 100 creator runs on one CPU, a failed 500 creator single CPU run, a first two CPU attempt with connection failures, and the passing full rerun with a 128 connection ingress backlog. Preserve all attempts.

```sh
docker build -f deploy/capacity/Dockerfile -t justcreate-capacity:scheduler-20261231 .
JC_CAPACITY_IMAGE=justcreate-capacity:scheduler-20261231 \
JC_CAPACITY_OUTPUT="$PWD/data/capacity-scheduler-NEW" \
JC_CAPACITY_PREFIX=scheduler-NEW- \
.venv-live/bin/python deploy/capacity/run.py --creators 20 100 500
JC_CAPACITY_IMAGE=justcreate-capacity:scheduler-20261231 \
JC_CAPACITY_OUTPUT="$PWD/data/capacity-scheduler-NEW" \
.venv-live/bin/python deploy/capacity/run.py --creators 500 --cpus 2 --tag scheduler-NEW-500-2cpu
```

The CPU option changes only the app allocation and records it in results. Provider and ingress allocations remain fixed. The driver records health_at so application startup readiness can be measured separately from fixture creation using before_restart/ready.json. Analysis now explicitly gates runtime startup under sixty seconds when this metadata is present. Application startup is not an operating system cold boot measurement.

The ingress uses a backlog of 128 for the planned seventy one simultaneous clients. It records sanitized upstream failures and downstream closures. Preserve ingress logs before removing the proxy, and distinguish expected connection failures while the app is starting or stopped from failures during the measured burst. Restart the proxy after changing its source; a running Python process does not reload the mounted file.
