FROM registry.bstein.dev/bstein/ariadne-base:py312

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY ariadne /app/ariadne

EXPOSE 8080

CMD ["uvicorn", "ariadne.app:app", "--host", "0.0.0.0", "--port", "8080"]
