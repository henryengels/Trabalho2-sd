# Implantação no Google Cloud (Cloud Run + Cloud SQL)

Em produção o sistema usa apenas serviços gerenciados. Não há máquina virtual.

| Serviço gerenciado    | Uso                                                                                   |
|-----------------------|---------------------------------------------------------------------------------------|
| **Cloud Run**         | Quatro serviços em contêineres: `frontend`, `api-gateway`, `conta-service`, `pagamento-service`. Cada um tem um endereço `https://...run.app` com certificado do Google |
| **Cloud SQL**         | PostgreSQL 18 com os bancos `fintech_contas` e `fintech_pagamentos`                   |
| **Artifact Registry** | Repositório Docker `fintech` com as quatro imagens                                    |
| **Cloud Build**       | Constrói as imagens a partir dos Dockerfiles ([cloudbuild.yaml](../cloudbuild.yaml))  |
| **Secret Manager**    | Segredo JWT e senhas dos usuários do banco                                            |
| **Cloud Logging**     | Logs dos quatro serviços (tudo o que eles escrevem na saída padrão)                   |

Como os serviços se falam:

- O navegador acessa o `frontend`, que serve as páginas e encaminha `/api` ao `api-gateway` por HTTPS.
- O `api-gateway` chama os dois serviços gRPC por TLS na porta 443. `conta-service` e `pagamento-service`
  só aceitam chamadas com um token de identidade da conta de serviço `fintech-run` (papel *Cloud Run
  Invoker*).
- O `conta-service` conecta ao Cloud SQL pelo conector para JDBC, e o `pagamento-service` pelo socket que o
  Cloud Run monta em `/cloudsql`. A instância não tem nenhum IP liberado.

Todos os comandos rodam no **Cloud Shell** (ícone `>_` no canto superior direito do console), que já tem
`gcloud`, `git`, `psql` e `docker`.

## 1. Projeto e variáveis

```bash
gcloud config set project ID_DO_SEU_PROJETO

cat > ~/fintech-vars.sh <<'EOF'
export PROJETO=$(gcloud config get-value project 2>/dev/null)
export REGIAO=us-central1
export INSTANCIA=fintech-db
EOF
source ~/fintech-vars.sh
```

> Se o Cloud Shell desconectar, rode `source ~/fintech-vars.sh` antes de continuar.

## 2. Cloud SQL for PostgreSQL 18

**Se a instância já existe**, só confira se está ligada:

```bash
gcloud sql instances describe $INSTANCIA --format='value(state,settings.activationPolicy)'
# esperado: RUNNABLE  ALWAYS. Se estiver parada:
gcloud sql instances patch $INSTANCIA --activation-policy=ALWAYS
```

**Para criar do zero** (leva de 5 a 10 minutos):

```bash
gcloud services enable sqladmin.googleapis.com
touch ~/fintech.env && chmod 600 ~/fintech.env
echo "DB_ADMIN_SENHA=$(openssl rand -hex 24)" >> ~/fintech.env

gcloud sql instances create $INSTANCIA \
  --database-version=POSTGRES_18 \
  --edition=enterprise \
  --tier=db-f1-micro \
  --region=$REGIAO \
  --storage-size=10GB \
  --root-password="$(sed -n 's/^DB_ADMIN_SENHA=//p' ~/fintech.env)"
```

- `--edition=enterprise` é necessário para usar `db-f1-micro`, a máquina mais barata.
- Não crie bancos nem usuários à mão: o script do passo 3 roda
  [banco/preparar-bancos.sql](../banco/preparar-bancos.sql).

O arquivo `~/fintech.env` guarda as senhas e o segredo JWT. Ele fica só no Cloud Shell: não o coloque no
Git. Se ele já existe de uma implantação anterior, o script reaproveita os valores.

## 3. Implantar

```bash
git clone https://github.com/henryengels/Trabalho2-sd.git
cd Trabalho2-sd
bash scripts/implantar-cloud-run.sh
```

O [script](../scripts/implantar-cloud-run.sh) leva de 8 a 12 minutos na primeira vez e pode ser repetido
à vontade. Ele faz, na ordem:

1. Ativa as APIs (Cloud Run, Artifact Registry, Cloud Build, Secret Manager, Cloud SQL Admin).
2. Lê `~/fintech.env` e gera o que faltar (`DB_CONTAS_SENHA`, `DB_PAGAMENTOS_SENHA`, `JWT_SEGREDO`).
3. Abre um túnel temporário até o Cloud SQL e roda `banco/preparar-bancos.sql`, que cria ou atualiza os
   bancos e usuários. Se a senha do `postgres` não estiver em `~/fintech.env`, o script pergunta.
4. Grava os três segredos no Secret Manager.
5. Cria a conta de serviço `fintech-run` com os papéis *Cloud SQL Client* e leitura dos três segredos.
6. Cria o repositório `fintech` no Artifact Registry e constrói as quatro imagens com o Cloud Build.
7. Implanta os quatro serviços no Cloud Run e dá à `fintech-run` o papel *Cloud Run Invoker* nos dois
   serviços gRPC.
8. Chama `/api/saude` pelo frontend e mostra os endereços.

Saída final esperada:

```text
Serviços no Cloud Run:
  Frontend            https://frontend-xxxxxxxxxx-uc.a.run.app
  API Gateway         https://api-gateway-xxxxxxxxxx-uc.a.run.app        (Swagger em /api/docs)
  conta-service       https://conta-service-xxxxxxxxxx-uc.a.run.app      (gRPC, exige token do IAM)
  pagamento-service   https://pagamento-service-xxxxxxxxxx-uc.a.run.app  (gRPC, exige token do IAM)
```

Para ver os endereços de novo:

```bash
gcloud run services list --region $REGIAO --format='table(metadata.name,status.url)'
```

## 4. Testar

- Frontend: abra o endereço do `frontend`. O certificado é válido, sem aviso do navegador.
- Swagger: `https://ENDERECO_DO_GATEWAY/api/docs` (ou `/api/docs` no endereço do frontend).
- Teste automático de ponta a ponta (26 verificações):

```bash
bash scripts/testar-api.sh https://ENDERECO_DO_FRONTEND
```

- Postman ou Insomnia: importe `docs/postman/Fintech-SD.postman_collection.json` e troque a variável
  `base_url` pelo endereço do frontend ou do gateway.

Os endereços dos serviços gRPC respondem **403** no navegador: eles só aceitam chamadas gRPC com o token
da conta de serviço.

## 5. Variáveis de ambiente no painel

Em **Cloud Run → serviço → Editar e implantar nova revisão → Variáveis e secrets**. Cada alteração cria
uma revisão nova, que assume o tráfego em cerca de meio minuto.

| Serviço             | Variáveis                                                                                         | Segredos (Secret Manager)                  |
|---------------------|---------------------------------------------------------------------------------------------------|--------------------------------------------|
| `frontend`          | `GATEWAY_HOST` (host do gateway, sem `https://`)                                                  | —                                          |
| `api-gateway`       | `CONTAS_HOST`, `CONTAS_PORTA=443`, `PAGAMENTOS_HOST`, `PAGAMENTOS_PORTA=443`, `GRPC_TLS=true`, `GRPC_AUTENTICACAO_IAM=true`, `CORS_ORIGENS`, `JWT_EXPIRACAO_MINUTOS`, `DOCS_HABILITADA` | `JWT_SEGREDO` ← `fintech-jwt-segredo` |
| `conta-service`     | `DB_URL` (com `cloudSqlInstance` e `socketFactory`), `DB_USUARIO=conta_app`, `DB_POOL_MAX=4`, `SIMULAR_FALHA` (opcional) | `DB_SENHA` ← `fintech-db-contas-senha` |
| `pagamento-service` | `DB_HOST=/cloudsql/PROJETO:REGIAO:INSTANCIA`, `DB_NOME`, `DB_USUARIO=pagamento_app`, `DB_POOL_MAX=4`, `CONTAS_HOST`, `CONTAS_PORTA=443`, `GRPC_TLS=true`, `GRPC_AUTENTICACAO_IAM=true`, `SIMULAR_FALHA` (opcional) | `DB_SENHA` ← `fintech-db-pagamentos-senha` |

A porta não é uma variável definida à mão: o Cloud Run fornece `PORT` a cada contêiner (9091 no
`conta-service`, 9090 no `pagamento-service`, conforme a porta do contêiner configurada no serviço), e
os dois serviços abrem o listener gRPC nela.

`DB_POOL_MAX=4` mantém o total de conexões abaixo do limite da instância `db-f1-micro` (25), mesmo com
duas instâncias de cada serviço.

## 6. Logs no Cloud Logging

No console: **Cloud Run → serviço → aba Registros**, ou **Logging → Análise de registros** com a consulta:

```text
resource.type="cloud_run_revision"
resource.labels.service_name=("frontend" OR "api-gateway" OR "conta-service" OR "pagamento-service")
```

Pelo Cloud Shell:

```bash
gcloud run services logs read pagamento-service --region $REGIAO --limit 30
gcloud run services logs read conta-service --region $REGIAO --limit 30
```

Uma transferência aparece nos três serviços: a requisição HTTP no `api-gateway`, `Transação <id>
recebida` e `APROVADA` no `pagamento-service`, e `Transferência recebida ... chave=<id>` no
`conta-service`. O id da transação é o mesmo nos três.

## 7. Demonstração de tolerância a falhas

No Cloud Run não há como parar um contêiner à mão. A variável `SIMULAR_FALHA` faz o serviço se comportar
como se estivesse com problema. Ela pode ser trocada no painel (passo 5) ou pelos comandos abaixo. Depois
de cada troca, espere a revisão nova ficar ativa (cerca de 30 s).

**Cenário A: a resposta se perde depois do commit (idempotência + nova tentativa).**

```bash
gcloud run services update conta-service --region $REGIAO --update-env-vars SIMULAR_FALHA=perder-resposta
```

Faça um depósito ou uma transferência no frontend. O resultado é **APROVADA** e o saldo muda uma única
vez. Nos logs:

```text
conta-service      Resultado: aprovada=true, repetida=false, mensagem=Depósito efetivado.
conta-service      Falha simulada: operação gravada, resposta descartada (UNAVAILABLE).
pagamento-service  Operação <id>: tentativa 1/4 sem resposta do serviço de contas (UNAVAILABLE); repetindo em 0.5 s com a mesma chave de idempotência.
conta-service      Resultado: aprovada=true, repetida=true, mensagem=Depósito efetivado.
pagamento-service  Depósito <id> APROVADA: Depósito efetivado.
```

`repetida=true` mostra que a segunda chamada encontrou a chave em `conta.movimentacoes` e não moveu o
dinheiro de novo.

**Cenário B: o conta-service fora do ar.**

```bash
gcloud run services update conta-service --region $REGIAO --update-env-vars SIMULAR_FALHA=indisponivel
```

Um depósito leva cerca de 3,5 s e termina em **503**. Os logs do `pagamento-service` mostram as tentativas
1/4, 2/4 e 3/4 e a transação como `PENDENTE`: sem resposta, ele não afirma que falhou. Nenhum saldo muda.

Volte o serviço ao normal (`--remove-env-vars SIMULAR_FALHA`), espere a transação completar 30 s e
atualize o extrato. O `pagamento-service` confere a chave no `conta-service` e a transação passa a
`FALHA` ("Não efetivada; conferida na conciliação"). Nos logs: `Conciliação: chave=<id>,
efetivada=false` no `conta-service` e `Conciliação: transação <id> FALHA.` no `pagamento-service`.

**Cenário C: o pagamento-service fora do ar.**

```bash
gcloud run services update conta-service --region $REGIAO --remove-env-vars SIMULAR_FALHA
gcloud run services update pagamento-service --region $REGIAO --update-env-vars SIMULAR_FALHA=indisponivel
```

O painel continua mostrando o saldo (vindo do `conta-service`) e avisa que o histórico está
temporariamente indisponível. Um depósito responde **503**. Nos logs do `api-gateway` aparece `Extrato de
<conta> sem histórico: pagamento-service respondeu UNAVAILABLE`, depois das novas tentativas do canal.

**Voltar ao normal:**

```bash
gcloud run services update conta-service --region $REGIAO --remove-env-vars SIMULAR_FALHA
gcloud run services update pagamento-service --region $REGIAO --remove-env-vars SIMULAR_FALHA
```

## 8. Excluir a VM da implantação anterior

Depois de conferir que o sistema funciona pelos endereços do Cloud Run:

```bash
gcloud compute instances list                       # confira o nome e a zona
gcloud compute instances delete fintech-vm --zone=us-central1-a
gcloud compute firewall-rules delete fintech-permitir-web
gcloud compute instances list                       # esperado: "Listed 0 items."
```

No console, **Compute Engine → Instâncias de VM** deve aparecer vazio. A exclusão apaga o disco da VM. Os
dados não são afetados, porque ficam no Cloud SQL.

## 9. Consultar os dados no Cloud SQL

**Cloud SQL Studio (navegador).** Acesse **SQL → fintech-db → Cloud SQL Studio** e entre com o usuário
`postgres` e a senha `DB_ADMIN_SENHA` (`grep ADMIN ~/fintech.env` no Cloud Shell), em cada banco:

```sql
-- banco fintech_contas
SELECT id, titular, saldo_centavos, criada_em FROM conta.contas ORDER BY criada_em;
SELECT chave_idempotencia, tipo, conta_origem, conta_destino, valor_centavos, criada_em
FROM conta.movimentacoes ORDER BY criada_em DESC;

-- banco fintech_pagamentos
SELECT id, tipo, conta_origem, conta_destino, valor_centavos, status, mensagem, criada_em
FROM pagamento.transacoes ORDER BY criada_em DESC;
```

O `id` de uma transação `APROVADA` em `pagamento.transacoes` é a `chave_idempotencia` da linha
correspondente em `conta.movimentacoes`.

**`psql` no Cloud Shell:**

```bash
gcloud sql connect $INSTANCIA --user=postgres --database=fintech_contas
```

O `gcloud` libera o IP do Cloud Shell por 5 minutos e pede a senha do `postgres`.

## 10. Atualizar o código

```bash
cd ~/Trabalho2-sd
git pull
PREPARAR_BANCO=nao bash scripts/implantar-cloud-run.sh
```

Cada execução publica imagens com uma etiqueta nova (data e hora) e cria uma revisão em cada serviço. As
revisões anteriores ficam listadas no painel e podem voltar a receber o tráfego.

## 11. Custos: reduzir e apagar

Com `MIN_INSTANCIAS=1` (padrão do script) cada serviço mantém uma instância ligada, o que evita a espera
da primeira requisição. Fora das demonstrações, deixe escalar a zero e pare o banco:

```bash
for s in frontend api-gateway conta-service pagamento-service; do
  gcloud run services update $s --region $REGIAO --min-instances 0
done
gcloud sql instances patch $INSTANCIA --activation-policy=NEVER
```

Para retomar: `gcloud sql instances patch $INSTANCIA --activation-policy=ALWAYS` e
`--min-instances 1` nos serviços.

Apagar tudo no fim do semestre:

```bash
for s in frontend api-gateway conta-service pagamento-service; do
  gcloud run services delete $s --region $REGIAO --quiet
done
gcloud artifacts repositories delete fintech --location $REGIAO
for s in fintech-jwt-segredo fintech-db-contas-senha fintech-db-pagamentos-senha; do
  gcloud secrets delete $s --quiet
done
gcloud iam service-accounts delete fintech-run@$PROJETO.iam.gserviceaccount.com
gcloud sql instances delete $INSTANCIA
```

## 12. Problemas comuns

| Sintoma | Causa provável | Solução |
|---|---|---|
| `Invalid Tier (db-f1-micro) for (ENTERPRISE_PLUS) Edition` | Faltou `--edition=enterprise` | Repita o comando do passo 2 com o parâmetro |
| Script para em "A instância ... está em STOPPED" (ou outro estado) | Cloud SQL desligado | `gcloud sql instances patch $INSTANCIA --activation-policy=ALWAYS` e rode de novo |
| `password authentication failed for user "postgres"` no passo 3 do script | `DB_ADMIN_SENHA` de `~/fintech.env` diferente da senha da instância | `gcloud sql users set-password postgres --instance=$INSTANCIA --password=NOVA_SENHA` e corrija a linha no arquivo |
| Build falha com `denied: Permission "artifactregistry.repositories.uploadArtifacts"` | A conta usada pelo Cloud Build não pode gravar no repositório | Em **Cloud Build → Configurações**, veja a conta de serviço usada e dê a ela o papel *Artifact Registry Writer* |
| `conta-service` não inicia; log com `Unable to obtain credentials` ou `NOT_AUTHORIZED` | Conta de serviço sem o papel *Cloud SQL Client* ou API Cloud SQL Admin desativada | Rode o script de novo (passos 1 e 5) |
| `conta-service` ou `pagamento-service` não inicia; log com `password authentication failed` | Senha do segredo diferente da senha do usuário no banco | Rode o script sem `PREPARAR_BANCO=nao`, para regravar as senhas dos usuários |
| Log com `remaining connection slots are reserved` | Limite de conexões da instância (a VM antiga ainda ligada também ocupa conexões) | Exclua a VM (passo 8) ou reduza `DB_POOL_MAX` |
| Frontend abre, mas a API responde **502** | `GATEWAY_HOST` errado no serviço `frontend` | Confira com `gcloud run services list` e corrija a variável (sem `https://`) |
| API responde **503** em tudo; log do gateway com `UNAUTHENTICATED` ou `PERMISSION_DENIED` | Falta o papel *Cloud Run Invoker* da `fintech-run` nos serviços gRPC | Rode o script de novo (passo 7) |
| API responde **503** só depois de mexer na demonstração | `SIMULAR_FALHA` ainda definida | Comandos de "Voltar ao normal" no passo 7 |
| `--allow-unauthenticated` recusado na implantação | Política da organização proíbe acesso público | Use um projeto pessoal ou peça a liberação de `allUsers` como *Cloud Run Invoker* |
