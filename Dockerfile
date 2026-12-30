FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir .
COPY app ./app
COPY config.json ./config.json
RUN useradd --create-home --uid 10001 botuser
USER botuser
CMD ["python", "-m", "app"]

FROM runtime AS test
USER root
COPY tests ./tests
RUN pip install --no-cache-dir '.[test]'
USER botuser
CMD ["pytest", "-q", "-p", "no:cacheprovider"]

# Render builds the last stage by default. Keep its default command on the bot;
# Compose selects the test stage explicitly for the test service.
FROM runtime AS bot
CMD ["python", "-m", "app"]
