"""Arquivos do app instalável (PWA) do painel (05b, D41).

Públicos de propósito: o navegador baixa o manifesto, os ícones e o service worker
sem mandar o login. Nenhum deles tem dado de cliente; todas as telas e rotas de
conteúdo continuam exigindo o login do painel.
"""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, Response

STATIC = Path(__file__).resolve().parent.parent / "web" / "static"
router = APIRouter(prefix="/painel")
NO_CACHE = {"Cache-Control": "no-cache"}

ZIP_TYPES = ["application/zip", "application/x-zip-compressed", ".zip"]

MANIFEST = {
    "name": "Assistente Surminski",
    "short_name": "Assistente",
    "lang": "pt-BR",
    "id": "/painel/",
    "start_url": "/painel/importar",
    "scope": "/painel/",
    "display": "standalone",
    "background_color": "#f6f7f9",
    "theme_color": "#1d2f4a",
    "icons": [
        {"src": "/painel/icones/icone-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "/painel/icones/icone-512.png", "sizes": "512x512", "type": "image/png"},
        {
            "src": "/painel/icones/icone-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "maskable",
        },
    ],
    "share_target": {
        "action": "/painel/compartilhar",
        "method": "POST",
        "enctype": "multipart/form-data",
        "params": {"files": [{"name": "file", "accept": ZIP_TYPES}]},
    },
}


@router.get("/manifest.webmanifest")
def manifest() -> JSONResponse:
    return JSONResponse(MANIFEST, media_type="application/manifest+json", headers=NO_CACHE)


@router.get("/sw.js")
def service_worker() -> Response:
    content = (STATIC / "sw.js").read_bytes()
    return Response(content, media_type="text/javascript", headers=NO_CACHE)


@router.get("/icones/{name}")
def icon(name: str) -> Response:
    if name not in ("icone-192.png", "icone-512.png"):
        raise HTTPException(404)
    return Response((STATIC / name).read_bytes(), media_type="image/png", headers=NO_CACHE)
