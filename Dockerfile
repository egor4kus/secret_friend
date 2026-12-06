FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY secret_friend /app/secret_friend
CMD ["python", "-m", "secret_friend"]
