# Oracle Cloud private staging deployment

Status: in progress, 2026-11-28. The user's home region is `ap-hyderabad-1`. OCI CLI authentication works. A1 VM launch at 2 OCPU / 12 GB returned an initial tenant `TooManyRequests`, then `Out of host capacity` on a controlled retry. A smaller 1 OCPU / 6 GB attempt was rate-limited. No new instance was created. Do not repeatedly retry while throttled; Oracle advises waiting for capacity, and Hyderabad has one availability domain. This is a staging plan, not a claim that the site is online.

## Why private staging
The user does not have a domain. Keep Django and PostgreSQL on an Always Free eligible Ampere A1 VM, with the web process bound only to 127.0.0.1. Access through `ssh -L 8000:127.0.0.1:8000` from the local computer. HTTP inside that tunnel is encrypted by SSH. This avoids publishing an HTTP login page. Do not open port 8000 in OCI security lists or the VM firewall.

`PRIVATE_TUNNEL_MODE=1` is for this specific setup: it allows loopback HTTP with DEBUG=0, turns off secure cookies and HTTP-to-HTTPS redirect, and requires loopback-only ALLOWED_HOSTS. Never run it behind a public HTTP endpoint. When a domain and HTTPS reverse proxy are ready, remove PRIVATE_TUNNEL_MODE and follow `docs/DEPLOYMENT.md`.

## Planned server steps
1. Launch 2 OCPU / 12 GB A1 in Hyderabad, on an existing public subnet, with a 50 GB boot volume and SSH key. Confirm Always Free eligible resources and capacity before accepting the VM.
2. SSH as `ubuntu`, update Ubuntu packages, install Python 3.12, PostgreSQL, compiler and service prerequisites.
3. Transfer the source from the private GitHub repository using the local authenticated checkout rather than putting a GitHub token on the VM. Keep production data separate from the checked-in demo DB.
4. Create dedicated PostgreSQL role and database, random database password and Django SECRET_KEY. Store settings in a root-owned environment file on the VM (0600), never in the repository or this document.
5. Create a Python environment, install pinned requirements, migrate, collect static files, run `check --deploy` with the private staging exception noted, and start Gunicorn as a systemd service bound to 127.0.0.1:8000.
6. Verify `/health/`, create a real admin account through the signup page over the SSH tunnel, and run tenant and payment smoke checks without live charging.
7. Set up backup and restore verification before using real student data. Add domain/TLS, email verification and shared login throttling before public launch.

## CLI access
The task installed OCI CLI 3.97.1 in the workspace's `work/oci-cli-venv`. Use `work/oci-cli-venv/bin/oci ... --auth security_token --region ap-hyderabad-1` while the session is valid. Never output `--debug` logs, since CLI debug traces can include signed authorization data. A session login may need refresh after expiry. The SSH private key lives in workspace `work/oracle-keys/centredesk-oci` with mode 0600; do not commit or distribute it.
