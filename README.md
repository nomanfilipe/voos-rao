# Voos saindo de Ribeirão Preto (RAO)

Busca no Google Voos, 3 vezes por dia, as passagens que saem de Ribeirão Preto (RAO), com o preço por pessoa (só ida, 1 adulto, econômica). O painel tem três blocos:

1. **João Pessoa, 15 a 31 de março:** calendário dia a dia, o dia mais barato com botão Comprar, os 3 mais baratos e a tendência do menor preço a cada busca.
2. **Joinville, 15 a 30 de junho:** o mesmo, para Joinville.
3. **Brasil, próximos 7, 15 e 30 dias:** o menor preço de cada destino em cada janela, ordenado pela janela escolhida.

No topo, o status da última busca (se deu certo, quanto foi conferido e a próxima). As datas dos blocos 1 e 2 são buscadas em toda execução, antes do resto.

**Destinos do bloco Brasil (28):** São Paulo (Guarulhos e Congonhas), Campinas, Rio de Janeiro (Galeão e Santos Dumont), Belo Horizonte (Confins e Pampulha), Vitória, Ipatinga, Curitiba, Florianópolis, Porto Alegre, Joinville, Brasília, Goiânia, Cuiabá, Campo Grande, Salvador, Aracaju, Maceió, Recife, João Pessoa, Natal, Fortaleza, Jericoacoara, São Luís, Teresina, Porto Seguro, Ilhéus, Manaus e Belém. A lista fica em `config.json`. Dá para ter mais de uma cidade de saída (veja `origens` em Ajustes); com mais de uma, o painel mostra um seletor no topo.

- **Buscas:** 06:10, 12:10 e 18:10 (horário de Brasília): os dois períodos em foco e os próximos 30 dias. Cada busca leva até uns 40 minutos, porque o Google recusa parte das consultas e o coletor espera e tenta de novo.
- **Painel:** https://voos.filipenoman.com.br/
- **Aviso ao abrir:** quando o menor preço de João Pessoa ou de Joinville caiu desde a sua última visita, ou quando há uma busca nova.
- **Cores no bloco Brasil:** verde abaixo de R$ 500, vermelho abaixo de R$ 300. Todo preço abre o Google Voos na rota e na data.
- **E-mail:** desligado. Dá para ligar em `config.json` (`"email": true`), com os segredos do passo 4.

Tudo roda de graça no GitHub (Actions + Pages). Não precisa de servidor.

## Colocar no ar (uns 15 minutos, mais fácil no computador)

1. **Crie um repositório público** no GitHub, por exemplo `voos-rao`. O GitHub Pages gratuito exige repositório público. Ele só guarda preços públicos de passagens; a senha do e-mail fica em *Secrets*, que não aparecem para ninguém.
2. **Envie os arquivos.** Em *Add file → Upload files*, arraste todo o conteúdo desta pasta, inclusive a pasta `.github` (ela pode estar oculta no seu computador: mostre os arquivos ocultos). Se preferir, crie `.github/workflows/voos-rao.yml` em *Add file → Create new file* e cole o conteúdo.
3. **(Só se quiser e-mail.) Crie uma senha de app do Gmail.** Conta Google → Segurança → ative a verificação em duas etapas → *Senhas de app* → crie uma chamada "Voos RAO" e copie os 16 caracteres. É essa senha que vai no passo seguinte, não a senha normal do Gmail.
4. **(Só se quiser e-mail.) Cadastre os segredos** em *Settings → Secrets and variables → Actions → New repository secret*:

   | Nome | Valor |
   |---|---|
   | `EMAIL_REMETENTE` | o Gmail que envia, ex.: `voce@gmail.com` |
   | `EMAIL_SENHA_APP` | a senha de app do passo 3 |
   | `EMAIL_DESTINO` | quem recebe (opcional; se vazio, vai para o remetente; vários separados por vírgula) |

   Outro provedor de e-mail: em *Variables* crie `EMAIL_SMTP_HOST` e `EMAIL_SMTP_PORTA` (ex.: `smtp.office365.com` e `587`).
5. **Ative o painel:** *Settings → Pages → Source: GitHub Actions*.
6. **Teste:** *Actions → Voos RAO → Run workflow* e rode. Leva até uns 40 minutos. O painel fica em `https://SEU-USUARIO.github.io/voos-rao/`.

Daí em diante roda sozinho nos três horários.

## Ajustes

Em `config.json`:

- `origens`: as cidades de saída (código IATA e nome). Para incluir outra, acrescente aqui e também na linha `origem: [RAO]` de `.github/workflows/voos-rao.yml` (ex.: `[RAO, JOI]`); cada uma busca num computador separado do GitHub, ao mesmo tempo. Aeroportos pequenos podem não funcionar: em Ipatinga (IPN), por exemplo, o Google só mostra os voos depois que a página carrega no navegador, e a busca automática volta vazia.
- `focos`: os períodos em foco (blocos 1 e 2): destino (código do 1º aeroporto em `destinos`), título, início e fim. Para mudar a viagem, troque as datas aqui.
- `janelas` (7, 15, 30) e `dias_a_frente` (30): as janelas do bloco Brasil e quantos dias à frente são buscados.
- `destinos`: a lista de destinos. Cada um tem nome, aeroportos (código IATA; São Paulo tem dois), país e grupo (a região que aparece embaixo do nome). Para incluir uma cidade, copie uma linha e troque os dados; `outros_nomes` ajuda quando o Google escreve o nome de outro jeito.
- `regioes`: as regiões do Explorar, com o identificador do Google. Brasil (`/m/015fr`) cobre a lista atual.
- `max_consultas_extras` (320): limite de buscas diretas por execução, para destinos que o Explorar não trouxe.
- `tempo_max_min` (38): tempo máximo de busca por execução. O workflow corta em 50 minutos; deixe uma folga de uns 10.
- `explorar_fracao` (0.5): parte desse tempo que pode ir para o Explorar antes da busca direta.
- `limite_painel` (500) e `limite_email` (300): os limites em reais (o de 300 é o dos alertas).
- `email` (false): `true` para receber também por e-mail o resumo das 7h e os alertas.
- `max_escalas` (1): 0 para só voos diretos, 2 para aceitar até 2 conexões (aparecem mais cidades pequenas).

Para mudar os horários, edite a linha `cron` em `.github/workflows/voos-rao.yml` (horário UTC = Brasília + 3h) e o campo `horarios_coleta` do `config.json`, que é só o texto mostrado no painel.

## Como funciona

- **Fonte:** a busca *Explorar* do Google Voos, pela biblioteca `flights` (fli). Uma consulta "de RAO para o Brasil" numa data devolve dezenas de cidades, cada uma com o menor preço do dia; ficam só as da lista. Por dia de voo é 1 consulta, então os 30 dias custam 30 consultas por busca.
- **Focos:** as datas de João Pessoa e de Joinville são buscadas rota por rota em toda execução, antes do resto (33 consultas).
- **Busca direta:** o que o Explorar não trouxe é buscado rota por rota (RAO → destino numa data), até `max_consultas_extras` por execução, começando pelos pares data × destino conferidos há mais tempo. Assim as 3 execuções do dia se revezam e cobrem os 30 dias mesmo quando o Google recusa boa parte das consultas. Um destino com 8 buscas seguidas sem voo (em datas sorteadas) é pulado no resto daquela execução.
- **Histórico de preços:** cada busca grava o preço de cada destino em `docs/data/<saída>/precos/AAAA-MM-DD.json` (uma pasta por cidade de saída, um arquivo por data de voo). O painel lê esse histórico: o preço atual, o da 1ª busca (para o ▲▼) e se o voo ainda apareceu da última vez que o destino foi conferido naquela data (se sumiu, o preço fica riscado). Consulta recusada pelo Google não conta como conferida: o preço anterior continua valendo.
- **Status das buscas:** cada execução grava em `docs/data/<saída>/execucoes.json` quando rodou e quantos pares conferiu; o painel mostra as últimas.
- **Falhas:** o Google recusa boa parte das consultas que saem do GitHub, e recusa por fases. A cada 8 recusas seguidas o coletor espera 60 segundos e continua; depois de 4 esperas sem nenhum acerto, para e deixa o resto para a próxima execução. Se nada funcionar, o painel mostra a busca como sem dados e mantém os preços das anteriores.

## Limitações

- O Google Voos não tem API oficial. Se o Google mudar o Explorar, a busca pode parar de funcionar até a biblioteca ser atualizada: troque a versão de `flights` em `requirements.txt` e rode de novo.
- O preço é o menor do dia para a cidade (em cidades com mais de um aeroporto, como São Paulo, vale o mais barato). O botão Comprar abre o aeroporto desse preço.
- Voos fretados de pacotes (ex.: Azul Viagens) não aparecem no Google Voos.
- Preço sem bagagem despachada; confira no site antes de comprar.
- O GitHub pode atrasar as execuções agendadas em alguns minutos.

## Rodar no seu computador

```bash
pip install -r requirements.txt
python coletor.py --origem RAO      # busca de verdade e atualiza docs/data/RAO
python exemplo.py                   # ou: dados fictícios, só para ver o painel
python -m http.server -d docs 8000  # abra http://localhost:8000
```
