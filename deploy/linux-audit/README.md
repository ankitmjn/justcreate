# Synthetic Linux validation

This harness measures the app, private Ollama classifier and private OCR service. It never needs production data or provider keys. Results from 31 December 2026 are in [the validation report](../../data/linux-validation-20261231/report.md).

The app is published only on localhost port 18040. AI and OCR have only an internal Docker network. Five workspaces use synthetic credentials. Do not use this Compose file to host customer data.

## Reproduce on a clean test environment

Requirements: Docker Engine or Docker Desktop, Docker Compose and Python 3.12. Run from the repository root. Model download needs internet access and about 1 GB of model storage; image builds need additional space. Existing benchmark output is overwritten by the collector, so archive the output directory before repeating it.

Build app and OCR images:

```sh
docker compose -f deploy/linux-audit/compose.yaml build
```

Prepare the local model using a temporary downloader with no app data or credentials:

```sh
docker volume create justcreate-linux-audit_models
docker run --rm -d --name justcreate-linux-model-download -e OLLAMA_MODELS=/models -v justcreate-linux-audit_models:/models ollama/ollama:0.40.24
docker exec justcreate-linux-model-download ollama pull qwen2.5:1.5b
docker stop justcreate-linux-model-download
```

Seed the synthetic workspaces, start services and measure:

```sh
docker compose -f deploy/linux-audit/compose.yaml run --rm app python /app/audit_workload.py seed
docker compose -f deploy/linux-audit/compose.yaml up -d
python3 deploy/linux-audit/measure.py
python3 deploy/linux-audit/forecast.py
```

Inspect each workload's recorded ok field and exit status. The collector records failures as evidence; its final complete field means measurement ended, not that every validation passed. The original root owned backup volume from the first run remains on the author's machine. A repeat using that volume requires correcting its ownership or creating a fresh synthetic backup volume. The successful fix was validated with the separate justcreate-linux-audit_backups_owned volume.

Run the full offline test suite:

```sh
docker build -f deploy/linux-audit/Dockerfile.tests -t justcreate-linux-audit:tests .
docker run --rm --network=none justcreate-linux-audit:tests
```

The suite includes mocked public provider adapters and skips existing macOS specific tests on Linux. Resource measurements use the host's native Docker architecture. An AMD64 app smoke check is separate from full performance measurements.

Stop the benchmark when finished:

```sh
docker compose -f deploy/linux-audit/compose.yaml down
```

This preserves synthetic volumes and downloaded images. Never mount a live workspace, real .env file or real provider credentials into the harness. It is a local preflight, not proof of Railway billing or public service reliability.

## Current hosted AI profile

The older three service benchmark above tests local Qwen. The intended Railway deployment uses Haiku for enquiries, so use [the current Railway profile](../railway/README.md) and compose.railway.yaml for the relevant forecast. The original measurements are preserved for comparison.
