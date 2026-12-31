# JustCreate private VPS migration

Prepared on 19 December 2026. Updated on 31 December 2026 after local Linux validation. The app, Qwen and OCR containers now have measured results; no remote VPS or Railway deployment has been made. See the [Linux validation and Railway budget report](../../data/linux-validation-20261231/report.md).

The original VPS investigation used a ₹500 monthly limit. On 31 December the user authorized comparison up to $15 monthly for reliability. The candidate prices and provisioning sequence below preserve the earlier VPS investigation; they are not a new purchase authorization. No hosting purchase has been completed by this validation.

## Candidate and billing checks

WebEyeSoft LV 12 advertises 2 vCPU, 4 GB RAM and 50 GB NVMe for ₹399. The anonymous order page showed one month, ₹399 renewal and zero setup fee. With 18% GST the expected invoice is ₹470.82. The final tax invoice, IPv4 inclusion, virtualization and stock remain unverified because Chrome blocked the next checkout step with an extension popup.

Sources: https://www.webeyesoft.com/vps/4gb-vps-cheap/128 and https://www.webeyesoft.com/client-area/accounts/product/159

Their terms define a month as 30 days. They do not guarantee customer backups. Refunds are conditional on unresolved server faults and do not cover app incompatibility or third party blocking of the server IP. Check outbound access to Meta and Google before moving production data. This candidate has not been independently benchmarked for reliability.

## Runtime layout

1. One Flask and Waitress app container, 512 MiB memory limit, persistent SQLite workspace.
2. Qwen2.5 1.5B Q4_K_M through Ollama, 2 GiB limit, one CPU, one request at a time, model unloaded after each response. This is the same base model in a Linux compatible quantization, not the original MLX runtime. Validate its output quality on representative synthetic enquiries.
3. Poppler and Tesseract OCR, 512 MiB limit, one document at a time, 6 MiB uploads, 10 PDF pages, 45 second worker deadline. OCR temporary files live in memory and are removed after each request.
4. Caddy for HTTPS, 128 MiB limit. Only ports 80 and 443 are published. AI and OCR have no public ports, workspace mounts or internet route.
5. A host timer checks app health every minute, restarts after three unhealthy checks with a 15 minute recovery cooldown, and creates seven retained daily SQLite snapshots. Backups on the same VPS do not protect against loss of the VPS. Arrange and test a separate copy before cutover.

The configured container memory limits total 3.125 GiB. This leaves approximately 896 MiB for the OS on a true 4 GiB machine. These are ceilings, not measured working set sizes. Local Linux measurements are now available in the linked report. Actual provider performance and resource enforcement remain untested.

## Provisioning sequence

1. Verify the final monthly invoice is at most ₹500 with taxes and fees, fixed public IPv4 is included, and Ubuntu 24.04 can run Docker with cgroup memory enforcement. Do not purchase a container VPS that cannot enforce these limits. Do not accept an annual term.
2. Create the account using the user's own details. Configure SSH public key access and record the server host key through the provider console before transferring secrets. Keep provider recovery access available.
3. Install Docker Engine and Compose from Docker's official Ubuntu repository. Enable unattended security updates. Permit SSH, HTTP and HTTPS only. Do not publish app, database, OCR or Ollama ports.
4. Copy only source and deployment files to `/opt/justcreate`, excluding `.env*`, `.venv*`, `.git`, `data`, `tmp`, `output` and caches. The Docker ignore file also excludes these secrets and runtime files.
5. Create `/var/lib/justcreate/workspace` and `/var/lib/justcreate/backups` owned by uid 10001 with mode 700. Create separate `models` and `caddy` directories under `/var/lib/justcreate`. Create `/etc/justcreate` mode 700.
6. Choose `justcreate.<server IPv4>.sslip.io` as the free hostname and verify public DNS. Save `JUSTCREATE_DOMAIN=<hostname>` in `/etc/justcreate/domain.env` with mode 600. This hostname depends on the server IP remaining assigned. Verify Google and Meta accept its callback URLs before cutover.
7. Create `/etc/justcreate/app.env` mode 600. Preserve the existing APP_SECRET, ADMIN_PASSWORD and META_VERIFY_TOKEN without logging them. Set `APP_MODE=live`, `APP_BASE_URL=https://<hostname>`, `HOST=0.0.0.0`, `PORT=8040`, `DATA_DIR=/app/data`, and initially `APP_WORKERS_ENABLED=false`. Preserve encrypted `meta-setup.enc` and other connection data with the workspace. Do not enable workers on copied production data during staging.
8. Pull the pinned Ollama image and download `qwen2.5:1.5b` into `/var/lib/justcreate/models` using a temporary model downloader container with internet access and no workspace or secret mounts. Remove the downloader before starting production AI. Verify the downloaded model digest and quantization, then mount models read only in the private AI container.
9. Build and start the staging containers with `docker compose --env-file /etc/justcreate/domain.env -f /opt/justcreate/deploy/vps/compose.yaml up -d --build`. No command in this document has been run against a remote server yet.
10. Install the supplied systemd service and timer under `/etc/systemd/system`, reload systemd and enable the timer only after staging health works. The timer expects the checkout at `/opt/justcreate`.

## Cutover gates

1. Confirm whether the other four existing beta workspaces must remain active. They currently share a Meta webhook with the owner. Moving only the owner without a routing decision could interrupt them. Do not delete, suspend or silently move those workspaces.
2. Test the Linux images with synthetic data: text PDF, scanned PDF, screenshot, encrypted and oversized rejection, AI introduction, positive and negative campaign classification, invoice upload larger than 1 MiB, and login and CSRF protection.
3. Measure peak memory, AI completion time and web health during simultaneous AI and OCR. Test actual container memory enforcement. Keep app health responsive under limits. Do not weaken limits to make an overloaded AI test pass.
4. Verify Meta and Gmail connectivity from the VPS and configure the stable HTTPS callback URLs. Existing Meta app quota limits are independent of this migration.
5. Create a fresh consistent backup and verify a restore with workers disabled. Copy it over verified SSH, including existing encryption keys through a separate secure path. Verify decryption and record counts. Never paste credentials into chat or a public build context.
6. Stop the old workers before taking the final snapshot and enabling the new workers. Never run both copies of the same Instagram automations at once. Keep the old data and tested rollback available.
7. Change `APP_WORKERS_ENABLED=true`, recreate the app and verify worker heartbeat, webhooks, Gmail sync, login, invoice extraction and AI. If rolling back, stop the VPS workers first and reconcile any writes made since cutover before starting the Mac copy.

## Original validation on 19 December

The Compose configuration parses locally. Two regression batches passed, 163 tests and 165 tests, covering 328 tests in total. These include 24 new checks for the server adapters and recovery policy. The current Mac app, database and all five workspace workers reported healthy after preparation. The Mac's Docker daemon was intentionally left stopped to avoid adding a Linux VM to the machine with reported memory pressure. Native Linux OCR tools, actual model inference, HTTPS issuance and provider resource enforcement require the remote server and remain pending.

## Linux validation on 31 December

The complete offline Linux suite passed with 2230 tests and 21 existing macOS specific skips. Real local Qwen and OCR ran together within enforced container limits. A consistent snapshot restored 11 healthy databases, and the restored AMD64 app retained five workspaces through restart. Fixed Compose tmpfs quoting and Docker backup directory ownership. Public HTTPS, remote connectivity, actual host billing and long running availability remain unverified. Docker was used temporarily for these checks; production data and the existing Mac app were left untouched. See the linked report for cost assumptions and unresolved Railway configuration requirements.

## Hosted AI correction

The active enquiry configuration selects Haiku, while this VPS profile includes the older Qwen service. Use [the Railway hosted AI profile](../railway/README.md) for the current launch architecture and resource forecast. The local Qwen layout remains an optional legacy configuration.
