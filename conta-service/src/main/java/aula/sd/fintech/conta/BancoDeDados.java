package aula.sd.fintech.conta;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;

import javax.sql.DataSource;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;

// Abre o pool de conexões com o PostgreSQL e prepara as tabelas do serviço.
public final class BancoDeDados {

    private BancoDeDados() {
    }

    public static HikariDataSource conectar(String url, String usuario, String senha, int conexoesMaximas) {
        HikariConfig config = new HikariConfig();
        config.setPoolName("conta-service");
        config.setJdbcUrl(url);
        config.setUsername(usuario);
        config.setPassword(senha);
        // Máximo de conexões abertas por instância do serviço (variável DB_POOL_MAX).
        config.setMaximumPoolSize(conexoesMaximas);
        // Limites de cada conexão: no máximo 2 s esperando um lock (ex.: conta bloqueada por
        // outra transferência) e 5 s por comando. Sem eles o PostgreSQL espera para sempre,
        // e uma consulta travada prenderia uma thread gRPC e uma conexão do pool.
        config.setConnectionInitSql("SET lock_timeout = '2s'; SET statement_timeout = '5s'");
        // Em contêineres, o banco pode demorar alguns segundos para aceitar conexões. O pool insiste por até 60 s antes de desistir.
        config.setInitializationFailTimeout(60_000);
        return new HikariDataSource(config);
    }

    // Executa o schema.sql empacotado no jar. Como ele usa IF NOT EXISTS, pode rodar
    // a cada inicialização sem apagar dados.
    public static void criarTabelas(DataSource banco) throws IOException, SQLException {
        String sql;
        try (InputStream entrada = BancoDeDados.class.getResourceAsStream("/schema.sql")) {
            if (entrada == null) {
                throw new IOException("schema.sql não encontrado no classpath.");
            }
            sql = new String(entrada.readAllBytes(), StandardCharsets.UTF_8);
        }
        try (Connection conexao = banco.getConnection(); Statement comando = conexao.createStatement()) {
            comando.execute(sql);
        }
    }
}
