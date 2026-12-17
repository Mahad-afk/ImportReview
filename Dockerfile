# Runtime needs only the standard library. The test stage is built by CI.
FROM python:3.13-slim AS validation
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY importreview.py demo.py evaluate.py ./
COPY tests ./tests
COPY examples ./examples
RUN python -m unittest discover -s tests -v && python demo.py >/dev/null && python evaluate.py >/dev/null

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=validation /app/importreview.py ./importreview.py
USER 10001:10001
ENTRYPOINT ["python", "/app/importreview.py"]
