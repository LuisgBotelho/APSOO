from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import re
import sqlite3
import threading
import uuid
from typing import Dict, List, Optional

from src.domain.models import (
    CheckIn, Credencial, Evento, Inscricao, Lote, Pagamento, Participante,
    StatusInscricao, StatusPagamento, Workshop,
)


class SQLiteDatabase:
    def __init__(self, path: str):
        self.path = str(path)
        self._uri = self.path == ":memory:"
        self._dsn = (
            f"file:eventos_{uuid.uuid4().hex}?mode=memory&cache=shared"
            if self._uri else self.path
        )
        if not self._uri:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._lock = threading.RLock()
        self._keeper = self._connect() if self._uri else None
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self._dsn, timeout=30, check_same_thread=False, uri=self._uri)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def close(self) -> None:
        if self._keeper is not None:
            self._keeper.close()
            self._keeper = None

    @contextmanager
    def _connection(self):
        active = getattr(self._local, "connection", None)
        if active is not None:
            yield active
            return
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self):
        active = getattr(self._local, "connection", None)
        if active is not None:
            yield active
            return
        with self._lock:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE")
            self._local.connection = conn
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                self._local.connection = None
                conn.close()

    def execute(self, sql: str, params=()) -> int:
        with self._connection() as conn:
            return conn.execute(sql, params).rowcount

    def fetchone(self, sql: str, params=()):
        with self._connection() as conn:
            return conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params=()):
        with self._connection() as conn:
            return conn.execute(sql, params).fetchall()

    def _initialize(self):
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS registrations(
                        id TEXT PRIMARY KEY, event_id TEXT NOT NULL, participant_id TEXT NOT NULL,
                        status TEXT NOT NULL, expires_at TEXT NOT NULL, payload TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_registration_status_expiry
                        ON registrations(status, expires_at);
                    CREATE INDEX IF NOT EXISTS idx_registration_participant
                        ON registrations(participant_id);
                    CREATE TABLE IF NOT EXISTS credentials(
                        id TEXT PRIMARY KEY, registration_id TEXT NOT NULL UNIQUE,
                        token_digest TEXT NOT NULL UNIQUE, token TEXT NOT NULL, issued_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS checkins(
                        id TEXT PRIMARY KEY, credential_id TEXT NOT NULL UNIQUE,
                        event_id TEXT NOT NULL, validated_at TEXT NOT NULL,
                        FOREIGN KEY(credential_id) REFERENCES credentials(id)
                    );
                    CREATE TABLE IF NOT EXISTS payments(
                        id TEXT PRIMARY KEY, registration_id TEXT NOT NULL,
                        status TEXT NOT NULL, processed_at TEXT NOT NULL, amount TEXT NOT NULL,
                        reference TEXT NOT NULL DEFAULT '', reported_by TEXT,
                        reviewed_by TEXT, reviewed_at TEXT, reason TEXT NOT NULL DEFAULT '',
                        refund_reference TEXT NOT NULL DEFAULT '', refunded_by TEXT,
                        refunded_at TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_payment_registration
                        ON payments(registration_id, processed_at);
                    CREATE TABLE IF NOT EXISTS users(
                        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        name TEXT NOT NULL, cpf TEXT NOT NULL DEFAULT '',
                        role TEXT NOT NULL CHECK(role IN ('organizer','participant')),
                        is_student INTEGER NOT NULL DEFAULT 0, password_hash TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS sessions(
                        token_digest TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );
                """)
                conn.execute("BEGIN IMMEDIATE")
                existing = {row["name"] for row in conn.execute("PRAGMA table_info(payments)")}
                new_columns = {
                    "reference": "TEXT NOT NULL DEFAULT ''",
                    "reported_by": "TEXT",
                    "reviewed_by": "TEXT",
                    "reviewed_at": "TEXT",
                    "reason": "TEXT NOT NULL DEFAULT ''",
                    "refund_reference": "TEXT NOT NULL DEFAULT ''",
                    "refunded_by": "TEXT",
                    "refunded_at": "TEXT",
                }
                for name, definition in new_columns.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE payments ADD COLUMN {name} {definition}")
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_reference_unique "
                    "ON payments(reference COLLATE NOCASE) WHERE reference <> ''"
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_refund_reference_unique "
                    "ON payments(refund_reference COLLATE NOCASE) WHERE refund_reference <> ''"
                )
                conn.commit()
            finally:
                conn.close()


def _event_payload(event: Evento) -> dict:
    return {
        "id": str(event.id), "nome": event.nome,
        "data_evento": event.data_evento.isoformat(),
        "hora_inicio": event.hora_inicio.isoformat(),
        "hora_fim": event.hora_fim.isoformat(), "local": event.local,
        "instrucoes_pagamento": event.instrucoes_pagamento,
        "lotes": [{
            "id": str(item.id), "numero_ordem": item.numero_ordem,
            "preco": str(item.preco), "capacidade": item.capacidade,
            "inicio_venda": item.inicio_venda.isoformat(),
            "fim_venda": item.fim_venda.isoformat(),
            "vagas_ocupadas": item.vagas_ocupadas,
            "aberto_em": item.aberto_em.isoformat() if item.aberto_em else None,
        } for item in event.lotes],
        "workshops": [{
            "id": str(item.id), "titulo": item.titulo,
            "hora_inicio": item.hora_inicio.isoformat(),
            "hora_fim": item.hora_fim.isoformat(),
            "capacidade": item.capacidade, "vagas_ocupadas": item.vagas_ocupadas,
        } for item in event.workshops],
    }


def _event_from_payload(data: dict) -> Evento:
    event = Evento(
        nome=data["nome"], data_evento=datetime.fromisoformat(data["data_evento"]).date(),
        hora_inicio=time.fromisoformat(data["hora_inicio"]),
        hora_fim=time.fromisoformat(data["hora_fim"]), local=data["local"],
        id=uuid.UUID(data["id"]), instrucoes_pagamento=data.get("instrucoes_pagamento", ""),
    )
    event.lotes = [Lote(
        numero_ordem=item["numero_ordem"], preco=Decimal(item["preco"]),
        capacidade=item["capacidade"], inicio_venda=datetime.fromisoformat(item["inicio_venda"]),
        fim_venda=datetime.fromisoformat(item["fim_venda"]),
        vagas_ocupadas=item["vagas_ocupadas"], id=uuid.UUID(item["id"]),
        aberto_em=datetime.fromisoformat(item["aberto_em"]) if item.get("aberto_em") else None,
    ) for item in data.get("lotes", [])]
    event.workshops = [Workshop(
        titulo=item["titulo"], hora_inicio=time.fromisoformat(item["hora_inicio"]),
        hora_fim=time.fromisoformat(item["hora_fim"]),
        capacidade=item["capacidade"], vagas_ocupadas=item["vagas_ocupadas"],
        id=uuid.UUID(item["id"]),
    ) for item in data.get("workshops", [])]
    return event


class SQLiteEventoRepository:
    def __init__(self, db: SQLiteDatabase):
        self.db = db

    def buscar_por_id(self, evento_id: uuid.UUID) -> Optional[Evento]:
        row = self.db.fetchone("SELECT payload FROM events WHERE id=?", (str(evento_id),))
        return _event_from_payload(json.loads(row["payload"])) if row else None

    def listar_todos(self) -> List[Evento]:
        rows = self.db.fetchall("SELECT payload FROM events ORDER BY rowid DESC")
        return [_event_from_payload(json.loads(row["payload"])) for row in rows]

    def salvar(self, evento: Evento) -> None:
        self.db.execute(
            "INSERT INTO events(id,payload) VALUES(?,?) "
            "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (str(evento.id), json.dumps(_event_payload(evento), ensure_ascii=False)),
        )


class SQLiteInscricaoRepository:
    def __init__(self, db: SQLiteDatabase, evento_repo: SQLiteEventoRepository):
        self.db, self.evento_repo = db, evento_repo

    def _serialize(self, item: Inscricao) -> dict:
        p = item.participante
        return {
            "id": str(item.id),
            "participant": {"id": str(p.id), "nome": p.nome, "cpf": p.cpf,
                            "email": p.email, "eh_estudante": p.eh_estudante},
            "event_id": str(item.evento.id), "lot_id": str(item.lote.id),
            "workshop_ids": [str(w.id) for w in item.workshops],
            "valor_original": str(item.valor_original), "valor_desconto": str(item.valor_desconto),
            "valor_final": str(item.valor_final), "criado_em": item.criado_em.isoformat(),
            "expira_em": item.expira_em.isoformat(), "status": item.status.value,
        }

    def _deserialize(self, data: dict, cache=None) -> Optional[Inscricao]:
        cache = cache if cache is not None else {}
        event_id = uuid.UUID(data["event_id"])
        event = cache.get(event_id)
        if event is None:
            event = self.evento_repo.buscar_por_id(event_id)
            if event is None:
                return None
            cache[event_id] = event
        lot = next((lot for lot in event.lotes if str(lot.id) == data["lot_id"]), None)
        workshop_map = {str(w.id): w for w in event.workshops}
        if lot is None or any(wid not in workshop_map for wid in data["workshop_ids"]):
            return None
        p = data["participant"]
        participant = Participante(
            nome=p["nome"], cpf=p.get("cpf", ""), email=p["email"],
            eh_estudante=p.get("eh_estudante", False), id=uuid.UUID(p["id"]),
        )
        return Inscricao(
            participante=participant, evento=event, lote=lot,
            workshops=[workshop_map[wid] for wid in data["workshop_ids"]],
            valor_original=Decimal(data["valor_original"]),
            valor_desconto=Decimal(data["valor_desconto"]), valor_final=Decimal(data["valor_final"]),
            criado_em=datetime.fromisoformat(data["criado_em"]),
            expira_em=datetime.fromisoformat(data["expira_em"]),
            status=StatusInscricao(data["status"]), id=uuid.UUID(data["id"]),
        )

    def buscar_por_id(self, inscricao_id: uuid.UUID) -> Optional[Inscricao]:
        row = self.db.fetchone("SELECT payload FROM registrations WHERE id=?", (str(inscricao_id),))
        return self._deserialize(json.loads(row["payload"])) if row else None

    def _list(self, sql: str, params=()) -> List[Inscricao]:
        rows = self.db.fetchall(sql, params)
        cache = {}
        result = []
        for row in rows:
            item = self._deserialize(json.loads(row["payload"]), cache)
            if item is not None:
                result.append(item)
        return result

    def listar_todos(self) -> List[Inscricao]:
        return self._list("SELECT payload FROM registrations ORDER BY rowid DESC")

    def listar_pendentes(self) -> List[Inscricao]:
        return self._list("SELECT payload FROM registrations WHERE status=? ORDER BY expires_at",
                          (StatusInscricao.PENDING_PAYMENT.value,))

    def listar_por_participante(self, participante_id: uuid.UUID) -> List[Inscricao]:
        return self._list("SELECT payload FROM registrations WHERE participant_id=? ORDER BY rowid DESC",
                          (str(participante_id),))

    def salvar(self, inscricao: Inscricao) -> None:
        data = self._serialize(inscricao)
        self.db.execute(
            "INSERT INTO registrations(id,event_id,participant_id,status,expires_at,payload) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "event_id=excluded.event_id,participant_id=excluded.participant_id,"
            "status=excluded.status,expires_at=excluded.expires_at,payload=excluded.payload",
            (str(inscricao.id), str(inscricao.evento.id), str(inscricao.participante.id),
             inscricao.status.value, inscricao.expira_em.isoformat(),
             json.dumps(data, ensure_ascii=False)),
        )


class SQLiteCredencialRepository:
    def __init__(self, db: SQLiteDatabase):
        self.db = db

    def buscar_por_token(self, token: str) -> Optional[Credencial]:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        row = self.db.fetchone("SELECT * FROM credentials WHERE token_digest=?", (digest,))
        return self._from_row(row) if row else None

    def buscar_por_inscricao(self, inscricao_id: uuid.UUID) -> Optional[Credencial]:
        row = self.db.fetchone("SELECT * FROM credentials WHERE registration_id=?",
                               (str(inscricao_id),))
        return self._from_row(row) if row else None

    @staticmethod
    def _from_row(row) -> Credencial:
        return Credencial(
            id=uuid.UUID(row["id"]), inscricao_id=uuid.UUID(row["registration_id"]),
            token=row["token"], token_digest=row["token_digest"],
            emitida_em=datetime.fromisoformat(row["issued_at"]),
        )

    def salvar(self, credencial: Credencial) -> None:
        self.db.execute(
            "INSERT INTO credentials(id,registration_id,token_digest,token,issued_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(registration_id) DO NOTHING",
            (str(credencial.id), str(credencial.inscricao_id), credencial.token_digest,
             credencial.token, credencial.emitida_em.isoformat()),
        )


class SQLiteCheckInRepository:
    def __init__(self, db: SQLiteDatabase):
        self.db = db

    def existe_para_credencial(self, credencial_id: uuid.UUID) -> bool:
        return self.db.fetchone("SELECT 1 FROM checkins WHERE credential_id=?",
                                (str(credencial_id),)) is not None

    def salvar(self, checkin: CheckIn) -> None:
        self.db.execute(
            "INSERT INTO checkins(id,credential_id,event_id,validated_at) VALUES(?,?,?,?)",
            (str(checkin.id), str(checkin.credencial_id), str(checkin.evento_id),
             checkin.validado_em.isoformat()),
        )


class SQLitePagamentoRepository:
    def __init__(self, db: SQLiteDatabase):
        self.db = db

    def salvar(self, pagamento: Pagamento) -> None:
        self.db.execute(
            "INSERT INTO payments(id,registration_id,status,processed_at,amount,reference,"
            "reported_by,reviewed_by,reviewed_at,reason,refund_reference,refunded_by,refunded_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "registration_id=excluded.registration_id,status=excluded.status,"
            "processed_at=excluded.processed_at,amount=excluded.amount,reference=excluded.reference,"
            "reported_by=excluded.reported_by,reviewed_by=excluded.reviewed_by,"
            "reviewed_at=excluded.reviewed_at,reason=excluded.reason,"
            "refund_reference=excluded.refund_reference,refunded_by=excluded.refunded_by,"
            "refunded_at=excluded.refunded_at",
            (str(pagamento.id), str(pagamento.inscricao_id), pagamento.status.value,
             pagamento.processado_em.isoformat(), str(pagamento.valor_pago),
             pagamento.referencia.strip(),
             str(pagamento.informado_por) if pagamento.informado_por else None,
             str(pagamento.revisado_por) if pagamento.revisado_por else None,
             pagamento.revisado_em.isoformat() if pagamento.revisado_em else None,
             pagamento.motivo, pagamento.referencia_estorno.strip(),
             str(pagamento.estornado_por) if pagamento.estornado_por else None,
             pagamento.estornado_em.isoformat() if pagamento.estornado_em else None),
        )

    @staticmethod
    def _from_row(row) -> Pagamento:
        return Pagamento(
            id=uuid.UUID(row["id"]), inscricao_id=uuid.UUID(row["registration_id"]),
            status=StatusPagamento(row["status"]),
            processado_em=datetime.fromisoformat(row["processed_at"]),
            valor_pago=Decimal(row["amount"]), referencia=row["reference"],
            informado_por=uuid.UUID(row["reported_by"]) if row["reported_by"] else None,
            revisado_por=uuid.UUID(row["reviewed_by"]) if row["reviewed_by"] else None,
            revisado_em=datetime.fromisoformat(row["reviewed_at"]) if row["reviewed_at"] else None,
            motivo=row["reason"], referencia_estorno=row["refund_reference"],
            estornado_por=uuid.UUID(row["refunded_by"]) if row["refunded_by"] else None,
            estornado_em=datetime.fromisoformat(row["refunded_at"]) if row["refunded_at"] else None,
        )

    def buscar_por_id(self, pagamento_id: uuid.UUID) -> Optional[Pagamento]:
        row = self.db.fetchone("SELECT * FROM payments WHERE id=?", (str(pagamento_id),))
        return self._from_row(row) if row else None

    def listar_por_inscricao(self, inscricao_id: uuid.UUID) -> List[Pagamento]:
        rows = self.db.fetchall(
            "SELECT * FROM payments WHERE registration_id=? ORDER BY processed_at DESC,rowid DESC",
            (str(inscricao_id),),
        )
        return [self._from_row(row) for row in rows]

    def listar_todos(self) -> List[Pagamento]:
        return [self._from_row(row) for row in self.db.fetchall(
            "SELECT * FROM payments ORDER BY processed_at DESC,rowid DESC"
        )]

    def _referencia_existe(self, column: str, referencia: str,
                          excluir_id: Optional[uuid.UUID]) -> bool:
        reference = referencia.strip()
        if not reference:
            return False
        sql = f"SELECT 1 FROM payments WHERE {column}=? COLLATE NOCASE"
        params = [reference]
        if excluir_id is not None:
            sql += " AND id<>?"
            params.append(str(excluir_id))
        return self.db.fetchone(sql, params) is not None

    def referencia_existe(self, referencia: str, excluir_id: Optional[uuid.UUID] = None) -> bool:
        return self._referencia_existe("reference", referencia, excluir_id)

    def referencia_estorno_existe(self, referencia: str,
                                 excluir_id: Optional[uuid.UUID] = None) -> bool:
        return self._referencia_existe("refund_reference", referencia, excluir_id)


class SQLiteAuthRepository:
    """Senhas PBKDF2 e sessões aleatórias mantidas no servidor."""
    ITERATIONS = 310_000

    def __init__(self, db: SQLiteDatabase):
        self.db = db

    def _hash_password(self, password: str) -> str:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, self.ITERATIONS)
        return "pbkdf2_sha256$" + str(self.ITERATIONS) + "$" + salt.hex() + "$" + digest.hex()

    @staticmethod
    def _verify_password(password: str, encoded: str) -> bool:
        try:
            algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
            if algorithm != "pbkdf2_sha256":
                return False
            digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex),
                                         int(iterations))
            return hmac.compare_digest(digest.hex(), digest_hex)
        except (ValueError, TypeError):
            return False

    def _create_user(self, email: str, name: str, password: str, role: str,
                     cpf: str = "", is_student: bool = False) -> str:
        email = email.strip().lower()
        if len(password) < 12:
            raise ValueError("A senha deve ter pelo menos 12 caracteres.")
        if not email or not name.strip():
            raise ValueError("Nome e e-mail são obrigatórios.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ValueError("Informe um e-mail válido.")
        user_id = str(uuid.uuid4())
        self.db.execute(
            "INSERT INTO users(id,email,name,cpf,role,is_student,password_hash) VALUES(?,?,?,?,?,?,?)",
            (user_id, email, name.strip(), cpf.strip(), role, int(is_student),
             self._hash_password(password)),
        )
        return user_id

    def ensure_admin(self, password: Optional[str], username: str = "admin@eventos.local") -> None:
        existing = self.db.fetchone("SELECT id FROM users WHERE role='organizer' LIMIT 1")
        if existing:
            return
        if not password:
            raise RuntimeError("Defina APP_ADMIN_PASSWORD (mínimo de 12 caracteres) para criar o organizador.")
        self._create_user(username, "Organizador", password, "organizer")

    def cadastrar_participante(self, nome: str, email: str, senha: str,
                               cpf: str = "", estudante: bool = False) -> str:
        return self._create_user(email, nome, senha, "participant", cpf, estudante)

    @staticmethod
    def _user(row) -> dict:
        return {"id": row["id"], "nome": row["name"], "email": row["email"],
                "cpf": row["cpf"], "perfil": row["role"],
                "eh_estudante": bool(row["is_student"])}

    def autenticar(self, email: str, password: str) -> Optional[dict]:
        row = self.db.fetchone("SELECT * FROM users WHERE email=? COLLATE NOCASE",
                               (email.strip().lower(),))
        if row is None or not self._verify_password(password, row["password_hash"]):
            return None
        return self._user(row)

    def criar_sessao(self, user_id: str, duracao_horas: int = 12) -> str:
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        expires = datetime.now(timezone.utc) + timedelta(hours=duracao_horas)
        self.db.execute("INSERT INTO sessions(token_digest,user_id,expires_at) VALUES(?,?,?)",
                        (digest, user_id, expires.isoformat()))
        return token

    def usuario_da_sessao(self, token: Optional[str]) -> Optional[dict]:
        if not token:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        row = self.db.fetchone(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_digest=? AND s.expires_at>?", (digest, now))
        return self._user(row) if row else None

    def encerrar_sessao(self, token: Optional[str]) -> None:
        if token:
            digest = hashlib.sha256(token.encode()).hexdigest()
            self.db.execute("DELETE FROM sessions WHERE token_digest=?", (digest,))


class InMemoryEventoRepository:
    def __init__(self):
        self._dados: Dict[uuid.UUID, Evento] = {}

    def buscar_por_id(self, evento_id: uuid.UUID) -> Optional[Evento]:
        return self._dados.get(evento_id)

    def listar_todos(self) -> List[Evento]:
        return list(self._dados.values())

    def salvar(self, evento: Evento) -> None:
        self._dados[evento.id] = evento


class InMemoryInscricaoRepository:
    def __init__(self):
        self._dados: Dict[uuid.UUID, Inscricao] = {}

    def buscar_por_id(self, inscricao_id: uuid.UUID) -> Optional[Inscricao]:
        return self._dados.get(inscricao_id)

    def listar_todos(self) -> List[Inscricao]:
        return list(self._dados.values())

    def listar_pendentes(self) -> List[Inscricao]:
        return [item for item in self._dados.values()
                if item.status == StatusInscricao.PENDING_PAYMENT]

    def listar_por_participante(self, participante_id: uuid.UUID) -> List[Inscricao]:
        return [item for item in self._dados.values()
                if item.participante.id == participante_id]

    def salvar(self, inscricao: Inscricao) -> None:
        self._dados[inscricao.id] = inscricao


class InMemoryCredencialRepository:
    def __init__(self):
        self._dados_id: Dict[uuid.UUID, Credencial] = {}
        self._dados_token: Dict[str, Credencial] = {}
        self._dados_inscricao: Dict[uuid.UUID, Credencial] = {}

    def buscar_por_token(self, token: str) -> Optional[Credencial]:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return self._dados_token.get(digest)

    def buscar_por_inscricao(self, inscricao_id: uuid.UUID) -> Optional[Credencial]:
        return self._dados_inscricao.get(inscricao_id)

    def salvar(self, credencial: Credencial) -> None:
        self._dados_id[credencial.id] = credencial
        self._dados_token[credencial.token_digest] = credencial
        self._dados_inscricao[credencial.inscricao_id] = credencial


class InMemoryCheckInRepository:
    def __init__(self):
        self._dados: Dict[uuid.UUID, CheckIn] = {}

    def existe_para_credencial(self, credencial_id: uuid.UUID) -> bool:
        return any(item.credencial_id == credencial_id for item in self._dados.values())

    def salvar(self, checkin: CheckIn) -> None:
        if self.existe_para_credencial(checkin.credencial_id):
            raise ValueError("Credencial já utilizada.")
        self._dados[checkin.id] = checkin


class InMemoryPagamentoRepository:
    def __init__(self):
        self._dados: Dict[uuid.UUID, Pagamento] = {}

    def salvar(self, pagamento: Pagamento) -> None:
        if self.referencia_existe(pagamento.referencia, pagamento.id):
            raise sqlite3.IntegrityError("A referência de pagamento já foi registrada.")
        if self.referencia_estorno_existe(pagamento.referencia_estorno, pagamento.id):
            raise sqlite3.IntegrityError("A referência de estorno já foi registrada.")
        self._dados[pagamento.id] = pagamento

    def buscar_por_id(self, pagamento_id: uuid.UUID) -> Optional[Pagamento]:
        return self._dados.get(pagamento_id)

    def listar_por_inscricao(self, inscricao_id: uuid.UUID) -> List[Pagamento]:
        return sorted(
            (item for item in self._dados.values() if item.inscricao_id == inscricao_id),
            key=lambda item: item.processado_em, reverse=True,
        )

    def listar_todos(self) -> List[Pagamento]:
        return sorted(self._dados.values(), key=lambda item: item.processado_em, reverse=True)

    def _referencia_existe(self, atributo: str, referencia: str,
                          excluir_id: Optional[uuid.UUID]) -> bool:
        reference = referencia.strip().casefold()
        if not reference:
            return False
        return any(
            item.id != excluir_id and getattr(item, atributo).strip().casefold() == reference
            for item in self._dados.values()
        )

    def referencia_existe(self, referencia: str, excluir_id: Optional[uuid.UUID] = None) -> bool:
        return self._referencia_existe("referencia", referencia, excluir_id)

    def referencia_estorno_existe(self, referencia: str,
                                 excluir_id: Optional[uuid.UUID] = None) -> bool:
        return self._referencia_existe("referencia_estorno", referencia, excluir_id)

