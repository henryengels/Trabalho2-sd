"""Canais e stubs gRPC usados pelo gateway para falar com os microsserviços.

Os canais são assíncronos (grpc.aio): enquanto espera a resposta de um serviço,
o gateway continua atendendo outras requisições HTTP.
"""

import json

import grpc
from fastapi import Request

import conta_pb2_grpc
import pagamento_pb2_grpc

from .config import Configuracoes
from .identidade_gcp import credenciais_do_canal

# Novas tentativas automáticas do próprio gRPC, só para chamadas de leitura: repetir uma
# consulta não muda nada nos bancos. Quando o serviço responde UNAVAILABLE (instância
# reiniciando, conexão recusada), a chamada é refeita até 4 vezes, com esperas de 0,3 s,
# 0,6 s e 1,2 s. Depósito e transferência ficam de fora: cada chamada ao
# pagamento-service registra uma transação nova, então repeti-las aqui duplicaria o
# registro. A repetição segura delas acontece entre o pagamento-service e o
# conta-service, protegida pela chave de idempotência.
_LEITURAS = [
    {"service": "conta.ContaService", "method": "ConsultarSaldo"},
    {"service": "conta.ContaService", "method": "Autenticar"},
    {"service": "pagamento.PagamentoService", "method": "ListarTransacoes"},
    {"service": "pagamento.PagamentoService", "method": "ConsultarTransacao"},
]
_CONFIG_DE_SERVICO = json.dumps({
    "methodConfig": [{
        "name": _LEITURAS,
        "retryPolicy": {
            "maxAttempts": 4,
            "initialBackoff": "0.3s",
            "maxBackoff": "2s",
            "backoffMultiplier": 2,
            "retryableStatusCodes": ["UNAVAILABLE"],
        },
    }],
})
_OPCOES_DO_CANAL = [
    ("grpc.enable_retries", 1),
    ("grpc.service_config", _CONFIG_DE_SERVICO),
]


def _abrir_canal(host: str, porta: int, config: Configuracoes) -> grpc.aio.Channel:
    destino = f"{host}:{porta}"
    if config.grpc_tls:
        # Cloud Run: TLS na porta 443 e, se configurado, token de identidade do IAM.
        credenciais = credenciais_do_canal(host, config.grpc_autenticacao_iam)
        return grpc.aio.secure_channel(destino, credenciais, options=_OPCOES_DO_CANAL)
    # Docker Compose: rede interna, sem TLS.
    return grpc.aio.insecure_channel(destino, options=_OPCOES_DO_CANAL)


class ClientesGrpc:
    def __init__(self, config: Configuracoes):
        # Cada canal mantém uma conexão HTTP/2 reaproveitada por todas as chamadas.
        self._canal_contas = _abrir_canal(config.contas_host, config.contas_porta, config)
        self._canal_pagamentos = _abrir_canal(config.pagamentos_host, config.pagamentos_porta, config)

        # conta-service (Java) e pagamento-service (Python).
        self.contas = conta_pb2_grpc.ContaServiceStub(self._canal_contas)
        self.pagamentos = pagamento_pb2_grpc.PagamentoServiceStub(self._canal_pagamentos)
        self.timeout = config.grpc_timeout_segundos

    async def fechar(self) -> None:
        await self._canal_contas.close()
        await self._canal_pagamentos.close()


def obter_clientes(request: Request) -> ClientesGrpc:
    """Dependência do FastAPI: devolve os clientes abertos na inicialização."""
    return request.app.state.grpc
