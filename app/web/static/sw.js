"use strict";
// Service worker do painel (05b, D41). Mínimo de propósito:
// - NÃO guarda nada em cache (nem página, nem resposta, nem arquivo): nenhum
//   conteúdo de cliente fica no celular;
// - recebe o compartilhamento do Android ("Assistente Surminski" na tela de
//   compartilhar), segura o arquivo só na memória e abre a tela de importação,
//   que pede o arquivo e o envia em corpo bruto para a rota cifrada de upload.
//   Se a sessão expirou, o navegador pede login ao abrir a tela e o envio continua.
let pendentes = null;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "POST" || url.pathname !== "/painel/compartilhar") return;
  event.respondWith((async () => {
    try {
      const form = await event.request.formData();
      const arquivos = form.getAll("file").filter((f) => f instanceof File);
      pendentes = arquivos.length ? arquivos : null;
    } catch (_erro) {
      pendentes = null;
    }
    const destino = pendentes ? "/painel/importar?compartilhado=1" : "/painel/importar?compartilhado=falhou";
    return Response.redirect(destino, 303);
  })());
});

self.addEventListener("message", (event) => {
  if (event.data !== "arquivos-compartilhados" || !event.ports[0]) return;
  event.ports[0].postMessage(pendentes || []);
  pendentes = null; // entregue uma vez só; depois some da memória
});
