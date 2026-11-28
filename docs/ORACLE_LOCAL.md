# Local CentreDesk with Oracle Object Storage backups

Updated 2026-11-28. CentreDesk runs on this computer at `http://127.0.0.1:8000` using local SQLite. Oracle Cloud hosts only a private Standard Object Storage backup bucket in the home region `ap-hyderabad-1`. No Oracle VM, managed database, public app endpoint, email sender or domain is configured.

## Verified configuration
- Bucket: `centredesk-local-backups-1a361814`
- Namespace: `axtiju1qn0fw`
- Region: `ap-hyderabad-1` (the account's home region)
- Access: `NoPublicAccess`; Standard tier; versioning disabled
- Local CLI: workspace `work/oci-cli-venv/bin/oci`, version 3.97.1, with authenticated security-token session
- Local backup settings: `.local/oci-backup.json` (ignored by Git)
- Encryption passphrase: `.local/backup-passphrase` (0600, ignored by Git)

The initial encrypted SQLite snapshot was uploaded as `sqlite/centredesk-20261128T065040Z-ec3d7c4f.sqlite3.gz.gpg`. It was downloaded, decrypted to a different file, passed SQLite `integrity_check`, and contained two demo institutes and 17 people. The current local database is demo data, including the browser QA changes. No real customer records were uploaded.

## Start and stop local CentreDesk
From the project directory, run `sh scripts/dev.sh --demo` to start at `http://127.0.0.1:8000`. It preserves the existing demo records. Stop with Ctrl+C in the terminal. Do not bind the development server to a public interface. The app is intended for local exploration only at this stage.

## Create a manual encrypted backup
From the workspace root, with an unexpired Oracle CLI session:

```sh
python3 outputs/centredesk/scripts/oci_backup.py
```

The script uses SQLite's online backup API to make a consistent snapshot, checks its integrity, compresses it, encrypts it with GPG AES-256 using the ignored local passphrase file, uploads a unique object name with checksum verification, and prints its object name and SHA-256 digest. It does not pause the app. The bucket remains private.

If Oracle reports an expired token, refresh the CLI session interactively using Oracle's `oci session authenticate` flow and then rerun the backup. Never put the session token or encryption passphrase in a command line, chat, GitHub, or a public note.

**Save the passphrase in your password manager or another independent secure location.** If this computer is lost and that passphrase is lost with it, the encrypted Oracle backups cannot be restored. Keeping only a second copy on the same computer is insufficient. Do not upload the passphrase to the same Oracle bucket.

## Test a restore without touching the live database
Use the exact object name printed by the backup command:

```sh
python3 outputs/centredesk/scripts/oci_restore_check.py \
  sqlite/centredesk-20261128T065040Z-ec3d7c4f.sqlite3.gz.gpg \
  work/centredesk-restore-check.sqlite3
```

Choose a new output path each time. The script refuses to overwrite the live DB or an existing output file. It downloads, decrypts, decompresses, runs SQLite `integrity_check`, and reports the table count. For a disaster recovery, first stop the local app, preserve the damaged database separately, restore into a new file, inspect it, then deliberately replace the app's database. There is no automatic destructive restore command.

## Free usage and maintenance
Oracle's Always Free resources page currently lists 20 GB combined Object Storage in an Always Free-only account and 50,000 Object Storage API requests per month. Trial or paid account tier allocations differ. Check the Oracle Console's actual Limits, Quotas and Usage for this tenancy before expanding backups. Each dated backup consumes storage until deleted. No automatic retention or scheduled backup is enabled; the current security-token CLI session expires, so unattended backup would require a separately designed credential and key-management flow. Review object count and total bytes regularly and delete old backups only after a newer restore is verified.

Object Storage is the only Oracle service needed for the current local deployment. Email Delivery needs a verified sender and integration; no domain is available yet. OCI Monitoring cannot monitor a laptop-hosted Django process without an agent or custom telemetry, so it has not been provisioned. The existing Oracle VCNs do not support the local app. Oracle database services are not used because the app currently uses SQLite locally and PostgreSQL for future hosting.
