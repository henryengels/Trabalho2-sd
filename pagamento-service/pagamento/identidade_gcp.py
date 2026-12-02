"""Credenciais dos canais gRPC quando os microsserviços rodam no Cloud Run.

No Cloud Run cada serviço atende em https://<nome>-<id>.run.app, com TLS terminado
pelo Google. Os serviços gRPC internos (conta-service e pagamento-service) só aceitam
chamadas autenticadas pelo IAM: quem chama envia, no cabeçalho "authorization", um
token de identidade da própria conta de serviço, emitido para o endereço do serviço
de destino. O Cloud Run confere o token e o papel "Cloud Run Invoker" antes de
entregar a chamada ao contêiner.

O token vem do servidor de metadados, que existe em todo contêiner do Cloud Run.
Nenhuma chave de conta de serviço é guardada na imagem ou em variáveis de ambiente.
"""

import base64
import json
import threading
import time
import urllib.parse
import urllib.request

import grpc

_URL_METADADOS = (
    "http://metadata.google.internal/computeMetadata/v1/"
    "instance/service-accounts/default/identity?audience="
)
# O token vale cerca de 1 hora; é trocado quando faltam menos de 5 minutos.
_FOLGA_SEGUNDOS = 300


class TokenDeIdentidade(grpc.AuthMetadataPlugin):
    """Acrescenta "authorization: Bearer <token>" a cada chamada do canal."""

    def __init__(self, audiencia: str):
        # A audiência é o endereço https do serviço chamado; o Cloud Run recusa tokens
        # emitidos para outro destino.
        self._audiencia = audiencia
        self._trava = threading.Lock()
        self._token = ""
        self._expira_em = 0.0

    def __call__(self, _contexto, callback) -> None:
        try:
            callback((("authorization", f"Bearer {self._obter()}"),), None)
        except Exception as erro:  # sem token, a chamada falha em vez de seguir anônima
            callback(None, erro)

    def _obter(self) -> str:
        with self._trava:
            if time.time() >= self._expira_em - _FOLGA_SEGUNDOS:
                endereco = _URL_METADADOS + urllib.parse.quote(self._audiencia, safe="")
                pedido = urllib.request.Request(endereco, headers={"Metadata-Flavor": "Google"})
                with urllib.request.urlopen(pedido, timeout=5) as resposta:
                    self._token = resposta.read().decode("ascii").strip()
                self._expira_em = _expiracao(self._token)
            return self._token


def _expiracao(token: str) -> float:
    """Lê o campo "exp" do JWT (segundos desde 1970). A assinatura é conferida pelo Cloud Run."""
    corpo = token.split(".")[1]
    corpo += "=" * (-len(corpo) % 4)
    return float(json.loads(base64.urlsafe_b64decode(corpo))["exp"])


def credenciais_do_canal(host: str, autenticar_iam: bool) -> grpc.ChannelCredentials:
    """TLS com as autoridades certificadoras públicas e, se pedido, o token de identidade."""
    tls = grpc.ssl_channel_credentials()
    if not autenticar_iam:
        return tls
    token = grpc.metadata_call_credentials(TokenDeIdentidade(f"https://{host}"))
    return grpc.composite_channel_credentials(tls, token)
