"use strict";
const aviso = (texto) => { document.getElementById("aviso").textContent = texto; };
async function enviar(url, corpo, tipo) {
  const r = await fetch(url, {
    method: "POST",
    body: corpo,
    headers: { "X-Requested-With": "painel", "Content-Type": tipo },
  });
  let dados = {};
  try { dados = await r.json(); } catch { /* resposta sem JSON */ }
  if (!r.ok) throw new Error(dados.erro || "Não foi possível concluir. Tente de novo.");
  return dados;
}
const enviarJson = (url, dados) => enviar(url, JSON.stringify(dados), "application/json");
function ligar(id, evento, acao) {
  const el = document.getElementById(id);
  if (!el) return;
  el.addEventListener(evento, async (e) => {
    e.preventDefault();
    const botao = el.tagName === "BUTTON" ? el : el.querySelector("button");
    botao.disabled = true;
    try { await acao(el); } catch (erro) { aviso(erro.message); } finally { botao.disabled = false; }
  });
}
ligar("envio", "submit", async () => {
  aviso("Enviando. Não feche esta página.");
  const { id } = await enviar("/painel/importar", document.getElementById("arquivo").files[0], "application/zip");
  location.href = `/painel/importar/${id}`;
});
ligar("telefone", "submit", async (el) => {
  await enviarJson(`/painel/importar/${el.dataset.id}/telefone`, { phone: document.getElementById("fone").value });
  location.reload();
});
ligar("confirmar", "submit", async (el) => {
  const f = new FormData(el);
  const contato = f.get("contato");
  if (!contato) throw new Error("Escolha um contato ou informe o telefone.");
  await enviarJson(`/painel/importar/${el.dataset.id}/confirmar`, {
    contact_id: contato === "novo" ? null : Number(contato),
    author_index: Number(f.get("autor")),
    classification: f.get("classe") || null,
  });
  location.reload();
});
ligar("cancelar", "click", async (el) => {
  await enviarJson(`/painel/importar/${el.dataset.id}/cancelar`, {});
  location.reload();
});
