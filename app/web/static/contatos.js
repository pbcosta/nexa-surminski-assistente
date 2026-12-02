"use strict";
// Usa enviarJson, ligar e aviso de importar.js.
for (const botao of document.querySelectorAll("button[data-post]")) {
  botao.addEventListener("click", async () => {
    botao.disabled = true;
    try {
      await enviarJson(botao.dataset.post, JSON.parse(botao.dataset.corpo || "{}"));
      if (botao.dataset.destino) location.href = botao.dataset.destino;
      else location.reload();
    } catch (erro) {
      aviso(erro.message);
      botao.disabled = false;
    }
  });
}
ligar("apagar", "submit", async (el) => {
  const palavra = document.getElementById("palavra");
  await enviarJson(`/painel/contatos/${el.dataset.id}/apagar`, {
    acao: el.dataset.acao,
    ciente: document.getElementById("ciente").checked,
    total: Number(el.dataset.total),
    last_message_id: Number(el.dataset.ultima),
    palavra: palavra ? palavra.value : null,
  });
  location.href = "/painel/contatos";
});
document.getElementById("exclusao")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const acao = e.submitter?.value === "remover" ? "remover" : "incluir";
  try {
    const r = await enviarJson(`/painel/contatos/exclusao/${acao}`, {
      phone: document.getElementById("fone-exclusao").value,
    });
    if (r.contact_id) location.href = `/painel/contatos/${r.contact_id}/apagar?acao=exclude`;
    else location.reload();
  } catch (erro) { aviso(erro.message); }
});
