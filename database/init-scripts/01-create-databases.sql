-- Create separate databases for each service
CREATE DATABASE litellm_db;
CREATE DATABASE langflow_db;
CREATE DATABASE worker_db;
CREATE DATABASE openwebui_db;
CREATE DATABASE langfuse_db;

-- Grant permissions
GRANT ALL PRIVILEGES ON DATABASE litellm_db TO postgres;
GRANT ALL PRIVILEGES ON DATABASE langflow_db TO postgres;
GRANT ALL PRIVILEGES ON DATABASE worker_db TO postgres;
GRANT ALL PRIVILEGES ON DATABASE openwebui_db TO postgres;
GRANT ALL PRIVILEGES ON DATABASE langfuse_db TO postgres;