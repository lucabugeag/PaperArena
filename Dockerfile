FROM python:3.13-slim AS build
WORKDIR /build
COPY LICENSE README.md pyproject.toml ./
COPY paperarena ./paperarena
RUN pip install --no-cache-dir .
WORKDIR /tmp
RUN paperarena demo --historical --out /tmp/sample && paperarena verify /tmp/sample

FROM python:3.13-slim
COPY --from=build /tmp/sample/dashboard.html /site/index.html
USER 65534:65534
EXPOSE 8080
CMD ["python", "-m", "http.server", "8080", "--directory", "/site"]
