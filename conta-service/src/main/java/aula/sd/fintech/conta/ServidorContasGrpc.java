package aula.sd.fintech.conta;

import com.zaxxer.hikari.HikariDataSource;
import io.grpc.Metadata;
import io.grpc.Server;
import io.grpc.ServerBuilder;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.ServerInterceptors;
import io.grpc.ServerServiceDefinition;
import io.grpc.Status;

import java.util.concurrent.TimeUnit;
import java.util.logging.Level;
import java.util.logging.Logger;

// Inicializa o servidor gRPC do serviço de contas: conecta ao PostgreSQL, garante que
// as tabelas existam e publica a implementação do ContaService.
public class ServidorContasGrpc {

    public static void main(String[] args) throws Exception {
        // Silencia os logs INFO do gRPC/Netty; só avisos e erros aparecem no console.
        Logger.getLogger("io.grpc").setLevel(Level.WARNING);

        // Configuração por variáveis de ambiente: no Docker Compose vêm do docker-compose.yml
        // (que lê o .env); no Cloud Run, das variáveis e segredos definidos no serviço. Os
        // valores padrão servem para rodar fora do Docker, na própria máquina.
        // O banco fintech_contas é exclusivo deste serviço (database-per-service).
        // PORT é a variável com que o Cloud Run informa a porta em que entrega as requisições;
        // tem prioridade. PORTA é usada no Docker Compose e fora de contêiner.
        int porta = Integer.parseInt(variavel("PORT", variavel("PORTA", "9091")));
        // No Cloud Run a URL não tem servidor: os parâmetros cloudSqlInstance e socketFactory
        // fazem o driver abrir a conexão pelo conector do Cloud SQL (TLS + autorização IAM).
        String dbUrl = variavel("DB_URL", "jdbc:postgresql://localhost:5432/fintech_contas");
        String dbUsuario = variavel("DB_USUARIO", "conta_app");
        String dbSenha = variavel("DB_SENHA", "");
        int dbPoolMax = Integer.parseInt(variavel("DB_POOL_MAX", "10"));
        // Só para demonstrar a tolerância a falhas (vazio = funcionamento normal):
        //   indisponivel    → toda chamada responde UNAVAILABLE, como um serviço fora do ar;
        //   perder-resposta → transferências e depósitos são gravados, mas a primeira
        //                     resposta de cada um é trocada por UNAVAILABLE, como se tivesse
        //                     se perdido na rede depois do commit.
        String simularFalha = variavel("SIMULAR_FALHA", "").strip().toLowerCase();

        HikariDataSource banco = BancoDeDados.conectar(dbUrl, dbUsuario, dbSenha, dbPoolMax);
        BancoDeDados.criarTabelas(banco);
        System.out.println("Conectado ao banco " + dbUrl + " (schema conta pronto)");

        // Registra o serviço que atenderá os métodos definidos no arquivo .proto.
        ServerServiceDefinition servico =
                new ContaServiceImpl(new ContaRepositorio(banco), "perder-resposta".equals(simularFalha))
                        .bindService();
        if ("indisponivel".equals(simularFalha)) {
            servico = ServerInterceptors.intercept(servico, new RespostaIndisponivel());
        }
        if (!simularFalha.isEmpty()) {
            System.out.println("ATENÇÃO: falha simulada ativa (SIMULAR_FALHA=" + simularFalha + ").");
        }
        Server servidor = ServerBuilder.forPort(porta)
                                       .addService(servico)
                                       .build()
                                       .start();

        System.out.println("Servidor de contas gRPC ouvindo na porta " + porta);

        // "docker compose stop" e o Cloud Run (ao desligar uma instância) enviam SIGTERM:
        // termina as chamadas em andamento e fecha o pool.
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            System.out.println("Encerrando o servidor de contas...");
            servidor.shutdown();
            try {
                servidor.awaitTermination(5, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            banco.close();
        }));

        // Mantém o processo ativo enquanto o servidor espera novas chamadas.
        servidor.awaitTermination();
    }

    // Simula a queda do serviço: encerra toda chamada com UNAVAILABLE antes de ela chegar
    // à implementação. No Cloud Run não há como parar um contêiner à mão; trocar a variável
    // SIMULAR_FALHA no painel cria uma revisão que se comporta como um serviço fora do ar.
    private static final class RespostaIndisponivel implements ServerInterceptor {
        @Override
        public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(ServerCall<ReqT, RespT> chamada,
                                                                     Metadata cabecalhos,
                                                                     ServerCallHandler<ReqT, RespT> proximo) {
            System.out.printf("Falha simulada: %s respondeu UNAVAILABLE.%n",
                              chamada.getMethodDescriptor().getFullMethodName());
            chamada.close(Status.UNAVAILABLE.withDescription("Serviço de contas indisponível (falha simulada)."),
                          new Metadata());
            return new ServerCall.Listener<>() {
            };
        }
    }

    private static String variavel(String nome, String padrao) {
        String valor = System.getenv(nome);
        return valor == null || valor.isBlank() ? padrao : valor;
    }
}
