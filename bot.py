import asyncio
import logging
import os
import random
import re
import sqlite3
from collections import Counter
from datetime import timedelta
from pathlib import Path

import discord
from discord import app_commands
from dotenv import load_dotenv

from contagem import META_PADRAO, Contagem, formatar, ler_numero

# Lê o ficheiro .env que está na mesma pasta
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")
CANAL_CONTAGEM = "count-to-"  # o número a seguir é a meta (count-to-2100)
CARGO_VERGONHA = "Vergonha da Contagem"
MARCOS = (100, 500, 1000)
FICHEIRO_BD = Path(__file__).with_name("contagem.db")
# Ignora avisos do sistema, como "X criou o tópico 57"
TIPOS_VALIDOS = (discord.MessageType.default, discord.MessageType.reply)


def ler_meta(nome):
    """'count-to-2100' -> 2100"""
    numero = re.search(re.escape(CANAL_CONTAGEM) + r"(\d{1,6})", nome)
    return int(numero[1]) if numero and int(numero[1]) else META_PADRAO


class Memoria:
    """Guarda o que não se consegue saber só a ler o canal."""

    def __init__(self, ficheiro):
        self.bd = sqlite3.connect(ficheiro)
        self.bd.execute(
            "CREATE TABLE IF NOT EXISTS erros_apagados (id INTEGER PRIMARY KEY, autor INTEGER)"
        )
        self.bd.execute(
            "CREATE TABLE IF NOT EXISTS estado (chave TEXT PRIMARY KEY, valor INTEGER)"
        )

    def ler(self, chave):
        linha = self.bd.execute(
            "SELECT valor FROM estado WHERE chave = ?", (chave,)
        ).fetchone()
        return linha[0] if linha else None

    def guardar(self, chave, valor):
        with self.bd:
            self.bd.execute("REPLACE INTO estado VALUES (?, ?)", (chave, valor))

    def guardar_erros(self, erros):
        with self.bd:
            self.bd.executemany(
                "INSERT OR IGNORE INTO erros_apagados VALUES (?, ?)", erros
            )

    def erros_apagados(self):
        return self.bd.execute("SELECT id, autor FROM erros_apagados").fetchall()


class MeuBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # necessário para ler os números
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.canal = None
        self.meta = META_PADRAO
        self.numeros = {}  # id da mensagem -> (número, motivo, id do autor)
        self.ultima_do_bot = None  # última mensagem do bot no canal
        self.aceites = []  # (id da mensagem, id do autor) dos números certos
        self.trinco = asyncio.Lock()
        self.trinco_cargo = asyncio.Lock()
        self.memoria = Memoria(FICHEIRO_BD)

    async def setup_hook(self):
        # Faz os botões funcionar mesmo depois de reiniciar o bot
        self.add_dynamic_items(BotaoApagar)
        # Regista os comandos apenas no teu servidor
        servidor = discord.Object(id=int(GUILD_ID))
        self.tree.copy_global_to(guild=servidor)
        comandos = await self.tree.sync(guild=servidor)
        print(f"{len(comandos)} comandos registados")

    async def on_ready(self):
        print(f"Ligado como {self.user}")
        servidor = self.get_guild(int(GUILD_ID))
        if servidor is None:
            print("O bot não está no servidor indicado em GUILD_ID")
            return
        canais = [c for c in servidor.text_channels if CANAL_CONTAGEM in c.name]
        if not canais:
            print(f"Não encontrei nenhum canal com {CANAL_CONTAGEM} no nome")
            return
        # Se houver vários, usa o que tem a meta mais alta
        canal = max(canais, key=lambda c: ler_meta(c.name))
        self.meta = ler_meta(canal.name)
        print(f"A usar o canal #{canal.name} (meta: {self.meta})")
        if len(canais) > 1:
            print("⚠️ Há vários canais de contagem, estou a ignorar os outros")

        pode = canal.permissions_for(servidor.me)
        necessarias = {
            "Ver Canal": pode.view_channel,
            "Ler Histórico de Mensagens": pode.read_message_history,
            "Enviar Mensagens": pode.send_messages,
            "Gerir Mensagens (botão de apagar)": pode.manage_messages,
            "Gerir Cargos (cargo da vergonha)": pode.manage_roles,
        }
        faltam = [nome for nome, tem in necessarias.items() if not tem]
        if faltam:
            print(f"⚠️ Faltam permissões em #{canal.name}: {', '.join(faltam)}")
        if not (pode.view_channel and pode.read_message_history):
            return  # sem histórico, o bot ia achar que a contagem está no 1

        contagem, erros = await self.ler_historico(canal)
        print(f"Contagem vai em {contagem.atual}")
        print(f"Em falta: {formatar(contagem.em_falta()) or 'nenhum'}")

        # Avisa no canal sobre os erros feitos com o bot desligado. Na primeira
        # vez mostra os antigos, mas sem notificar ninguém.
        visto = self.memoria.ler("ultima_vista") or self.ultima_do_bot
        if visto is not None:
            erros = [e for e in erros if e[0] > visto]
        if self.numeros:
            self.memoria.guardar("ultima_vista", max(visto or 0, *self.numeros))
        if erros:
            await self.avisar(
                "👋 Estou de volta!\n"
                + resumo_erros(canal, erros)
                + f"\nO próximo número é o **{contagem.esperado}**.",
                notificar=visto is not None,
                view=botoes_apagar(erros),
            )
            if visto is not None:
                await self.dar_vergonha(erros[-1][1])

    async def avisar(self, texto, resposta_a=None, notificar=True, view=None):
        """Envia uma mensagem para o canal da contagem."""
        referencia = None
        if resposta_a is not None:
            # Se a mensagem já tiver sido apagada, envia à mesma
            referencia = resposta_a.to_reference(fail_if_not_exists=False)
        try:
            await self.canal.send(
                texto,
                reference=referencia,
                view=view,
                mention_author=False,  # a menção no texto já notifica
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=notificar
                ),
            )
        except discord.Forbidden:
            print(f"⚠️ Sem permissão para enviar mensagens em #{self.canal.name}")
        except discord.HTTPException as erro:
            print(f"⚠️ Não consegui enviar o aviso: {erro}")

    async def ler_historico(self, canal):
        """Lê o canal todo e devolve (contagem, erros)."""
        async with self.trinco:
            # As mensagens que chegarem durante a leitura esperam pelo trinco
            anterior, self.canal = self.canal, canal
            numeros = {}
            ultima_do_bot = None
            try:
                async for msg in canal.history(limit=None):
                    if msg.author.id == self.user.id:
                        ultima_do_bot = max(ultima_do_bot or 0, msg.id)
                    if not msg.author.bot and msg.type in TIPOS_VALIDOS:
                        numeros[msg.id] = (*ler_numero(msg.content), msg.author.id)
            except discord.HTTPException:
                self.canal = anterior
                raise
            self.numeros = numeros
            self.ultima_do_bot = ultima_do_bot
            return self.calcular()

    def calcular(self, sem=None):
        """Revê a contagem toda, opcionalmente sem uma das mensagens."""
        # Os ids do Discord são cronológicos, por isso ordenar por id chega
        contagem = Contagem(self.meta)
        erros = []  # (id da mensagem, id do autor, o que fez, esperado)
        aceites = []
        for id_msg in sorted(self.numeros):
            if id_msg == sem:
                continue
            n, motivo, id_autor = self.numeros[id_msg]
            resultado, esperado = contagem.adicionar(n, id_autor)
            if resultado in ("certo", "recuperado"):
                aceites.append((id_msg, id_autor))
            else:
                feito = motivo or f"escreveu **{n}**"
                if resultado == "seguida":
                    feito = f"contou duas vezes seguidas (**{n}**)"
                erros.append((id_msg, id_autor, feito, esperado))
        if sem is None:
            self.aceites = aceites
        return contagem, erros

    def esquecer(self, ids):
        """Tira mensagens apagadas da contagem, mas lembra-se dos erros."""
        ids = [i for i in ids if i in self.numeros]
        if ids:
            _, erros = self.calcular()
            self.memoria.guardar_erros([e[:2] for e in erros if e[0] in ids])
            for id_msg in ids:
                del self.numeros[id_msg]

    def historial(self):
        """Devolve (contagem, [(id da mensagem, id do autor, certo?), ...])."""
        contagem, erros = self.calcular()
        jogadas = [(i, autor, True) for i, autor in self.aceites]
        jogadas += [(e[0], e[1], False) for e in erros]
        jogadas += [
            (i, autor, False)
            for i, autor in self.memoria.erros_apagados()
            if i not in self.numeros
        ]
        return contagem, sorted(jogadas)

    def previsao(self, contagem):
        """Estima quando acaba, com base nos últimos 50 números certos."""
        recentes = self.aceites[-50:]
        if len(recentes) < 2 or contagem.atual >= self.meta:
            return None
        agora = discord.utils.utcnow()
        passado = agora - discord.utils.snowflake_time(recentes[0][0])
        dias = passado.total_seconds() / 86400 / len(recentes)
        dias *= self.meta - contagem.atual
        if dias > 3650:
            return "Ao ritmo atual, ainda faltam mais de 10 anos 💀"
        fim = discord.utils.format_dt(agora + timedelta(days=dias), "D")
        return f"Ao ritmo atual, acabam a {fim}."

    async def dar_vergonha(self, id_autor):
        """Passa o cargo da vergonha para quem errou por último."""
        servidor = self.canal.guild
        async with self.trinco_cargo:
            try:
                cargo = discord.utils.get(servidor.roles, name=CARGO_VERGONHA)
                if cargo is None:
                    cargo = await servidor.create_role(
                        name=CARGO_VERGONHA, colour=discord.Colour.dark_gold()
                    )
                anterior = self.memoria.ler("vergonha")
                if anterior is not None and anterior != id_autor:
                    try:
                        membro = await servidor.fetch_member(anterior)
                        await membro.remove_roles(cargo)
                    except discord.NotFound:
                        pass  # já saiu do servidor
                membro = await servidor.fetch_member(id_autor)
                await membro.add_roles(cargo)
                self.memoria.guardar("vergonha", id_autor)
            except discord.Forbidden:
                print(
                    f"⚠️ Não consegui dar o cargo {CARGO_VERGONHA}: dá-me a permissão "
                    "Gerir Cargos e põe o meu cargo acima desse"
                )
            except discord.HTTPException as erro:
                print(f"⚠️ Não consegui dar o cargo {CARGO_VERGONHA}: {erro}")

    async def on_message(self, message):
        if self.canal is None or message.channel.id != self.canal.id:
            return
        if message.author.bot or message.type not in TIPOS_VALIDOS:
            return
        n, motivo = ler_numero(message.content)

        async with self.trinco:
            if self.canal is None or message.id in self.numeros:
                return
            contagem, _ = self.calcular()
            antes = contagem.atual
            resultado, esperado = contagem.adicionar(n, message.author.id)
            self.numeros[message.id] = (n, motivo, message.author.id)
            if resultado in ("certo", "recuperado"):
                self.aceites.append((message.id, message.author.id))
            self.memoria.guardar("ultima_vista", message.id)

        textos = {
            "errado": f"escreveste mal o número, agora era o **{esperado}**!"
            + (f" ({motivo})" if motivo else ""),
            "seguida": "não podes contar duas vezes seguidas! "
            f"O **{esperado}** tem de ser outra pessoa.",
            "terminado": f"a contagem já acabou no {self.meta}!",
        }
        if resultado in textos:
            await self.avisar(
                f"❌ {message.author.mention} {textos[resultado]}",
                resposta_a=message,
                view=botoes_apagar([(message.id,)]),
            )
            await self.dar_vergonha(message.author.id)
        elif resultado == "recuperado":
            await self.avisar(
                f"✅ O **{n}** estava em falta e já está resolvido.",
                resposta_a=message,
            )

        for marco in MARCOS:
            if antes < marco <= contagem.atual:
                texto = f"🏆 Chegaram ao **{marco}**! Faltam {self.meta - contagem.atual}."
                await self.avisar(f"{texto} {self.previsao(contagem) or ''}")
        if resultado in ("certo", "recuperado") and len(contagem.vistos) == self.meta:
            await self.avisar(f"🎉 Chegaram a {self.meta} sem números em falta!")

    # Se mudarem o nome do canal, a meta muda logo, sem reiniciar
    async def on_guild_channel_update(self, antes, depois):
        if self.canal is None or depois.id != self.canal.id:
            return
        async with self.trinco:
            self.canal = depois
            if CANAL_CONTAGEM not in depois.name:
                return
            self.meta = ler_meta(depois.name)
        if antes.name != depois.name:
            print(f"O canal agora é #{depois.name} (meta: {self.meta})")

    # Se alguém corrigir ou apagar uma mensagem, a contagem acompanha
    async def on_raw_message_edit(self, payload):
        if self.canal is None or payload.channel_id != self.canal.id:
            return
        if "content" not in payload.data:
            return
        id_msg = payload.message_id
        async with self.trinco:
            if id_msg not in self.numeros:
                return
            antigo = self.numeros[id_msg]
            novo = (*ler_numero(payload.data["content"]), antigo[2])
            if novo == antigo:
                return
            antes = {e[0] for e in self.calcular()[1]}
            self.numeros[id_msg] = novo
            erros = {e[0]: e for e in self.calcular()[1]}

        # Avisa se a edição estragou uma mensagem que estava certa
        if id_msg in erros and id_msg not in antes:
            await self.avisar(
                f"❌ <@{antigo[2]}> editaste uma mensagem que estava certa, "
                f"aí era o **{erros[id_msg][3]}**!",
                resposta_a=self.canal.get_partial_message(id_msg),
            )

    async def on_raw_message_delete(self, payload):
        async with self.trinco:
            self.esquecer([payload.message_id])

    async def on_raw_bulk_message_delete(self, payload):
        async with self.trinco:
            self.esquecer(payload.message_ids)


def resumo_erros(canal, erros):
    """Lista quem se enganou nas últimas 8 mensagens erradas."""
    linhas = [f"⚠️ Mensagens erradas: {len(erros)}"]
    if len(erros) > 8:
        linhas[0] += " (mostro as últimas 8)"
    for i, (id_msg, id_autor, feito, esperado) in enumerate(erros[-8:], 1):
        link = canal.get_partial_message(id_msg).jump_url
        devia = f"era o **{esperado}**" if esperado <= bot.meta else "já tinha acabado"
        linhas.append(f"**{i}.** <@{id_autor}>: {feito}, {devia} ([ver]({link}))")
    return "\n".join(linhas)


def botoes_apagar(erros):
    """Um botão para apagar cada mensagem errada (máximo 8)."""
    view = discord.ui.View(timeout=None)
    erros = erros[-8:]
    for i, erro in enumerate(erros, 1):
        texto = f"Apagar {i}" if len(erros) > 1 else "Apagar mensagem errada"
        view.add_item(BotaoApagar(erro[0], texto))
    return view


class BotaoApagar(
    discord.ui.DynamicItem[discord.ui.Button], template=r"apagar:(?P<id>\d+)"
):
    def __init__(self, id_msg, texto="Apagar"):
        self.id_msg = id_msg
        super().__init__(
            discord.ui.Button(label=texto, emoji="🗑️", custom_id=f"apagar:{id_msg}")
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]), item.label)

    async def callback(self, interaction):
        bot = interaction.client

        async def recusar(texto):
            await interaction.followup.send(texto, ephemeral=True)

        await interaction.response.defer()
        if bot.canal is None:
            return await recusar("Ainda estou a arrancar, tenta daqui a pouco.")

        async with bot.trinco:
            if self.id_msg in bot.numeros:
                autor = bot.numeros[self.id_msg][2]
                moderador = bot.canal.permissions_for(interaction.user).manage_messages
                if interaction.user.id != autor and not moderador:
                    return await recusar(
                        "Só quem escreveu a mensagem ou um moderador a pode apagar."
                    )
                # Entretanto a mensagem pode ter sido corrigida ou aproveitada
                com, _ = bot.calcular()
                sem, _ = bot.calcular(sem=self.id_msg)
                if com.vistos != sem.vistos:
                    return await recusar(
                        "Esta mensagem já faz parte da contagem. "
                        "Se a apagasse, ficava um número em falta."
                    )
                try:
                    await bot.canal.get_partial_message(self.id_msg).delete()
                except discord.NotFound:
                    pass  # alguém já a apagou
                except discord.HTTPException:
                    return await recusar(
                        "Não consegui apagar. Confirma que tenho a permissão "
                        "Gerir Mensagens neste canal."
                    )
                bot.esquecer([self.id_msg])

            # Mantém só os botões das mensagens que ainda existem
            aviso = interaction.message
            linhas = aviso.content.split("\n")
            view = discord.ui.View(timeout=None)
            for fila in aviso.components:
                for botao in fila.children:
                    id_msg = int(botao.custom_id.split(":")[1])
                    if id_msg in bot.numeros:
                        view.add_item(BotaoApagar(id_msg, botao.label))
                        continue
                    for i, linha in enumerate(linhas):
                        if f"/{id_msg})" in linha:
                            linhas[i] = linha.split(" ")[0] + " 🗑️ apagada"

            if view.children:
                await interaction.edit_original_response(
                    content="\n".join(linhas), view=view
                )
                return
            await interaction.edit_original_response(
                content="🗑️ Apagado. Este aviso desaparece daqui a 15 segundos.",
                view=None,
            )
        await aviso.delete(delay=15)


bot = MeuBot()


@bot.tree.command(name="ping", description="Mostra a latência do bot")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"Pong! {round(bot.latency * 1000)} ms")


@bot.tree.command(name="ola", description="O bot cumprimenta-te")
async def ola(interaction: discord.Interaction):
    await interaction.response.send_message(f"Olá, {interaction.user.mention}!")


@bot.tree.command(name="dado", description="Lança um dado")
@app_commands.describe(lados="Número de lados do dado (6 por omissão)")
async def dado(
    interaction: discord.Interaction,
    lados: app_commands.Range[int, 2, 1000] = 6,
):
    resultado = random.randint(1, lados)
    await interaction.response.send_message(f"🎲 Saiu **{resultado}** (1 a {lados})")


@bot.tree.command(name="verificar", description="Procura erros em toda a contagem")
@app_commands.guild_only()
async def verificar(interaction: discord.Interaction):
    if bot.canal is None:
        await interaction.response.send_message(
            "Não tenho acesso ao canal da contagem.", ephemeral=True
        )
        return
    await interaction.response.defer()
    contagem, erros = await bot.ler_historico(bot.canal)
    em_falta = contagem.em_falta()
    linhas = [f"📊 A contagem vai em **{contagem.atual}** de {bot.meta}."]
    if em_falta:
        linhas.append(f"❌ Em falta ({len(em_falta)}): {formatar(em_falta)}")
    else:
        linhas.append("✅ Não falta nenhum número.")
    if erros:
        linhas.append(resumo_erros(bot.canal, erros))
    # Mostra os nomes sem notificar as pessoas
    await interaction.followup.send(
        "\n".join(linhas),
        allowed_mentions=discord.AllowedMentions.none(),
        **({"view": botoes_apagar(erros)} if erros else {}),
    )


@bot.tree.command(name="ranking", description="Quem contou mais e quem errou mais")
@app_commands.guild_only()
async def ranking(interaction: discord.Interaction):
    if bot.canal is None:
        await interaction.response.send_message(
            "Não tenho acesso ao canal da contagem.", ephemeral=True
        )
        return
    async with bot.trinco:
        contagem, jogadas = bot.historial()
        previsao = bot.previsao(contagem)

    linhas = [f"📊 A contagem vai em **{contagem.atual}** de {bot.meta}."]
    for titulo, certo in (("🏆 **Mais números**", True), ("💀 **Mais erros**", False)):
        linhas.append(titulo)
        top = Counter(autor for _, autor, c in jogadas if c == certo).most_common(10)
        linhas += [f"{i}. <@{autor}>: {n}" for i, (autor, n) in enumerate(top, 1)]
        if not top:
            linhas.append("Ninguém, por enquanto.")
    if previsao:
        linhas.append(f"📅 {previsao}")
    await interaction.response.send_message(
        "\n".join(linhas), allowed_mentions=discord.AllowedMentions.none()
    )


@bot.tree.command(name="stats", description="Precisão e melhor sequência")
@app_commands.describe(pessoa="De quem queres ver (tu, por omissão)")
@app_commands.guild_only()
async def stats(
    interaction: discord.Interaction, pessoa: discord.Member | None = None
):
    if bot.canal is None:
        await interaction.response.send_message(
            "Não tenho acesso ao canal da contagem.", ephemeral=True
        )
        return
    pessoa = pessoa or interaction.user
    async with bot.trinco:
        _, todas = bot.historial()
    jogadas = [certo for _, autor, certo in todas if autor == pessoa.id]
    if not jogadas:
        texto = f"{pessoa.mention} ainda não contou nada."
    else:
        certos = sum(jogadas)
        melhor = atual = 0
        for certo in jogadas:
            atual = atual + 1 if certo else 0
            melhor = max(melhor, atual)
        texto = (
            f"📈 {pessoa.mention}\n"
            f"Números certos: **{certos}**\n"
            f"Erros: **{len(jogadas) - certos}**\n"
            f"Precisão: **{100 * certos / len(jogadas):.1f}%**\n"
            f"Melhor sequência sem erros: **{melhor}** (atual: {atual})"
        )
    await interaction.response.send_message(
        texto, allowed_mentions=discord.AllowedMentions.none()
    )


@bot.tree.command(name="limpar", description="Apaga as últimas mensagens do canal")
@app_commands.describe(quantidade="Quantas mensagens apagar (1 a 100)")
@app_commands.guild_only()
@app_commands.default_permissions(manage_messages=True)
@app_commands.checks.has_permissions(manage_messages=True)
@app_commands.checks.bot_has_permissions(
    manage_messages=True, read_message_history=True
)
async def limpar(
    interaction: discord.Interaction,
    quantidade: app_commands.Range[int, 1, 100],
):
    # Apagar pode demorar mais de 3 s, por isso avisamos o Discord primeiro
    await interaction.response.defer(ephemeral=True)
    apagadas = await interaction.channel.purge(limit=quantidade)
    await interaction.followup.send(f"{len(apagadas)} mensagens apagadas.")


@bot.tree.error
async def ao_falhar(
    interaction: discord.Interaction, erro: app_commands.AppCommandError
):
    if isinstance(erro, app_commands.MissingPermissions):
        texto = "Não tens permissão para usar este comando."
    elif isinstance(erro, app_commands.BotMissingPermissions):
        texto = "Faltam-me permissões neste canal para fazer isso."
    else:
        logging.error("Erro num comando", exc_info=erro)
        texto = "Ocorreu um erro. Vê o terminal para mais detalhes."

    if interaction.response.is_done():
        await interaction.followup.send(texto, ephemeral=True)
    else:
        await interaction.response.send_message(texto, ephemeral=True)


if __name__ == "__main__":
    if not TOKEN or not GUILD_ID:
        raise SystemExit("Falta DISCORD_TOKEN ou GUILD_ID no ficheiro .env")
    bot.run(TOKEN, root_logger=True)