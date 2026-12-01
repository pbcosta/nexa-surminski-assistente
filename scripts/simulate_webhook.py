#!/usr/bin/env python3
"""Simulador de webhooks da Cloud API (coexistência) com dados FICTÍCIOS.

Gera payloads de cada tipo (messages, smb_message_echoes, history,
smb_app_state_sync) a partir de três conversas inventadas: Família (pensão),
Sucessões (inventário) e Trabalhista (rescisão). Inclui áudio, PDF, foto de
documento, edição, remoção, histórico em fases e lotes, recusa de histórico
(2593109), agenda de contatos e um evento de grupo (que deve ser ignorado).

Todos os nomes são claramente fictícios, os telefones são de exemplo e os CPFs
são gerados na hora (dígitos verificadores válidos, semente fixa). Nada aqui
pertence a pessoa real.

Uso:
    # (re)gera as fixtures versionadas
    python scripts/simulate_webhook.py write [--out tests/fixtures/webhooks]

    # lista os cenários
    python scripts/simulate_webhook.py list

    # envia ao servidor local, assinado conforme o provedor
    WHATSAPP_APP_SECRET=... python scripts/simulate_webhook.py post \\
        --url http://localhost:8000/webhooks/whatsapp --mode meta_direct [--only NOME]
    WHATSAPP_WEBHOOK_SECRET=... python scripts/simulate_webhook.py post \\
        --url http://localhost:8000/webhooks/whatsapp --mode 360dialog
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "tests" / "fixtures" / "webhooks"

# Telefones de exemplo (padrão de placeholder aceito por scripts/check_pii.py).
BUSINESS = "5551900000000"
PHONE_ID = "PHONE_ID_FICTICIO"
WABA_ID = "WABA_FICTICIO_0001"

FAMILIA = {"wa_id": "5551911110000", "name": "Fulana de Teste"}
SUCESSOES = {"wa_id": "5551922220000", "name": "Beltrano Exemplo"}
TRABALHISTA = {"wa_id": "5551933330000", "name": "Cicrana Fictícia"}
PESSOAL = {"wa_id": "5551944440000", "name": "Prima Inventada"}

T0 = 1_795_000_000  # instante base fixo (novembro de 2026)


def fake_cpf(seed: int) -> str:
    """CPF com dígitos verificadores válidos, gerado de forma determinística."""
    rng = random.Random(seed)  # noqa: S311 - não é uso criptográfico
    while True:
        base = [rng.randint(0, 9) for _ in range(9)]
        if len(set(base)) > 1:
            break
    for size in (9, 10):
        total = sum(d * w for d, w in zip(base, range(size + 1, 1, -1), strict=True))
        base.append((total * 10) % 11 % 10)
    d = "".join(map(str, base))
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


# ---------------------------------------------------------------- construtores


def envelope(field: str, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": WABA_ID, "changes": [{"field": field, "value": value}]}],
    }


def _meta() -> dict[str, str]:
    return {"display_phone_number": BUSINESS, "phone_number_id": PHONE_ID}


def _wamid(slug: str) -> str:
    return f"wamid.FICTICIO.{slug}"


def _media_id(slug: str) -> str:
    return f"MEDIA_FICTICIA_{slug}"


def _sha(slug: str) -> str:
    return hashlib.sha256(slug.encode()).hexdigest()


def incoming(person: dict, messages: list[dict]) -> dict[str, Any]:
    return envelope(
        "messages",
        {
            "messaging_product": "whatsapp",
            "metadata": _meta(),
            "contacts": [{"profile": {"name": person["name"]}, "wa_id": person["wa_id"]}],
            "messages": [{"from": person["wa_id"], **m} for m in messages],
        },
    )


def echo(person: dict, messages: list[dict]) -> dict[str, Any]:
    return envelope(
        "smb_message_echoes",
        {
            "messaging_product": "whatsapp",
            "metadata": _meta(),
            "message_echoes": [{"from": BUSINESS, "to": person["wa_id"], **m} for m in messages],
        },
    )


def text_msg(slug: str, body: str, dt: int) -> dict:
    return {"id": _wamid(slug), "timestamp": str(T0 + dt), "type": "text", "text": {"body": body}}


def history_chunk(phase: int, chunk: int, progress: int, threads: list[dict]) -> dict[str, Any]:
    return envelope(
        "history",
        {
            "messaging_product": "whatsapp",
            "metadata": _meta(),
            "history": [
                {
                    "metadata": {"phase": phase, "chunk_order": chunk, "progress": progress},
                    "threads": threads,
                }
            ],
        },
    )


def thread(person: dict, messages: list[dict]) -> dict:
    return {"id": person["wa_id"], "context": {"wa_id": person["wa_id"]}, "messages": messages}


def hist_msg(slug: str, sender: str, dt: int, body: str | None = None) -> dict:
    base = {
        "from": sender,
        "id": _wamid(slug),
        "timestamp": str(T0 - 86_400 * 30 + dt),
        "history_context": {"status": "read"},
    }
    if body is None:
        return {**base, "type": "media_placeholder"}
    return {**base, "type": "text", "text": {"body": body}}


# ---------------------------------------------------------------- cenários


def scenarios() -> dict[str, dict[str, Any]]:
    cpf_mae = fake_cpf(1)
    cpf_herdeiro = fake_cpf(2)
    cpf_trab = fake_cpf(3)
    f, s, t = FAMILIA, SUCESSOES, TRABALHISTA

    return {
        # --- Família: pensão alimentícia (cliente escreve) ---
        "messages_text_familia": incoming(
            f,
            [
                text_msg(
                    "fam1",
                    "Boa tarde, doutora! Sou a Fulana de Teste, quero revisar a pensão do meu "
                    f"filho. Meu CPF é {cpf_mae}. O pai dele ganha uns R$ 4.000 por mês.",
                    0,
                )
            ],
        ),
        "messages_audio_familia": incoming(
            f,
            [
                {
                    "id": _wamid("fam2"),
                    "timestamp": str(T0 + 60),
                    "type": "audio",
                    "audio": {
                        "id": _media_id("AUDIO_FAM"),
                        "mime_type": "audio/ogg; codecs=opus",
                        "sha256": _sha("AUDIO_FAM"),
                        "voice": True,
                    },
                }
            ],
        ),
        "messages_edit_familia": incoming(
            f,
            [
                {
                    "id": _wamid("fam1-edit"),
                    "timestamp": str(T0 + 120),
                    "type": "edit",
                    "edit": {
                        "original_message_id": _wamid("fam1"),
                        "message": {
                            "type": "text",
                            "text": {
                                "body": "Boa tarde, doutora! Quero revisar a pensão do meu "
                                f"filho. Meu CPF é {cpf_mae}. O pai dele ganha uns R$ 5.000."
                            },
                        },
                    },
                }
            ],
        ),
        "messages_revoke_familia": incoming(
            f,
            [
                text_msg("fam3", "Mensagem enviada por engano (fictícia).", 180),
            ],
        ),
        "messages_revoke_familia_2": incoming(
            f,
            [
                {
                    "id": _wamid("fam3-revoke"),
                    "timestamp": str(T0 + 200),
                    "type": "revoke",
                    "revoke": {"original_message_id": _wamid("fam3")},
                }
            ],
        ),
        # --- Sucessões: inventário (PDF da certidão) ---
        "messages_document_sucessoes": incoming(
            s,
            [
                {
                    "id": _wamid("suc1"),
                    "timestamp": str(T0 + 300),
                    "type": "document",
                    "document": {
                        "id": _media_id("PDF_SUC"),
                        "mime_type": "application/pdf",
                        "sha256": _sha("PDF_SUC"),
                        "filename": "certidao_obito_ficticia.pdf",
                        "caption": f"Certidão do meu pai. Meu CPF: {cpf_herdeiro}",
                    },
                }
            ],
        ),
        "messages_varios_sucessoes": incoming(
            s,
            [
                {
                    "id": _wamid("suc2"),
                    "timestamp": str(T0 + 360),
                    "type": "location",
                    "location": {
                        "latitude": -29.9,
                        "longitude": -51.1,
                        "name": "Imóvel do inventário (fictício)",
                        "address": "Rua Inventada, 100, Canoas/RS",
                    },
                },
                {
                    "id": _wamid("suc3"),
                    "timestamp": str(T0 + 420),
                    "type": "contacts",
                    "contacts": [
                        {
                            "name": {"formatted_name": "Irmão Fictício Exemplo"},
                            "phones": [{"phone": "+55 51 95555-0000", "wa_id": "5551955550000"}],
                        }
                    ],
                },
                {
                    "id": _wamid("suc4"),
                    "timestamp": str(T0 + 480),
                    "type": "reaction",
                    "reaction": {"message_id": _wamid("suc1"), "emoji": "🙏"},
                },
                {
                    "id": _wamid("suc5"),
                    "timestamp": str(T0 + 540),
                    "type": "video",
                    "video": {
                        "id": _media_id("VIDEO_SUC"),
                        "mime_type": "video/mp4",
                        "sha256": _sha("VIDEO_SUC"),
                    },
                },
            ],
        ),
        # --- Trabalhista: rescisão (foto da carteira de trabalho) ---
        "messages_image_trabalhista": incoming(
            t,
            [
                {
                    "id": _wamid("tra1"),
                    "timestamp": str(T0 + 600),
                    "type": "image",
                    "image": {
                        "id": _media_id("IMG_TRA"),
                        "mime_type": "image/jpeg",
                        "sha256": _sha("IMG_TRA"),
                        "caption": f"Foto da minha CTPS (fictícia). CPF {cpf_trab}",
                    },
                }
            ],
        ),
        # --- Mensagens da advogada pelo app (echo) ---
        "echo_text_trabalhista": echo(
            t,
            [
                text_msg(
                    "tra2",
                    "Recebi, Cicrana. Me envie também o termo de rescisão, por favor.",
                    660,
                )
            ],
        ),
        "echo_edit_trabalhista": echo(
            t,
            [
                {
                    "id": _wamid("tra2-edit"),
                    "timestamp": str(T0 + 700),
                    "type": "edit",
                    "edit": {
                        "original_message_id": _wamid("tra2"),
                        "message": {
                            "type": "text",
                            "text": {
                                "body": "Recebi, Cicrana. Me envie também o termo de "
                                "rescisão e os três últimos holerites, por favor."
                            },
                        },
                    },
                }
            ],
        ),
        "echo_revoke_trabalhista": echo(
            t,
            [
                {
                    "id": _wamid("tra3-revoke"),
                    "timestamp": str(T0 + 760),
                    "type": "revoke",
                    "revoke": {"original_message_id": _wamid("tra3")},
                }
            ],
        ),
        "echo_text_trabalhista_2": echo(
            t, [text_msg("tra3", "Mensagem da advogada apagada depois (fictícia).", 740)]
        ),
        # --- Histórico: 3 fases, fase 0 em 2 lotes ---
        "history_phase0_chunk1": history_chunk(
            0,
            1,
            20,
            [
                thread(
                    f,
                    [
                        hist_msg("h-fam1", f["wa_id"], 0, "Oi doutora, a audiência foi marcada."),
                        hist_msg("h-fam2", BUSINESS, 60, "Obrigada, Fulana. Anotei a data."),
                    ],
                )
            ],
        ),
        "history_phase0_chunk2": history_chunk(
            0,
            2,
            40,
            [thread(s, [hist_msg("h-suc1", s["wa_id"], 120, "Doutora, já tenho a certidão.")])],
        ),
        "history_phase1_chunk1": history_chunk(
            1,
            1,
            70,
            [
                thread(
                    t,
                    [
                        hist_msg("h-tra1", t["wa_id"], 180),  # mídia antiga (placeholder)
                        hist_msg("h-tra2", t["wa_id"], 240),  # mídia recente (placeholder)
                    ],
                )
            ],
        ),
        "history_phase2_chunk1": history_chunk(
            2,
            1,
            100,
            # Repete uma mensagem já entregue na fase 0: não pode duplicar.
            [
                thread(
                    f, [hist_msg("h-fam1", f["wa_id"], 0, "Oi doutora, a audiência foi marcada.")]
                )
            ],
        ),
        # Conteúdo da mídia recente (chega depois, só para os últimos 14 dias).
        "history_media_trabalhista": envelope(
            "history",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "messages": [
                    {
                        "from": t["wa_id"],
                        "id": _wamid("h-tra2"),
                        "timestamp": str(T0 - 86_400 * 30 + 240),
                        "type": "image",
                        "image": {
                            "id": _media_id("IMG_HIST_TRA"),
                            "mime_type": "image/jpeg",
                            "sha256": _sha("IMG_HIST_TRA"),
                            "caption": "Holerite de outubro (fictício)",
                        },
                    }
                ],
            },
        ),
        "history_declined": envelope(
            "history",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "history": [
                    {
                        "errors": [
                            {
                                "code": 2593109,
                                "title": "History sync is turned off by the business "
                                "from the WhatsApp Business App",
                                "message": "History sync is turned off by the business "
                                "from the WhatsApp Business App",
                                "error_data": {
                                    "details": "History sharing is turned off by the business"
                                },
                            }
                        ]
                    }
                ],
            },
        ),
        # --- Agenda de contatos do app ---
        "state_sync_add": envelope(
            "smb_app_state_sync",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "state_sync": [
                    {
                        "type": "contact",
                        "contact": {
                            "full_name": "Fulana de Teste (pensão)",
                            "first_name": "Fulana",
                            "phone_number": f["wa_id"],
                        },
                        "action": "add",
                        "metadata": {"timestamp": str(T0 + 800)},
                    },
                    {
                        "type": "contact",
                        "contact": {
                            "full_name": "Prima Inventada",
                            "first_name": "Prima",
                            "phone_number": PESSOAL["wa_id"],
                        },
                        "action": "add",
                        "metadata": {"timestamp": str(T0 + 801)},
                    },
                ],
            },
        ),
        "state_sync_edit": envelope(
            "smb_app_state_sync",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "state_sync": [
                    {
                        "type": "contact",
                        "contact": {
                            "full_name": "Fulana de Teste (revisional)",
                            "first_name": "Fulana",
                            "phone_number": f["wa_id"],
                        },
                        "action": "add",
                        "metadata": {"timestamp": str(T0 + 900)},
                    }
                ],
            },
        ),
        "state_sync_remove": envelope(
            "smb_app_state_sync",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "state_sync": [
                    {
                        "type": "contact",
                        "contact": {"phone_number": PESSOAL["wa_id"]},
                        "action": "remove",
                        "metadata": {"timestamp": str(T0 + 1000)},
                    }
                ],
            },
        ),
        # --- Devem ser ignorados ---
        "group_message": incoming(
            f,
            [
                {
                    **text_msg("grp1", "Mensagem de grupo (fictícia)", 1100),
                    "group_id": "GRUPO_FICTICIO_1",
                }
            ],
        ),
        "statuses_only": envelope(
            "messages",
            {
                "messaging_product": "whatsapp",
                "metadata": _meta(),
                "statuses": [
                    {
                        "id": _wamid("status1"),
                        "status": "read",
                        "timestamp": str(T0 + 1200),
                        "recipient_id": f["wa_id"],
                    }
                ],
            },
        ),
    }


# ---------------------------------------------------------------- serialização e envio


def dumps(payload: dict[str, Any]) -> bytes:
    """Serialização canônica: o mesmo cenário gera sempre os mesmos bytes."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sign_meta(body: bytes, app_secret: str) -> str:
    return "sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()


def auth_headers(body: bytes, mode: str, secret: str) -> dict[str, str]:
    if mode == "meta_direct":
        return {"X-Hub-Signature-256": sign_meta(body, secret)}
    if mode == "360dialog":
        return {"X-Webhook-Secret": secret}
    raise ValueError(f"modo desconhecido: {mode}")


def write_fixtures(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, payload in scenarios().items():
        path = out / f"{name}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written


def post_all(url: str, mode: str, only: str | None) -> int:
    import httpx

    env = "WHATSAPP_APP_SECRET" if mode == "meta_direct" else "WHATSAPP_WEBHOOK_SECRET"
    secret = os.environ.get(env, "")
    if not secret:
        print(f"defina {env} no ambiente", file=sys.stderr)
        return 2
    failures = 0
    for name, payload in scenarios().items():
        if only and name != only:
            continue
        body = dumps(payload)
        headers = {"Content-Type": "application/json", **auth_headers(body, mode, secret)}
        resp = httpx.post(url, content=body, headers=headers, timeout=10)
        print(f"{resp.status_code}  {name}")
        failures += resp.status_code != 200
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="gera as fixtures JSON")
    w.add_argument("--out", type=Path, default=DEFAULT_OUT)
    sub.add_parser("list", help="lista os cenários")
    p = sub.add_parser("post", help="envia os cenários a um servidor")
    p.add_argument("--url", required=True)
    p.add_argument("--mode", choices=["meta_direct", "360dialog"], default="meta_direct")
    p.add_argument("--only")
    args = parser.parse_args(argv)

    if args.cmd == "write":
        for path in write_fixtures(args.out):
            print(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)
        return 0
    if args.cmd == "list":
        print("\n".join(scenarios()))
        return 0
    return post_all(args.url, args.mode, args.only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
