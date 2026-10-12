#!/bin/bash
set -e

# ============================================================================
# Langflow Component Bundle Watcher (Sidecar)
# Periodically checks for component bundle updates and restarts langflow
# ============================================================================

# Configuration
POLL_INTERVAL="${POLL_INTERVAL:-30}"
BUNDLE_URL="${LANGFLOW_COMPONENTS_BUNDLE_URL:-}"
HASH_FILE="/app/data/bundle.sha256"
ZIP_FILE="/tmp/components.zip"
COMPONENTS_DIR="${LANGFLOW_COMPONENTS_PATH:-/app/data/components}"

# Logging functions with timestamps
log_info() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [SIDECAR] [INFO] $1"
}

log_warn() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [SIDECAR] [WARN] $1"
}

log_error() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [SIDECAR] [ERROR] $1" >&2
}

log_debug() {
    if [ "${DEBUG:-false}" = "true" ]; then
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] [SIDECAR] [DEBUG] $1"
    fi
}

# ============================================================================
# Docker Container Restart Function
# ============================================================================
restart_langflow() {
    log_info "Triggering langflow container restart..."
    
    # Use Docker socket to restart the langflow container
    if [ -S /var/run/docker.sock ]; then
        local container_name="${LANGFLOW_CONTAINER_NAME:-langflow_app}"
        log_info "Restarting container: $container_name"
        
        # Send restart signal via Docker API
        if curl -s --unix-socket /var/run/docker.sock -X POST "http://localhost/containers/${container_name}/restart?t=10" > /dev/null 2>&1; then
            log_info "Restart signal sent successfully to $container_name"
            return 0
        else
            log_error "Failed to restart container via Docker socket"
            return 1
        fi
    else
        log_error "Docker socket not available at /var/run/docker.sock"
        return 1
    fi
}

# ============================================================================
# Bundle Check and Update
# ============================================================================
check_and_update_bundle() {
    if [ -z "$BUNDLE_URL" ]; then
        log_warn "LANGFLOW_COMPONENTS_BUNDLE_URL is not set, skipping check"
        return 0
    fi
    
    # Add timestamp parameter to prevent caching
    local timestamp=$(date +%s)
    local url_with_timestamp="${BUNDLE_URL}"
    
    # Check if URL already has query parameters
    if [[ "$BUNDLE_URL" == *"?"* ]]; then
        url_with_timestamp="${BUNDLE_URL}&t=${timestamp}"
    else
        url_with_timestamp="${BUNDLE_URL}?t=${timestamp}"
    fi
    
    log_debug "Fetching bundle from: $url_with_timestamp"
    
    # Download the bundle to temporary file
    if ! curl -fsSL --connect-timeout 30 --max-time 300 -o "$ZIP_FILE" "$url_with_timestamp" 2>&1; then
        log_warn "Failed to download bundle from: $url_with_timestamp"
        return 0  # Don't fail the loop, just skip this iteration
    fi
    
    # Verify the file was downloaded
    if [ ! -f "$ZIP_FILE" ]; then
        log_warn "Download completed but file not found"
        return 0
    fi
    
    # Calculate hash of downloaded file
    local new_hash=$(sha256sum "$ZIP_FILE" | cut -d' ' -f1)
    log_debug "New bundle hash: $new_hash"
    
    # Check if components directory exists and has files
    local components_exist=false
    if [ -d "$COMPONENTS_DIR" ] && [ "$(ls -A "$COMPONENTS_DIR" 2>/dev/null)" ]; then
        components_exist=true
    fi
    
    # Get stored hash (only if file exists and is not empty)
    local stored_hash=""
    if [ -f "$HASH_FILE" ] && [ -s "$HASH_FILE" ]; then
        stored_hash=$(cat "$HASH_FILE" 2>/dev/null || echo "")
    fi
    log_debug "Stored hash: ${stored_hash:-<none>}"
    log_debug "Components exist: $components_exist"
    
    # Compare hashes (only if we have a stored hash AND components actually exist)
    if [ -n "$stored_hash" ] && [ "$new_hash" = "$stored_hash" ] && [ "$components_exist" = true ]; then
        log_info "Bundle unchanged (hash: ${new_hash:0:16}...)"
        rm -f "$ZIP_FILE"
        return 0
    fi
    
    # Log reason for update
    local old_display="<none>"
    if [ -n "$stored_hash" ]; then
        old_display="${stored_hash:0:16}"
    fi
    if [ "$components_exist" = false ]; then
        log_info "Components missing, extracting bundle..."
    else
        log_info "Bundle changed! Old: ${old_display}... New: ${new_hash:0:16}..."
    fi
    
    # Validate zip file
    if ! unzip -t "$ZIP_FILE" > /dev/null 2>&1; then
        log_error "Downloaded file is not a valid zip archive"
        rm -f "$ZIP_FILE"
        return 0
    fi
    
    # Create components directory if needed
    mkdir -p "$COMPONENTS_DIR"
    
    # Clear existing components (except hidden files)
    log_info "Clearing existing components..."
    find "$COMPONENTS_DIR" -mindepth 1 -maxdepth 1 ! -name '.*' -exec rm -rf {} + 2>/dev/null || true
    
    # Extract new components
    log_info "Extracting new components..."
    local temp_extract="/tmp/extract_$$"
    mkdir -p "$temp_extract"
    
    unzip -q "$ZIP_FILE" -d "$temp_extract"
    
    # Handle nested directory structure (common in GitHub downloads)
    local source_dir="$temp_extract"
    local entries=($(ls "$temp_extract"))
    
    if [ ${#entries[@]} -eq 1 ] && [ -d "$temp_extract/${entries[0]}" ]; then
        # Check if there are no .py files at root level
        local py_files=$(find "$temp_extract" -maxdepth 1 -name "*.py" | wc -l)
        if [ "$py_files" -eq 0 ]; then
            source_dir="$temp_extract/${entries[0]}"
            log_debug "Using nested directory: $source_dir"
        fi
    fi
    
    # Copy files to components directory
    cp -r "$source_dir"/* "$COMPONENTS_DIR/" 2>/dev/null || true
    
    # Cleanup temp files
    rm -rf "$temp_extract"
    rm -f "$ZIP_FILE"
    
    # Count extracted files
    local py_count=$(find "$COMPONENTS_DIR" -type f -name "*.py" | wc -l | tr -d ' ')
    log_info "Extracted $py_count Python component files"
    
    # Save new hash
    echo "$new_hash" > "$HASH_FILE"
    log_info "Hash saved to $HASH_FILE"
    
    # Restart langflow
    restart_langflow
    
    return 0
}

# ============================================================================
# Main Loop
# ============================================================================
main() {
    log_info "=============================================="
    log_info "Langflow Component Bundle Watcher Starting"
    log_info "=============================================="
    log_info "Bundle URL: ${BUNDLE_URL:-<not set>}"
    log_info "Poll interval: ${POLL_INTERVAL}s"
    log_info "Components directory: $COMPONENTS_DIR"
    log_info "Hash file: $HASH_FILE"
    log_info "=============================================="
    
    # Ensure shared directory exists
    mkdir -p /shared
    mkdir -p "$COMPONENTS_DIR"
    
    # Initial check
    log_info "Performing initial bundle check..."
    check_and_update_bundle
    
    # Main polling loop
    while true; do
        sleep "$POLL_INTERVAL"
        log_debug "Checking for bundle updates..."
        check_and_update_bundle
    done
}

main "$@"
