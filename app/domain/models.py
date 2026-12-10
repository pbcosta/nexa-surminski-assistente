"""Modelos iniciais do domínio.

Campos com dado pessoal ou conteúdo usam `EncryptedText` (cifrados em repouso).
Quando um valor cifrado precisa ser buscado (ex.: wa_id), guardamos também um
índice cego `*_hash` (HMAC-SHA256) — ver `app.core.crypto.hmac_digest`.
"""

import enum
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    text as sa_text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from app.core.crypto import EncryptedText

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _enum(cls: type[enum.Enum], name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e])


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContactClassification(enum.StrEnum):
    UNKNOWN = "unknown"
    CLIENT = "client"
    LEAD = "lead"
    PERSONAL = "personal"
    SUPPLIER_OTHER = "supplier_other"
    UNCERTAIN = "uncertain"  # fila "Revisar contatos"


class ClassificationSource(enum.StrEnum):
    AI = "ai"
    MANUAL = "manual"


class MessageDirection(enum.StrEnum):
    IN = "in"
    OUT = "out"


class MessageOrigin(enum.StrEnum):
    API = "api"
    APP_ECHO = "app_echo"
    HISTORY = "history"
    EXPORT = "export"


class MediaStatus(enum.StrEnum):
    PENDING = "pending"
    DOWNLOADED = "downloaded"
    PROCESSED = "processed"
    FAILED = "failed"
    PURGED = "purged"
    # Mídia de histórico sem ID (Meta não envia); completada na etapa 04.
    UNAVAILABLE = "unavailable"
    # Baixada e cifrada, mas o contato ainda não foi classificado como cliente/lead.
    AWAITING_CLASSIFICATION = "awaiting_classification"
    # Tipo sem leitor (figurinha, docx etc.): o arquivo fica até a retenção.
    SKIPPED = "skipped"


class RawEvent(Base):
    """Evento bruto recebido (webhook ou importação), gravado de forma idempotente."""

    __tablename__ = "raw_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="webhook")
    provider: Mapped[str | None] = mapped_column(String(32))
    # Vazio depois do prazo (RAW_EVENT_PAYLOAD_RETENTION_HOURS) ou se o contato é bloqueado.
    payload: Mapped[str | None] = mapped_column(EncryptedText)
    # HMAC do payload em claro: evita duplicatas sem permitir confirmar conteúdo.
    payload_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    processed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Novas tentativas (ex.: edição que chegou antes da mensagem original).
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # Só o nome da exceção; nunca conteúdo.
    last_error_type: Mapped[str | None] = mapped_column(String(64))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # O teto de 72 h do payload com falha conta daqui e não reinicia.
    first_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_raw_events_unprocessed", "processed", "received_at"),)


class Contact(TimestampMixin, Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wa_id_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    # Vazio depois do expurgo: só o hash fica, para descartar mensagens futuras.
    wa_id: Mapped[str | None] = mapped_column(EncryptedText)
    phone: Mapped[str | None] = mapped_column(EncryptedText)
    profile_name: Mapped[str | None] = mapped_column(EncryptedText)
    # Nome salvo na agenda do app WhatsApp Business (smb_app_state_sync).
    saved_name: Mapped[str | None] = mapped_column(EncryptedText)
    saved_name_removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    classification: Mapped[ContactClassification] = mapped_column(
        _enum(ContactClassification, "contact_classification"),
        default=ContactClassification.UNKNOWN,
        nullable=False,
    )
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    classification_source: Mapped[ClassificationSource | None] = mapped_column(
        _enum(ClassificationSource, "classification_source")
    )
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    classification_reason: Mapped[str | None] = mapped_column(EncryptedText)
    classified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Última mensagem já considerada (marca d'água da promoção lead → cliente).
    classified_up_to_message_id: Mapped[int | None] = mapped_column(Integer)
    classify_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    classify_next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Já foi cliente ou lead: apagar exige confirmação extra.
    ever_client_or_lead: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )
    # Fim da carência (só pessoal pela IA). Pessoal sem prazo = apagar já.
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Modo exportação (05b): última importação concluída e data/hora da última mensagem
    # do export mais recente ("conversa lida até").
    last_import_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    covered_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Cadeia pós-importação pedida e ainda não concluída (app.services.pipeline).
    pipeline_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    messages: Mapped[list["Message"]] = relationship(back_populates="contact")

    @validates("classification")
    def _remember_client_or_lead(self, _key, value):
        if value in (ContactClassification.CLIENT, ContactClassification.LEAD):
            self.ever_client_or_lead = True
        return value


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wamid: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False
    )
    direction: Mapped[MessageDirection] = mapped_column(
        _enum(MessageDirection, "message_direction"), nullable=False
    )
    origin: Mapped[MessageOrigin] = mapped_column(
        _enum(MessageOrigin, "message_origin"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str | None] = mapped_column(EncryptedText)
    # Texto anterior à primeira edição (preserva o que foi dito originalmente).
    original_text: Mapped[str | None] = mapped_column(EncryptedText)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_event_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_events.id", ondelete="SET NULL")
    )
    # Importação que criou a mensagem ("Desfazer" remove só estas).
    chat_import_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_imports.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    contact: Mapped[Contact] = relationship(back_populates="messages")
    media: Mapped[list["Media"]] = relationship(back_populates="message")

    __table_args__ = (Index("ix_messages_contact_sent", "contact_id", "sent_at"),)


class Media(TimestampMixin, Base):
    __tablename__ = "media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    wa_media_id: Mapped[str | None] = mapped_column(String(255))
    mime_type: Mapped[str | None] = mapped_column(String(127))
    sha256: Mapped[str | None] = mapped_column(String(128))
    caption: Mapped[str | None] = mapped_column(EncryptedText)
    filename: Mapped[str | None] = mapped_column(EncryptedText)
    storage_path: Mapped[str | None] = mapped_column(EncryptedText)
    status: Mapped[MediaStatus] = mapped_column(
        _enum(MediaStatus, "media_status"), default=MediaStatus.PENDING, nullable=False
    )
    # Transcrição do áudio ou texto lido do documento/imagem.
    extracted_text: Mapped[str | None] = mapped_column(EncryptedText)
    # Imagens: tipo de documento descrito pela IA (ex.: "RG (frente)").
    doc_description: Mapped[str | None] = mapped_column(EncryptedText)
    # SHA-256 do arquivo em claro (integridade; conferido com o da Meta).
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    file_size: Mapped[int | None] = mapped_column(Integer)
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Fim do processamento (sucesso, falha definitiva ou ignorado). A retenção conta daqui.
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Só o nome da exceção; nunca conteúdo.
    last_error_type: Mapped[str | None] = mapped_column(String(64))
    # Texto lido já passou pela extração do cadastro (etapa 06).
    registration_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    message: Mapped[Message] = relationship(back_populates="media")

    __table_args__ = (Index("ix_media_status_next", "status", "next_attempt_at"),)


class UsageLog(Base):
    """Uso das APIs de IA por chamada, para o relatório de custos. Sem conteúdo."""

    __tablename__ = "usage_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    service: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    media_id: Mapped[int | None] = mapped_column(
        ForeignKey("media.id", ondelete="SET NULL"), index=True
    )
    # Etapa 07: a quem a chamada serviu (só IDs) e custo estimado (teto por importação e
    # teto diário). Sem FK para o contato: o custo sobrevive ao expurgo, como a trilha.
    contact_id: Mapped[int | None] = mapped_column(Integer, index=True)
    chat_import_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_imports.id", ondelete="SET NULL"), index=True
    )
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Numeric(12, 6))
    audio_seconds: Mapped[float | None] = mapped_column(Float)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_type: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (Index("ix_usage_logs_created", "created_at"),)


class HistorySyncChunk(Base):
    """Progresso da sincronização de histórico (coexistência). Sem conteúdo."""

    __tablename__ = "history_sync_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phase: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_order: Mapped[int] = mapped_column(Integer, nullable=False)
    progress: Mapped[int] = mapped_column(Integer, nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    raw_event_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_events.id", ondelete="SET NULL")
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("phase", "chunk_order", name="uq_history_phase_chunk"),)


class ChatImportStatus(enum.StrEnum):
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    QUEUED = "queued"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNDONE = "undone"  # desfeita pela advogada: as mensagens criadas foram removidas


class ChatImportChannel(enum.StrEnum):
    PANEL = "panel"  # tela de importação ou app do painel (Android)
    SHORTCUT = "shortcut"  # atalho do iPhone, com token de envio


class ChatImport(TimestampMixin, Base):
    """Importação de uma conversa exportada (zip). Campos com dado pessoal são
    cifrados e limpos quando a importação termina."""

    __tablename__ = "chat_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[ChatImportStatus] = mapped_column(
        _enum(ChatImportStatus, "chat_import_status"), nullable=False
    )
    # Zip cifrado, relativo a MEDIA_DIR. Vazio depois de apagado.
    storage_path: Mapped[str | None] = mapped_column(EncryptedText)
    title: Mapped[str | None] = mapped_column(EncryptedText)
    authors: Mapped[str | None] = mapped_column(EncryptedText)  # lista JSON
    contact_author: Mapped[str | None] = mapped_column(EncryptedText)
    new_phone: Mapped[str | None] = mapped_column(EncryptedText)  # contato ainda inexistente
    suggestions: Mapped[str | None] = mapped_column(String(500))  # lista JSON de IDs
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id", ondelete="SET NULL"))
    export_format: Mapped[str] = mapped_column(String(16), nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, nullable=False)
    media_count: Mapped[int] = mapped_column(Integer, nullable=False)
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    n_new: Mapped[int | None] = mapped_column(Integer)
    n_duplicate: Mapped[int | None] = mapped_column(Integer)
    n_media: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_type: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    channel: Mapped[str] = mapped_column(
        String(16), default=ChatImportChannel.PANEL.value, server_default="panel", nullable=False
    )
    upload_token_id: Mapped[int | None] = mapped_column(
        ForeignKey("upload_tokens.id", ondelete="SET NULL")
    )
    # Como o contato foi associado: phone, alias ou lawyer (confirmação na tela).
    associated_by: Mapped[str | None] = mapped_column(String(16))
    # "Conversa lida até" antes desta importação (resumo "N novas desde ...").
    previous_covered_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Fim da cadeia pós-importação (classificação, mídia...).
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_chat_imports_status_next", "status", "next_attempt_at"),)


class ChatAlias(Base):
    """Lembra a associação de uma conversa exportada a um contato (05b, D43).

    Guarda só o HMAC do título normalizado (nome no arquivo ou autor do _chat.txt).
    """

    __tablename__ = "chat_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False
    )
    alias_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # "title" (nome no arquivo, Android) ou "author" (autor das mensagens do contato).
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    confirmed_by: Mapped[str] = mapped_column(String(64), nullable=False)

    __table_args__ = (
        UniqueConstraint("contact_id", "alias_hash", "kind", name="uq_chat_aliases_contact_hash"),
    )


class UploadToken(Base):
    """Token de envio do atalho do iPhone: só permite mandar .zip para a fila (D41).

    O token em si nunca é guardado: só o HMAC.
    """

    __tablename__ = "upload_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_name: Mapped[str] = mapped_column(String(60), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """Trilha de decisões sobre contatos. Sem conteúdo, nome ou telefone."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    contact_id: Mapped[int | None] = mapped_column(Integer)  # sem FK: sobrevive ao contato
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SystemAlert(Base):
    """Alerta exibido no painel (ex.: histórico recusado pela advogada)."""

    __tablename__ = "system_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    message_pt: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Um alerta aberto por código: eventos repetidos não poluem o painel.
        Index(
            "uq_system_alerts_open_code",
            "code",
            unique=True,
            postgresql_where=sa_text("resolved_at IS NULL"),
        ),
    )


class ClientKind(enum.StrEnum):
    LEAD = "lead"
    CLIENT = "client"
    FORMER_CLIENT = "former_client"  # só a advogada define


class EvidenceStatus(enum.StrEnum):
    SUGGESTED = "suggested"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class Client(TimestampMixin, Base):
    """Cadastro de cliente ou lead (etapa 06). Um por contato.

    Os campos de dado pessoal guardam o valor vigente: o confirmado pela advogada ou,
    sem ele, a sugestão válida mais recente. A origem de cada valor fica em
    `FieldEvidence`. O código legível (CLI-0001) é o do contato (D47).
    """

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    kind: Mapped[ClientKind] = mapped_column(_enum(ClientKind, "client_kind"), nullable=False)
    full_name: Mapped[str | None] = mapped_column(EncryptedText)
    cpf: Mapped[str | None] = mapped_column(EncryptedText)
    email: Mapped[str | None] = mapped_column(EncryptedText)
    # Da associação confirmada na importação (D29), nunca do texto da conversa.
    phone: Mapped[str | None] = mapped_column(EncryptedText)
    street: Mapped[str | None] = mapped_column(EncryptedText)  # logradouro e número
    complement: Mapped[str | None] = mapped_column(EncryptedText)
    district: Mapped[str | None] = mapped_column(EncryptedText)
    city: Mapped[str | None] = mapped_column(EncryptedText)
    state: Mapped[str | None] = mapped_column(EncryptedText)  # UF
    postal_code: Mapped[str | None] = mapped_column(EncryptedText)
    # Etapa 07 em diante (ficha do caso) e advogada.
    area: Mapped[str | None] = mapped_column(String(64))
    category: Mapped[str | None] = mapped_column(String(120))
    summary: Mapped[str | None] = mapped_column(EncryptedText)
    next_action: Mapped[str | None] = mapped_column(EncryptedText)
    status: Mapped[str | None] = mapped_column(String(64))
    pending_items: Mapped[str | None] = mapped_column(EncryptedText)
    first_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_conversation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kit_generated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )
    fee_amount: Mapped[float | None] = mapped_column(Numeric(12, 2))
    case_number: Mapped[str | None] = mapped_column(EncryptedText)
    folder_url: Mapped[str | None] = mapped_column(String(500))
    data_origin: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(EncryptedText)
    # Extração incremental: última mensagem lida (texto digitado).
    extracted_up_to_message_id: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    extract_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    extract_next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    evidences: Mapped[list["FieldEvidence"]] = relationship(back_populates="client")


class FieldEvidence(Base):
    """De onde veio cada valor do cadastro: valor sugerido, mensagem e trecho literal.

    `value_hash` e `excerpt_hash` (HMAC) impedem duplicar uma sugestão e recriar uma
    rejeitada para o mesmo trecho, mesmo depois de "Desfazer" e reimportar.
    """

    __tablename__ = "field_evidences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    field: Mapped[str] = mapped_column(String(32), nullable=False)
    value: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    value_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    excerpt: Mapped[str | None] = mapped_column(EncryptedText)
    excerpt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), index=True
    )
    media_id: Mapped[int | None] = mapped_column(ForeignKey("media.id", ondelete="SET NULL"))
    # Data da mensagem de origem (sobrevive ao "Desfazer").
    informed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # text, audio, document ou manual (correção da advogada).
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[EvidenceStatus] = mapped_column(
        _enum(EvidenceStatus, "evidence_status"), default=EvidenceStatus.SUGGESTED, nullable=False
    )
    # CPF com dígito verificador errado: mostrado como aviso, nunca usado no cadastro.
    invalid: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )
    # Observação fixa, sem dado pessoal (ex.: divergência de nome).
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(64))

    client: Mapped[Client] = relationship(back_populates="evidences")

    __table_args__ = (
        UniqueConstraint(
            "client_id", "field", "value_hash", "excerpt_hash", name="uq_field_evidences_key"
        ),
    )


class DailyLog(Base):
    """Registro diário (etapa 07): um por contato e por DIA DE MENSAGEM (fuso de São
    Paulo), nunca por dia de importação. Refeito quando o dia muda (`fingerprint`).

    Listas (assuntos, documentos, pendências, fatos) ficam em JSON cifrado; cada item
    guarda os IDs das mensagens de origem.
    """

    __tablename__ = "daily_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    summary: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    topics: Mapped[str] = mapped_column(EncryptedText, nullable=False)  # JSON
    documents: Mapped[str] = mapped_column(EncryptedText, nullable=False)  # JSON
    pending_items: Mapped[str] = mapped_column(EncryptedText, nullable=False)  # JSON
    facts: Mapped[str] = mapped_column(EncryptedText, nullable=False)  # JSON
    suggested_status: Mapped[str | None] = mapped_column(String(64))
    message_count: Mapped[int] = mapped_column(Integer, nullable=False)
    audio_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Resumo das mensagens do dia no momento da geração (IDs e mídias lidas). Mudou: refaz.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Já incorporado à ficha do caso.
    sheet_applied: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )

    __table_args__ = (UniqueConstraint("contact_id", "day", name="uq_daily_logs_contact_day"),)


class CaseSheet(Base):
    """Ficha do caso (etapa 07): uma por contato, atualizada de forma incremental.

    Área, categoria e status aqui são SUGESTÕES da IA; o status da advogada fica em
    `Client.status` e nunca é sobrescrito. `content` é o JSON cifrado da ficha, com os
    IDs das mensagens de origem de cada afirmação.
    """

    __tablename__ = "case_sheets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    content: Mapped[str | None] = mapped_column(EncryptedText)
    suggested_area: Mapped[str | None] = mapped_column(String(64))
    suggested_category: Mapped[str | None] = mapped_column(String(120))
    suggested_status: Mapped[str | None] = mapped_column(String(64))
    # "Conversa lida até" (o covered_until da etapa 05b) no momento da ficha.
    covered_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model: Mapped[str | None] = mapped_column(String(64))
    # Varredura: última rodada e maior mensagem vista (acha contatos com novidade).
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scanned_max_message_id: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # Dias prontos ainda sem registro (teto de chamadas ou de gasto). Painel: "N dias
    # antigos ainda sem resumo".
    pending_days: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # "Desfazer" pede nova rodada.
    dirty: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("false"), nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
