#!/usr/bin/env bash
# Publica as imagens no Artifact Registry e implanta o sistema no Cloud Run.
#
# Rode no Cloud Shell, na raiz do repositório clonado:
#   gcloud config set project ID_DO_PROJETO
#   bash scripts/implantar-cloud-run.sh
#
# Pode rodar quantas vezes for preciso: cria o que falta e atualiza o que já existe.
# A instância do Cloud SQL (padrão: fintech-db) precisa existir; o passo a passo está
# em docs/gcp.md.
#
# Variáveis opcionais (valores padrão entre parênteses):
#   REGIAO (us-central1)     região do Cloud Run e do Artifact Registry
#   INSTANCIA (fintech-db)   nome da instância do Cloud SQL
#   REPOSITORIO (fintech)    repositório Docker no Artifact Registry
#   TAG (data e hora)        etiqueta das imagens
#   MIN_INSTANCIAS (1)       instâncias sempre ligadas por serviço (0 = escala a zero)
#   ARQUIVO_SEGREDOS (~/fintech.env)  onde ficam as senhas e o segredo JWT
#   PREPARAR_BANCO (sim)     "nao" pula a criação/atualização dos bancos e usuários
set -euo pipefail
cd "$(dirname "$0")/.."

PROJETO="${PROJETO:-$(gcloud config get-value project 2>/dev/null)}"
REGIAO="${REGIAO:-us-central1}"
INSTANCIA="${INSTANCIA:-fintech-db}"
REPOSITORIO="${REPOSITORIO:-fintech}"
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
MIN_INSTANCIAS="${MIN_INSTANCIAS:-1}"
ARQUIVO_SEGREDOS="${ARQUIVO_SEGREDOS:-$HOME/fintech.env}"
PREPARAR_BANCO="${PREPARAR_BANCO:-sim}"

CONTA_SERVICO_NOME="fintech-run"
SEGREDO_JWT="fintech-jwt-segredo"
SEGREDO_DB_CONTAS="fintech-db-contas-senha"
SEGREDO_DB_PAGAMENTOS="fintech-db-pagamentos-senha"

[ -n "$PROJETO" ] || { echo "Defina o projeto: gcloud config set project ID_DO_PROJETO" >&2; exit 1; }
NUMERO="$(gcloud projects describe "$PROJETO" --format='value(projectNumber)')"
CONTA_SERVICO="${CONTA_SERVICO_NOME}@${PROJETO}.iam.gserviceaccount.com"
IMAGENS="${REGIAO}-docker.pkg.dev/${PROJETO}/${REPOSITORIO}"

etapa() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# ---------------------------------------------------------------- 1. APIs
etapa "1/8 Ativando as APIs do projeto $PROJETO"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
    secretmanager.googleapis.com sqladmin.googleapis.com iam.googleapis.com --project "$PROJETO"

# ---------------------------------------------------------------- 2. Segredos
etapa "2/8 Senhas e segredo JWT ($ARQUIVO_SEGREDOS)"
# Reaproveita os valores do arquivo, se existir (é o mesmo usado na implantação anterior,
# então as senhas dos usuários do banco continuam valendo). O que faltar é gerado.
touch "$ARQUIVO_SEGREDOS" && chmod 600 "$ARQUIVO_SEGREDOS"
ler() { sed -n "s/^$1=//p" "$ARQUIVO_SEGREDOS" | tail -n 1; }
garantir() {  # garantir NOME VALOR_SE_FALTAR
    if [ -z "$(ler "$1")" ]; then
        # Uma senha de banco nova só passa a valer se o passo 3 a gravar no Cloud SQL.
        if [ "$PREPARAR_BANCO" != "sim" ] && [ "$1" != "JWT_SEGREDO" ]; then
            echo "$1 não está em $ARQUIVO_SEGREDOS. Rode sem PREPARAR_BANCO=nao para criar a senha" >&2
            echo "e gravá-la no banco, ou acrescente a linha $1=... com a senha atual do usuário." >&2
            exit 1
        fi
        echo "$1=$2" >> "$ARQUIVO_SEGREDOS"
        echo "  $1: gerado"
    else
        echo "  $1: reaproveitado"
    fi
}
garantir DB_CONTAS_SENHA "$(openssl rand -hex 24)"
garantir DB_PAGAMENTOS_SENHA "$(openssl rand -hex 24)"
garantir JWT_SEGREDO "$(openssl rand -hex 32)"
DB_CONTAS_SENHA="$(ler DB_CONTAS_SENHA)"
DB_PAGAMENTOS_SENHA="$(ler DB_PAGAMENTOS_SENHA)"
JWT_SEGREDO="$(ler JWT_SEGREDO)"

# ---------------------------------------------------------------- 3. Banco
CONEXAO="$(gcloud sql instances describe "$INSTANCIA" --project "$PROJETO" --format='value(connectionName)')"
ESTADO="$(gcloud sql instances describe "$INSTANCIA" --project "$PROJETO" --format='value(state)')"
if [ "$ESTADO" != "RUNNABLE" ]; then
    echo "A instância $INSTANCIA está em $ESTADO. Ligue-a antes de continuar:" >&2
    echo "  gcloud sql instances patch $INSTANCIA --activation-policy=ALWAYS" >&2
    exit 1
fi

if [ "$PREPARAR_BANCO" = "sim" ]; then
    etapa "3/8 Bancos e usuários no Cloud SQL ($CONEXAO)"
    # A senha do administrador "postgres" só é usada aqui, para rodar banco/preparar-bancos.sql.
    DB_ADMIN_SENHA="${DB_ADMIN_SENHA:-$(ler DB_ADMIN_SENHA)}"
    if [ -z "$DB_ADMIN_SENHA" ]; then
        read -r -s -p "Senha do usuário postgres do Cloud SQL: " DB_ADMIN_SENHA; echo
    fi
    PROXY="$(command -v cloud-sql-proxy || true)"
    if [ -z "$PROXY" ]; then
        PROXY="$HOME/cloud-sql-proxy"
        if [ ! -x "$PROXY" ]; then
            curl -fsSL -o "$PROXY" \
                https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.14.1/cloud-sql-proxy.linux.amd64
            chmod +x "$PROXY"
        fi
    fi
    # Túnel temporário do Cloud Shell até a instância (TLS + IAM), só durante este passo.
    "$PROXY" --port 5433 "$CONEXAO" > /tmp/fintech-proxy.log 2>&1 &
    PID_PROXY=$!
    trap 'kill "$PID_PROXY" 2>/dev/null || true' EXIT
    export PGHOST=127.0.0.1 PGPORT=5433 PGUSER=postgres PGDATABASE=postgres PGPASSWORD="$DB_ADMIN_SENHA"
    for _ in $(seq 1 30); do pg_isready -q -t 2 && break; sleep 1; done
    pg_isready -q -t 2 || { echo "O proxy não conectou; veja /tmp/fintech-proxy.log" >&2; exit 1; }
    psql -q -v senha_contas="$DB_CONTAS_SENHA" -v senha_pagamentos="$DB_PAGAMENTOS_SENHA" \
        -f banco/preparar-bancos.sql
    kill "$PID_PROXY" 2>/dev/null || true
    trap - EXIT
    unset PGPASSWORD
else
    etapa "3/8 Bancos e usuários: etapa pulada (PREPARAR_BANCO=$PREPARAR_BANCO)"
fi

# ---------------------------------------------------------------- 4. Secret Manager
etapa "4/8 Segredos no Secret Manager"
gravar_segredo() {  # gravar_segredo NOME VALOR
    if ! gcloud secrets describe "$1" --project "$PROJETO" > /dev/null 2>&1; then
        gcloud secrets create "$1" --project "$PROJETO" --replication-policy=automatic > /dev/null
    fi
    # Só cria uma versão nova quando o valor mudou.
    local atual
    atual="$(gcloud secrets versions access latest --secret "$1" --project "$PROJETO" 2>/dev/null || true)"
    if [ "$atual" != "$2" ]; then
        printf '%s' "$2" | gcloud secrets versions add "$1" --project "$PROJETO" --data-file=- > /dev/null
        echo "  $1: nova versão"
    else
        echo "  $1: sem mudança"
    fi
}
gravar_segredo "$SEGREDO_JWT" "$JWT_SEGREDO"
gravar_segredo "$SEGREDO_DB_CONTAS" "$DB_CONTAS_SENHA"
gravar_segredo "$SEGREDO_DB_PAGAMENTOS" "$DB_PAGAMENTOS_SENHA"

# ---------------------------------------------------------------- 5. Conta de serviço
etapa "5/8 Conta de serviço $CONTA_SERVICO"
# Identidade com que os contêineres rodam. Recebe só o necessário: conectar ao Cloud SQL
# e ler os três segredos. (A permissão de chamar os serviços gRPC é dada no passo 7.)
if ! gcloud iam service-accounts describe "$CONTA_SERVICO" --project "$PROJETO" > /dev/null 2>&1; then
    gcloud iam service-accounts create "$CONTA_SERVICO_NOME" --project "$PROJETO" \
        --display-name="Fintech SD - servicos do Cloud Run"
    sleep 10  # a conta leva alguns segundos para poder receber papéis
fi
gcloud projects add-iam-policy-binding "$PROJETO" --member="serviceAccount:$CONTA_SERVICO" \
    --role=roles/cloudsql.client --condition=None > /dev/null
for segredo in "$SEGREDO_JWT" "$SEGREDO_DB_CONTAS" "$SEGREDO_DB_PAGAMENTOS"; do
    gcloud secrets add-iam-policy-binding "$segredo" --project "$PROJETO" \
        --member="serviceAccount:$CONTA_SERVICO" --role=roles/secretmanager.secretAccessor > /dev/null
done

# ---------------------------------------------------------------- 6. Imagens
etapa "6/8 Build das imagens e publicação em $IMAGENS (tag $TAG)"
if ! gcloud artifacts repositories describe "$REPOSITORIO" --location "$REGIAO" --project "$PROJETO" > /dev/null 2>&1; then
    gcloud artifacts repositories create "$REPOSITORIO" --repository-format=docker --location "$REGIAO" \
        --project "$PROJETO" --description="Imagens da Fintech SD"
fi
# O Cloud Build roda com a conta padrão do Compute Engine; ela precisa gravar no
# repositório e escrever os logs do build.
gcloud artifacts repositories add-iam-policy-binding "$REPOSITORIO" --location "$REGIAO" --project "$PROJETO" \
    --member="serviceAccount:${NUMERO}-compute@developer.gserviceaccount.com" \
    --role=roles/artifactregistry.writer > /dev/null 2>&1 || true
gcloud builds submit --project "$PROJETO" --config cloudbuild.yaml \
    --substitutions="_REPOSITORIO=${IMAGENS},_TAG=${TAG}" .

# ---------------------------------------------------------------- 7. Cloud Run
etapa "7/8 Implantando os serviços no Cloud Run ($REGIAO)"
url_de() { gcloud run services describe "$1" --project "$PROJETO" --region "$REGIAO" --format='value(status.url)'; }
COMUNS=(--project "$PROJETO" --region "$REGIAO" --service-account "$CONTA_SERVICO"
        --min-instances "$MIN_INSTANCIAS" --max-instances 2 --cpu 1 --quiet)

# conta-service (Java, gRPC). --port define a porta do contêiner; o Cloud Run a informa ao
# serviço pela variável PORT, que ele lê ao iniciar. --use-http2: o Cloud Run entrega HTTP/2 ao contêiner, exigido
# pelo gRPC. --no-allow-unauthenticated: só chamadas com token do IAM entram.
# O separador ^@^ existe porque a DB_URL tem "=" e "&".
gcloud run deploy conta-service "${COMUNS[@]}" \
    --image "${IMAGENS}/conta-service:${TAG}" \
    --port 9091 --use-http2 --no-allow-unauthenticated --memory 512Mi --cpu-boost \
    --set-env-vars "^@^DB_USUARIO=conta_app@DB_POOL_MAX=4@DB_URL=jdbc:postgresql:///fintech_contas?cloudSqlInstance=${CONEXAO}&socketFactory=com.google.cloud.sql.postgres.SocketFactory" \
    --set-secrets "DB_SENHA=${SEGREDO_DB_CONTAS}:latest"
URL_CONTAS="$(url_de conta-service)"

# pagamento-service (Python, gRPC). --add-cloudsql-instances monta o socket do Cloud SQL
# em /cloudsql/<conexão>, usado como DB_HOST.
gcloud run deploy pagamento-service "${COMUNS[@]}" \
    --image "${IMAGENS}/pagamento-service:${TAG}" \
    --port 9090 --use-http2 --no-allow-unauthenticated --memory 512Mi \
    --add-cloudsql-instances "$CONEXAO" \
    --set-env-vars "DB_HOST=/cloudsql/${CONEXAO},DB_NOME=fintech_pagamentos,DB_USUARIO=pagamento_app,DB_POOL_MAX=4,CONTAS_HOST=${URL_CONTAS#https://},CONTAS_PORTA=443,GRPC_TLS=true,GRPC_AUTENTICACAO_IAM=true" \
    --set-secrets "DB_SENHA=${SEGREDO_DB_PAGAMENTOS}:latest"
URL_PAGAMENTOS="$(url_de pagamento-service)"

# Só a conta de serviço do sistema pode chamar os dois serviços gRPC.
for servico in conta-service pagamento-service; do
    gcloud run services add-iam-policy-binding "$servico" --project "$PROJETO" --region "$REGIAO" \
        --member="serviceAccount:$CONTA_SERVICO" --role=roles/run.invoker > /dev/null
done

# api-gateway (FastAPI): público. A autenticação dos usuários é o JWT da própria API.
gcloud run deploy api-gateway "${COMUNS[@]}" \
    --image "${IMAGENS}/api-gateway:${TAG}" \
    --port 8000 --allow-unauthenticated --memory 512Mi \
    --set-env-vars "CONTAS_HOST=${URL_CONTAS#https://},CONTAS_PORTA=443,PAGAMENTOS_HOST=${URL_PAGAMENTOS#https://},PAGAMENTOS_PORTA=443,GRPC_TLS=true,GRPC_AUTENTICACAO_IAM=true,JWT_EXPIRACAO_MINUTOS=30,DOCS_HABILITADA=true" \
    --set-secrets "JWT_SEGREDO=${SEGREDO_JWT}:latest"
URL_GATEWAY="$(url_de api-gateway)"

# frontend (nginx): público; serve as páginas e encaminha /api ao gateway.
gcloud run deploy frontend "${COMUNS[@]}" \
    --image "${IMAGENS}/frontend:${TAG}" \
    --port 8080 --allow-unauthenticated --memory 256Mi \
    --set-env-vars "GATEWAY_HOST=${URL_GATEWAY#https://}"
URL_FRONTEND="$(url_de frontend)"

# O gateway só aceita chamadas de navegador (CORS) vindas do endereço do frontend.
gcloud run services update api-gateway --project "$PROJETO" --region "$REGIAO" --quiet \
    --update-env-vars "CORS_ORIGENS=${URL_FRONTEND}" > /dev/null

# ---------------------------------------------------------------- 8. Conferência
etapa "8/8 Conferindo"
# A revisão nova pode levar alguns segundos para atender; uma falha aqui não desfaz nada.
if curl -fsS --retry 5 --retry-delay 3 --retry-all-errors "${URL_FRONTEND}/api/saude"; then
    echo "  <- gateway respondeu pelo frontend"
else
    echo "  AVISO: ${URL_FRONTEND}/api/saude ainda não respondeu; tente de novo em instantes."
fi

cat <<EOF

Serviços no Cloud Run:
  Frontend            ${URL_FRONTEND}
  API Gateway         ${URL_GATEWAY}        (Swagger em /api/docs)
  conta-service       ${URL_CONTAS}         (gRPC, exige token do IAM)
  pagamento-service   ${URL_PAGAMENTOS}     (gRPC, exige token do IAM)

Teste de ponta a ponta:
  bash scripts/testar-api.sh ${URL_FRONTEND}

Próximos passos (docs/gcp.md): demonstração de falhas e exclusão da VM antiga.
EOF
