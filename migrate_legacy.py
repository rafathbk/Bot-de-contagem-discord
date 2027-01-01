"""One-time offline repair of a historical import made with strict rules.

This migration-only copy of the previous engine is never imported by the bot.
New messages are always evaluated by the strict engine.
"""
import argparse
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from counting_bot.engine import Contagem

PERMITIR_SEGUIDAS = False


class LegacyContagem:
    def __init__(self, meta):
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


def plan(db, scope, target, expected_current):
    state = dict(db.execute(
        "SELECT key, value FROM counting_state WHERE guild_id=? AND channel_id=?", scope))
    if not state.get("initialized") or "bootstrap_cutoff" not in state:
        raise ValueError("Database has no completed initial history import.")
    if state.get("legacy_history_migrated"):
        raise ValueError("This history has already been migrated.")
    cutoff = state["bootstrap_cutoff"]
    rows = db.execute(
        "SELECT * FROM counting_attempts WHERE guild_id=? AND channel_id=? ORDER BY message_id", scope
    ).fetchall()
    legacy = LegacyContagem(target)
    updates = []
    historical_results = Counter()
    for row in rows:
        if row["message_id"] > cutoff:
            break
        # An imported deleted-error tombstone is not a message to replay.
        if row["deleted"] and row["expected"] == 0 and row["number"] is None:
            continue
        if row["edited"] or row["deleted"]:
            raise ValueError("Historical messages changed after import; manual review required.")
        result, expected = legacy.adicionar(row["number"], row["author_id"])
        # The old bot treated recovered attempts as successful for statistics.
        result = "certo" if result == "recuperado" else result
        updates.append((result, expected, row["message_id"]))
        historical_results[result] += 1
    if legacy.atual != expected_current:
        raise ValueError(f"Legacy history reconstructs {legacy.atual}, not the confirmed {expected_current}.")
    count = Contagem(target, legacy.atual, legacy.autor_atual)
    live_updates = []
    for row in rows:
        if row["message_id"] <= cutoff:
            continue
        result, expected = count.adicionar(row["number"], row["author_id"])
        # Never turn a previously rejected live message into an accepted count.
        # If any live verdict would change, stop for manual review instead.
        if result != row["result"]:
            raise ValueError(f"Post-migration message {row['message_id']} would change verdict; manual review required.")
        live_updates.append((result, expected, row["message_id"]))
    return updates, live_updates, historical_results, count.atual


def migrate(path, target, expected_current, apply=False, backup_dir=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError("Existing SQLite database not found.")
    if not 0 <= expected_current <= target:
        raise ValueError("Confirmed current number must be between zero and target.")
    # A caller must stop the bot before applying. IMMEDIATE additionally
    # prevents another SQLite writer during validation, backup, and update.
    db = sqlite3.connect(path.as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        scopes = db.execute("SELECT DISTINCT guild_id, channel_id FROM counting_attempts").fetchall()
        if len(scopes) != 1:
            raise ValueError("Exactly one counting channel must be present for this repair.")
        scope = tuple(scopes[0])
        historical, live, results, current = plan(db, scope, target, expected_current)
        summary = {"historical": len(historical), "live": len(live), "results": dict(results),
                   "current": current, "next": current + 1, "backup": None}
        if not apply:
            return summary
        backup_dir = Path(backup_dir or path.parent / "data" / "migration-backups")
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"{path.stem}-before-legacy-migration-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.db"
        # SQLite's backup API includes committed contents of any WAL file.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(backup_path)) as backup:
                reader.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity check failed; no migration applied.")
        # Clear historical verdicts before updating so unique accepted-number
        # constraints cannot conflict with a row still carrying its old verdict.
        db.executemany("UPDATE counting_attempts SET result='__migration__' WHERE guild_id=? AND channel_id=? AND message_id=?",
                       [(*scope, message_id) for _, _, message_id in historical])
        db.executemany("UPDATE counting_attempts SET result=?, expected=? WHERE guild_id=? AND channel_id=? AND message_id=?",
                       [(result, expected, *scope, message_id) for result, expected, message_id in historical + live])
        actual = db.execute("SELECT COALESCE(MAX(number),0) FROM counting_attempts WHERE guild_id=? AND channel_id=? AND result='certo'", scope).fetchone()[0]
        if actual != current or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Migration validation failed; rolled back.")
        db.execute("INSERT INTO counting_state VALUES (?,?,?,?)", (*scope, "legacy_history_migrated", 1))
        db.commit()
        summary["backup"] = str(backup_path)
        return summary
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="contagem.db")
    parser.add_argument("--target", type=int, required=True)
    parser.add_argument("--expected-current", type=int, required=True,
                        help="Last accepted number confirmed independently in the old counting channel")
    parser.add_argument("--apply", action="store_true", help="Apply only with the bot stopped; creates a backup")
    args = parser.parse_args()
    try:
        print(migrate(args.database, args.target, args.expected_current, args.apply))
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Migration refused: {error}\n")


if __name__ == "__main__":
    main()
