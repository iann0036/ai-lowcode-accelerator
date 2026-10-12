#!/bin/bash

# Development boot script for AI Workflow Builder
# Usage: ./scripts/start.sh

set -e

echo "🚀 Starting AI Workflow Builder in Development Mode"

# Check if Docker and Docker Compose are installed
if ! command -v docker &> /dev/null; then
    echo "❌ Docker is not installed. Please install Docker first."
    exit 1
fi

if ! docker compose version &> /dev/null; then
    echo "❌ Docker Compose is not installed. Please install Docker Compose first."
    exit 1
fi

# Check if .env file exists
if [ ! -f .env ]; then
    echo "📋 .env file not found. Creating from .env.example..."
    if [ -f .env.example ]; then
        cp .env.example .env
        echo "✅ Created .env file from .env.example"
        echo "🔧 Please review and update .env file with your API keys"
    else
        echo "❌ .env.example file not found. Please create .env file manually."
        exit 1
    fi
fi

# Load environment variables
source .env

# Check if Docker daemon is running
if ! docker info &> /dev/null; then
    echo "❌ Docker daemon is not running. Please start Docker first."
    exit 1
fi

# Pull latest images
echo "📦 Pulling latest Docker images..."
docker compose pull

# Build services
echo "🔨 Building Docker services..."
docker compose build

# Start PostgreSQL first
echo "🎯 Starting PostgreSQL..."
docker compose up -d postgres

# Wait for database to be ready
echo "⏳ Waiting for database to be ready..."
max_attempts=30
attempt=0
until docker compose exec postgres pg_isready -U postgres &> /dev/null; do
    attempt=$((attempt + 1))
    if [ $attempt -ge $max_attempts ]; then
        echo "❌ Database failed to start within 60 seconds"
        exit 1
    fi
    sleep 2
done

# Start supporting services (Redis, ClickHouse, MinIO)
echo "🔧 Starting supporting services (Redis, ClickHouse, MinIO)..."
docker compose up -d redis clickhouse minio

# Wait for supporting services to be ready
echo "⏳ Waiting for supporting services..."
sleep 15

# Start all services
echo "🌟 Starting all services..."
docker compose up -d

# Wait for services to be healthy
echo "🔍 Checking service health..."
sleep 10

# Display status
echo ""
echo "✅ AI Workflow Builder Development Environment Started!"
echo ""
echo "📊 Service Status:"
docker compose ps

echo ""
echo "🌐 Application URLs:"
echo "   PostgreSQL:   postgresql://postgres:password@localhost:5432/ai_workflow_db"
echo "   LiteLLM:      http://localhost:4000"
echo "   Langflow:     http://localhost:7860"
echo "   OpenWebUI:    http://localhost:9999"
echo "   Langfuse:     http://localhost:3000"
echo "   ClickHouse:   http://localhost:8123"
echo "   MinIO:        http://localhost:9090"
echo "   MinIO Admin:  http://localhost:9091"
echo "   Worker App:   http://localhost:8080"
echo ""
echo "📝 View logs with: docker compose logs -f [service_name]"
echo "🛑 Stop with: docker compose down"
echo "🔄 Restart with: docker compose restart [service_name]"
echo "🩺 Health check: ./scripts/health-check.sh"