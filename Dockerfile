ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}
WORKDIR /app
COPY requirements.lock.txt .
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --timeout 60 --retries 3 --index-url "$PIP_INDEX_URL" -r requirements.lock.txt && useradd --create-home app
COPY app ./app
RUN mkdir /app/data && chown app:app /app/data
USER app
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
