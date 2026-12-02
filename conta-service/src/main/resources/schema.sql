-- Tabelas do conta-service, no banco fintech_contas. Só o usuário conta_app tem acesso
-- a esse banco; os demais serviços consultam as contas apenas pelas chamadas gRPC do
-- ContaService. Executado a cada inicialização: os comandos IF NOT EXISTS não apagam dados.
CREATE SCHEMA IF NOT EXISTS conta;

CREATE TABLE IF NOT EXISTS conta.contas (
    -- Identificador escolhido pelo cliente; também é o login.
    id             VARCHAR(30)  PRIMARY KEY,
    titular        VARCHAR(100) NOT NULL,
    -- Hash BCrypt (60 caracteres, com sal embutido). A senha em texto nunca é gravada.
    senha_hash     VARCHAR(60)  NOT NULL,
    -- Saldo em centavos. O CHECK impede saldo negativo mesmo se a validação falhar.
    saldo_centavos BIGINT       NOT NULL DEFAULT 0 CHECK (saldo_centavos >= 0),
    criada_em      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Uma linha por transferência ou depósito efetivado, gravada na mesma transação que
-- altera os saldos. A chave primária é a chave de idempotência enviada por quem chamou:
-- se a mesma operação chegar de novo (nova tentativa após uma resposta perdida), ela é
-- encontrada aqui e o dinheiro não é movido outra vez.
CREATE TABLE IF NOT EXISTS conta.movimentacoes (
    chave_idempotencia        VARCHAR(64) PRIMARY KEY,
    tipo                      VARCHAR(15) NOT NULL CHECK (tipo IN ('TRANSFERENCIA', 'DEPOSITO')),
    -- NULL em depósitos, que não têm conta de origem.
    conta_origem              VARCHAR(30),
    conta_destino             VARCHAR(30) NOT NULL,
    valor_centavos            BIGINT      NOT NULL CHECK (valor_centavos > 0),
    -- Saldo da conta de origem (transferência) ou da conta creditada (depósito) logo
    -- após a operação; é o valor devolvido quando a chamada é repetida.
    saldo_resultante_centavos BIGINT      NOT NULL,
    criada_em                 TIMESTAMPTZ NOT NULL DEFAULT now()
);
