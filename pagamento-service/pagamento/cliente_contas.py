"""Cliente gRPC interno usado pelo serviço de pagamentos para falar com o
serviço de contas.

O conta-service é escrito em Java; aqui só existe o stub Python gerado a partir
do mesmo conta.proto. As mensagens viajam em Protobuf binário, então a linguagem
de cada lado não importa.
"""

import time
from collections.abc import Callable

import grpc

import conta_pb2
import conta_pb2_grpc

from .identidade_gcp import credenciais_do_canal

# Cada operação é tentada até 4 vezes. Como toda chamada leva a chave de idempotência,
# repetir é seguro: se a tentativa anterior chegou a ser efetivada e só a resposta se
# perdeu, o conta-service reconhece a chave e devolve o resultado já gravado.
TENTATIVAS = 4
# Tempo máximo de espera por resposta em cada tentativa. Sem prazo, uma chamada a um
# serviço travado prenderia a thread do servidor indefinidamente.
TIMEOUT_TENTATIVA_SEGUNDOS = 3.0
# Espera antes da 2ª tentativa; dobra a cada nova tentativa (0,5 s, 1 s, 2 s). O total
# cobre uma queda curta do conta-service, como a troca ou o reinício de uma instância.
ESPERA_INICIAL_SEGUNDOS = 0.5
# Folga para o pagamento-service ainda gravar o resultado e responder ao gateway
# antes de o prazo da chamada original acabar.
MARGEM_SEGUNDOS = 0.5
# Prazo da consulta de conciliação. É curto porque ela roda dentro de uma leitura do
# extrato: se o conta-service não responder, a transação continua PENDENTE e a
# conferência fica para a próxima leitura.
TIMEOUT_CONCILIACAO_SEGUNDOS = 2.0
# Só falhas de comunicação são repetidas: nelas não se sabe se o conta-service recebeu
# ou concluiu a operação. Erros de negócio ou de validação teriam a mesma resposta.
CODIGOS_REPETIVEIS = (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED)


class ClienteContasGrpc:
    def __init__(self, host: str, porta: int, tls: bool = False, autenticar_iam: bool = False):
        # O canal mantém a conexão HTTP/2 com o conta-service e é reaproveitado
        # por todas as chamadas.
        if tls:
            # Cloud Run: TLS na porta 443 e, se configurado, token de identidade do IAM.
            self._canal = grpc.secure_channel(f"{host}:{porta}", credenciais_do_canal(host, autenticar_iam))
        else:
            # Docker Compose: rede interna, sem TLS.
            self._canal = grpc.insecure_channel(f"{host}:{porta}")
        self._stub = conta_pb2_grpc.ContaServiceStub(self._canal)

    def transferir(
        self,
        chave: str,
        origem: str,
        destino: str,
        valor_centavos: int,
        tempo_restante: Callable[[], float | None],
    ) -> conta_pb2.TransferirResponse:
        request = conta_pb2.TransferirRequest(
            conta_origem=origem,
            conta_destino=destino,
            valor_centavos=valor_centavos,
            chave_idempotencia=chave,
        )
        return self._chamar(self._stub.Transferir, request, chave, tempo_restante)

    def depositar(
        self,
        chave: str,
        conta: str,
        valor_centavos: int,
        tempo_restante: Callable[[], float | None],
    ) -> conta_pb2.DepositarResponse:
        request = conta_pb2.DepositarRequest(conta=conta, valor_centavos=valor_centavos, chave_idempotencia=chave)
        return self._chamar(self._stub.Depositar, request, chave, tempo_restante)

    def consultar_movimentacao(self, chave: str) -> conta_pb2.ConsultarMovimentacaoResponse:
        """Pergunta ao conta-service se a operação com esta chave foi efetivada (conciliação)."""
        request = conta_pb2.ConsultarMovimentacaoRequest(chave_idempotencia=chave)
        return self._stub.ConsultarMovimentacao(request, timeout=TIMEOUT_CONCILIACAO_SEGUNDOS)

    def _chamar(self, metodo, request, chave: str, tempo_restante: Callable[[], float | None]):
        """Chama o conta-service, repetindo a mesma requisição quando não há resposta.

        tempo_restante informa quantos segundos faltam para o prazo de quem chamou o
        pagamento-service (None se não houver prazo). As tentativas param quando esse
        tempo acaba, para que o resultado ainda possa ser gravado e devolvido.
        """
        espera = ESPERA_INICIAL_SEGUNDOS
        for tentativa in range(1, TENTATIVAS + 1):
            try:
                return metodo(request, timeout=_prazo_da_tentativa(tempo_restante()))
            except grpc.RpcError as erro:
                if erro.code() not in CODIGOS_REPETIVEIS or tentativa == TENTATIVAS:
                    raise
                restante = tempo_restante()
                if restante is not None and restante - espera <= MARGEM_SEGUNDOS:
                    raise
                print(f"Operação {chave}: tentativa {tentativa}/{TENTATIVAS} sem resposta do serviço de contas "
                      f"({erro.code().name}); repetindo em {espera:.1f} s com a mesma chave de idempotência.")
                time.sleep(espera)
                espera *= 2

    def fechar(self) -> None:
        self._canal.close()


def _prazo_da_tentativa(restante: float | None) -> float:
    if restante is None:
        return TIMEOUT_TENTATIVA_SEGUNDOS
    # Nunca espera além do prazo de quem chamou (menos a margem), nem menos que 0,1 s.
    return max(0.1, min(TIMEOUT_TENTATIVA_SEGUNDOS, restante - MARGEM_SEGUNDOS))
