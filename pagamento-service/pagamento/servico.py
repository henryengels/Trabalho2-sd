"""Implementação do PagamentoService definido em proto/pagamento.proto."""

import dataclasses
import functools
import uuid
from datetime import datetime, timedelta, timezone

import grpc
import psycopg
from google.protobuf.timestamp_pb2 import Timestamp
from psycopg import errors

import pagamento_pb2
import pagamento_pb2_grpc

from .cliente_contas import ClienteContasGrpc
from .repositorio import TransacaoRegistrada, TransacaoRepositorio

LIMITE_PADRAO = 20
LIMITE_MAXIMO = 100

# Erros do conta-service depois dos quais não se sabe se a operação foi gravada: a
# chamada pode ter sido efetivada e só a resposta não ter chegado. Nesses casos a
# transação fica PENDENTE até a conciliação. Os demais códigos (ex.: ABORTED,
# INVALID_ARGUMENT) só são devolvidos quando nada foi gravado, e viram FALHA na hora.
DESFECHO_DESCONHECIDO = (
    grpc.StatusCode.UNAVAILABLE,
    grpc.StatusCode.DEADLINE_EXCEEDED,
    grpc.StatusCode.CANCELLED,
    grpc.StatusCode.INTERNAL,
    grpc.StatusCode.UNKNOWN,
)


def _tratar_erro_banco(metodo):
    """Converte falhas do PostgreSQL em status gRPC.

    O detalhe do erro fica só no log do servidor; o chamador recebe uma mensagem genérica.
    """

    @functools.wraps(metodo)
    def envolvido(self, request, context):
        try:
            return metodo(self, request, context)
        except (errors.LockNotAvailable, errors.QueryCanceled) as erro:
            # lock_timeout ou statement_timeout: o banco desfez o comando e nada foi gravado.
            print(f"Operação abortada por tempo no banco: {erro}")
            context.abort(grpc.StatusCode.ABORTED, "Banco de pagamentos ocupado; tente novamente.")
        except psycopg.Error as erro:
            print(f"Erro no banco de dados: {erro}")
            context.abort(grpc.StatusCode.INTERNAL, "Erro ao acessar o banco de dados.")

    return envolvido


class PagamentoServiceImpl(pagamento_pb2_grpc.PagamentoServiceServicer):
    """Recebe as solicitações do api-gateway, registra cada transação e delega a
    validação e a movimentação dos saldos ao conta-service (Java)."""

    def __init__(self, repositorio: TransacaoRepositorio, contas: ClienteContasGrpc,
                 conciliacao_segundos: float = 30.0):
        self._repositorio = repositorio
        self._contas = contas
        self._idade_para_conciliar = timedelta(seconds=conciliacao_segundos)

    @_tratar_erro_banco
    def ProcessarTransacao(self, request, context):
        origem, destino, valor = request.conta_origem, request.conta_destino, request.valor_centavos
        _validar_entrada(context, valor, origem, destino)

        # A requisição já chega desserializada como uma mensagem Protobuf.
        transacao_id = self._repositorio.registrar("TRANSFERENCIA", origem, destino, valor)
        print(f"Transação {transacao_id} recebida: origem={origem}, destino={destino}, "
              f"valor={_formatar_reais(valor)}")

        # O serviço de contas (Java) valida saldo e contas e efetiva o débito/crédito.
        # O id da transação é a chave de idempotência: se a chamada for repetida, o
        # conta-service reconhece a operação e não move o dinheiro duas vezes.
        try:
            resultado = self._contas.transferir(str(transacao_id), origem, destino, valor, context.time_remaining)
        except grpc.RpcError as erro:
            self._registrar_falha(transacao_id, erro, context)

        status = "APROVADA" if resultado.aprovada else "RECUSADA"
        self._repositorio.atualizar_status(transacao_id, status, resultado.mensagem)
        print(f"Transação {transacao_id} {status}: {resultado.mensagem}")

        return pagamento_pb2.ProcessarTransacaoResponse(
            transacao_id=str(transacao_id),
            status=status,
            mensagem=resultado.mensagem,
            saldo_origem_centavos=resultado.saldo_origem_centavos,
        )

    @_tratar_erro_banco
    def RealizarDeposito(self, request, context):
        conta, valor = request.conta, request.valor_centavos
        _validar_entrada(context, valor, conta)

        transacao_id = self._repositorio.registrar("DEPOSITO", None, conta, valor)
        print(f"Depósito {transacao_id} recebido: conta={conta}, valor={_formatar_reais(valor)}")

        try:
            resultado = self._contas.depositar(str(transacao_id), conta, valor, context.time_remaining)
        except grpc.RpcError as erro:
            self._registrar_falha(transacao_id, erro, context)

        status = "APROVADA" if resultado.aprovada else "RECUSADA"
        self._repositorio.atualizar_status(transacao_id, status, resultado.mensagem)
        print(f"Depósito {transacao_id} {status}: {resultado.mensagem}")

        return pagamento_pb2.ProcessarTransacaoResponse(
            transacao_id=str(transacao_id),
            status=status,
            mensagem=resultado.mensagem,
            saldo_origem_centavos=resultado.saldo_centavos,
        )

    @_tratar_erro_banco
    def ListarTransacoes(self, request, context):
        if not request.conta:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Conta é obrigatória.")
        # limite = 0 significa "não informado" (valor padrão de int32 no proto3).
        limite = request.limite or LIMITE_PADRAO
        limite = max(1, min(limite, LIMITE_MAXIMO))

        transacoes = self._conciliar(self._repositorio.listar(request.conta, limite))
        transacoes = [t for t in transacoes if _visivel_para(t, request.conta)]
        print(f"Extrato consultado: conta={request.conta}, itens={len(transacoes)}")
        return pagamento_pb2.ListarTransacoesResponse(transacoes=[_para_mensagem(t) for t in transacoes])

    @_tratar_erro_banco
    def ConsultarTransacao(self, request, context):
        if not request.conta:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Conta é obrigatória.")
        try:
            transacao_id = uuid.UUID(request.id)
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Identificador de transação inválido.")

        transacao = self._repositorio.buscar(transacao_id, request.conta)
        if transacao is None:
            # A mesma resposta para id inexistente e para transação de outra conta: não revela
            # a terceiros que o identificador existe.
            context.abort(grpc.StatusCode.NOT_FOUND, "Transação não encontrada.")
        transacao = self._conciliar([transacao])[0]
        if not _visivel_para(transacao, request.conta):
            context.abort(grpc.StatusCode.NOT_FOUND, "Transação não encontrada.")
        print(f"Transação consultada: id={transacao_id}, conta={request.conta}")
        return _para_mensagem(transacao)

    def _conciliar(self, transacoes: list[TransacaoRegistrada]) -> list[TransacaoRegistrada]:
        """Define o desfecho das transações que ficaram PENDENTE sem resposta.

        Para cada uma, pergunta ao conta-service se a chave de idempotência (o id da
        transação) está gravada: se estiver, o dinheiro foi movido e ela vira APROVADA;
        se não, nada foi movido e ela vira FALHA. Assim o histórico nunca diverge dos
        saldos, mesmo que o conta-service tenha caído logo depois de gravar.

        Roda dentro das leituras (extrato e comprovante) em vez de numa thread de fundo
        porque, no Cloud Run, o contêiner só tem CPU garantida enquanto atende uma
        requisição. Só são conferidas transações mais antigas que o prazo máximo de uma
        operação, para nunca decidir sobre uma chamada ainda em andamento.
        """
        limite = datetime.now(timezone.utc) - self._idade_para_conciliar
        resultado = list(transacoes)
        for indice, transacao in enumerate(resultado):
            if transacao.status != "PENDENTE" or transacao.criada_em > limite:
                continue
            try:
                resposta = self._contas.consultar_movimentacao(str(transacao.id))
            except grpc.RpcError as erro:
                # conta-service ainda fora do ar: continuam PENDENTE; fica para a próxima leitura.
                print(f"Conciliação adiada: serviço de contas respondeu {erro.code().name}.")
                break
            if resposta.efetivada:
                status, mensagem = "APROVADA", "Efetivada; confirmada na conciliação com o serviço de contas."
            else:
                status, mensagem = "FALHA", "Não efetivada; conferida na conciliação com o serviço de contas."
            self._repositorio.concluir_pendente(transacao.id, status, mensagem)
            print(f"Conciliação: transação {transacao.id} {status}.")
            resultado[indice] = dataclasses.replace(transacao, status=status, mensagem=mensagem)
        return resultado

    def _registrar_falha(self, transacao_id, erro: grpc.RpcError, context) -> None:
        """Registra o erro do conta-service e repassa ao chamador o status gRPC recebido.

        Chega aqui quando o conta-service devolveu um erro ou quando as novas tentativas
        (feitas pelo ClienteContasGrpc com a mesma chave de idempotência) se esgotaram
        sem resposta. Se o desfecho é desconhecido, a transação continua PENDENTE e é
        resolvida depois por _conciliar; marcar FALHA aqui poderia contradizer um
        dinheiro que já foi movido.
        """
        if erro.code() in DESFECHO_DESCONHECIDO:
            status = "PENDENTE"
            mensagem = "Sem confirmação do serviço de contas; o resultado será conferido automaticamente."
        else:
            status = "FALHA"
            mensagem = erro.details() or "Falha ao chamar o serviço de contas."
        self._repositorio.atualizar_status(transacao_id, status, mensagem)
        print(f"Transação {transacao_id} {status}: {erro.code().name} - {erro.details()}")
        # abort() lança uma exceção e encerra o RPC com o mesmo código (ex.: UNAVAILABLE).
        context.abort(erro.code(), mensagem)


def _validar_entrada(context, valor: int, *contas: str) -> None:
    """Defesa em profundidade: o gateway já valida, mas o serviço não confia nisso."""
    if any(not conta for conta in contas):
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Conta é obrigatória.")
    if valor <= 0:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Valor deve ser maior que zero.")


def _visivel_para(transacao: TransacaoRegistrada, conta: str) -> bool:
    """Quem recebe uma transferência só a vê depois de aprovada.

    Recusas e falhas interessam a quem tentou enviar; para o destinatário, nada
    aconteceu na conta dele. Depósitos (sem origem) são sempre do próprio dono.
    """
    iniciada_pela_conta = transacao.conta_origem in (None, "", conta)
    return iniciada_pela_conta or transacao.status == "APROVADA"


def _para_mensagem(transacao: TransacaoRegistrada) -> pagamento_pb2.Transacao:
    # Timestamp do Protobuf: segundos e nanossegundos desde 1970 (UTC).
    criada_em = Timestamp(
        seconds=int(transacao.criada_em.timestamp()),
        nanos=transacao.criada_em.microsecond * 1000,
    )
    return pagamento_pb2.Transacao(
        id=str(transacao.id),
        tipo=transacao.tipo,
        conta_origem=transacao.conta_origem or "",
        conta_destino=transacao.conta_destino,
        valor_centavos=transacao.valor_centavos,
        status=transacao.status,
        mensagem=transacao.mensagem,
        criada_em=criada_em,
    )


def _formatar_reais(centavos: int) -> str:
    return f"R$ {centavos // 100},{abs(centavos % 100):02d}"
