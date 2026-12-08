FROM python:3.12-slim
ARG SERVICE
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.* uvicorn==0.32.* httpx==0.27.* python-multipart==0.0.*
COPY ${SERVICE}/app.py /app/app.py
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
