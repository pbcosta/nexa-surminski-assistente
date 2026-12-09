"use strict";
const aviso = (texto) => { const el = document.getElementById("aviso"); if (el) el.textContent = texto; };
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

// ---------------------------------------------------------------- app instalável (Android)
// O service worker não guarda nada em cache; serve para o compartilhamento do Android.
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/painel/sw.js", { scope: "/painel/" }).catch(() => {});
}

// ---------------------------------------------------------------- vários arquivos
// Um arquivo por requisição, em corpo bruto (o servidor cifra em blocos). O nome do
// arquivo (que traz o nome do contato) só aparece nesta tela: não vai para o servidor.
const FINAIS = new Set(["done", "failed", "cancelled", "undone", "awaiting_confirmation"]);
function linha(lista, nome) {
  const li = document.createElement("li");
  const titulo = document.createElement("strong");
  titulo.textContent = nome;
  const estado = document.createElement("span");
  estado.textContent = " · recebendo…";
  li.append(titulo, estado);
  lista.append(li);
  return estado;
}
async function acompanhar(ids) {
  const pendentes = new Map(ids);
  for (let volta = 0; pendentes.size && volta < 120; volta++) {
    await new Promise((ok) => setTimeout(ok, volta ? 5000 : 1000));
    const r = await fetch(`/painel/importar/estado?ids=${[...pendentes.keys()].join(",")}`);
    if (!r.ok) return;
    for (const item of await r.json()) {
      const { estado, link } = pendentes.get(item.id);
      estado.textContent = ` · ${item.etapa}${item.resumo ? ` · ${item.resumo}` : ""}${item.erro ? ` · ${item.erro}` : ""} `;
      estado.append(link);
      const processado = item.status === "done" && item.etapa === "Processado";
      if (processado || (FINAIS.has(item.status) && item.status !== "done")) pendentes.delete(item.id);
    }
  }
}
async function enviarArquivos(arquivos) {
  const lista = document.getElementById("progresso");
  const form = document.getElementById("envio");
  const limite = Number(form?.dataset.maxMb || 0) * 1024 * 1024;
  const ids = [];
  aviso("Enviando. Não feche esta página.");
  for (const arquivo of arquivos) {
    const estado = linha(lista, arquivo.name || "conversa.zip");
    if (limite && arquivo.size > limite) {
      estado.textContent = ` · Arquivo maior que o limite de ${form.dataset.maxMb} MB. Exporte sem mídia.`;
      continue;
    }
    try {
      const { id, etapa } = await enviar("/painel/importar", arquivo, "application/zip");
      const link = document.createElement("a");
      link.href = `/painel/importar/${id}`;
      link.textContent = "abrir";
      estado.textContent = ` · ${etapa} `;
      estado.append(link);
      ids.push([id, { estado, link }]);
    } catch (erro) {
      estado.textContent = ` · ${erro.message}`;
    }
  }
  aviso(ids.length ? "Arquivos enviados. Confira o resultado de cada um abaixo." : "Nenhum arquivo foi aceito.");
  if (ids.length) await acompanhar(ids);
}
ligar("envio", "submit", async () => {
  await enviarArquivos([...document.getElementById("arquivo").files]);
});

// Compartilhamento do Android: o service worker segura o arquivo só na memória.
async function receberCompartilhado() {
  const params = new URLSearchParams(location.search);
  if (params.get("compartilhado") !== "1" || !("serviceWorker" in navigator)) return;
  history.replaceState(null, "", "/painel/importar");
  const sw = (await navigator.serviceWorker.ready).active;
  const arquivos = await new Promise((ok) => {
    const canal = new MessageChannel();
    const espera = setTimeout(() => ok([]), 5000);
    canal.port1.onmessage = (e) => { clearTimeout(espera); ok(e.data || []); };
    sw.postMessage("arquivos-compartilhados", [canal.port2]);
  });
  if (!arquivos.length) {
    aviso("Não consegui receber o arquivo compartilhado. A conversa continua no WhatsApp: abra o painel e envie de novo.");
    return;
  }
  await enviarArquivos(arquivos);
}
receberCompartilhado().catch(() => aviso("Não consegui receber o arquivo compartilhado. Abra o painel e envie de novo."));

// ---------------------------------------------------------------- confirmação e desfazer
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
async function desfazer(botao) {
  if (!confirm("Desfazer remove as mensagens que esta importação trouxe (e as transcrições delas). Continuar?")) return;
  botao.disabled = true;
  try {
    const { removidas } = await enviarJson(`/painel/importar/${botao.dataset.id}/desfazer`, {});
    aviso(`Importação desfeita: ${removidas} mensagens removidas.`);
    location.reload();
  } catch (erro) { aviso(erro.message); botao.disabled = false; }
}
document.querySelectorAll("#desfazer, .desfazer").forEach((b) => b.addEventListener("click", () => desfazer(b)));
