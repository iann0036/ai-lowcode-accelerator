"""
Database management for Langflow and OpenWebUI connections.
All database access is centralized in this module.
"""
import base64
import hashlib
import json
import logging
import os
import secrets
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Any

import psycopg
from psycopg.rows import dict_row

from config import API_KEY_NAME, is_mcpo_tool_server_url

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("worker")

# ---------------------------------------------------------------------------
# SQL Queries
# ---------------------------------------------------------------------------

FLOW_QUERY = """
SELECT
    flow.id,
    flow.name,
    COALESCE(flow.description, '') as description,
    COALESCE(flow.data::text, '{}') as data,
    COALESCE(flow.user_id::text, '') as user_id,
    COALESCE(flow.folder_id::text, '') as folder_id,
    COALESCE(flow.endpoint_name, '') as endpoint_name,
    COALESCE(flow.mcp_enabled, false) as mcp_enabled,
    COALESCE(flow.action_name, '') as action_name,
    COALESCE(flow.updated_at, CURRENT_TIMESTAMP) as updated_at,
    COALESCE(flow.webhook, false) as webhook,
    COALESCE(flow.locked, false) as locked,
    folder.name as folder_name,
    "user".username
FROM flow
INNER JOIN folder ON flow.folder_id = folder.id
INNER JOIN "user" ON flow.user_id = "user".id
WHERE folder.name != 'Starter Projects'
  AND flow.user_id IS NOT NULL
  AND flow.folder_id IS NOT NULL
ORDER BY COALESCE(flow.updated_at, CURRENT_TIMESTAMP) DESC
"""


@dataclass
class DBStatus:
    """Point-in-time health snapshot of one database connection."""
    name: str
    dsn_env: str
    connected: bool
    error: str = ""
    database: str = ""
    user: str = ""
    host: str = ""
    port: str = ""


class DBManager:
    """
    Manages connections to langflow_db (required) and openwebui_db (optional).
    All database access is centralized here.
    """

    def __init__(self, langflow_dsn: str, openwebui_dsn: str) -> None:
        self.langflow_dsn = langflow_dsn
        self.openwebui_dsn = openwebui_dsn

        self._langflow_conn: Optional[psycopg.Connection] = None
        self._openwebui_conn: Optional[psycopg.Connection] = None

        # Lock for thread-safe operations
        self._lock = threading.Lock()

    def connect_initial(self) -> None:
        """Attempt initial connections. Log warnings if unavailable."""
        self._langflow_conn = self._try_connect("langflow_db", self.langflow_dsn)
        self._openwebui_conn = self._try_connect("openwebui_db", self.openwebui_dsn)

    def _try_connect(self, name: str, dsn: str) -> Optional[psycopg.Connection]:
        """Create a psycopg connection with autocommit and dict rows."""
        if not dsn:
            log.warning("DB connect skipped: %s DSN is empty", name)
            return None

        try:
            return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        except Exception as e:
            log.warning("Failed to connect to %s: %s", name, e)
            return None

    @property
    def has_openwebui_db(self) -> bool:
        """Check if OpenWebUI database is connected."""
        return self._openwebui_conn is not None

    def check_and_log_status(self) -> tuple[DBStatus, DBStatus]:
        """Check and log status of both database connections."""
        with self._lock:
            langflow_status = self._check_one(
                name="langflow_db",
                dsn_env="LANGFLOW_DATABASE_URL",
                dsn=self.langflow_dsn,
                conn_attr="_langflow_conn",
            )
            openwebui_status = self._check_one(
                name="openwebui_db",
                dsn_env="OPENWEBUI_DATABASE_URL",
                dsn=self.openwebui_dsn,
                conn_attr="_openwebui_conn",
            )

        self._log_db_status(langflow_status)
        self._log_db_status(openwebui_status)
        return langflow_status, openwebui_status

    def _check_one(self, name: str, dsn_env: str, dsn: str, conn_attr: str) -> DBStatus:
        """Check a single database connection and reconnect if needed."""
        conn: Optional[psycopg.Connection] = getattr(self, conn_attr)

        if not dsn:
            setattr(self, conn_attr, None)
            return DBStatus(name=name, dsn_env=dsn_env, connected=False, error="DSN missing")

        if conn is None:
            conn = self._try_connect(name, dsn)
            setattr(self, conn_attr, conn)

        if conn is None:
            return DBStatus(name=name, dsn_env=dsn_env, connected=False, error="connect failed")

        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT
                        current_database() AS database,
                        current_user AS user,
                        inet_server_addr()::text AS host,
                        inet_server_port()::text AS port
                """)
                row = cur.fetchone() or {}

            return DBStatus(
                name=name,
                dsn_env=dsn_env,
                connected=True,
                database=str(row.get("database", "")),
                user=str(row.get("user", "")),
                host=str(row.get("host", "")),
                port=str(row.get("port", "")),
            )
        except Exception as e:
            try:
                conn.close()
            except Exception:
                pass
            setattr(self, conn_attr, None)
            return DBStatus(name=name, dsn_env=dsn_env, connected=False, error=str(e))

    def _log_db_status(self, status: DBStatus) -> None:
        """Log the status of a database connection."""
        if status.connected:
            log.info(
                "DB status: %s=OK db=%s user=%s host=%s port=%s",
                status.name, status.database, status.user, status.host, status.port
            )
        else:
            log.warning(
                "DB status: %s=DOWN (%s) env=%s",
                status.name, status.error or "unknown error", status.dsn_env
            )

    # ---------------------------------------------------------------------------
    # Langflow Queries
    # ---------------------------------------------------------------------------

    def fetch_langflow_flows(self) -> List[Dict[str, Any]]:
        """Fetch all flows from Langflow database (excluding Starter Projects)."""
        with self._lock:
            conn = self._langflow_conn
            if conn is None:
                raise RuntimeError("langflow_db not connected")

            with conn.cursor() as cur:
                cur.execute(FLOW_QUERY)
                rows = cur.fetchall() or []
            return rows

    def get_or_create_langflow_user_api_key(self, user_id: str) -> str:
        """
        Get or create an API key for a Langflow user.
        """
        user_id = (user_id or "").strip()
        if not user_id:
            raise ValueError("user_id is required")

        with self._lock:
            conn = self._langflow_conn
            if conn is None:
                raise RuntimeError("langflow_db not connected")

            with conn.cursor() as cur:
                # Check for existing API key
                cur.execute(
                    """
                    SELECT id, api_key
                    FROM apikey
                    WHERE user_id = %s AND name = %s
                    LIMIT 1
                    """,
                    (user_id, API_KEY_NAME),
                )
                row = cur.fetchone()
                if row and (row.get("api_key") or "").strip():
                    return str(row["api_key"]).strip()

                # Generate new API key (matches Go format)
                raw = secrets.token_bytes(32)
                encoded = base64.urlsafe_b64encode(raw).decode("utf-8").rstrip("=")
                new_key = f"sk-{encoded}"

                # Insert new API key (created_at and total_uses are NOT NULL)
                cur.execute(
                    """
                    INSERT INTO apikey (id, name, api_key, user_id, is_active, created_at, total_uses)
                    VALUES (gen_random_uuid(), %s, %s, %s, true, NOW(), 0)
                    RETURNING api_key
                    """,
                    (API_KEY_NAME, new_key, user_id),
                )
                inserted = cur.fetchone()
                if inserted and (inserted.get("api_key") or "").strip():
                    return str(inserted["api_key"]).strip()

            return new_key

    # ---------------------------------------------------------------------------
    # OpenWebUI Queries
    # ---------------------------------------------------------------------------

    def ensure_openwebui_api_keys_enabled(self) -> bool:
        """
        Make sure OpenWebUI accepts API key authentication.

        "auth.enable_api_keys" defaults to false and the persisted value wins
        over the environment, so without this the admin key is rejected with a
        403. Returns True if the setting had to be switched on.
        """
        with self._lock:
            conn = self._openwebui_conn
            if conn is None:
                raise RuntimeError("openwebui_db not connected")

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO config (key, value, updated_at)
                    VALUES ('auth.enable_api_keys', 'true'::json, EXTRACT(EPOCH FROM NOW())::bigint)
                    ON CONFLICT (key) DO UPDATE
                        SET value = 'true'::json, updated_at = EXTRACT(EPOCH FROM NOW())::bigint
                        WHERE config.value::text <> 'true'
                    RETURNING key
                    """
                )
                changed = cur.fetchone() is not None

        if changed:
            log.info("Enabled OpenWebUI API key authentication (auth.enable_api_keys)")
        return changed

    def get_openwebui_admin_api_key(self) -> str:
        """
        Get or create an API key for the first admin user in OpenWebUI.

        OpenWebUI stores keys in the "api_key" table (there is no
        "user".api_key column), so an unexpired key for the admin is reused
        when present and a new one is inserted otherwise.
        """
        with self._lock:
            conn = self._openwebui_conn
            if conn is None:
                raise RuntimeError("openwebui_db not connected")

            with conn.cursor() as cur:
                cur.execute(
                    'SELECT id FROM "user" WHERE role = %s ORDER BY id ASC LIMIT 1',
                    ("admin",)
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("No admin user found in openwebui_db")
                admin_id = str(row.get("id", "") or "").strip()
                if not admin_id:
                    raise RuntimeError("Admin user in openwebui_db has no id")

                # Reuse an existing, unexpired key (ours first, then any other)
                cur.execute(
                    """
                    SELECT key
                    FROM api_key
                    WHERE user_id = %s
                      AND (expires_at IS NULL OR expires_at > EXTRACT(EPOCH FROM NOW()))
                    ORDER BY (data->>'name' = %s) DESC, created_at ASC
                    LIMIT 1
                    """,
                    (admin_id, API_KEY_NAME),
                )
                row = cur.fetchone()
                if row and (row.get("key") or "").strip():
                    return str(row["key"]).strip()

                # Generate a new key (matches OpenWebUI's "sk-" + 32 hex chars)
                new_key = f"sk-{secrets.token_hex(16)}"
                cur.execute(
                    """
                    INSERT INTO api_key (id, user_id, key, data, created_at, updated_at)
                    VALUES (
                        gen_random_uuid()::text, %s, %s, %s::json,
                        EXTRACT(EPOCH FROM NOW())::bigint,
                        EXTRACT(EPOCH FROM NOW())::bigint
                    )
                    RETURNING key
                    """,
                    (admin_id, new_key, json.dumps({"name": API_KEY_NAME})),
                )
                inserted = cur.fetchone()
                if inserted and (inserted.get("key") or "").strip():
                    return str(inserted["key"]).strip()

                return new_key

    def upsert_openwebui_user_tool_servers(
        self,
        user_email: str,
        folder_ids: List[str],
        mcpo_base_url: str,
    ) -> bool:
        """
        Update tool servers for an OpenWebUI user.
        Removes existing MCP tool servers and adds new ones for the specified folders.
        Returns True if the user's settings were updated.
        """
        folder_ids = [f for f in folder_ids if f]
        if not folder_ids:
            return False

        with self._lock:
            conn = self._openwebui_conn
            if conn is None:
                raise RuntimeError("openwebui_db not connected")

            with conn.cursor() as cur:
                # Query user by email
                cur.execute(
                    'SELECT id, email, settings FROM "user" WHERE email = %s LIMIT 1',
                    (user_email,)
                )
                row = cur.fetchone()
                if not row:
                    log.info("OpenWebUI user not found for email=%s; skipping toolServers update", user_email)
                    return False

                user_id = row.get("id")
                settings_raw = row.get("settings")

                # Parse existing settings
                settings: Dict[str, Any] = {}
                if isinstance(settings_raw, dict):
                    settings = settings_raw
                elif isinstance(settings_raw, str):
                    try:
                        settings = json.loads(settings_raw)
                    except Exception:
                        settings = {}
                if not isinstance(settings, dict):
                    settings = {}

                # Snapshot before mutating: for a json column psycopg hands back
                # the parsed dict, so `settings` and `settings_raw` are the same
                # object and mutating one would hide the change from the compare
                # below.
                current_settings_str = json.dumps(settings, separators=(",", ":"), sort_keys=False)

                # Ensure ui section exists
                ui = settings.get("ui")
                if not isinstance(ui, dict):
                    ui = {}
                    settings["ui"] = ui

                # Get existing tool servers
                tool_servers = ui.get("toolServers")
                if not isinstance(tool_servers, list):
                    tool_servers = []

                # Filter out existing MCP tool servers (ours, whatever base URL
                # they carry)
                filtered: List[Dict[str, Any]] = []
                for ts in tool_servers:
                    if isinstance(ts, dict):
                        if is_mcpo_tool_server_url(ts.get("url")):
                            continue  # Remove existing MCP servers
                        filtered.append(ts)

                # Add new MCP tool servers
                for folder_id in sorted(set(folder_ids)):
                    filtered.append({
                        "url": f"{mcpo_base_url.rstrip('/')}/{folder_id}",
                        "path": "openapi.json",
                        "auth_type": "none",
                        "key": "",
                        "config": {"enable": True, "access_control": {}},
                        "info": {"id": "", "name": "", "description": ""},
                    })

                ui["toolServers"] = filtered
                updated_settings_str = json.dumps(settings, separators=(",", ":"), sort_keys=False)

                if updated_settings_str == current_settings_str:
                    return False

                # Update user settings
                cur.execute(
                    'UPDATE "user" SET settings = %s WHERE id = %s',
                    (updated_settings_str, user_id)
                )

        log.info("Updated OpenWebUI user toolServers: email=%s added=%d", user_email, len(set(folder_ids)))
        return True

    # ---------------------------------------------------------------------------
    # GitHub Sync Helpers
    # ---------------------------------------------------------------------------

    def get_or_create_langflow_user(self, username: str) -> Dict[str, Any]:
        """Get or create a Langflow user for GitHub sync."""
        username = (username or "").strip()
        if not username:
            raise ValueError("username is required")

        with self._lock:
            conn = self._langflow_conn
            if conn is None:
                raise RuntimeError("langflow_db not connected")

            with conn.cursor() as cur:
                cur.execute(
                    'SELECT id, username FROM "user" WHERE username = %s LIMIT 1',
                    (username,),
                )
                row = cur.fetchone()
                if row:
                    return {"id": str(row.get("id")), "username": str(row.get("username"))}

                cur.execute(
                    """
                    INSERT INTO "user" (id, username, password, is_active, is_superuser, create_at, updated_at)
                    VALUES (gen_random_uuid(), %s, %s, true, false, NOW(), NOW())
                    RETURNING id, username
                    """,
                    (username, "placeholder"),
                )
                inserted = cur.fetchone() or {}
                return {"id": str(inserted.get("id")), "username": str(inserted.get("username"))}

    def get_or_create_langflow_folder(self, user_id: str, folder_name: str) -> Dict[str, Any]:
        """Get or create a Langflow folder for the user."""
        user_id = (user_id or "").strip()
        folder_name = (folder_name or "").strip()
        if not user_id or not folder_name:
            raise ValueError("user_id and folder_name are required")

        with self._lock:
            conn = self._langflow_conn
            if conn is None:
                raise RuntimeError("langflow_db not connected")

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name FROM folder WHERE name = %s AND user_id = %s LIMIT 1",
                    (folder_name, user_id),
                )
                row = cur.fetchone()
                if row:
                    return {"id": str(row.get("id")), "name": str(row.get("name"))}

                cur.execute(
                    """
                    INSERT INTO folder (id, name, user_id, parent_id, description)
                    VALUES (gen_random_uuid(), %s, %s, NULL, NULL)
                    RETURNING id, name
                    """,
                    (folder_name, user_id),
                )
                inserted = cur.fetchone() or {}
                return {"id": str(inserted.get("id")), "name": str(inserted.get("name"))}

    def upsert_langflow_flow(
        self,
        flow_id: str,
        flow_name: str,
        description: str,
        data: str,
        user_id: str,
        folder_id: str,
        mcp_enabled: bool,
    ) -> None:
        """Create or update a Langflow flow by ID (used for GitHub sync)."""
        with self._lock:
            conn = self._langflow_conn
            if conn is None:
                raise RuntimeError("langflow_db not connected")

            with conn.cursor() as cur:
                cur.execute("SELECT id, COALESCE(user_id::text, '') AS user_id FROM flow WHERE id = %s LIMIT 1", (flow_id,))
                row = cur.fetchone()
                if row:
                    existing_user_id = str(row.get("user_id", ""))
                    cur.execute(
                        """
                        UPDATE flow
                        SET name = %s,
                            description = %s,
                            data = %s,
                            user_id = %s,
                            folder_id = %s,
                            mcp_enabled = %s,
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (flow_name, description, data, user_id, folder_id, mcp_enabled, flow_id),
                    )
                    if existing_user_id and existing_user_id != user_id:
                        log.info(
                            "Reassigned flow owner during GitHub sync: flow_id=%s from_user=%s to_user=%s",
                            flow_id,
                            existing_user_id,
                            user_id,
                        )
                    log.info("Updated existing flow %s", flow_name)
                    return

                cur.execute(
                    """
                    INSERT INTO flow (
                        id, name, description, data, user_id, folder_id,
                        endpoint_name, mcp_enabled, action_name, webhook, locked,
                        access_type, is_component, tags
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        NULL, %s, NULL, false, false,
                        'PRIVATE', false, '[]'
                    )
                    """,
                    (
                        flow_id,
                        flow_name,
                        description,
                        data,
                        user_id,
                        folder_id,
                        mcp_enabled,
                    ),
                )
                log.info("Created new flow %s", flow_name)

    # ---------------------------------------------------------------------------
    # Utility Methods
    # ---------------------------------------------------------------------------

    @staticmethod
    def sha1_hex(data: str) -> str:
        """Compute SHA1 hash of a string and return hex digest."""
        return hashlib.sha1(data.encode("utf-8")).hexdigest()

    @staticmethod
    def generate_flows_checksum(flow_strings: List[str]) -> str:
        """
        Generate a checksum for a list of flow strings.
        """
        joined = ",".join(sorted(flow_strings))
        return hashlib.sha1(joined.encode("utf-8")).hexdigest()

    @staticmethod
    def log_poll_summary(flows: List[Dict[str, Any]]) -> None:
        """Log a concise summary of the polled flows."""
        total = len(flows)
        mcp_enabled = [r for r in flows if bool(r.get("mcp_enabled"))]
        mcp_count = len(mcp_enabled)

        # Count MCP flows per folder
        folder_mcp_counts: Dict[str, int] = {}
        folder_name_by_id: Dict[str, str] = {}
        for r in mcp_enabled:
            fid = str(r.get("folder_id", ""))
            folder_mcp_counts[fid] = folder_mcp_counts.get(fid, 0) + 1
            folder_name_by_id[fid] = str(r.get("folder_name", ""))

        log.info(
            "Flows: total=%d mcp_enabled=%d folders=%d",
            total, mcp_count, len(folder_mcp_counts)
        )

        # Log folder breakdown (one line)
        if folder_mcp_counts:
            folder_summary = ", ".join(
                f"{folder_name_by_id.get(fid, fid)}({cnt})"
                for fid, cnt in sorted(folder_mcp_counts.items(), key=lambda kv: -kv[1])
            )
            log.info("MCP folders: %s", folder_summary)
