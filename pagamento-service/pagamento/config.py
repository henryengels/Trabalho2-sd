"""Configuração do serviço lida de variáveis de ambiente.

No Docker Compose os valores vêm do docker-compose.yml (que lê o .env); no Cloud Run,
das variáveis e segredos definidos no serviço. Os padrões servem para rodar o serviço
direto na máquina.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    porta: int
    contas_host: str
    contas_porta: int
    db_host: str
    db_porta: int
    db_nome: str
    db_usuario: str
    db_senha: str
    db_pool_max: int
    contas_tls: bool
    contas_autenticacao_iam: bool
    simular_falha: str
    conciliacao_segundos: float

    def conninfo(self) -> str:
        """String de conexão no formato aceito pelo psycopg (libpq).

        db_host pode ser um nome de servidor ou, no Cloud Run, a pasta do socket Unix
        que a plataforma monta para o Cloud SQL (/cloudsql/PROJETO:REGIAO:INSTANCIA).

        options define limites para cada sessão: no máximo 2 s esperando um lock e 5 s
        por comando. Sem eles o PostgreSQL espera para sempre, e uma consulta travada
        prenderia uma thread gRPC e uma conexão do pool.
        """
        return (
            f"host={self.db_host} port={self.db_porta} dbname={self.db_nome} "
            f"user={self.db_usuario} password={self.db_senha} "
            "options='-c lock_timeout=2s -c statement_timeout=5s'"
        )


def carregar() -> Config:
    return Config(
        # PORT é a variável com que o Cloud Run informa a porta em que entrega as
        # requisições; tem prioridade. PORTA é usada no Docker Compose e fora de contêiner.
        porta=int(os.getenv("PORT") or os.getenv("PORTA") or "9090"),
        contas_host=os.getenv("CONTAS_HOST", "localhost"),
        contas_porta=int(os.getenv("CONTAS_PORTA", "9091")),
        db_host=os.getenv("DB_HOST", "localhost"),
        db_porta=int(os.getenv("DB_PORTA", "5432")),
        # O banco fintech_pagamentos é exclusivo deste serviço (database-per-service).
        db_nome=os.getenv("DB_NOME", "fintech_pagamentos"),
        db_usuario=os.getenv("DB_USUARIO", "pagamento_app"),
        db_senha=os.getenv("DB_SENHA", ""),
        # Máximo de conexões abertas com o PostgreSQL por instância do serviço.
        db_pool_max=int(os.getenv("DB_POOL_MAX", "10")),
        # Cloud Run: o canal até o conta-service usa TLS e envia um token de identidade
        # do IAM (ver identidade_gcp.py). No Docker Compose ficam desligados.
        contas_tls=_ligado("GRPC_TLS"),
        contas_autenticacao_iam=_ligado("GRPC_AUTENTICACAO_IAM"),
        # Só para demonstrar a tolerância a falhas: "indisponivel" faz o serviço
        # responder UNAVAILABLE a todas as chamadas. Vazio = funcionamento normal.
        simular_falha=os.getenv("SIMULAR_FALHA", "").strip().lower(),
        # Idade mínima de uma transação PENDENTE para ser conferida no conta-service.
        # Precisa ser maior que a duração máxima de uma operação (10 s no gateway), para
        # nunca conferir uma chamada que ainda está em andamento.
        conciliacao_segundos=float(os.getenv("CONCILIACAO_SEGUNDOS", "30")),
    )


def _ligado(nome: str) -> bool:
    return os.getenv(nome, "").strip().lower() in ("1", "true", "sim")
