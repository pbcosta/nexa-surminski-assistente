"use strict";
// Configurações → Aparelhos: cria e revoga tokens de envio do atalho do iPhone.
// O token só existe nesta página, logo depois de criado; não é guardado no navegador.
(() => {
  const form = document.getElementById("novo-aparelho");
  if (!form) return;
  const post = async (url, dados) => {
    const r = await fetch(url, {
      method: "POST",
      body: JSON.stringify(dados),
      headers: { "X-Requested-With": "painel", "Content-Type": "application/json" },
    });
    let corpo = {};
    try { corpo = await r.json(); } catch { /* sem JSON */ }
    if (!r.ok) throw new Error(corpo.erro || "Não foi possível concluir. Tente de novo.");
    return corpo;
  };
  const aviso = (t) => { document.getElementById("aviso").textContent = t; };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const { token } = await post("/painel/aparelhos", { nome: document.getElementById("nome-aparelho").value });
      document.getElementById("token-texto").textContent = token;
      document.getElementById("token-novo").hidden = false;
      form.querySelector("button").disabled = true;
      aviso("Token criado. Copie agora; ao sair desta página ele não aparece mais.");
    } catch (erro) { aviso(erro.message); }
  });
  document.getElementById("copiar-token").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(document.getElementById("token-texto").textContent);
      aviso("Token copiado.");
    } catch { aviso("Não consegui copiar. Selecione o texto e copie à mão."); }
  });
  document.querySelectorAll(".revogar").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Revogar este aparelho? O atalho dele para de funcionar na hora.")) return;
    try { await post(`/painel/aparelhos/${b.dataset.id}/revogar`, {}); location.reload(); } catch (erro) { aviso(erro.message); }
  }));
})();
