"""Bounded transcript extraction and deterministic lexical file-card ranking."""

from __future__ import annotations

import collections
import hashlib
import json
import math
import re
import sqlite3
import zlib
from collections.abc import Iterator

FIELDS = ("title", "first_user", "users", "assistant", "last_assistant", "tool")
WEIGHTS = (3, 2, 1, 1, 1, 0.3)
TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CONTEXT = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<system-reminder>",
    "<user_instructions>",
    "<INSTRUCTIONS>",
    "<permissions instructions>",
    "<collaboration_mode>",
    "<recommended_plugins>",
)


def tokens(text: str) -> Iterator[str]:
    for match in TOKEN.finditer(text.lower()):
        word = match.group()
        if len(word) > 256:
            continue
        yield word
        if "-" in word:
            yield from word.split("-")


class Thin:
    def __init__(self, limit: int):
        self.limit = limit
        self.stride = 1
        self.n = 0
        self.kept: list[str] = []

    def add(self, item: str) -> None:
        if self.n % self.stride == 0:
            self.kept.append(item)
        if len(self.kept) > self.limit:
            self.kept = self.kept[::2]
            self.stride *= 2
        self.n += 1


class Accumulator:
    def __init__(self):
        self.first: str | None = None
        self.users: list[str] = []
        self.assistant = Thin(16)
        self.tool = Thin(10)
        self.last = ""

    def add(self, role: str, kind: str, text: str, agent: str) -> None:
        if kind == "user_prompt":
            if agent in ("codex", "factory") and text.lstrip().startswith(CONTEXT):
                return
            if self.first is None:
                self.first = text[:6000]
            elif len(self.users) < 6:
                self.users.append(text[:1000])
        elif kind == "assistant_text" and role == "assistant":
            self.assistant.add(text[:800])
            self.last = text[:4000]
        elif kind == "tool_output":
            self.tool.add(text[:400])

    def fields(self) -> dict[str, str]:
        first = self.first or ""
        return dict(
            zip(
                FIELDS,
                (
                    first.split("\n", 1)[0][:100],
                    first,
                    "\n".join(self.users),
                    "\n".join(self.assistant.kept),
                    self.last,
                    "\n".join(self.tool.kept),
                ),
            )
        )

    def dumps(self) -> str:
        return json.dumps(
            {
                "first": self.first,
                "users": self.users,
                "last": self.last,
                "assistant": vars(self.assistant),
                "tool": vars(self.tool),
            }
        )

    @classmethod
    def loads(cls, data: str) -> Accumulator:
        value = json.loads(data)
        out = cls()
        out.first, out.users, out.last = value["first"], value["users"], value["last"]
        if (
            out.first is not None
            and (not isinstance(out.first, str) or len(out.first) > 6000)
            or not isinstance(out.last, str)
            or len(out.last) > 4000
            or not isinstance(out.users, list)
            or len(out.users) > 6
            or any(not isinstance(text, str) or len(text) > 1000 for text in out.users)
        ):
            raise ValueError("invalid card accumulator")
        for name in ("assistant", "tool"):
            thin = getattr(out, name)
            saved = value[name]
            cap = 800 if name == "assistant" else 400
            if (
                not isinstance(saved, dict)
                or saved.get("limit") != thin.limit
                or type(saved.get("n")) is not int
                or saved["n"] < 0
                or type(saved.get("stride")) is not int
                or saved["stride"] < 1
                or saved["stride"] & (saved["stride"] - 1)
                or not isinstance(saved.get("kept"), list)
                or len(saved["kept"]) > thin.limit
                or any(
                    not isinstance(text, str) or len(text) > cap
                    for text in saved["kept"]
                )
            ):
                raise ValueError("invalid card sampler")
            thin.n, thin.stride, thin.kept = saved["n"], saved["stride"], saved["kept"]
        return out


def analyze(fields: dict[str, str]) -> dict:
    return {f: dict(collections.Counter(tokens(fields[f]))) for f in FIELDS}


def query_terms(query: str) -> list[str]:
    return sorted(set(tokens(query)))


def score(
    fields: dict, terms: list[str], n: int, df: dict, totals: dict, expired=None
) -> float:
    result = 0.0
    lengths = {field: sum(fields[field].values()) for field in FIELDS}
    averages = {
        field: totals[field] / max(n, 1) if totals[field] else 1e-9 for field in FIELDS
    }
    for term in terms:
        if expired is not None and expired():
            raise TimeoutError
        tf = 0.0
        for field, weight in zip(FIELDS, WEIGHTS):
            counts = fields[field]
            length = lengths[field]
            avg = averages[field]
            tf += weight * counts.get(term, 0) / (1 - 0.75 + 0.75 * length / avg)
        if tf > 0:
            freq = df.get(term, 0)
            result += math.log(1 + (n - freq + 0.5) / (freq + 0.5)) * tf / (1.2 + tf)
    return result


def fuse(hits: list, scores: list[float]) -> list:
    count = min(len(hits), 120)
    order = sorted(range(count), key=lambda i: (-scores[i], i))
    ranks = {i: rank for rank, i in enumerate(order, 1)}
    order = sorted(
        range(count),
        key=lambda i: (1 / (10 + i + 1) + 1 / (10 + ranks[i]), -i),
        reverse=True,
    )
    return [hits[i] for i in order] + hits[count:]


SCHEMA = """
CREATE TABLE IF NOT EXISTS file_cards(
 file TEXT PRIMARY KEY, store_off INTEGER NOT NULL, content_off INTEGER NOT NULL,
 guard BLOB NOT NULL, accumulator BLOB NOT NULL, analyzed BLOB NOT NULL, digest BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS file_cards_digest ON file_cards(file, digest);
CREATE TABLE IF NOT EXISTS card_df(term TEXT PRIMARY KEY, files INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS card_totals(field TEXT PRIMARY KEY, tokens INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS card_meta(id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
 n INTEGER NOT NULL, revision INTEGER NOT NULL);
INSERT OR IGNORE INTO card_meta VALUES(1, 1, 0, 0);
"""


class InvalidCard(ValueError):
    """Unusable card data. Never include transcript text in the error."""


def unpack(state: str, data: bytes, digest: bytes) -> dict:
    if hashlib.sha256(state.encode() + data).digest() != digest:
        raise InvalidCard("card checksum mismatch")
    try:
        fields = json.loads(zlib.decompress(data))
        if set(fields) != set(FIELDS) or any(
            not isinstance(counts, dict)
            or any(
                not isinstance(t, str) or type(n) is not int or n <= 0
                for t, n in counts.items()
            )
            for counts in fields.values()
        ):
            raise ValueError
        return fields
    except (ValueError, TypeError, zlib.error):
        raise InvalidCard("invalid analyzed card") from None


class Store:
    """Cards and exact corpus statistics, owned by the driver's transaction."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def create(self, *, bootstrap: bool = True) -> None:
        """Add tables; writers may defer the corpus scan until work is admitted."""
        # Writer-only bootstrap. Unlike executescript, this preserves the driver's
        # transaction, including rollback of a schema upgrade and its completion proof.
        self.db.execute("SAVEPOINT card_bootstrap")
        try:
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    self.db.execute(statement)
            self.db.executemany(
                "INSERT OR IGNORE INTO card_totals VALUES (?,0)", [(f,) for f in FIELDS]
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS card_completion("
                "id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, "
                "cards INTEGER NOT NULL, dirty INTEGER NOT NULL)"
            )
            if bootstrap and (
                self.db.execute("SELECT 1 FROM card_completion WHERE id=1").fetchone()
                is None
            ):
                self._bootstrap_completion()
            self.db.execute("RELEASE card_bootstrap")
        except BaseException:
            self.db.execute("ROLLBACK TO card_bootstrap")
            self.db.execute("RELEASE card_bootstrap")
            raise

    def _bootstrap_completion(self) -> None:
        # Per-key state makes REPLACE correct with recursive_triggers either on or
        # off: recomputation is idempotent even when SQLite suppresses implicit deletes.
        self.db.execute(
            "CREATE TABLE card_state(file TEXT PRIMARY KEY, present INTEGER NOT NULL, "
            "dirty INTEGER NOT NULL)"
        )
        self.db.execute("INSERT INTO card_completion VALUES(1,1,0,0)")
        self.db.execute(
            "CREATE TRIGGER card_state_insert AFTER INSERT ON card_state BEGIN "
            "UPDATE card_completion SET cards=cards+NEW.present, dirty=dirty+NEW.dirty WHERE id=1; END"
        )
        self.db.execute(
            "CREATE TRIGGER card_state_delete AFTER DELETE ON card_state BEGIN "
            "UPDATE card_completion SET cards=cards-OLD.present, dirty=dirty-OLD.dirty WHERE id=1; END"
        )

        def refresh(key: str) -> str:
            return (
                f"DELETE FROM card_state WHERE file={key}; "
                "INSERT INTO card_state SELECT "
                f"{key}, EXISTS(SELECT 1 FROM file_cards WHERE file={key}), "
                "NOT EXISTS(SELECT 1 FROM streams s JOIN file_cards c ON c.file=s.file "
                "AND c.store_off=s.store_off AND c.content_off=s.content_off AND c.guard=s.guard "
                f"WHERE s.file={key}) "
                f"WHERE EXISTS(SELECT 1 FROM streams WHERE file={key}) "
                f"OR EXISTS(SELECT 1 FROM file_cards WHERE file={key}); "
            )

        for table in ("streams", "file_cards"):
            for event, keys in (
                ("INSERT", ("NEW.file",)),
                ("DELETE", ("OLD.file",)),
                (
                    "UPDATE OF file, store_off, content_off, guard",
                    ("OLD.file", "NEW.file"),
                ),
            ):
                name = f"card_watch_{table}_{event.split()[0].lower()}"
                self.db.execute(
                    f"CREATE TRIGGER {name} AFTER {event} ON {table} BEGIN "
                    + "".join(refresh(key) for key in keys)
                    + "END"
                )
        self.db.execute(
            "INSERT INTO card_state "
            "SELECT s.file, c.file IS NOT NULL, c.file IS NULL OR "
            "c.store_off!=s.store_off OR c.content_off!=s.content_off OR c.guard!=s.guard "
            "FROM streams s LEFT JOIN file_cards c ON c.file=s.file "
            "UNION ALL SELECT c.file, 1, 1 FROM file_cards c "
            "WHERE NOT EXISTS(SELECT 1 FROM streams s WHERE s.file=c.file)"
        )

    def row(self, file: str):
        row = self.db.execute(
            "SELECT accumulator, analyzed, digest, store_off, content_off, guard FROM file_cards WHERE file=?",
            (file,),
        ).fetchone()
        if row is not None and isinstance(row[0], bytes):
            try:
                decoder = zlib.decompressobj()
                # All capped fields fit below this even with JSON surrogate escapes.
                state = decoder.decompress(row[0], 512 * 1024 + 1)
                if len(state) > 512 * 1024 or not decoder.eof or decoder.unused_data:
                    raise ValueError
                row = (state.decode("utf-8"), *row[1:])
            except (ValueError, zlib.error):
                raise InvalidCard("invalid compressed card accumulator") from None
        return row

    def accumulator(self, cursor):
        try:
            row = self.row(cursor.file)
            if row is None or row[3:] != (
                cursor.store_off,
                cursor.content_off,
                cursor.guard,
            ):
                return None
            unpack(*row[:3])
            return Accumulator.loads(row[0])
        except (InvalidCard, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _adjust(self, fields: dict, sign: int) -> None:
        terms = set()
        for field in FIELDS:
            terms.update(fields[field])
            self.db.execute(
                "UPDATE card_totals SET tokens=tokens+? WHERE field=?",
                (sign * sum(fields[field].values()), field),
            )
        self.db.executemany(
            "INSERT INTO card_df VALUES (?,?) ON CONFLICT(term) DO UPDATE SET files=files+excluded.files",
            [(term, sign) for term in sorted(terms)],
        )
        if sign < 0:
            self.db.executemany(
                "DELETE FROM card_df WHERE term=? AND files=0",
                [(term,) for term in terms],
            )
        self.db.execute(
            "UPDATE card_meta SET n=n+?, revision=revision+1 WHERE id=1", (sign,)
        )

    def remove(self, file: str) -> None:
        try:
            row = self.row(file)
            if row is None:
                return
            fields = unpack(*row[:3])
        except InvalidCard:
            self.clear()
            return
        self._adjust(fields, -1)
        self.db.execute("DELETE FROM file_cards WHERE file=?", (file,))

    def replace(self, cursor, accumulator: Accumulator, projected: Accumulator) -> None:
        self.remove(cursor.file)
        state = accumulator.dumps()
        fields = analyze(projected.fields())
        data = zlib.compress(json.dumps(fields, separators=(",", ":")).encode())
        digest = hashlib.sha256(state.encode() + data).digest()
        self.db.execute(
            "INSERT INTO file_cards VALUES (?,?,?,?,?,?,?)",
            (
                cursor.file,
                cursor.store_off,
                cursor.content_off,
                cursor.guard,
                zlib.compress(state.encode()),
                data,
                digest,
            ),
        )
        self._adjust(fields, 1)

    def clear(self) -> None:
        self.db.execute("DELETE FROM file_cards")
        self.db.execute("DELETE FROM card_df")
        self.db.execute("UPDATE card_totals SET tokens=0")
        self.db.execute("UPDATE card_meta SET n=0, revision=revision+1")

    def status(self) -> str:
        try:
            meta = self.db.execute(
                # LIMIT 0 resolves required tables without reading their corpus.
                "SELECT m.version, m.n, r.version, r.cards, r.dirty, "
                "(SELECT file FROM streams LIMIT 0), "
                "(SELECT file FROM file_cards LIMIT 0), "
                "(SELECT file FROM card_state LIMIT 0) FROM card_meta m "
                "LEFT JOIN card_completion r ON r.id=m.id WHERE m.id=1"
            ).fetchone()
            if meta is None or meta[0] != 1 or meta[2] != 1:
                return "unavailable"
            if meta[1] != meta[3] or meta[4]:
                return "backfilling"
            totals = dict(
                self.db.execute("SELECT field, tokens FROM card_totals LIMIT 7")
            )
            if set(totals) != set(FIELDS) or any(v < 0 for v in totals.values()):
                return "unavailable"
            return "usable"
        except sqlite3.DatabaseError:
            return "unavailable"

    def scores(self, files: list[str], query: str, expired) -> list[float]:
        if self.status() != "usable":
            raise InvalidCard("cards not ready")
        n = self.db.execute("SELECT n FROM card_meta WHERE id=1").fetchone()[0]
        totals = dict(self.db.execute("SELECT field, tokens FROM card_totals LIMIT 7"))
        terms = query_terms(query)
        df = {}
        for term in terms:
            if expired():
                raise TimeoutError
            row = self.db.execute(
                "SELECT files FROM card_df WHERE term=?", (term,)
            ).fetchone()
            df[term] = row[0] if row else 0
            if not 0 <= df[term] <= n:
                raise InvalidCard("invalid document frequency")
        scores = []
        for file in files:
            if expired():
                raise TimeoutError
            row = self.row(file)
            scores.append(
                score(unpack(*row[:3]), terms, n, df, totals, expired) if row else 0.0
            )
        return scores
