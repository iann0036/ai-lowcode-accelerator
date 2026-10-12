#!/bin/bash

# Stop script for AI Workflow Builder
# Usage: ./scripts/stop.sh [dev|prod]

set -e

MODE=${1:-dev}

echo "🛑 Stopping AI Workflow Builder ($MODE mode)"

if [ "$MODE" = "prod" ]; then
    COMPOSE_FILES="-f docker-compose.yml -f docker-compose.prod.yml"
else
    COMPOSE_FILES=""
fi

# Stop services gracefully
echo "⏹️ Stopping services..."
docker compose $COMPOSE_FILES stop

# Optional: Remove containers (uncomment if desired)
# echo "🗑️ Removing containers..."
# docker compose $COMPOSE_FILES down

echo ""
echo "✅ AI Workflow Builder stopped successfully!"
echo ""
echo "📝 To remove all containers and volumes:"
echo "   docker compose $COMPOSE_FILES down -v"
echo ""
echo "🔄 To restart:"
if [ "$MODE" = "prod" ]; then
    echo "   ./scripts/prod-start.sh"
else
    echo "   ./scripts/start.sh"
fi