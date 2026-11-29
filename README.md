# AI Workflow Builder

> Presented at AWS re:Invent 2026 (COM311)

A reference architecture for AI tooling using Open WebUI, Langflow and LiteLLM. Everything runs locally under Docker Compose:

- **Open WebUI**: the chat interface, with Google SSO.
- **Langflow**: a visual workflow builder, patched to support federated/OIDC sign-in.
- **LiteLLM**: an OpenAI-compatible proxy in front of AWS Bedrock (and optionally a local Ollama), with a Bedrock guardrail.
- **Langfuse**: LLM tracing and analytics, fed by LiteLLM and an Open WebUI pipeline.
- **Worker**: a custom Python service that publishes Langflow flows to Open WebUI as tools, through [MCPO](https://github.com/open-webui/mcpo). It can also publish flows to GitHub.

## 🏗️ Architecture

![Architecture Diagram](./arch.png)

![Architecture Diagram](./E2E_AI_v5.drawio.png)

### How the Worker connects Langflow to Open WebUI

Every `DATABASE_POLLER_INTERVAL`, the worker reads the Langflow database and finds flows that have MCP enabled **and** contain a _Chat Input_ component. It groups them by Langflow project (folder) and serves each project as an MCP server through MCPO on port `8002`. It then registers those servers as tool servers in Open WebUI:

- Projects owned by `GITHUB_REPO_SYNC_USERNAME` become **system-wide** tool servers, set through the Open WebUI API using the first admin user's API key.
- All other projects become **per-user** tool servers for the Open WebUI user with the same email address as the Langflow owner. These are written directly to the Open WebUI database.

**GitHub publishing (optional):** flows in a Langflow project whose name starts with `[PUBLISH]` are committed to `GITHUB_PUBLISH_REPO` using a GitHub App (`GITHUB_PUBLISHING_ENABLED`). With `GITHUB_REPO_POLLING_ENABLED=true` ("prod mode"), the worker does the reverse and syncs flows from that repo into Langflow under `GITHUB_REPO_SYNC_USERNAME`.

## 📋 Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with [Docker Compose](https://docs.docker.com/compose/install/) v2 (`docker compose`)
- 8GB+ RAM available to Docker. The stack runs about a dozen containers, including ClickHouse.
- An **AWS Bedrock API key** (`AWS_BEARER_TOKEN_BEDROCK`) with access in `ap-southeast-2`
- A **Google OAuth client** (ID and secret) for Open WebUI sign-in, with `http://localhost:9999/oauth/google/callback` as an authorised redirect URI
- (optional) [Ollama](https://ollama.com/) running on the host at port `11434`, for the `ollama-llama3.2` model
- (optional) A GitHub App, for flow publishing

## 🚦 Quick Start

### 1. Clone and Setup

```bash
git clone https://github.com/iann0036/ai-lowcode-accelerator.git
cd ai-lowcode-accelerator
cp .env.example .env
```

`./scripts/start.sh` also creates `.env` from `.env.example` if it is missing.

### 2. Configure Environment

Edit `.env`. At a minimum, set:

| Variable | Purpose |
| --- | --- |
| `AWS_BEARER_TOKEN_BEDROCK` | Bedrock API key used by LiteLLM |
| `OAUTH2_PROXY_CLIENT_ID` / `OAUTH2_PROXY_CLIENT_SECRET` | Google OAuth client, used for Open WebUI SSO |
| `LANGFUSE_INIT_USER_EMAIL` / `LANGFUSE_INIT_USER_PASSWORD` | The Langfuse login that is created on first start |
| `NEXTAUTH_URL` | Must be `http://localhost:3000`. The value in `.env.example` (`3001`) does not match the Langfuse port. |

Langfuse creates its organisation, project and API keys automatically on first start from the `LANGFUSE_INIT_*` values. LiteLLM and Langflow read the same `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` / `LANGFUSE_INIT_PROJECT_SECRET_KEY`.

The other values (for example `LITELLM_MASTER_KEY`, `LANGFLOW_SUPERUSER_PASSWORD`, `WEBUI_SECRET_KEY` and the Langfuse/MinIO/Redis secrets in `docker-compose.yml` marked `CHANGEME`) have working development defaults. Change them for anything beyond local use.

LiteLLM models are defined in [litellm/litellm-config.yaml](litellm/litellm-config.yaml): `claude-sonnet-45`, `gpt-56-luna` and `ollama-llama3.2`. The Claude model and the guardrail (`default_on: true`) point to a specific Bedrock inference profile and guardrail ID. Replace these with resources in your own AWS account.

### 3. Start the Environment

```bash
make start        # or ./scripts/start.sh
```

This pulls and builds the images, starts PostgreSQL and the Langfuse dependencies first, then starts everything else.

### 4. Access the Applications

- **Open WebUI (Chat)**: http://localhost:9999
- **Langflow (Workflows)**: http://localhost:7860
- **Langfuse (Tracing)**: http://localhost:3000

#### Auxiliary Services (not for direct user access)

| Service | URL |
| --- | --- |
| LiteLLM (API proxy) | http://localhost:4000 |
| Open WebUI Pipelines | http://localhost:9099 |
| Worker | http://localhost:8080 (`/health`) |
| MCPO (served by the worker) | http://localhost:8002 |
| PostgreSQL | `postgresql://postgres:password@localhost:5432/ai_workflow_db` (each service has its own database: `litellm_db`, `langflow_db`, `openwebui_db`, `langfuse_db`, `worker_db`) |
| MinIO (S3 API / console) | http://localhost:9090 / http://localhost:9091 |
| ClickHouse | http://localhost:8123 |

## 🛠️ Development

### Service Management

```bash
make start                  # Start all services (./scripts/start.sh)
make stop                   # Stop all services (./scripts/stop.sh)
make restart                # Stop, then start
make health                 # Container status, endpoint checks and resource usage (./scripts/health-check.sh)
make logs                   # Follow logs from all services
make logs SERVICE=worker    # Follow logs from one service
make purge                  # ⚠️ Destroy all containers and volumes (./scripts/purge.sh)
```

> ⚠️ `purge` runs without asking for confirmation. It also runs `docker volume prune -f` and `docker system prune -f`, which remove unused Docker resources from **other** projects on your machine too.

### Manual Bootstrapping Steps (from a clean state)

1. Sign in to **Open WebUI** at http://localhost:9999 with your Google account (SSO).
    - The first user to sign up becomes the Open WebUI admin. The worker needs an admin user to register system-wide tool servers.
    - Then go to _Admin Panel_ -> _Settings_ -> _Connections_ -> _Add OpenAI Connection_ and:
        - set the _URL_ to: http://host.docker.internal:9099
        - set the _Bearer_ to: `0p3n-w3bu!` (the Pipelines default API key)
        - click _Save_
    - Refresh the UI.
    - Go to _Admin Panel_ -> _Settings_ -> _Pipelines_, select the Langfuse filter pipeline, and:
        - set the public and secret keys to the `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` / `LANGFUSE_INIT_PROJECT_SECRET_KEY` values from `.env`
        - set the host to Langfuse: http://host.docker.internal:3000
        - click _Save_
2. Sign in to **Langflow** at http://localhost:7860/login with the superuser details (`administrator` / `securepassword` by default).
    - Go to _Admin Page_ and create a user whose username is the same email address you use in Open WebUI. The worker matches the two accounts by this email.
    - The _Sign in as Company Staff_ button uses the federated flow, which expects a trusted OAuth proxy in front of Langflow that sets `X-Forwarded-Email`. No proxy is included in this compose file, so locally you sign in with the username and password you set here.
3. (optional) Create a flow to test the MCP connection.
    - In **Langflow**, sign out of `administrator` and sign in as your email user.
    - Create a new project and a flow inside it that includes a _Chat Input_ component, for example the _Basic Prompting_ template. Flows without _Chat Input_ are skipped.
    - Wait for the worker poll (`DATABASE_POLLER_INTERVAL`), then refresh **Open WebUI** and enable the project's tool server in the chat's integrations menu.
    - Ask the chat for information and ask it to use your flow.
    - If Open WebUI can't reach the tool server, check `make logs SERVICE=worker` and the `MCPO_PORT` / `MCPO_HOST_CLIENT` / `MCPO_HOST_SERVER` values in `.env`.
4. (optional) Check **Langfuse** at http://localhost:3000. Sign in with `LANGFUSE_INIT_USER_EMAIL` / `LANGFUSE_INIT_USER_PASSWORD`. Traces from LiteLLM and the Open WebUI pipeline appear in the initial project.
5. (optional) Open the **LiteLLM** Swagger UI at http://localhost:4000.
    - Click _Authorize_, enter the `LITELLM_MASTER_KEY` from [`.env`](.env), then click _Authorize_ and _Close_.
    - Expand an API method (for example `GET /models`), click _Try it out_, then _Execute_, and check for a successful response.
