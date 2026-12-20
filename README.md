# Voos saindo de Ribeirão Preto (RAO)

Busca no Google Voos, 3 vezes por dia, as passagens que saem de RAO para uma lista de destinos, com o preço por pessoa (só ida, 1 adulto, econômica). Publica um painel e avisa por e-mail.

**Destinos:** Salvador, Aracaju, Maceió, Recife, João Pessoa, Natal, Fortaleza, Jericoacoara, São Luís, Teresina, Porto Seguro, Ilhéus, Ipatinga, Montevidéu, Buenos Aires e Santiago. A lista fica em `config.json`.

- **Buscas:** 06:50, 12:50 e 18:50 (horário de Brasília), cobrindo as próximas 4 semanas. Cada busca leva uns 5 minutos.
- **Painel:** as 4 semanas, dia a dia: o menor preço de cada destino em cada dia, quanto ele subiu ou caiu desde a 1ª busca (▲▼) e um botão **Comprar** que abre o Google Voos na rota e na data. Dá para filtrar por Nordeste, Minas Gerais ou América do Sul, procurar um destino e ver só o que está abaixo de R$ 500.
- **E-mail:** resumo todo dia por volta das 7h, com o mais barato de cada semana; e, a cada busca, aviso quando aparecer passagem **abaixo de R$ 300** para qualquer destino (a mesma passagem não é avisada de novo, a não ser que o preço caia).

Tudo roda de graça no GitHub (Actions + Pages). Não precisa de servidor.

## Colocar no ar (uns 15 minutos, mais fácil no computador)

1. **Crie um repositório público** no GitHub, por exemplo `voos-rao`. O GitHub Pages gratuito exige repositório público. Ele só guarda preços públicos de passagens; a senha do e-mail fica em *Secrets*, que não aparecem para ninguém.
2. **Envie os arquivos.** Em *Add file → Upload files*, arraste todo o conteúdo desta pasta, inclusive a pasta `.github` (ela pode estar oculta no seu computador: mostre os arquivos ocultos). Se preferir, crie `.github/workflows/voos-rao.yml` em *Add file → Create new file* e cole o conteúdo.
3. **Crie uma senha de app do Gmail.** Conta Google → Segurança → ative a verificação em duas etapas → *Senhas de app* → crie uma chamada "Voos RAO" e copie os 16 caracteres. É essa senha que vai no passo seguinte, não a senha normal do Gmail.
4. **Cadastre os segredos** em *Settings → Secrets and variables → Actions → New repository secret*:

   | Nome | Valor |
   |---|---|
   | `EMAIL_REMETENTE` | o Gmail que envia, ex.: `voce@gmail.com` |
   | `EMAIL_SENHA_APP` | a senha de app do passo 3 |
   | `EMAIL_DESTINO` | quem recebe (opcional; se vazio, vai para o remetente; vários separados por vírgula) |

   Outro provedor de e-mail: em *Variables* crie `EMAIL_SMTP_HOST` e `EMAIL_SMTP_PORTA` (ex.: `smtp.office365.com` e `587`).
5. **Ative o painel:** *Settings → Pages → Source: GitHub Actions*.
6. **Teste:** *Actions → Voos RAO → Run workflow*, marque "Enviar o e-mail de resumo agora" e rode. Leva uns 5 minutos. O painel fica em `https://SEU-USUARIO.github.io/voos-rao/`.

Daí em diante roda sozinho nos três horários.

## Ajustes

Em `config.json`:

- `destinos`: a lista de destinos. Cada um tem nome, aeroportos (código IATA; Buenos Aires tem dois), país e grupo (usado no filtro do painel). Para incluir uma cidade, copie uma linha e troque os dados; `outros_nomes` ajuda quando o Google escreve o nome de outro jeito.
- `regioes`: as regiões do Explorar, com o identificador do Google. Brasil (`/m/015fr`) e América do Sul (`/m/06n3y`) cobrem a lista atual.
- `max_consultas_extras` (90): limite de buscas diretas por execução, para destinos que o Explorar não trouxe.
- `dias_a_frente` (28): quantos dias cada busca cobre. 28 = 4 semanas; cada dia a mais soma 2 consultas.
- `limite_painel` (500) e `limite_email` (300): os limites em reais.
- `max_escalas` (1): 0 para só voos diretos, 2 para aceitar até 2 conexões (aparecem mais cidades pequenas).

Para mudar os horários, edite a linha `cron` em `.github/workflows/voos-rao.yml` (horário UTC = Brasília + 3h) e o campo `horarios_coleta` do `config.json`, que é só o texto mostrado no painel.

## Como funciona

- **Fonte:** a busca *Explorar* do Google Voos, pela biblioteca `flights` (fli). Uma consulta "de RAO para o Brasil" numa data devolve dezenas de cidades, cada uma com o menor preço do dia; ficam só as da lista. Por dia de voo são 2 consultas (Brasil e América do Sul), então as 4 semanas custam 56 consultas por busca.
- **Busca direta:** se um destino da lista não veio no Explorar numa data, o coletor busca a rota RAO → destino direto, até `max_consultas_extras` por execução. Um destino que fica 5 datas seguidas sem voo é pulado no resto daquela execução.
- **Histórico de preços:** cada busca grava o preço de cada destino em `docs/data/precos/AAAA-MM-DD.json` (um arquivo por data de voo). O painel lê esse histórico: o preço atual, o da 1ª busca (para o ▲▼) e se o preço apareceu na última busca daquela data (se não apareceu, ele fica riscado).
- **E-mails já enviados:** ficam em `estado/estado.json`, para não repetir aviso.
- **Falhas:** o Google recusa parte das consultas do Explorar de vez em quando. A biblioteca tenta de novo, e o coletor ainda refaz no fim da busca o que falhou. Se nada funcionar, você recebe um e-mail avisando.

## Limitações

- O Google Voos não tem API oficial. Se o Google mudar o Explorar, a busca pode parar de funcionar até a biblioteca ser atualizada: troque a versão de `flights` em `requirements.txt` e rode de novo.
- O preço é o menor do dia para a cidade (em cidades com mais de um aeroporto, como São Paulo, vale o mais barato). O botão Comprar abre o aeroporto desse preço.
- Voos fretados de pacotes (ex.: Azul Viagens) não aparecem no Google Voos.
- Preço sem bagagem despachada; confira no site antes de comprar.
- O GitHub pode atrasar as execuções agendadas em alguns minutos.

## Rodar no seu computador

```bash
pip install -r requirements.txt
python coletor.py --sem-email       # busca de verdade e atualiza docs/data
python exemplo.py                   # ou: dados fictícios, só para ver o painel
python -m http.server -d docs 8000  # abra http://localhost:8000
```
