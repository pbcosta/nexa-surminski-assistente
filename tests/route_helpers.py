"""Lista as rotas de verdade da aplicação.

No FastAPI instalado, `app.routes` traz os routers incluídos como `_IncludedRouter`
(sem `path` nem `methods`); as rotas ficam em `original_router.routes`.
"""

from __future__ import annotations


def all_routes(app) -> list[tuple[str, set[str]]]:
    out: list[tuple[str, set[str]]] = []

    def walk(routes) -> None:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes)
                continue
            out.append((getattr(route, "path", ""), set(getattr(route, "methods", None) or ())))

    walk(app.routes)
    return out
