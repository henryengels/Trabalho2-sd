# syntax=docker/dockerfile:1
# Imagem do api-gateway (Python 3.12 + FastAPI). Contexto de build: raiz do
# repositório, porque os stubs gRPC são gerados a partir dos .proto em proto/.

# Estágio 1: instala as dependências num ambiente virtual e gera os stubs gRPC.
# O compilador de Protobuf (grpcio-tools) fica só neste estágio.
FROM python:3.12-slim AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
COPY api-gateway/requirements.txt api-gateway/requirements-build.txt /tmp/
RUN /opt/venv/bin/pip install -r /tmp/requirements.txt \
 && pip install --target /ferramentas -r /tmp/requirements-build.txt

# Gera conta_pb2*.py e pagamento_pb2*.py: os mesmos contratos usados pelo Java.
COPY proto /proto
RUN mkdir /gerado && PYTHONPATH=/ferramentas python -m grpc_tools.protoc -I /proto \
      --python_out=/gerado --grpc_python_out=/gerado \
      /proto/conta.proto /proto/pagamento.proto

# Estágio 2: só o interpretador, as dependências de execução, os stubs e o código.
FROM python:3.12-slim
# Logs aparecem imediatamente (docker compose logs, Cloud Logging) e nenhum .pyc é gravado.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH

RUN useradd --system --no-create-home fintech
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --from=build /gerado gerado
COPY api-gateway/app app

USER fintech
EXPOSE 8000
# --proxy-headers: usa X-Forwarded-For/Proto enviados pelo proxy da frente (nginx no
# Docker Compose, Google Front End no Cloud Run): IP real do cliente e esquema https.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
