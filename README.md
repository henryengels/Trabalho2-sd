# Fintech SD — API Gateway, microsserviços gRPC e PostgreSQL no Cloud Run

Fintech de pagamentos da disciplina de Sistemas Distribuídos. É a evolução do
[Trabalho 1](https://github.com/henryengels/Trabalho1-sd), que tinha dois serviços Java com gRPC, saldos
em memória e um cliente de terminal. Agora o sistema roda em contêineres, em serviços gerenciados do
Google Cloud (**Cloud Run** e **Cloud SQL**), sem nenhuma máquina virtual:

- **Frontend web** (HTML, CSS e JavaScript) servido por **nginx**, com HTTPS.
- **API Gateway em FastAPI**: ponto único de entrada, com autenticação **JWT**, validação **Pydantic** e
  **CORS** restrito. Ele traduz JSON em chamadas **gRPC/Protobuf**.
- **Dois microsserviços gRPC em linguagens diferentes**, falando entre si pelos mesmos contratos `.proto`:
  - `conta-service` em **Java 21**: contas, credenciais e saldos.
  - `pagamento-service` em **Python 3.12**: registro e histórico das transações.
- **PostgreSQL 18** como banco real, com um banco por microsserviço, no **Cloud SQL**.
- **Tolerância a falhas**: novas tentativas automáticas, chave de idempotência nas movimentações e
  degradação do extrato quando o serviço de pagamentos cai.

**Equipe:** Henry Engels de Aguiar, Paulo Francisco Oliveira Teles e Matheus Santana de Moura.

Repositório: <https://github.com/henryengels/Trabalho2-sd> · Aplicação: <https://frontend-k7xfuv6l6q-uc.a.run.app> · Relatório técnico: [docs/relatorio.pdf](docs/relatorio.pdf)

## Arquitetura

![Arquitetura de microsserviços](docs/arquitetura.png)

| Componente          | Tecnologia                                   | Onde roda (produção)            | Responsabilidade                                                              |
|---------------------|----------------------------------------------|---------------------------------|-------------------------------------------------------------------------------|
| `frontend`          | HTML, CSS, JavaScript, nginx 1.27            | Cloud Run, HTTPS público        | Telas de login, cadastro, saldo, depósito, transferência e extrato; cabeçalhos de segurança, rate limit e proxy de `/api` |
| `api-gateway`       | Python 3.12, FastAPI, PyJWT, grpcio (aio)    | Cloud Run, HTTPS público        | Valida, autentica, traduz JSON ↔ Protobuf e orquestra os serviços             |
| `conta-service`     | Java 21, grpc-java, JDBC, HikariCP, BCrypt   | Cloud Run, gRPC com token IAM   | Dono das contas: cadastro, login, saldo, transferência e depósito             |
| `pagamento-service` | Python 3.12, grpcio, psycopg 3               | Cloud Run, gRPC com token IAM   | Dono das transações: registra, delega ao conta-service e lista o extrato      |
| banco de dados      | PostgreSQL 18                                | Cloud SQL                       | Bancos `fintech_contas` e `fintech_pagamentos`, um por microsserviço          |

Serviços gerenciados de apoio: **Artifact Registry** (imagens Docker), **Cloud Build** (build das
imagens), **Secret Manager** (segredo JWT e senhas do banco) e **Cloud Logging** (logs dos quatro
serviços).

No Cloud Run cada serviço tem um endereço `https://<serviço>-<id>.run.app`, com certificado emitido e
renovado pelo Google. O frontend e o gateway são públicos. Os dois serviços gRPC só aceitam chamadas que
tragam um token de identidade da conta de serviço do sistema, então o navegador só alcança os
microsserviços passando pelo gateway.

Para desenvolvimento, o mesmo sistema sobe na própria máquina com Docker Compose: um nginx com
certificado autoassinado na borda, os três serviços na rede interna e o PostgreSQL 18 em contêiner
(acessível em `127.0.0.1:15432` para ferramentas como o DBeaver).

![Painel do frontend](docs/img/tela-painel.png)

### Fluxo de uma transferência

1. O frontend envia `POST /api/transacoes/transferencia` com `{"conta_destino": "bruno", "valor": 150.50}`
   e o cabeçalho `Authorization: Bearer <token>`.
2. O serviço `frontend` (nginx) encaminha a requisição ao gateway. O TLS é terminado pelo Cloud Run
   (no Docker Compose, pelo próprio nginx).
3. O middleware JWT do gateway valida assinatura, emissor e expiração. Sem token válido, responde **401**
   ali mesmo.
4. O Pydantic valida o corpo: campos obrigatórios, formato da conta, valor positivo com até 2 casas e
   nenhum campo extra. Se algo falhar, a resposta é **400**.
5. O gateway monta um `ProcessarTransacaoRequest` (Protobuf). A conta de origem vem do token, nunca do
   corpo. A mensagem segue por gRPC ao `pagamento-service` (Python).
6. O `pagamento-service` grava a transação como `PENDENTE` e chama `ContaService.Transferir` por gRPC no
   `conta-service` (Java), enviando o id da transação como **chave de idempotência**.
7. O `conta-service` abre uma transação no seu banco (`fintech_contas`). Bloqueia as duas contas (`SELECT ... FOR UPDATE`),
   valida existência e saldo, debita, credita, grava a chave em `conta.movimentacoes` e faz commit.
8. O `pagamento-service` atualiza a transação para `APROVADA` ou `RECUSADA` e responde ao gateway. Se o
   `conta-service` não responder, ele repete a chamada com a mesma chave (até 4 tentativas).
9. O gateway converte a resposta em JSON: **201 Created**, ou **400** quando a regra de negócio recusou
   (saldo insuficiente, destino inexistente).

## API REST do gateway

Documentação interativa (Swagger): `https://<host>/api/docs`.

| Método | Rota                             | Token | Chamadas gRPC                                                   | Sucesso | Erros               |
|--------|----------------------------------|-------|-----------------------------------------------------------------|---------|---------------------|
| GET    | `/api/saude`                     | não   | —                                                               | 200     |                     |
| POST   | `/api/auth/registro`             | não   | `ContaService.CriarConta`                                       | **201** | 400, 409            |
| POST   | `/api/auth/login`                | não   | `ContaService.Autenticar`, depois o gateway emite o JWT         | 200     | 400, 401            |
| GET    | `/api/contas/me`                 | sim   | `ContaService.ConsultarSaldo`                                   | 200     | 401                 |
| GET    | `/api/contas/me/extrato?limite=` | sim   | `ConsultarSaldo` (Java) e `ListarTransacoes` (Python) em paralelo | 200     | 400, 401            |
| POST   | `/api/transacoes/deposito`       | sim   | `PagamentoService.RealizarDeposito` → `ContaService.Depositar`  | **201** | 400, 401, 409, 503  |
| POST   | `/api/transacoes/transferencia`  | sim   | `PagamentoService.ProcessarTransacao` → `ContaService.Transferir` | **201** | 400, 401, 409, 503 |
| GET    | `/api/transacoes/{id}`           | sim   | `PagamentoService.ConsultarTransacao` (comprovante)             | 200     | 400, 401, 404       |

As respostas **201** trazem o cabeçalho `Location` com o endereço do recurso criado: `/api/contas/me` no
cadastro e `/api/transacoes/{id}` (o comprovante) no depósito e na transferência.

Significado dos status:

| Status                      | Quando                                                                                       |
|-----------------------------|----------------------------------------------------------------------------------------------|
| 200 OK / 201 Created        | Consulta ou login bem-sucedidos / conta, depósito ou transferência criados                   |
| 400 Bad Request             | JSON malformado, campo ausente, tipo ou formato inválido, campo desconhecido, transferência para a própria conta; ou transação recusada pela regra de negócio, como saldo insuficiente (fica registrada como `RECUSADA`) |
| 401 Unauthorized            | Token ausente, inválido ou expirado (barrado no middleware) ou login com senha errada        |
| 404 Not Found               | Transação inexistente ou de outra conta (comprovante)                                        |
| 409 Conflict                | Cadastro com conta já existente, ou conta ocupada por outra operação além de 2 s (nada é gravado; pode repetir) |
| 429 Too Many Requests       | Limite de requisições do nginx excedido                                                      |
| 503 Service Unavailable     | Um microsserviço não respondeu no prazo                                                      |

Exemplo de erro 400 de validação:

```json
{
  "detail": "Dados inválidos.",
  "erros": [
    {"campo": "valor", "mensagem": "Use no máximo 2 casas decimais."},
    {"campo": "conta_destino", "mensagem": "Campo obrigatório."}
  ]
}
```

Exemplo de erro 400 por regra de negócio (a transação recusada fica no extrato):

```json
{
  "detail": "Saldo insuficiente.",
  "transacao_id": "0b6f4c1e-5d2a-4f0e-9b56-3f1f7a2c8d10",
  "status": "RECUSADA",
  "mensagem": "Saldo insuficiente.",
  "saldo_centavos": 84950
}
```

## Contratos gRPC

Os contratos ficam em [`proto/`](proto) e são a fonte única dos dois lados. O módulo Maven
`contratos-grpc` gera as classes Java. Os Dockerfiles do gateway e do `pagamento-service` geram os stubs
Python com `grpcio-tools`. Como as mensagens trafegam em Protobuf binário, Python e Java conversam sem
nenhuma camada extra.

| Serviço (linguagem)           | RPC                  | Chamado por                       |
|-------------------------------|----------------------|-----------------------------------|
| `ContaService` (Java)         | `CriarConta`         | gateway                           |
|                               | `Autenticar`         | gateway                           |
|                               | `ConsultarSaldo`     | gateway                           |
|                               | `Transferir`         | pagamento-service                 |
|                               | `Depositar`          | pagamento-service                 |
|                               | `ConsultarMovimentacao` | pagamento-service (conciliação) |
| `PagamentoService` (Python)   | `ProcessarTransacao` | gateway                           |
|                               | `RealizarDeposito`   | gateway                           |
|                               | `ListarTransacoes`   | gateway                           |
|                               | `ConsultarTransacao` | gateway                           |

Valores monetários trafegam em centavos (`int64`), como no Trabalho 1, para evitar erros de
arredondamento. Erros usam os códigos padrão do gRPC (`INVALID_ARGUMENT`, `ALREADY_EXISTS`,
`UNAUTHENTICATED`, `ABORTED`, `UNAVAILABLE`...), e o gateway os traduz para HTTP.

## Banco de dados

PostgreSQL 18 foi escolhido por ser relacional e transacional (ACID). Numa fintech, débito e crédito
precisam acontecer juntos ou não acontecer, e restrições como saldo não negativo devem ser garantidas pelo
próprio banco. Em produção o servidor é uma instância gerenciada do **Cloud SQL**.

Cada microsserviço tem **o próprio banco e o próprio usuário** (padrão *database-per-service*), na mesma
instância PostgreSQL:

| Banco                | Usuário         | Microsserviço       | Tabela                 | Conteúdo                                                                   |
|----------------------|-----------------|---------------------|------------------------|----------------------------------------------------------------------------|
| `fintech_contas`     | `conta_app`     | `conta-service`     | `conta.contas`         | `id`, `titular`, `senha_hash` (BCrypt), `saldo_centavos` (`CHECK >= 0`), `criada_em` |
|                      |                 |                     | `conta.movimentacoes`  | `chave_idempotencia` (chave primária), `tipo`, contas, `valor_centavos`, `saldo_resultante_centavos`, `criada_em` |
| `fintech_pagamentos` | `pagamento_app` | `pagamento-service` | `pagamento.transacoes` | `id` (UUID), `tipo`, `conta_origem`, `conta_destino`, `valor_centavos`, `status`, `mensagem`, datas |

- O contêiner `preparar-banco` roda [banco/preparar-bancos.sql](banco/preparar-bancos.sql) com o usuário
  administrador `postgres` antes de os serviços iniciarem. Ele cria os dois bancos e usuários se ainda não
  existirem e retira o acesso público. O resultado é que `pagamento_app` não consegue nem se conectar a
  `fintech_contas`, e vice-versa. Os usuários das aplicações não são administradores.
- As tabelas são criadas pelo próprio serviço na inicialização (`CREATE ... IF NOT EXISTS`).
- Um serviço só obtém dados do outro pela API gRPC, nunca lendo o banco alheio.

Todas as consultas, inserções e alterações vão ao banco. Não há listas em memória, dados fixos nem
respostas simuladas. A transferência usa `SELECT ... FOR UPDATE` com as contas sempre bloqueadas na mesma
ordem, o que evita saldo lido em duplicidade e deadlocks. Num teste com 20 transferências simultâneas de
R$ 100,00 a partir de um saldo de R$ 849,50, exatamente 8 foram aprovadas, 12 recusadas, e a soma dos
saldos no banco permaneceu a mesma.

Proteções contra operações presas:

- **`lock_timeout` de 2 s e `statement_timeout` de 5 s** em todas as conexões dos dois serviços. Sem esses
  limites, o PostgreSQL esperaria para sempre por uma conta bloqueada, prendendo threads e conexões do
  pool. Quando um limite estoura, o banco faz rollback e o cliente recebe **409** "Conta ocupada por outra
  operação; tente novamente".
- **Prazo conferido antes do commit.** O `conta-service` recebe o prazo da chamada gRPC. Se o
  `pagamento-service` já desistiu quando a transferência ou o depósito chega ao commit, a operação é
  desfeita, em vez de mover dinheiro que o histórico registrou como `FALHA`.

### Idempotência e novas tentativas

Entre o commit no `conta-service` e a chegada da resposta ao `pagamento-service` a rede pode falhar. Sem
proteção, o dinheiro já teria sido movido e o histórico marcaria a transação como `FALHA`. Repetir a
chamada às cegas também não serviria, porque debitaria a conta duas vezes.

- O `pagamento-service` envia o id da transação (UUID) como `chave_idempotencia` em `Transferir` e
  `Depositar`.
- O `conta-service` grava a chave em `conta.movimentacoes` **na mesma transação** que altera os saldos.
  Saldos e chave são confirmados juntos ou desfeitos juntos.
- Quando uma chave já gravada chega de novo, o serviço devolve o resultado guardado (aprovada e o saldo
  daquele momento) sem tocar nos saldos. Uma trava por chave (`pg_advisory_xact_lock`) põe em fila duas
  chamadas simultâneas com a mesma chave.
- Com isso a repetição é segura: quando a chamada termina em `UNAVAILABLE` ou `DEADLINE_EXCEEDED`, o
  `pagamento-service` tenta de novo com a mesma chave, até 4 vezes (3 s por tentativa, esperas de 0,5 s,
  1 s e 2 s), sempre dentro do prazo de 10 s recebido do gateway. Se a primeira tentativa foi efetivada e só a resposta
  se perdeu, a segunda recebe o resultado gravado e a transação é registrada como `APROVADA`.
- Recusas (saldo insuficiente, conta inexistente) não gravam chave, porque nada foi movido.

### Conciliação

Se as tentativas se esgotam sem resposta, o `pagamento-service` não sabe se o `conta-service` gravou a
operação antes de cair. Marcar `FALHA` nesse momento poderia contradizer um dinheiro já movido. Por isso:

- A transação continua `PENDENTE` e o cliente recebe 503.
- Na próxima leitura do extrato ou do comprovante, o `pagamento-service` chama
  `ContaService.ConsultarMovimentacao` com a chave de cada transação `PENDENTE` com mais de 30 s. Se a
  chave está em `conta.movimentacoes`, a transação vira `APROVADA`; se não está, vira `FALHA`.
- Se o `conta-service` ainda estiver fora do ar, a transação segue `PENDENTE` até a leitura seguinte.

Os 30 s são maiores que o prazo máximo de uma operação (10 s), então a conferência nunca decide sobre uma
chamada ainda em andamento. Ela roda dentro das leituras, e não numa thread de fundo, porque no Cloud Run
o contêiner só tem CPU garantida enquanto atende uma requisição.

## Tolerância a falhas

| Falha                                                        | O que o sistema faz                                                                 | Resultado para o usuário |
|--------------------------------------------------------------|--------------------------------------------------------------------------------------|--------------------------|
| `conta-service` grava a operação e a resposta se perde       | O `pagamento-service` repete a chamada com a mesma chave de idempotência; o `conta-service` devolve o resultado gravado | 201, dinheiro movido uma única vez |
| `conta-service` fora do ar por pouco tempo (troca de instância) | Até 4 tentativas com espera crescente (0,5 s, 1 s, 2 s), dentro do prazo de 10 s   | 201, com alguns segundos de atraso |
| `conta-service` fora do ar por mais tempo                    | Tentativas se esgotam; a transação fica `PENDENTE` e é resolvida pela conciliação quando o serviço volta: `APROVADA` se o dinheiro foi movido, `FALHA` se não | 503; o extrato mostra `PENDENTE` e depois o desfecho real |
| `pagamento-service` fora do ar, numa consulta                | O gateway repete leituras (política de retry do canal gRPC, até 4 tentativas). No extrato, se ainda assim falhar, devolve o saldo com `historico_disponivel: false` | Painel mostra o saldo e avisa que o histórico está indisponível |
| `pagamento-service` fora do ar, num depósito ou transferência | O gateway não repete (cada chamada registraria uma transação nova)                  | 503; nada é gravado      |
| Banco lento ou conta bloqueada                               | `lock_timeout` de 2 s e `statement_timeout` de 5 s; rollback                         | 409 "tente novamente"    |
| Instância do Cloud Run encerrada                             | O serviço trata `SIGTERM`, termina as chamadas em andamento e fecha o pool; o Cloud Run sobe outra instância | Transparente             |

Para demonstrar as falhas sem derrubar nada à mão, os dois microsserviços aceitam a variável de ambiente
`SIMULAR_FALHA`, que pode ser trocada no painel do Cloud Run:

| Serviço             | Valor             | Efeito                                                                              |
|---------------------|-------------------|--------------------------------------------------------------------------------------|
| `conta-service`     | `perder-resposta` | Grava a transferência ou o depósito e responde `UNAVAILABLE` na primeira tentativa   |
| `conta-service`     | `indisponivel`    | Responde `UNAVAILABLE` a todas as chamadas                                           |
| `pagamento-service` | `indisponivel`    | Responde `UNAVAILABLE` a todas as chamadas                                           |

O roteiro da demonstração, com os comandos e o que aparece no Cloud Logging, está em
[docs/gcp.md](docs/gcp.md). No Docker Compose, as variáveis equivalentes são `SIMULAR_FALHA_CONTAS` e
`SIMULAR_FALHA_PAGAMENTOS` no `.env`.

## Segurança

- **HTTPS**: no Cloud Run, o certificado de `*.run.app` é emitido e renovado pelo Google, e `http://` é
  redirecionado para `https://`. No Docker Compose, o nginx usa TLS 1.2/1.3 com um certificado
  autoassinado gerado na inicialização.
- **Serviços gRPC fechados**: `conta-service` e `pagamento-service` são implantados com
  `--no-allow-unauthenticated`. Só a conta de serviço do sistema tem o papel *Cloud Run Invoker*, e cada
  chamada leva um token de identidade obtido no servidor de metadados (nenhuma chave em arquivo).
- **Cabeçalhos**: HSTS, `Content-Security-Policy` (somente a própria origem), `X-Frame-Options: DENY`,
  `X-Content-Type-Options`, `Referrer-Policy`.
- **Rate limit** no nginx (30 requisições/min por IP em `/api/auth/`) e limite de 16 KB no corpo.
- **JWT (HS256)** emitido no login e validado por um middleware do gateway em todas as rotas, exceto
  cadastro, login, saúde e documentação. Algoritmo fixo, emissor e expiração obrigatórios.
- **Autorização**: a conta de origem das operações vem do token, então nenhum usuário movimenta a conta de
  outro. Informar `conta_origem` no corpo gera 400.
- **Validação Pydantic** com `extra="forbid"`, padrões de formato e limites de tamanho e valor. Os serviços
  revalidam as entradas (defesa em profundidade).
- **CORS** restrito às origens listadas em `CORS_ORIGENS`, sem curinga.
- **Segredos** (`JWT_SEGREDO` e senhas do banco) no **Secret Manager**, entregues aos serviços do Cloud
  Run como variáveis de ambiente. No Docker Compose ficam no `.env`, que está no `.gitignore`, no
  `.dockerignore` e no `.gcloudignore`. O gateway recusa iniciar sem um segredo JWT de pelo menos 32
  caracteres.
- **Senhas** guardadas com BCrypt. O login responde no mesmo tempo para conta inexistente e para senha
  errada.
- **Banco por serviço**: cada microsserviço usa um usuário sem privilégios de administrador que só tem
  acesso ao próprio banco.
- **SQL parametrizado** em Java (`PreparedStatement`) e Python (`%s` do psycopg).
- **Acesso ao banco**: o Cloud SQL não tem nenhum IP liberado. O `conta-service` conecta pelo conector
  do Cloud SQL para JDBC e o `pagamento-service` pelo socket que o Cloud Run monta em `/cloudsql`; nos
  dois casos a conexão é cifrada e autorizada pelo IAM (papel *Cloud SQL Client*). No Docker Compose, o
  PostgreSQL fica em `127.0.0.1`, inacessível a outros computadores.
- **Contêineres sem root** (gateway, serviços Java e Python) e imagens *multi-stage*: compiladores, Maven
  e `grpcio-tools` ficam no estágio de build e não chegam à imagem final.

## Estrutura do repositório

```text
proto/                    contratos gRPC (conta.proto, pagamento.proto)
contratos-grpc/           módulo Maven que gera as classes Java dos contratos
conta-service/            microsserviço Java (gRPC + JDBC), schema.sql e Dockerfile
pagamento-service/        microsserviço Python (gRPC + psycopg), schema.sql e Dockerfile
api-gateway/              API Gateway FastAPI e Dockerfile
banco/                    script que cria os bancos e usuários de cada microsserviço
frontend/                 interface web (index.html, estilos.css, app.js)
nginx/                    Dockerfile.cloudrun e cloudrun.conf.template (frontend no Cloud Run);
                          Dockerfile, nginx.conf e certificado autoassinado (Docker Compose)
cloudbuild.yaml           build das quatro imagens e publicação no Artifact Registry
scripts/implantar-cloud-run.sh   segredos, banco, build e implantação no Cloud Run
scripts/testar-api.sh     teste de ponta a ponta da API (status HTTP esperados)
docs/                     guias de execução, diagrama, apresentação e coleção do Postman
docker-compose.yml        ambiente de desenvolvimento local
.env.example              modelo das variáveis de ambiente e segredos (Docker Compose)
pom.xml, mvnw             build Maven da parte Java
```

## Como executar

### Na máquina local (Docker Desktop)

```bash
cp .env.example .env               # PowerShell: Copy-Item .env.example .env
# edite o .env: preencha DB_ADMIN_SENHA, DB_CONTAS_SENHA, DB_PAGAMENTOS_SENHA e JWT_SEGREDO
# (para gerar valores: python -c "import secrets; print(secrets.token_urlsafe(48))")
docker compose up -d --build
```

Abra <https://localhost> e aceite o aviso do certificado autoassinado. O passo a passo completo, com
consultas ao banco e solução de problemas, está em [docs/guia-execucao.md](docs/guia-execucao.md).

### No Google Cloud (Cloud Run + Cloud SQL)

No Cloud Shell, com a instância do Cloud SQL criada:

```bash
git clone https://github.com/henryengels/Trabalho2-sd.git && cd Trabalho2-sd
gcloud config set project ID_DO_PROJETO
bash scripts/implantar-cloud-run.sh
```

O script cria os bancos e usuários, guarda os segredos no Secret Manager, constrói as quatro imagens
com o Cloud Build, publica no Artifact Registry, implanta os quatro serviços no Cloud Run e mostra os
endereços HTTPS. O passo a passo, as variáveis de cada serviço, os logs e a demonstração de falhas
estão em [docs/gcp.md](docs/gcp.md).

### Teste de ponta a ponta

```bash
bash scripts/testar-api.sh https://localhost     # ou o endereço do frontend no Cloud Run
```

O script cria contas novas e faz 26 verificações: 401 sem token, 400 para dados inválidos e JSON
malformado, 201 em cadastro, depósito e transferência, o cabeçalho `Location`, 404 para comprovante
inexistente, 409 para conta duplicada, 400 para saldo insuficiente e 200 nas consultas.

Também é possível testar pelo **Swagger** (`https://<host>/api/docs`) ou pelo **Postman/Insomnia**,
importando [docs/postman/Fintech-SD.postman_collection.json](docs/postman/Fintech-SD.postman_collection.json).
O passo a passo está na seção 5 de [docs/guia-execucao.md](docs/guia-execucao.md).

## Limitações conhecidas

- Os serviços gRPC têm endereço público no Cloud Run, protegido por token do IAM. Uma alternativa mais
  fechada é o ingresso interno com rede VPC, que não foi configurada.
- O gateway não repete depósitos e transferências quando o `pagamento-service` não responde, porque a
  chave de idempotência só existe entre o `pagamento-service` e o `conta-service`. O cliente recebe 503 e
  confere o extrato antes de tentar de novo.
- O limite de requisições do nginx é contado por instância do serviço `frontend`.
- A conciliação acontece quando alguém lê o extrato ou o comprovante. Uma transação `PENDENTE` de uma
  conta que ninguém consulta permanece assim até a próxima leitura (os saldos estão sempre corretos; só o
  status do histórico espera).
- O JWT não tem renovação (refresh token) nem lista de revogação: o usuário entra de novo quando o token
  expira (30 minutos por padrão).
