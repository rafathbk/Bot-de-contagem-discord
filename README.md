# Bot de contagem Discord

Um bot simples de contagem para um servidor Discord. Usa Python 3.12, discord.py e SQLite.

## Regras

- Só é aceite o inteiro esperado (o último número aceite + 1) e de um autor diferente do último número aceite.
- Qualquer erro recebe um aviso em português e não altera o número esperado. Não há recuperação, saltos, preenchimento de números em falta ou aceitação retroativa de mensagens já rejeitadas.
- O aviso tem dois botões persistentes: **Apagar** (apaga a mensagem errada) e **Dispensar** (fecha o aviso sem apagar a mensagem). Ambos exigem a permissão Gerir Mensagens no canal; não modificam a contagem nem as estatísticas. O cargo Vergonha da Contagem continua a ser atribuído ao último autor de um erro notificado.
- Uma mensagem rejeitada continua rejeitada mesmo se editada. Se alguém editar/apagar uma mensagem aceite, o bot regista a alteração e avisa; não reclassifica mensagens posteriores nem altera o número esperado. A moderação deve verificar a alteração.
- /verificar mostra o estado e erros pendentes; /ranking e /stats usam as tentativas registadas. /ping e /ola continuam disponíveis. /limpar só funciona fora do canal de contagem para proteger números aceites. /dado foi removido.

## Configuração

1. Cria ou usa a aplicação Discord existente e ativa **Message Content Intent** no Developer Portal.
2. Copia `.env.example` para `.env` e configura DISCORD_TOKEN e GUILD_ID. Nunca publiques o token. Opcionalmente fixa COUNTING_CHANNEL_ID para evitar mudar de canal inadvertidamente; por omissão escolhe o canal `count-to-N` com maior meta no arranque.
3. No canal, assegura Ver Canal, Ler Histórico, Enviar Mensagens, Gerir Mensagens. Para o cargo da vergonha, dá Gerir Cargos e coloca o cargo do bot acima desse cargo.
4. Apenas uma instância deve trabalhar sobre a mesma contagem.

### Desenvolvimento local

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
python bot.py
```

### Execução contínua (Docker Compose)

O servidor anfitrião deve ficar ligado e ter Docker/Compose e acesso ao Discord.

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f counting-bot
```

O container reinicia após falha do processo/reinício do host e mantém o SQLite e heartbeat no volume `counting-data`. Os logs JSON incluem arranque, ligação/desligamento, tentativas (ID, número, resultado), avisos, ações de moderação, erros e heartbeat de 30 s; não guardam conteúdo integral das mensagens nem o token. O healthcheck verifica prontidão do Discord, SQLite e heartbeat recente. Um estado `unhealthy` não causa por si só um reinício Docker: examina os logs. Não há serviço externo de alertas incluído. A ligação Discord tem reconexão automática.

```sh
docker compose exec counting-bot cat /data/health.json
docker compose restart counting-bot
docker compose down
```

### Migração (importante)

Para atualizar uma instalação existente, para primeiro o bot anterior e guarda uma cópia consistente do ficheiro contagem.db (incluindo os ficheiros WAL/SHM se existirem). No primeiro arranque a base nova importa o histórico do canal por ordem cronológica com as regras estritas, preservando também os erros já eliminados e o titular do cargo guardados na base antiga quando esta estiver disponível. Mensagens antigas podem ter sido anteriormente aceites pelo algoritmo permissivo; a posição estrita pode, portanto, ser inferior à posição antiga. Confirma /verificar antes de voltar a permitir novas mensagens. Não existe correção automática nem comando para saltar números.

**Migração de um canal já em curso:** se a primeira importação estrita não reproduzir a posição confirmada pelo bot antigo, mantém o bot parado. O utilitário local `migrate_legacy.py` permite corrigir essa importação histórica uma única vez, sem alterar as regras utilizadas nas novas mensagens. Indica a meta e o último número aceite que confirmaste independentemente no bot antigo. A primeira execução apenas apresenta a previsão; a segunda cria um backup SQLite consistente e aplica a alteração:

```sh
python migrate_legacy.py --target 2400 --expected-current 2386
python migrate_legacy.py --target 2400 --expected-current 2386 --apply
```

Os valores acima são um exemplo de migração. O utilitário recusa a operação se o histórico não reproduzir a posição confirmada, se já tiver sido migrado, ou se a decisão de uma mensagem posterior ao corte histórico tiver de mudar. Mantém as decisões de mensagens novas (incluindo as ações de moderação). O motor antigo existe apenas neste utilitário offline e não é utilizado pelo bot em funcionamento. Para uma instalação já migrada, transfere a base de dados corrigida para o volume Docker antes do primeiro arranque; não inicializes uma base vazia para o mesmo canal.

Para usar a base antiga ou já migrada com Docker, antes do primeiro `up`, copia a base parada e consistente para o volume, por exemplo:

```sh
docker compose build
docker compose run --rm --user root -v "$PWD/contagem.db:/migration.db:ro" counting-bot sh -c 'cp /migration.db /data/contagem.db && chown 10001:10001 /data/contagem.db'
```

Faz esta operação apenas se o volume ainda **não** tiver dados novos. Se o ficheiro antigo tiver WAL pendente, cria primeiro um backup consistente com SQLite (não copies apenas o ficheiro principal).

Posteriormente o bot lê apenas mensagens novas após o último ID registado; os veredictos anteriores persistem mesmo se forem editados ou apagados. O comando /verificar também verifica o histórico para detetar edições e eliminações que ocorreram enquanto o bot estava desligado, sem reconstruir os veredictos ou alterar a contagem. A entrega de avisos é tentada novamente após falhas, podendo repetir um aviso se o processo falhar entre o envio e a confirmação SQLite.
