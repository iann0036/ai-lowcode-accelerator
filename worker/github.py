"""
GitHub integration for publishing and syncing Langflow flows.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import jwt
import requests

from config import Config
from db import DBManager

log = logging.getLogger("worker.github")

PUBLISH_PREFIX = "[PUBLISH]"
GITHUB_API_BASE = "https://api.github.com"
_ENV_VAR_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_publish_lock = threading.Lock()
_last_published_updated_at: Dict[str, str] = {}
_pending_publish: Dict[str, Dict[str, Any]] = {}
_pending_updated_at: Dict[str, str] = {}
_in_flight_updated_at: Dict[str, str] = {}
_publish_timers: Dict[str, threading.Timer] = {}
_process_start_time = time.time()
_startup_delay_logged = False
_startup_delay_done_logged = False
_skip_baseline_logged = False
_skip_baseline_flow_ids: set[str] = set()
_baseline_applied_flow_ids: set[str] = set()
_skip_unchanged_flow_ids: set[str] = set()
_skip_unchanged_logged_at = 0.0
_startup_delay_timer: Optional[threading.Timer] = None


@dataclass
class GitHubPublishRequest:
    flow_id: str
    flow_name: str
    folder_name: str
    flow_data: str
    description: str
    user_email: str
    source_path: str = ""


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def is_github_publishing_enabled(config: Config) -> bool:
    """Enabled by default when env var is not set (handled in config)."""
    return config.github_publishing_enabled


def is_github_repo_polling_enabled(config: Config) -> bool:
    """Disabled by default when env var is not set (handled in config)."""
    return config.github_repo_polling_enabled


def is_github_repo_polling_use_different_flow_ids_enabled(config: Config) -> bool:
    """Disabled by default when env var is not set (handled in config)."""
    return config.github_repo_polling_use_different_flow_ids


def get_github_publish_debounce_seconds(config: Config) -> int:
    return config.github_publish_debounce_seconds


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def strip_publish_prefix(folder_name: str) -> str:
    trimmed = (folder_name or "").strip()
    upper_trimmed = trimmed.upper()
    upper_prefix = PUBLISH_PREFIX.upper()
    if upper_trimmed.startswith(upper_prefix):
        return trimmed[len(PUBLISH_PREFIX):].strip()
    return folder_name


def normalize_repo_path_segment(folder_name: str, max_length: int = 80) -> str:
    """
    Normalize untrusted folder names into a single safe repository path segment.
    """
    normalized = (folder_name or "").strip()
    if not normalized:
        return "Default"

    normalized = normalized.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part and part not in {".", ".."}]
    normalized = "-".join(parts)
    normalized = normalized.replace("..", "-")
    normalized = re.sub(r"[^A-Za-z0-9._ -]", "-", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip(" .")

    if not normalized:
        return "Default"

    if len(normalized) > max_length:
        normalized = normalized[:max_length].rstrip(" .")

    return normalized or "Default"


def transform_uuid_for_import(original_uuid: str, config: Config) -> str:
    """Deterministically transform a UUID for import (matches Go logic)."""

    if not is_github_repo_polling_use_different_flow_ids_enabled(config):
        return original_uuid

    prefixed = f"github-import:{original_uuid}".encode("utf-8")
    digest = hashlib.sha1(prefixed).digest()
    hash_bytes = bytearray(digest[:16])

    # Set version (4) and variant (10)
    hash_bytes[6] = (hash_bytes[6] & 0x0F) | 0x40
    hash_bytes[8] = (hash_bytes[8] & 0x3F) | 0x80

    transformed_uuid = (
        f"{hash_bytes[0:4].hex()}-"
        f"{hash_bytes[4:6].hex()}-"
        f"{hash_bytes[6:8].hex()}-"
        f"{hash_bytes[8:10].hex()}-"
        f"{hash_bytes[10:16].hex()}"
    )

    log.info("Generated deterministic id %s for original id %s", transformed_uuid, original_uuid)

    return transformed_uuid


def sanitize_flow_data(flow_data_json: str) -> str:
    try:
        flow_data = json.loads(flow_data_json or "{}")
    except Exception as exc:
        raise ValueError(f"failed to parse flow data JSON: {exc}") from exc

    _apply_secret_field_mutations(flow_data, _sanitize_secret_field_payload)

    try:
        return json.dumps(flow_data)
    except Exception as exc:
        raise ValueError(f"failed to marshal sanitized flow data: {exc}") from exc


def hydrate_flow_data_for_import(flow_data_json: str) -> str:
    """Resolve secret references for import, using env values when available."""
    try:
        flow_data = json.loads(flow_data_json or "{}")
    except Exception as exc:
        raise ValueError(f"failed to parse flow data JSON: {exc}") from exc

    _apply_secret_field_mutations(flow_data, _hydrate_secret_field_payload)

    try:
        return json.dumps(flow_data)
    except Exception as exc:
        raise ValueError(f"failed to marshal hydrated flow data: {exc}") from exc


def _extract_env_var_reference(raw_value: Any) -> str:
    if not isinstance(raw_value, str):
        return ""
    candidate = raw_value.strip()
    if not candidate:
        return ""
    # Accept common env-reference forms.
    if candidate.startswith("${") and candidate.endswith("}"):
        candidate = candidate[2:-1].strip()
    elif candidate.startswith("$"):
        candidate = candidate[1:].strip()
    if not candidate:
        return ""
    if _ENV_VAR_NAME_PATTERN.fullmatch(candidate):
        return candidate
    return ""


def _resolve_env_secret_reference(payload: Dict[str, Any]) -> str:
    # Langflow payloads may store the env-var identifier in "name" while "value" is blank.
    for candidate_key in ("value", "name"):
        env_ref = _extract_env_var_reference(payload.get(candidate_key))
        if env_ref:
            return env_ref
    return ""


def _looks_like_secret_field_payload(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    return any(key in payload for key in ("name", "value", "load_from_db", "password"))


def _sanitize_secret_field_payload(field_key: str, payload: Dict[str, Any]) -> bool:
    if not _looks_like_secret_field_payload(payload):
        return False

    del field_key  # Field-name fallback is intentionally not used.

    secret_identifier = _resolve_env_secret_reference(payload)
    load_from_db = payload.get("load_from_db") is True
    current_value = str(payload.get("value", "") or "")

    if load_from_db:
        if secret_identifier:
            if current_value != secret_identifier:
                payload["value"] = secret_identifier
                return True
            return False

        # load_from_db=true without an env-var reference should not persist literal secrets.
        if current_value:
            payload["value"] = ""
            return True
        return False

    if payload.get("password") is True and current_value:
        payload["value"] = ""
        return True

    return False


def _hydrate_secret_field_payload(field_key: str, payload: Dict[str, Any]) -> bool:
    if not _looks_like_secret_field_payload(payload):
        return False

    del field_key

    if payload.get("load_from_db") is not True:
        return False

    secret_identifier = _resolve_env_secret_reference(payload)
    if not secret_identifier:
        return False

    current_value = str(payload.get("value", "") or "")
    env_value = (os.getenv(secret_identifier, "") or "").strip()
    desired_value = env_value or secret_identifier
    if current_value == desired_value:
        return False

    payload["value"] = desired_value
    return True


def _apply_secret_field_mutations(
    flow_data: Dict[str, Any],
    mutate_field_fn: Callable[[str, Dict[str, Any]], bool],
) -> int:
    updated_count = 0

    nodes = flow_data.get("nodes")
    if not isinstance(nodes, list):
        return updated_count

    for node in nodes:
        if not isinstance(node, dict):
            continue

        data = node.get("data")
        if not isinstance(data, dict):
            continue
        node_data = data.get("node")
        if not isinstance(node_data, dict):
            continue

        template = node_data.get("template")
        if isinstance(template, dict):
            for key, field in list(template.items()):
                if not isinstance(field, dict):
                    continue
                if mutate_field_fn(str(key), field):
                    template[key] = field
                    updated_count += 1

        # Some components expose field payloads directly under node_data, e.g. node_data["api-key"].
        for key, field in list(node_data.items()):
            if key == "template" or not isinstance(field, dict):
                continue
            if mutate_field_fn(str(key), field):
                node_data[key] = field
                updated_count += 1

    return updated_count


def extract_node_name_from_id(node_id: str) -> str:
    last_hyphen = node_id.rfind("-")
    if last_hyphen == -1:
        return node_id
    return node_id[:last_hyphen]


def generate_mermaid_diagram(flow_data_json: str) -> str:
    try:
        flow_data = json.loads(flow_data_json or "{}")
    except Exception:
        return "```mermaid\nflowchart TD\n    Error[\"Failed to parse flow data\"]\n```"

    lines: List[str] = ["```mermaid", "flowchart TD"]
    node_map: Dict[str, str] = {}
    node_counter = 1

    nodes = flow_data.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if not isinstance(node, dict):
                continue
            sanitized_id = f"N{node_counter}"
            node_id = ""
            if isinstance(node.get("id"), str):
                node_id = node["id"]
                node_map[node_id] = sanitized_id

            node_label = extract_node_name_from_id(node_id) or "Node"
            node_label = node_label.replace("\"", "'").replace("\n", " ")
            if len(node_label) > 20:
                node_label = node_label[:17] + "..."

            lines.append(f"    {sanitized_id}[\"{node_label}\"]")
            node_counter += 1

    edges = flow_data.get("edges")
    if isinstance(edges, list) and edges:
        lines.append("")
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source_id = edge.get("source") if isinstance(edge.get("source"), str) else ""
            target_id = edge.get("target") if isinstance(edge.get("target"), str) else ""

            sanitized_source = node_map.get(source_id)
            sanitized_target = node_map.get(target_id)
            if sanitized_source and sanitized_target:
                lines.append(f"    {sanitized_source} --> {sanitized_target}")

    lines.append("```")
    return "\n".join(lines)


def _format_updated_at(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return str(value)


def _updated_at_epoch(value: Any) -> Optional[float]:
    if value is None:
        return None
    if hasattr(value, "timestamp"):
        try:
            return float(value.timestamp())
        except Exception:
            return None
    if isinstance(value, str):
        try:
            return float(datetime.fromisoformat(value).timestamp())
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def _get_github_app_credentials(config: Config) -> Tuple[str, str, str]:
    app_id = config.github_app_id
    installation_id = config.github_app_installation_id
    private_key = config.github_app_private_key

    if not app_id or not installation_id or not private_key:
        raise RuntimeError(
            "missing GitHub App configuration: GITHUB_APP_ID, "
            "GITHUB_APP_INSTALLATION_ID, or GITHUB_APP_PRIVATE_KEY"
        )

    private_key = private_key.replace("\\n", "\n")
    return app_id, installation_id, private_key


def get_github_access_token(config: Config) -> str:
    app_id, installation_id, private_key = _get_github_app_credentials(config)

    now = int(time.time())
    payload = {
        "iat": now,
        "exp": now + 10 * 60,
        "iss": str(app_id),
    }

    jwt_token = jwt.encode(payload, private_key, algorithm="RS256")
    if isinstance(jwt_token, bytes):
        jwt_token = jwt_token.decode("utf-8")

    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "Accept": "application/vnd.github+json",
    }

    url = f"{GITHUB_API_BASE}/app/installations/{installation_id}/access_tokens"
    response = requests.post(url, headers=headers, json={}, timeout=15)
    if response.status_code >= 400:
        raise RuntimeError(
            f"failed to create installation token: {response.status_code} {response.text}"
        )

    data = response.json()
    token = data.get("token")
    if not token:
        raise RuntimeError("installation token missing from GitHub response")

    return token


def _get_repo_owner_and_name(config: Config) -> Tuple[str, str]:
    repo_url = config.github_publish_repo
    if not repo_url:
        raise RuntimeError("GITHUB_PUBLISH_REPO environment variable not set")

    if "github.com/" in repo_url:
        parts = repo_url.split("/")
        if len(parts) < 2:
            raise RuntimeError("invalid GITHUB_PUBLISH_REPO format")
        owner = parts[-2]
        repo = parts[-1].removesuffix(".git")
    elif "/" in repo_url:
        repo_parts = repo_url.split("/")
        if len(repo_parts) != 2:
            raise RuntimeError("invalid GITHUB_PUBLISH_REPO format, expected owner/repo")
        owner, repo = repo_parts[0], repo_parts[1]
    else:
        raise RuntimeError("invalid GITHUB_PUBLISH_REPO format")

    return owner, repo


def _github_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }


def _github_request(
    method: str,
    url: str,
    token: str,
    **kwargs: Any,
) -> requests.Response:
    headers = kwargs.pop("headers", {})
    merged_headers = {**_github_headers(token), **headers}
    response = requests.request(method, url, headers=merged_headers, timeout=20, **kwargs)
    return response


def _github_json(
    method: str,
    url: str,
    token: str,
    **kwargs: Any,
) -> Any:
    response = _github_request(method, url, token, **kwargs)
    if response.status_code >= 400:
        raise RuntimeError(f"GitHub API error {response.status_code}: {response.text}")
    return response.json()


# ---------------------------------------------------------------------------
# GitHub publishing
# ---------------------------------------------------------------------------

def _get_publish_cache_key(flow: Dict[str, Any]) -> str:
    flow_id = str(flow.get("id", ""))
    updated_at = _format_updated_at(flow.get("updated_at"))
    return f"{flow_id}:{updated_at}"


def _is_publish_folder(folder_name: str) -> bool:
    trimmed = (folder_name or "").strip()
    return trimmed.upper().startswith(PUBLISH_PREFIX.upper())


def queue_publish_flow(flow: Dict[str, Any], config: Config) -> None:
    global _startup_delay_logged
    global _startup_delay_done_logged
    global _skip_baseline_logged
    global _skip_unchanged_logged_at
    global _startup_delay_timer
    folder_name = str(flow.get("folder_name", ""))

    if not _is_publish_folder(folder_name):
        return

    if not is_github_publishing_enabled(config):
        log.info(
            "GitHub publishing disabled - skipping flow %s from publish folder %s",
            flow.get("name"),
            folder_name,
        )
        return

    if config.debug_enabled and config.github_publish_startup_delay_seconds > 0 and _startup_delay_timer is None:
        def _log_delay_ready() -> None:
            global _startup_delay_done_logged
            if not _startup_delay_done_logged:
                log.info("GitHub publishing is now active after startup delay.")
                _startup_delay_done_logged = True

        _startup_delay_timer = threading.Timer(
            config.github_publish_startup_delay_seconds,
            _log_delay_ready,
        )
        _startup_delay_timer.daemon = True
        _startup_delay_timer.start()

    flow_id = str(flow.get("id", ""))
    updated_at_value = flow.get("updated_at")
    updated_at = _format_updated_at(updated_at_value)
    if not flow_id:
        return

    if config.github_publish_skip_existing_on_startup:
        updated_at_epoch = _updated_at_epoch(updated_at_value)
        if (
            updated_at_epoch is not None
            and updated_at_epoch <= _process_start_time
            and flow_id not in _baseline_applied_flow_ids
        ):
            with _publish_lock:
                if updated_at and _last_published_updated_at.get(flow_id) != updated_at:
                    _last_published_updated_at[flow_id] = updated_at
                    _skip_baseline_flow_ids.add(flow_id)
                    _baseline_applied_flow_ids.add(flow_id)
                    if config.debug_enabled:
                        if not _skip_baseline_logged:
                            log.info(
                                "GitHub publish baseline: skipped %d existing flow(s) at startup; "
                                "only updates after startup will be published.",
                                len(_skip_baseline_flow_ids),
                            )
                            _skip_baseline_logged = True
            return

    with _publish_lock:
        if updated_at and _last_published_updated_at.get(flow_id) == updated_at:
            _skip_unchanged_flow_ids.add(flow_id)
            now = time.time()
            publishing_active = True
            if config.github_publish_startup_delay_seconds > 0:
                publishing_active = now >= (_process_start_time + config.github_publish_startup_delay_seconds)
            if (
                config.debug_enabled
                and publishing_active
                and now - _skip_unchanged_logged_at >= config.github_publish_skip_log_interval_seconds
            ):
                log.info(
                    "GitHub publish monitoring: %d flow(s) unchanged in last %ds",
                    len(_skip_unchanged_flow_ids),
                    config.github_publish_skip_log_interval_seconds,
                )
                _skip_unchanged_flow_ids.clear()
                _skip_unchanged_logged_at = now
            return

        if updated_at and _in_flight_updated_at.get(flow_id) == updated_at:
            return

        if updated_at and _pending_updated_at.get(flow_id) == updated_at:
            return

        _pending_publish[flow_id] = flow
        if updated_at:
            _pending_updated_at[flow_id] = updated_at

        existing_timer = _publish_timers.get(flow_id)
        if existing_timer:
            existing_timer.cancel()

        debounce_seconds = get_github_publish_debounce_seconds(config)
        min_delay = 0.0
        if config.github_publish_startup_delay_seconds > 0:
            min_delay = max(0.0, (_process_start_time + config.github_publish_startup_delay_seconds) - time.time())
            if min_delay > 0:
                if not _startup_delay_logged:
                    log.info(
                        "GitHub publishing delayed for %ds after startup",
                        config.github_publish_startup_delay_seconds,
                    )
                    _startup_delay_logged = True
            else:
                if config.debug_enabled:
                    if not _startup_delay_done_logged:
                        _startup_delay_done_logged = True
                    if not _skip_baseline_logged and _skip_baseline_flow_ids:
                        log.info(
                            "GitHub publish baseline: skipped %d existing flow(s) at startup; "
                            "only updates after startup will be published.",
                            len(_skip_baseline_flow_ids),
                        )
                        _skip_baseline_logged = True
        delay_seconds = max(debounce_seconds, min_delay)
        log.info(
            "GitHub publish scheduled: flow=%s debounce=%ss updated_at=%s",
            flow_id,
            delay_seconds,
            updated_at,
        )
        timer = threading.Timer(
            delay_seconds,
            _run_debounced_publish,
            args=(flow_id, config),
        )
        _publish_timers[flow_id] = timer
        timer.daemon = True
        timer.start()


def _run_debounced_publish(flow_id: str, config: Config) -> None:
    with _publish_lock:
        flow = _pending_publish.pop(flow_id, None)
        _pending_updated_at.pop(flow_id, None)
        _publish_timers.pop(flow_id, None)

    if not flow:
        return

    folder_name = str(flow.get("folder_name", ""))
    updated_at = _format_updated_at(flow.get("updated_at"))

    with _publish_lock:
        if updated_at:
            _in_flight_updated_at[flow_id] = updated_at

    try:
        publish_flow_to_github(flow, config)
    except Exception as exc:
        log.warning(
            "Failed to publish flow %s from folder %s to GitHub: %s",
            flow.get("name"),
            folder_name,
            exc,
        )
        with _publish_lock:
            _in_flight_updated_at.pop(flow_id, None)
        return

    with _publish_lock:
        if updated_at:
            _last_published_updated_at[flow_id] = updated_at
        _in_flight_updated_at.pop(flow_id, None)

    log.info("Successfully published flow %s from publish folder %s to GitHub", flow.get("name"), folder_name)


def publish_flow_to_github(flow: Dict[str, Any], config: Config) -> None:
    token = get_github_access_token(config)
    owner, repo = _get_repo_owner_and_name(config)

    repo_info = _github_json("GET", f"{GITHUB_API_BASE}/repos/{owner}/{repo}", token)
    default_branch = repo_info.get("default_branch")
    if not default_branch:
        raise RuntimeError("repository default branch not found")

    branch_name = f"publish-flow-{flow.get('id')}"
    branch_ref_resp = _github_request(
        "GET",
        f"{GITHUB_API_BASE}/repos/{owner}/{repo}/git/ref/heads/{branch_name}",
        token,
    )
    if branch_ref_resp.status_code == 404:
        ref = _github_json(
            "GET",
            f"{GITHUB_API_BASE}/repos/{owner}/{repo}/git/ref/heads/{default_branch}",
            token,
        )
        ref_sha = ref.get("object", {}).get("sha")
        if not ref_sha:
            raise RuntimeError("default branch ref SHA not found")

        create_ref_resp = _github_request(
            "POST",
            f"{GITHUB_API_BASE}/repos/{owner}/{repo}/git/refs",
            token,
            json={"ref": f"refs/heads/{branch_name}", "sha": ref_sha},
        )
        if create_ref_resp.status_code >= 400:
            raise RuntimeError(
                f"failed to create branch: {create_ref_resp.status_code} {create_ref_resp.text}"
            )
    elif branch_ref_resp.status_code >= 400:
        raise RuntimeError(
            f"failed to read branch ref: {branch_ref_resp.status_code} {branch_ref_resp.text}"
        )

    flow_name = str(flow.get("name", ""))
    flow_description = str(flow.get("description", ""))
    flow_data = str(flow.get("data", ""))

    try:
        sanitized_flow_data = sanitize_flow_data(flow_data)
        log.info("Successfully sanitized flow data for %s", flow_name)
    except Exception as exc:
        log.warning("Failed to sanitize flow data for %s: %s", flow_name, exc)
        sanitized_flow_data = flow_data

    stripped_folder_name = strip_publish_prefix(str(flow.get("folder_name", "")))
    safe_folder_segment = normalize_repo_path_segment(stripped_folder_name)

    publish_payload = GitHubPublishRequest(
        flow_id=str(flow.get("id", "")),
        flow_name=flow_name,
        folder_name=stripped_folder_name,
        flow_data=sanitized_flow_data,
        description=flow_description,
        user_email=str(flow.get("username", "")),
    )

    # Keep the published JSON schema stable; source_path is runtime metadata only.
    json_data = json.dumps(
        {
            "flow_id": publish_payload.flow_id,
            "flow_name": publish_payload.flow_name,
            "folder_name": publish_payload.folder_name,
            "flow_data": json.loads(publish_payload.flow_data),
            "description": publish_payload.description,
            "user_email": publish_payload.user_email,
        },
        indent=2,
    )
    encoded_content = base64.b64encode(json_data.encode("utf-8")).decode("utf-8")

    file_name = f"flows/{safe_folder_segment}/{flow.get('id')}.json"
    commit_message = f"Publish flow: {flow_name}"

    existing_sha: Optional[str] = None
    file_resp = _github_request(
        "GET",
        f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{file_name}",
        token,
        params={"ref": branch_name},
    )
    if file_resp.status_code == 200:
        existing_sha = file_resp.json().get("sha")

    file_payload: Dict[str, Any] = {
        "message": commit_message,
        "content": encoded_content,
        "branch": branch_name,
    }
    if existing_sha:
        file_payload["sha"] = existing_sha

    write_resp = _github_request(
        "PUT",
        f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{file_name}",
        token,
        json=file_payload,
    )
    if write_resp.status_code == 422:
        try:
            message = str(write_resp.json().get("message", "")).lower()
        except Exception:
            message = ""
        if "content is identical" in message:
            log.info("GitHub publish: content identical for %s; skipping file update", file_name)
        else:
            raise RuntimeError(
                f"failed to create/update file: {write_resp.status_code} {write_resp.text}"
            )
    elif write_resp.status_code >= 400:
        raise RuntimeError(
            f"failed to create/update file: {write_resp.status_code} {write_resp.text}"
        )

    mermaid_diagram = generate_mermaid_diagram(flow_data)
    pr_title = f"Publish Flow: {flow_name}"
    pr_body = (
        f"Automated publication of flow '{flow_name}' from folder '{stripped_folder_name}'.\n\n"
        "## Flow Information\n"
        f"- **Flow ID:** {flow.get('id')}\n"
        f"- **User:** {flow.get('username', '')}\n"
        f"- **Description:** {flow_description}\n\n"
        "## Flow Diagram\n"
        f"{mermaid_diagram}\n\n"
        "## Files Changed\n"
        f"- `flows/{safe_folder_segment}/{flow.get('id')}.json`\n\n"
        "This PR was automatically generated by the AI Workflow Builder system."
    )

    pr_payload = {
        "title": pr_title,
        "head": branch_name,
        "base": default_branch,
        "body": pr_body,
    }

    open_pr_resp = _github_request(
        "GET",
        f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls",
        token,
        params={"state": "open", "head": f"{owner}:{branch_name}"},
    )
    if open_pr_resp.status_code >= 400:
        raise RuntimeError(
            f"failed to list pull requests: {open_pr_resp.status_code} {open_pr_resp.text}"
        )

    open_prs = open_pr_resp.json()
    if isinstance(open_prs, list) and open_prs:
        pr_number = open_prs[0].get("number")
        if pr_number:
            update_resp = _github_request(
                "PATCH",
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}",
                token,
                json={"title": pr_title, "body": pr_body},
            )
            if update_resp.status_code >= 400:
                raise RuntimeError(
                    f"failed to update pull request: {update_resp.status_code} {update_resp.text}"
                )
            log.info(
                "Updated open PR #%s for flow %s on branch %s",
                pr_number,
                flow_name,
                branch_name,
            )
            pr_action = "updated"
        else:
            log.info(
                "Open PR already exists for flow %s on branch %s (no number found)",
                flow_name,
                branch_name,
            )
            pr_action = "existing"
    else:
        pr_resp = _github_request(
            "POST",
            f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls",
            token,
            json=pr_payload,
        )
        if pr_resp.status_code == 422:
            try:
                message = str(pr_resp.json().get("message", "")).lower()
            except Exception:
                message = ""
            if "no commits between" in message:
                log.info(
                    "GitHub publish: no diff between %s and %s; skipping PR create",
                    branch_name,
                    default_branch,
                )
                pr_action = "no_diff"
            else:
                raise RuntimeError(
                    f"failed to create pull request: {pr_resp.status_code} {pr_resp.text}"
                )
        elif pr_resp.status_code >= 400:
            raise RuntimeError(
                f"failed to create pull request: {pr_resp.status_code} {pr_resp.text}"
            )
        else:
            pr_action = "created"

    log.info(
        "GitHub publish complete for flow %s in %s/%s (pr=%s)",
        flow_name,
        owner,
        repo,
        pr_action,
    )


# ---------------------------------------------------------------------------
# GitHub repo sync (prod mode)
# ---------------------------------------------------------------------------

def fetch_github_repo_contents(config: Config) -> List[GitHubPublishRequest]:
    owner, repo = _get_repo_owner_and_name(config)
    token = get_github_access_token(config)

    def _list_contents(path: str) -> List[Dict[str, Any]]:
        resp = _github_request(
            "GET",
            f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{path}",
            token,
        )
        if resp.status_code == 404:
            raise FileNotFoundError(path)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"failed to get repository contents: {resp.status_code} {resp.text}"
            )
        data = resp.json()
        if not isinstance(data, list):
            raise RuntimeError("unexpected contents response")
        return data

    def _fetch_repo_file_json(file_path: str) -> Optional[Dict[str, Any]]:
        file_data = _github_json(
            "GET",
            f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{file_path}",
            token,
        )
        if not isinstance(file_data, dict):
            log.warning("Skipping file %s due to unexpected GitHub payload type", file_path)
            return None

        encoding = str(file_data.get("encoding", "") or "")
        content_raw = file_data.get("content", "")
        content_str = content_raw if isinstance(content_raw, str) else ""
        github_size = file_data.get("size")
        sha = str(file_data.get("sha", "") or "")
        download_url = file_data.get("download_url")
        used_download_url = False
        decoded = ""

        if content_str:
            if encoding == "base64":
                try:
                    decoded = base64.b64decode(content_str).decode("utf-8-sig")
                except Exception as exc:
                    log.warning(
                        "Failed to decode base64 content for %s: %s (encoding=%s size=%s content_chars=%d sha=%s)",
                        file_path,
                        exc,
                        encoding or "<none>",
                        github_size,
                        len(content_str),
                        sha or "<none>",
                    )
                    return None
            else:
                decoded = content_str

        if not decoded.strip() and isinstance(download_url, str) and download_url:
            raw_resp = _github_request(
                "GET",
                download_url,
                token,
                headers={"Accept": "application/vnd.github.raw"},
            )
            if raw_resp.status_code >= 400:
                log.warning(
                    "Failed to download raw JSON file %s: %s %s",
                    file_path,
                    raw_resp.status_code,
                    raw_resp.text,
                )
                return None
            decoded = raw_resp.text
            used_download_url = True

        decoded = decoded.lstrip("\ufeff")
        stripped = decoded.lstrip()
        if not stripped:
            log.warning(
                "Skipping empty JSON file %s (encoding=%s size=%s content_chars=%d decoded_chars=%d sha=%s used_download_url=%s)",
                file_path,
                encoding or "<none>",
                github_size,
                len(content_str),
                len(decoded),
                sha or "<none>",
                used_download_url,
            )
            return None

        try:
            parsed = json.loads(decoded)
        except Exception as exc:
            digest = hashlib.sha1(decoded.encode("utf-8", errors="ignore")).hexdigest()[:12]
            first_non_ws = stripped[0] if stripped else ""
            log.warning(
                "Failed to parse JSON file %s: %s (encoding=%s size=%s content_chars=%d decoded_chars=%d first_non_ws=%r sha=%s used_download_url=%s)",
                file_path,
                exc,
                encoding or "<none>",
                github_size,
                len(content_str),
                len(decoded),
                first_non_ws,
                digest,
                used_download_url,
            )
            return None

        if not isinstance(parsed, dict):
            log.warning(
                "Skipping JSON file %s because root payload is %s, expected object",
                file_path,
                type(parsed).__name__,
            )
            return None
        return parsed

    try:
        root_contents = _list_contents("flows")
    except FileNotFoundError:
        log.info("No flows directory found in repository %s/%s, trying root", owner, repo)
        root_contents = _list_contents("")

    flows: List[GitHubPublishRequest] = []

    for item in root_contents:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        name = item.get("name")
        path = item.get("path")

        if item_type == "dir":
            folder_name = str(name)
            folder_path = str(path)
            try:
                folder_contents = _list_contents(folder_path)
            except Exception as exc:
                log.warning("Failed to get contents of folder %s: %s", folder_name, exc)
                continue

            for file_item in folder_contents:
                if not isinstance(file_item, dict):
                    continue
                if file_item.get("type") == "file" and str(file_item.get("name", "")).endswith(".json"):
                    file_path = str(file_item.get("path"))
                    parsed = _fetch_repo_file_json(file_path)
                    if parsed is None:
                        continue

                    flow = GitHubPublishRequest(
                        flow_id=str(parsed.get("flow_id", "")),
                        flow_name=str(parsed.get("flow_name", "")),
                        folder_name=str(parsed.get("folder_name") or folder_name),
                        flow_data=str(json.dumps(parsed.get("flow_data", {}))),
                        description=str(parsed.get("description", "")),
                        user_email=str(parsed.get("user_email", "")),
                        source_path=file_path,
                    )
                    flows.append(flow)
        elif item_type == "file" and str(name).endswith(".json"):
            file_path = str(path)
            parsed = _fetch_repo_file_json(file_path)
            if parsed is None:
                continue

            folder_name = str(parsed.get("folder_name") or "Default")
            flow = GitHubPublishRequest(
                flow_id=str(parsed.get("flow_id", "")),
                flow_name=str(parsed.get("flow_name", "")),
                folder_name=folder_name,
                flow_data=str(json.dumps(parsed.get("flow_data", {}))),
                description=str(parsed.get("description", "")),
                user_email=str(parsed.get("user_email", "")),
                source_path=file_path,
            )
            flows.append(flow)

    return flows


def sync_github_repo_to_database(db: DBManager, config: Config) -> None:
    target_username = config.sync_username
    if not target_username:
        raise RuntimeError("GITHUB_REPO_SYNC_USERNAME environment variable not set")

    github_flows = fetch_github_repo_contents(config)

    user = db.get_or_create_langflow_user(target_username)

    imported_count = 0
    skipped_invalid_count = 0
    for github_flow in github_flows:
        flow_id = github_flow.flow_id.strip()
        flow_name = github_flow.flow_name.strip()
        if not flow_id or not flow_name:
            skipped_invalid_count += 1
            log.warning(
                "Skipping GitHub flow import from %s due to missing required fields (flow_id=%r flow_name=%r)",
                github_flow.source_path or "<unknown>",
                flow_id,
                flow_name,
            )
            continue

        folder = db.get_or_create_langflow_folder(user_id=user["id"], folder_name=github_flow.folder_name)
        transformed_id = transform_uuid_for_import(flow_id, config)
        # Import must preserve exactly what is stored in GitHub flow_data.
        # Do not mutate secret fields during sync.
        flow_data_for_import = github_flow.flow_data

        db.upsert_langflow_flow(
            flow_id=transformed_id,
            flow_name=f'PROMOTED: {flow_name}',
            description=github_flow.description,
            data=flow_data_for_import,
            user_id=user["id"],
            folder_id=folder["id"],
            mcp_enabled=True,
        )

        imported_count += 1

    log.info(
        "Successfully synchronized %d flows from GitHub repository (skipped %d invalid entries)",
        imported_count,
        skipped_invalid_count,
    )


def start_github_repo_poller(
    db: DBManager,
    config: Config,
    shutdown_event: Optional[threading.Event] = None,
) -> None:
    if not is_github_repo_polling_enabled(config):
        log.info("GitHub repository polling is disabled")
        return

    interval = config.github_poller_interval_seconds
    log.info("Starting GitHub repository poller (%ds interval)", interval)

    if shutdown_event is None or not shutdown_event.is_set():
        try:
            sync_github_repo_to_database(db, config)
        except Exception as exc:
            log.warning("Initial GitHub repository sync failed: %s", exc)

    while True:
        if shutdown_event is not None:
            if shutdown_event.wait(interval):
                log.info("Stopping GitHub repository poller")
                break
        else:
            time.sleep(interval)

        if shutdown_event is not None and shutdown_event.is_set():
            log.info("Stopping GitHub repository poller")
            break

        try:
            sync_github_repo_to_database(db, config)
        except Exception as exc:
            log.warning("GitHub repository sync failed: %s", exc)
