"""Mídia do WhatsApp: download cifrado, liberação por classificação, leitura e retenção.

Status (`MediaStatus`):
    pending ─download─► awaiting_classification ─contato vira cliente/lead─► downloaded
    pending ─download─► downloaded ─processa─► processed | failed | skipped
    processed/failed/skipped ─retenção (a partir de processed_at)─► purged
    contato pessoal ou excluído (qualquer ponto) ─► purged (arquivo e textos apagados)
"""
