"""Erros com mensagem para a tela. Nunca carregam conteúdo da conversa."""


class ImportRefusedError(ValueError):
    """O arquivo ou a associação não pode ser aceito (tentar de novo não resolve)."""

    def __init__(self, message_pt: str) -> None:
        super().__init__(message_pt)
        self.message_pt = message_pt


class UploadTooLargeError(ImportRefusedError):
    pass
