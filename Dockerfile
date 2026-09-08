FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py triage.py agent.py ./
COPY prompts ./prompts
COPY tools ./tools

EXPOSE 8000
CMD ["uvicorn", "tools.app:app", "--host", "0.0.0.0", "--port", "8000"]
