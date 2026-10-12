#!/bin/bash

# Purge script for AI Workflow Builder
# WARNING: This script will remove ALL database and volume data
# Usage: ./scripts/purge.sh

set -e

echo "🔄 AI Workflow Builder Purge Script"
echo "⚠️  WARNING: This will remove ALL database and volume data!"
echo ""
echo "This action will:"
echo "  • Stop all running services"
echo "  • Remove all containers"
echo "  • Delete all PostgreSQL databases"
echo "  • Delete all application data volumes"
echo "  • Remove Docker networks"
echo ""

echo ""
echo "🛑 Stopping all services..."
docker compose down --remove-orphans

echo "🧹 Removing containers..."
docker compose rm -f

echo "🗑️  Removing volumes..."
# Remove named volumes
docker volume rm -f ai_workflow_postgres_data || echo "Volume ai_workflow_postgres_data not found"
docker volume rm -f langflow_data || echo "Volume langflow_data not found"
docker volume rm -f open_webui_data || echo "Volume open_webui_data not found"
docker volume rm -f langfuse_postgres_data || echo "Volume langfuse_postgres_data not found"
docker volume rm -f langfuse_clickhouse_data || echo "Volume langfuse_clickhouse_data not found"
docker volume rm -f langfuse_clickhouse_logs || echo "Volume langfuse_clickhouse_logs not found"
docker volume rm -f langfuse_minio_data || echo "Volume langfuse_minio_data not found"

# Remove any anonymous volumes
echo "🧽 Cleaning up anonymous volumes..."
docker volume prune -f

echo "🌐 Removing network..."
docker network rm ai-workflow-network || echo "Network ai-workflow-network not found"

echo "🧼 Cleaning up unused Docker resources..."
docker system prune -f

echo ""
echo "✅ Purge complete!"
echo ""
echo "📋 Summary of what was removed:"
echo "  • All service containers"
echo "  • PostgreSQL data (ai_workflow_postgres_data)"
echo "  • Langflow data (langflow_data)"
echo "  • OpenWebUI data (open_webui_data)"
echo "  • Langfuse PostgreSQL data (langfuse_postgres_data)"
echo "  • Langfuse ClickHouse data (langfuse_clickhouse_data)"
echo "  • Langfuse ClickHouse logs (langfuse_clickhouse_logs)"
echo "  • Langfuse MinIO data (langfuse_minio_data)"
echo "  • Docker network (ai-workflow-network)"
echo "  • Unused Docker resources"
echo ""
echo "🚀 To start fresh, run: ./scripts/start.sh"