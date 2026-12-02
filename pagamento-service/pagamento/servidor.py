"""Inicializa o servidor gRPC do serviço de pagamentos.

Executar com: python -m pagamento.servidor
"""

import signal
from concurrent import futures

import grpc
from psycopg_pool import ConnectionPool

import pagamento_pb2_grpc

from . import config as configuracao
from .cliente_contas import ClienteContasGrpc
from .repositorio import TransacaoRepositorio
from .servico import PagamentoServiceImpl


class RespostaIndisponivel(grpc.ServerInterceptor):
    """Simula a queda do serviço: toda chamada termina com UNAVAILABLE.

    Ligado pela variável SIMULAR_FALHA=indisponivel. No Cloud Run não há como parar um
    contêiner à mão; trocar a variável no painel cria uma revisão que se comporta como
    um serviço fora do ar, o que permite mostrar as novas tentativas e a degradação.
    """

    def intercept_service(self, continuation, handler_call_details):
        def recusar(_request, context):
            print(f"Falha simulada: {handler_call_details.method} respondeu UNAVAILABLE.")
            context.abort(grpc.StatusCode.UNAVAILABLE, "Serviço de pagamentos indisponível (falha simulada).")

        return grpc.unary_unary_rpc_method_handler(recusar)


def main() -> None:
    config = configuracao.carregar()

    # Pool de conexões com o PostgreSQL. Em contêineres, o banco pode demorar a aceitar
    # conexões; open(wait=True) espera até 60 s.
    # check_connection testa cada conexão antes de entregá-la: se o servidor reiniciou
    # (manutenção do Cloud SQL, por exemplo), a conexão morta é trocada por uma nova em
    # vez de causar erro na requisição.
    pool = ConnectionPool(
        config.conninfo(),
        name="pagamento-service",
        min_size=1,
        max_size=config.db_pool_max,
        open=False,
        check=ConnectionPool.check_connection,
    )
    pool.open(wait=True, timeout=60)

    repositorio = TransacaoRepositorio(pool)
    repositorio.criar_tabelas()
    print(f"Conectado ao banco {config.db_host}:{config.db_porta}/{config.db_nome} (schema pagamento pronto)")

    contas = ClienteContasGrpc(
        config.contas_host, config.contas_porta, config.contas_tls, config.contas_autenticacao_iam)

    interceptadores = []
    if config.simular_falha == "indisponivel":
        print("ATENÇÃO: SIMULAR_FALHA=indisponivel; todas as chamadas responderão UNAVAILABLE.")
        interceptadores.append(RespostaIndisponivel())

    # Cada chamada gRPC é atendida por uma thread do pool.
    servidor = grpc.server(futures.ThreadPoolExecutor(max_workers=10), interceptors=interceptadores)
    pagamento_pb2_grpc.add_PagamentoServiceServicer_to_server(
        PagamentoServiceImpl(repositorio, contas, config.conciliacao_segundos), servidor)
    servidor.add_insecure_port(f"0.0.0.0:{config.porta}")
    servidor.start()

    print(f"Servidor de pagamentos gRPC ouvindo na porta {config.porta} "
          f"(serviço de contas em {config.contas_host}:{config.contas_porta})")

    # "docker compose stop" e o Cloud Run (ao desligar uma instância) enviam SIGTERM:
    # termina as chamadas em andamento (até 5 s).
    def encerrar(_sinal, _quadro):
        print("Encerrando o servidor de pagamentos...")
        servidor.stop(grace=5)

    signal.signal(signal.SIGTERM, encerrar)
    signal.signal(signal.SIGINT, encerrar)

    # Mantém o processo ativo enquanto o servidor espera novas chamadas.
    servidor.wait_for_termination()
    contas.fechar()
    pool.close()


if __name__ == "__main__":
    main()
