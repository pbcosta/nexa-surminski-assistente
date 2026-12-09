"""Erros com mensagem para a tela. Nunca carregam conteúdo da conversa."""


class ImportRefusedError(ValueError):
    """O arquivo ou a associação não pode ser aceito (tentar de novo não resolve)."""

    def __init__(self, message_pt: str) -> None:
        super().__init__(message_pt)
        self.message_pt = message_pt


class UploadTooLargeError(ImportRefusedError):
    pass


BLOCKED_PT = (
    "Este contato está na lista de exclusão ou é pessoal. A conversa não foi importada e o "
    "arquivo foi apagado."
)

GROUP_PT = "Este arquivo é de um grupo. Conversas de grupo não podem ser importadas."
