#!/bin/bash

# Health check script for AI Workflow Builder
# Usage: ./scripts/health-check.sh

echo "🔍 AI Workflow Builder Health Check"
echo "=================================="

# Check if Docker is running
if ! docker info &> /dev/null; then
    echo "❌ Docker is not running"
    exit 1
fi

echo "✅ Docker is running"

# Check service status
echo ""
echo "📊 Service Status:"
docker compose ps

echo ""
echo "🌐 Endpoint Health Checks:"

# Check PostgreSQL
if docker compose exec -T postgres pg_isready -U postgres &> /dev/null; then
    echo "✅ PostgreSQL Database - Healthy"
else
    echo "❌ PostgreSQL Database - Unhealthy"
fi

# Check LiteLLM
if curl -s -f http://localhost:4000/health/liveliness &> /dev/null; then
    echo "✅ LiteLLM Proxy (http://localhost:4000) - Healthy"
else
    echo "❌ LiteLLM Proxy (http://localhost:4000) - Unhealthy"
fi

# Check Langflow
if curl -s -f http://localhost:7860/health &> /dev/null; then
    echo "✅ Langflow (http://localhost:7860) - Healthy"
else
    echo "❓ Langflow (http://localhost:7860) - Status Unknown (may not have health endpoint)"
fi

# Check OpenWebUI
if curl -s -f http://localhost:9999/health &> /dev/null; then
    echo "✅ OpenWebUI (http://localhost:9999) - Healthy"
else
    echo "❓ OpenWebUI (http://localhost:9999) - Status Unknown (may not have health endpoint)"
fi

# Check Langfuse Web
if curl -s -f http://localhost:3000/api/public/health &> /dev/null; then
    echo "✅ Langfuse Web (http://localhost:3000) - Healthy"
else
    echo "❓ Langfuse Web (http://localhost:3000) - Status Unknown"
fi

# Check ClickHouse
if curl -s -f http://localhost:8123/ping &> /dev/null; then
    echo "✅ ClickHouse (http://localhost:8123) - Healthy"
else
    echo "❌ ClickHouse (http://localhost:8123) - Unhealthy"
fi

# Check MinIO
if curl -s -f http://localhost:9090/minio/health/live &> /dev/null; then
    echo "✅ MinIO (http://localhost:9090) - Healthy"
else
    echo "❓ MinIO (http://localhost:9090) - Status Unknown"
fi

# Check Redis
if docker compose exec -T redis redis-cli ping &> /dev/null; then
    echo "✅ Redis - Healthy"
else
    echo "❌ Redis - Unhealthy"
fi

# Check Worker App
if curl -s -f http://localhost:8080/health &> /dev/null; then
    echo "✅ Worker App (http://localhost:8080) - Healthy"
else
    echo "❌ Worker App (http://localhost:8080) - Unhealthy"
fi

echo ""
echo "💾 Resource Usage:"
docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"

echo ""
echo "🔗 Service URLs:"
echo "   PostgreSQL:   postgresql://localhost:5432/ai_workflow_db"
echo "   LiteLLM:      http://localhost:4000 (API Proxy)"
echo "   Langflow:     http://localhost:7860"
echo "   OpenWebUI:    http://localhost:9999"
echo "   Langfuse:     http://localhost:3000 (LLM Analytics)"
echo "   ClickHouse:   http://localhost:8123 (Analytics DB)"
echo "   MinIO:        http://localhost:9090 (Object Storage)"
echo "   MinIO UI:     http://localhost:9091 (Storage Admin)"
echo "   Worker App:   http://localhost:8080 (Backend API)"