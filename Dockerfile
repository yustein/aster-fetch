FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN groupadd --gid 10001 aster && useradd --uid 10001 --gid aster --create-home aster
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install .
USER aster
ENTRYPOINT ["aster-search"]
CMD ["serve"]
