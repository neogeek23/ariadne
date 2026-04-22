FROM registry.bstein.dev/bstein/ariadne-base:py312

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --chown=ariadne:ariadne ariadne /app/ariadne

EXPOSE 8080

USER ariadne
CMD ["uvicorn", "ariadne.app:app", "--host", "0.0.0.0", "--port", "8080"]
