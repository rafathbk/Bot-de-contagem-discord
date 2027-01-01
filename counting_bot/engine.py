"""Regras da contagem (não depende do Discord)."""
import re

META_PADRAO = 2000  # só usada se o nome do canal não tiver número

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
    """Strict sequence: only the next number by a different author advances it."""

    def __init__(self, meta=META_PADRAO, atual=0, autor_atual=None):
        self.meta = meta
        self.atual = atual
        self.autor_atual = autor_atual

    @property
    def esperado(self):
        return self.atual + 1

    def adicionar(self, n, autor=None):
        esperado = self.esperado
        if self.atual >= self.meta:
            return "terminado", esperado
        if n != esperado:
            return "errado", esperado
        if self.atual and autor == self.autor_atual:
            return "seguida", esperado
        self.atual, self.autor_atual = n, autor
        return "certo", esperado

    def em_falta(self):
        # A contagem aceite é sempre consecutiva.
        return []


def ler_meta(nome):
    numero = re.search(r"count-to-(\d{1,6})", nome)
    return int(numero[1]) if numero and int(numero[1]) else META_PADRAO
