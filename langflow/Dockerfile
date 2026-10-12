FROM langflowai/langflow:1.11.4

WORKDIR /app

# Copy all patches into image.
COPY src/ /app/

# Ensure sitecustomize.py runs, by being included in the PATH.
ENV PYTHONPATH="/app:$PYTHONPATH"

CMD ["langflow", "run"]
