import langflow.api.v1.mcp_projects as mcp_projects
import os

from langflow.logging.logger import logger
from langflow.services.database.models.folder.model import Folder
from sqlmodel import Session, create_engine, select


def apply_server_naming_patch():

    ProjectMCPServer = mcp_projects.ProjectMCPServer
    original_init = ProjectMCPServer.__init__

    # We may not need a cache as server names seem to be called once anyway, but - to be safe
    _project_name_cache = {}

    # Build a sync engine once
    database_url = os.getenv("LANGFLOW_DATABASE_URL")

    if not database_url:
        logger.warning("No LANGFLOW_DATABASE_URL found, MCP patch will not function")
        return

    sync_engine = create_engine(database_url)

    def patched_init(self, project_id, *args, **kwargs):
        project_id_str = str(project_id)
        server_name = f"langflow-mcp-project-{project_id}"

        if project_id_str in _project_name_cache:
            server_name = _project_name_cache[project_id_str]
            logger.info(f'Retrieved MCP server name "{server_name}" ({project_id}) from cache')
        else:
            try:
                with Session(sync_engine) as session:
                    project = session.exec(
                        select(Folder).where(Folder.id == project_id)
                    ).first()

                    if project:
                        server_name = project.name
                        _project_name_cache[project_id_str] = project.name
                        logger.info(f'MCP server "{server_name}" ({project_id}) added to name cache')

            except Exception as exc:
                logger.warning(f'MCP server name lookup failed for {project_id}: {exc}')

        # Call original constructor
        original_init(self, project_id, *args, **kwargs)

        # Override server name immediately
        self.server.name = server_name

    ProjectMCPServer.__init__ = patched_init
