"""Regras da contagem (não depende do Discord)."""
import re

META_PADRAO = 2000  # só usada se o nome do canal não tiver número
# Muda para True se quiseres testar o bot sozinho
PERMITIR_SEGUIDAS = False

# Coisas com dígitos que não são números da contagem: menções, emojis,
# datas do Discord, comandos e links
LIXO = re.compile(
    r"<(?:@[!&]?|\#|a?:\w+:|t:|/[^:<>]+:)-?\d+(?::\w)?>|https?://\S+", re.VERBOSE
)
# Caracteres invisíveis e os que transformam 2 em 2️⃣
INVISIVEIS = re.compile("[\u200b-\u200d\u2060\ufe0f\u20e3]")
# -57, - 57 no início, ,5 e .5 (mas não "numero-57" nem "olha...57")
NEGATIVO = re.compile(r"(?<!\w)[-−–]\d|^\s*[-−–]\s*\d")
DECIMAL = re.compile(r"\d[.,]\d|(?<![\w.,])[.,]\d")


def ler_numero(texto):
    """Lê o número de uma mensagem. Devolve (numero, None) ou (None, motivo).

    Pode haver texto à volta ('n era 12?') e espaços entre algarismos
    ('2 7 0'), mas só pode haver um número, inteiro e positivo.
    """
    texto = INVISIVEIS.sub("", LIXO.sub(" @ ", texto))
    numeros = re.findall(r"\d+(?:\s+\d+)*", texto)
    if not numeros:
        return None, "a mensagem não tem nenhum número"
    if NEGATIVO.search(texto):
        return None, "não há números negativos"
    if DECIMAL.search(texto):
        return None, "não há números decimais"
    # ² ou ½ ao lado do número também contam como outro número
    if len(numeros) > 1 or any(c.isnumeric() and not c.isdecimal() for c in texto):
        return None, "só pode haver um número por mensagem"
    algarismos = "".join(numeros[0].split())
    if len(algarismos) > 9:
        return None, "esse número é grande demais"
    return int(algarismos), None


class Contagem:
    def __init__(self, meta=META_PADRAO):
        self.meta = meta
        self.vistos = set()
        self.atual = 0  # número mais alto já aceite
        self.autor_atual = None  # quem escreveu esse número
        # Números seguidos que ainda não foram aceites, e quem os escreveu. Se o
        # grupo continuar por aí, a contagem segue, para o bot não passar a
        # marcar toda a gente como errada.
        self.adiantados = []
        self.autores = set()
        self.ultimo_autor = None  # autor do último número da sequência

    @property
    def esperado(self):
        return self.atual + 1

    def grupo_seguiu(self):
        """O grupo continuou mesmo a partir dos números adiantados?"""
        if self.adiantados[0] <= self.esperado:
            return True  # não falta nada pelo meio
        quantos, pessoas = len(self.adiantados), len(self.autores)
        if self.adiantados[0] - self.esperado <= 10:
            return pessoas >= 2
        return quantos >= 5 and pessoas >= 2  # salto grande: mais exigente

    def aceitar(self, n, autor):
        self.vistos.add(n)
        self.atual = n
        self.autor_atual = self.ultimo_autor = autor

    def adicionar(self, n, autor=None):
        """Processa uma mensagem (n é None se não tiver um número válido).

        Devolve (resultado, esperado). O resultado é "certo", "recuperado"
        (preencheu um número em falta), "errado", "seguida" (a mesma pessoa
        duas vezes seguidas) ou "terminado".
        """
        esperado = self.esperado

        if n is not None and 1 <= n < self.atual and n not in self.vistos:
            self.vistos.add(n)
            return "recuperado", esperado
        if self.atual == self.meta:
            return "terminado", esperado
        if n is None:
            return "errado", esperado

        if n == esperado:
            if autor == self.autor_atual and not PERMITIR_SEGUIDAS and self.atual:
                # Fica à espera: outra pessoa pode repetir este ou seguir daqui
                if self.adiantados and self.adiantados[0] == n + 1:
                    self.adiantados.insert(0, n)
                elif not self.adiantados or self.adiantados[0] != n:
                    self.adiantados, self.autores = [n], set()
                self.autores.add(autor)
                self.ultimo_autor = autor
                return "seguida", esperado
            self.aceitar(n, autor)
            if self.adiantados and (
                self.adiantados[-1] <= n or self.adiantados[0] - n > 10
            ):
                self.adiantados = []
            return "certo", esperado

        if esperado < n <= self.meta:
            # O número anterior só falhou por ser da mesma pessoa: pode seguir
            if (
                self.adiantados
                and self.adiantados[0] == esperado
                and n in self.adiantados
                and autor != self.ultimo_autor
            ):
                self.vistos.update(range(esperado, n))
                self.aceitar(n, autor)
                self.adiantados = []
                return "certo", esperado
            if self.adiantados and n == self.adiantados[-1] + 1:
                mesma_pessoa = autor == self.ultimo_autor and not PERMITIR_SEGUIDAS
                self.adiantados.append(n)
                self.autores.add(autor)
                self.ultimo_autor = autor
                if self.grupo_seguiu():
                    if mesma_pessoa:
                        return "seguida", esperado
                    self.vistos.update(self.adiantados)
                    self.aceitar(n, autor)
                    self.adiantados = []
                    return "certo", esperado
            else:
                self.adiantados = [n]
                self.autores = {autor}
                self.ultimo_autor = autor
        return "errado", esperado

    def em_falta(self):
        return [x for x in range(1, self.atual) if x not in self.vistos]


def formatar(numeros):
    """[3, 5, 6, 7] -> '3, 5-7' (cortado para caber numa mensagem)."""
    grupos = []
    for n in sorted(numeros):
        if grupos and n == grupos[-1][1] + 1:
            grupos[-1][1] = n
        else:
            grupos.append([n, n])
    texto = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in grupos)
    return texto if len(texto) <= 300 else texto[:300].rsplit(",", 1)[0] + ", ..."