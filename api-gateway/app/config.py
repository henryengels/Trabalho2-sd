"""Configuração do gateway.

Os valores vêm de variáveis de ambiente: no Docker Compose, o docker-compose.yml as
preenche a partir do .env; no Cloud Run, são definidas no serviço (o JWT_SEGREDO vem
do Secret Manager). Nenhum segredo fica no código: sem JWT_SEGREDO válido, o gateway
não inicia.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    # Fora do Docker, lê o .env da raiz do repositório (ou da pasta atual).
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    # Chave HMAC que assina os tokens. Com menos de 32 caracteres, o gateway recusa iniciar.
    jwt_segredo: str = Field(min_length=32)
    jwt_algoritmo: str = "HS256"
    jwt_expiracao_minutos: int = Field(default=30, ge=1, le=1440)

    # Origens autorizadas a chamar a API pelo navegador, separadas por vírgula.
    # Exemplo: https://localhost,https://34.123.45.67
    cors_origens: str = "https://localhost"

    # Endereços dos microsserviços gRPC. No Docker Compose são os nomes dos serviços na
    # rede interna; no Cloud Run, o host <servico>-<id>.run.app e a porta 443.
    contas_host: str = "localhost"
    contas_porta: int = 9091
    pagamentos_host: str = "localhost"
    pagamentos_porta: int = 9090
    # Cloud Run: os canais usam TLS e enviam um token de identidade do IAM, exigido
    # pelos serviços gRPC (ver identidade_gcp.py). No Docker Compose ficam desligados.
    grpc_tls: bool = False
    grpc_autenticacao_iam: bool = False
    # Prazo de cada chamada gRPC. O pagamento-service recebe esse prazo e distribui nele
    # as tentativas de chamada ao conta-service (até 4, de no máximo 3 s cada), parando
    # antes do fim para que o gateway receba a resposta em vez de desistir antes.
    grpc_timeout_segundos: float = 10.0

    # Swagger UI em /api/docs.
    docs_habilitada: bool = True

    @property
    def lista_cors(self) -> list[str]:
        return [origem.strip() for origem in self.cors_origens.split(",") if origem.strip()]


@lru_cache
def obter_configuracoes() -> Configuracoes:
    return Configuracoes()
