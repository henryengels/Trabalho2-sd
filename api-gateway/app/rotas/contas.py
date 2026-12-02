"""Consulta de saldo e extrato da conta autenticada."""

import asyncio
import logging

import grpc
from fastapi import APIRouter, Depends, HTTPException, Query

import conta_pb2
import pagamento_pb2

from ..clientes_grpc import ClientesGrpc, obter_clientes
from ..esquemas import ContaSaida, ErroSaida, ExtratoSaida, TransacaoSaida
from ..seguranca import Usuario, usuario_atual

router = APIRouter(prefix="/api/contas", tags=["Contas"])
log = logging.getLogger("api-gateway")

# Códigos gRPC que indicam serviço fora do ar ou sem resposta no prazo.
_SEM_RESPOSTA = (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED)


def _conta_saida(resposta: conta_pb2.ConsultarSaldoResponse) -> ContaSaida:
    if not resposta.existe:
        raise HTTPException(status_code=404, detail=resposta.mensagem)
    return ContaSaida(conta=resposta.conta, titular=resposta.titular, saldo_centavos=resposta.saldo_centavos)


@router.get(
    "/me",
    response_model=ContaSaida,
    responses={401: {"model": ErroSaida}},
    summary="Saldo da conta do usuário autenticado",
)
async def minha_conta(
    usuario: Usuario = Depends(usuario_atual),
    clientes: ClientesGrpc = Depends(obter_clientes),
):
    resposta = await clientes.contas.ConsultarSaldo(
        conta_pb2.ConsultarSaldoRequest(conta=usuario.conta),
        timeout=clientes.timeout,
    )
    return _conta_saida(resposta)


@router.get(
    "/me/extrato",
    response_model=ExtratoSaida,
    responses={
        400: {"model": ErroSaida},
        401: {"model": ErroSaida},
        503: {"model": ErroSaida, "description": "conta-service indisponível"},
    },
    summary="Saldo (conta-service) e últimas transações (pagamento-service)",
)
async def extrato(
    limite: int = Query(default=20, ge=1, le=100),
    usuario: Usuario = Depends(usuario_atual),
    clientes: ClientesGrpc = Depends(obter_clientes),
):
    # Orquestração no gateway: as duas consultas vão para serviços diferentes (Java e
    # Python) ao mesmo tempo, e as respostas são combinadas num único JSON.
    # return_exceptions=True: a falha de um serviço não cancela a consulta ao outro.
    saldo, lista = await asyncio.gather(
        clientes.contas.ConsultarSaldo(
            conta_pb2.ConsultarSaldoRequest(conta=usuario.conta),
            timeout=clientes.timeout,
        ),
        clientes.pagamentos.ListarTransacoes(
            pagamento_pb2.ListarTransacoesRequest(conta=usuario.conta, limite=limite),
            timeout=clientes.timeout,
        ),
        return_exceptions=True,
    )
    # Sem o saldo não há o que mostrar: o erro segue para o tratador (503, 404...).
    if isinstance(saldo, BaseException):
        raise saldo

    # Degradação: se só o pagamento-service estiver fora do ar (depois das novas
    # tentativas do canal), o saldo é devolvido com a lista vazia e um aviso, em vez
    # de a tela inteira falhar por causa do histórico.
    if isinstance(lista, grpc.aio.AioRpcError) and lista.code() in _SEM_RESPOSTA:
        log.warning("Extrato de %s sem histórico: pagamento-service respondeu %s", usuario.conta, lista.code().name)
        return ExtratoSaida(conta=_conta_saida(saldo), transacoes=[], historico_disponivel=False)
    if isinstance(lista, BaseException):
        raise lista

    transacoes = [TransacaoSaida.de_protobuf(t) for t in lista.transacoes]
    return ExtratoSaida(conta=_conta_saida(saldo), transacoes=transacoes)
