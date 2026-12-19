#!/usr/bin/env bash
set -euo pipefail

# Auto-retry script to provision an OCI Always Free VM.Standard.A1.Flex instance
# when "Out of host capacity" occurs. Contains no secrets or hardcoded OCIDs.
#
# Usage:
#   export OCI_COMPARTMENT_ID="ocid1.compartment.oc1..xxxx"   # optional (defaults to tenancy OCID from ~/.oci/config)
#   export OCI_SUBNET_ID="ocid1.subnet.oc1..xxxx"             # optional (auto-picks first public/available subnet)
#   export OCI_SSH_KEY_FILE="$HOME/.ssh/centredesk_oci_ed25519.pub"
#   export OCPUS=4                                            # try 2 OCPUs / 12 GB if 4/24 is tight
#   export MEMORY_GB=24
#   export SLEEP_SECONDS=90
#   ./scripts/oci_a1_retry.sh

OCI_BIN="${OCI_BIN:-$(command -v oci || echo /opt/homebrew/bin/oci)}"
OCI_PROFILE="${OCI_PROFILE:-DEFAULT}"
DISPLAY_NAME="${DISPLAY_NAME:-centredesk-arm}"
OCPUS="${OCPUS:-4}"
MEMORY_GB="${MEMORY_GB:-24}"
BOOT_VOLUME_GB="${BOOT_VOLUME_GB:-100}"
SLEEP_SECONDS="${SLEEP_SECONDS:-90}"
SSH_KEY_FILE="${OCI_SSH_KEY_FILE:-$HOME/.ssh/centredesk_oci_ed25519.pub}"

if [[ ! -x "$OCI_BIN" ]]; then
  echo "ERROR: oci CLI not found. Install with: brew install oci-cli" >&2
  exit 1
fi
if [[ ! -f "$SSH_KEY_FILE" ]]; then
  echo "ERROR: SSH public key not found at $SSH_KEY_FILE" >&2
  exit 1
fi

TENANCY_ID="${OCI_COMPARTMENT_ID:-$(awk -v prof="[$OCI_PROFILE]" '$0==prof{in_p=1;next} /^\[/{in_p=0} in_p && $1~/^tenancy/{split($0,a,"="); gsub(/[[:space:]]/,"",a[2]); print a[2]; exit}' "$HOME/.oci/config")}"
HAS_TOKEN=$(awk -v prof="[$OCI_PROFILE]" '$0==prof{in_p=1;next} /^\[/{in_p=0} in_p && $1~/^security_token_file/{print "1"; exit}' "$HOME/.oci/config")
AUTH_ARGS=()
if [[ "$HAS_TOKEN" == "1" ]]; then
  AUTH_ARGS=(--auth security_token)
fi
if [[ -z "$TENANCY_ID" ]]; then
  echo "ERROR: Could not determine compartment/tenancy OCID. Set OCI_COMPARTMENT_ID." >&2
  exit 1
fi

echo "Using compartment: $TENANCY_ID (${HAS_TOKEN:+security_token}${HAS_TOKEN:-api_key})"
ADS=()
while IFS= read -r line; do
  [[ -n "$line" ]] && ADS+=("$line")
done < <("$OCI_BIN" iam availability-domain list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --compartment-id "$TENANCY_ID" --query 'data[].name' --raw-output </dev/null | tr -d '[]," ' | awk 'NF')

SUBNET_ID="${OCI_SUBNET_ID:-$("$OCI_BIN" network subnet list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --compartment-id "$TENANCY_ID" --query 'data[0].id' --raw-output </dev/null)}"
IMAGE_ID="${OCI_IMAGE_ID:-$("$OCI_BIN" compute image list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --compartment-id "$TENANCY_ID" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" --shape "VM.Standard.A1.Flex" --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output </dev/null)}"

# Always Free total boot + block storage limit is 200 GB across the tenancy.
USED_GB=0
for AD in "${ADS[@]}"; do
  AD_BOOT_GB="$("$OCI_BIN" bv boot-volume list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --availability-domain "$AD" --compartment-id "$TENANCY_ID" --query 'data[?"lifecycle-state"!=`TERMINATED`]."size-in-gbs"' --raw-output </dev/null | tr -d '[], ' | awk '{s+=$1} END {print s+0}')"
  AD_BLOCK_GB="$("$OCI_BIN" bv volume list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --availability-domain "$AD" --compartment-id "$TENANCY_ID" --query 'data[?"lifecycle-state"!=`TERMINATED`]."size-in-gbs"' --raw-output </dev/null | tr -d '[], ' | awk '{s+=$1} END {print s+0}')"
  USED_GB=$((USED_GB + AD_BOOT_GB + AD_BLOCK_GB))
done

REMAINING_GB=$((200 - USED_GB))
echo "Always Free storage: ${USED_GB} GB used, ${REMAINING_GB} GB remaining of 200 GB."
if (( REMAINING_GB < 47 )); then
  echo "ERROR: Only ${REMAINING_GB} GB remaining (< 47 GB minimum boot volume). Free up storage first." >&2
  exit 1
fi
if (( BOOT_VOLUME_GB > REMAINING_GB )); then
  echo "Capping BOOT_VOLUME_GB from ${BOOT_VOLUME_GB} GB to ${REMAINING_GB} GB to stay within 200 GB Always Free limit."
  BOOT_VOLUME_GB="$REMAINING_GB"
fi

# Respect tenancy regional/AD limits for VM.Standard.A1.Flex (e.g., 2 OCPU / 12 GB on some tenancies).
MAX_A1_OCPUS="$("$OCI_BIN" limits value list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --compartment-id "$TENANCY_ID" --service-name compute --all --query 'data[?name==`standard-a1-core-count`].value | [0]' --raw-output </dev/null 2>/dev/null || true)"
MAX_A1_MEM="$("$OCI_BIN" limits value list --profile "$OCI_PROFILE" "${AUTH_ARGS[@]}" --compartment-id "$TENANCY_ID" --service-name compute --all --query 'data[?name==`standard-a1-memory-count`].value | [0]' --raw-output </dev/null 2>/dev/null || true)"
if [[ "$MAX_A1_OCPUS" =~ ^[0-9]+$ ]] && (( MAX_A1_OCPUS > 0 && OCPUS > MAX_A1_OCPUS )); then
  echo "Capping OCPUS from ${OCPUS} to ${MAX_A1_OCPUS} (tenancy standard-a1-core-count limit)."
  OCPUS="$MAX_A1_OCPUS"
fi
if [[ "$MAX_A1_MEM" =~ ^[0-9]+$ ]] && (( MAX_A1_MEM > 0 && MEMORY_GB > MAX_A1_MEM )); then
  echo "Capping MEMORY_GB from ${MEMORY_GB} to ${MAX_A1_MEM} (tenancy standard-a1-memory-count limit)."
  MEMORY_GB="$MAX_A1_MEM"
fi

if [[ -z "$SUBNET_ID" || "$SUBNET_ID" == "None" || -z "$IMAGE_ID" || "$IMAGE_ID" == "None" ]]; then
  echo "ERROR: Could not resolve SUBNET_ID ($SUBNET_ID) or IMAGE_ID ($IMAGE_ID)." >&2
  exit 1
fi

echo "Target: $DISPLAY_NAME | ${OCPUS} OCPU / ${MEMORY_GB} GB RAM | Subnet: $SUBNET_ID | Image: $IMAGE_ID"
echo "Availability domains: ${ADS[*]}"

attempt=0
while true; do
  for ad in "${ADS[@]}"; do
    attempt=$((attempt + 1))
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[$ts] Attempt #$attempt in $ad ..."
    set +e
    if [[ "$HAS_TOKEN" == "1" && $((attempt % 15)) -eq 0 ]]; then
      "$OCI_BIN" session refresh --profile "$OCI_PROFILE" </dev/null >/dev/null 2>&1 || true
    fi
    out="$("$OCI_BIN" compute instance launch \
      --profile "$OCI_PROFILE" \
      "${AUTH_ARGS[@]}" \
      --availability-domain "$ad" \
      --compartment-id "$TENANCY_ID" \
      --shape "VM.Standard.A1.Flex" \
      --shape-config "{\"ocpus\":${OCPUS},\"memoryInGBs\":${MEMORY_GB}}" \
      --display-name "$DISPLAY_NAME" \
      --image-id "$IMAGE_ID" \
      --subnet-id "$SUBNET_ID" \
      --assign-public-ip true \
      --boot-volume-size-in-gbs "$BOOT_VOLUME_GB" \
      --ssh-authorized-keys-file "$SSH_KEY_FILE" \
      --connection-timeout 10 \
      --read-timeout 30 \
      --wait-for-state RUNNING </dev/null 2>&1)"
    rc=$?
    set -e
    if [[ $rc -eq 0 ]]; then
      echo "SUCCESS! Instance launched in $ad:"
      echo "$out"
      exit 0
    fi
    if echo "$out" | grep -qiE "Out of host capacity|OutOfCapacity|InternalError|TooManyRequests"; then
      echo "  -> No capacity / throttled in $ad. Waiting ${SLEEP_SECONDS}s..."
    else
      echo "  -> Launch failed with unexpected error (stopping):" >&2
      echo "$out" >&2
      exit 1
    fi
    sleep "$SLEEP_SECONDS"
  done
done
