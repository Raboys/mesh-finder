# MeSH Term Finder

Buscador semántico de términos MeSH para médicos e investigadores.  
**URL**: https://mesh.praboy.com

## Qué hace

Ingresás un concepto médico en cualquier idioma (ej: "presión alta", "knee pain") y te devuelve los 10 términos MeSH más relevantes con:
- Nombre oficial MeSH + descriptor ID
- Cantidad de papers en PubMed
- Link directo a PubMed con el término correcto
- **Query Builder**: combiná múltiples términos (AND/OR) y ve en tiempo real cuántos papers tiene la combinación

## Stack

| Componente | Tecnología |
|---|---|
| Embeddings | `openai/text-embedding-3-large` vía OpenRouter |
| Vector DB | ChromaDB (persistente, ~488MB en disco) |
| Backend | FastAPI + uvicorn (2 workers) |
| Frontend | HTML vanilla, una sola página |
| Reverse proxy | Nginx + Let's Encrypt SSL |
| Servicio | systemd (`mesh-finder.service`) |

## Arquitectura

```
Usuario → nginx (443) → uvicorn (127.0.0.1:8000) → FastAPI
                                                      ├── ChromaDB (búsqueda vectorial)
                                                      ├── OpenRouter (embedding del query)
                                                      └── PubMed E-utilities (paper counts)
```

## Archivos

```
/opt/mesh-finder/
├── .env                 # OPENROUTER_API_KEY, NCBI_API_KEY
├── requirements.txt     # dependencias Python
├── ingest.py            # descarga MeSH XML + genera embeddings + carga ChromaDB
├── main.py              # FastAPI backend (search, count, rate limiter)
├── static/
│   └── index.html       # frontend completo
├── chroma_db/           # base vectorial persistente (~488MB)
└── venv/                # virtualenv Python
```

## Datos

- **Fuente**: NLM MeSH 2026 (`desc2026.xml`, ~300MB)
- **31,110 descriptores** indexados
- Cada descriptor incluye: nombre oficial, sinónimos, definición (scope note)
- Texto combinado embeddeado: `"{nombre}. Sinónimos: {sin1}, {sin2}. Definición: {scope}"`

## Features implementados

### v1 — Búsqueda semántica básica (2026-04-05)
- Descarga e ingesta del dump MeSH 2026 completo
- Búsqueda por embedding: query en cualquier idioma → top 10 MeSH terms
- Frontend dark theme estilo startup
- Nginx + SSL + systemd

### v2 — Paper counts + Query Builder (2026-04-05)
- **Paper counts**: cada resultado muestra cantidad de papers en PubMed (via E-utilities API)
- **NCBI API key**: rate limit de 10 req/seg (vs 3 sin key)
- **Rate limiter**: token bucket global (9/seg) con retry en 429, determinístico para múltiples usuarios concurrentes
- **Query Builder**: barra sticky para combinar términos
  - Botón "+ Combinar" en cada resultado (verbo autoexplicativo)
  - Operadores AND/OR clickeables entre términos
  - Count combinado en tiempo real en la barra
  - Nudge con 1 solo término: "Agregá otro término para cruzar resultados"
  - "Buscar en PubMed" abre la query armada
- **Combo counts inline**: `∩ 5K papers` — símbolo de intersección + count amarillo por resultado
- **Spinner animado**: texto que va cambiando según la etapa de la búsqueda
- **2 workers** uvicorn para concurrencia

### v3 — Rediseño de cards + UX copy (2026-04-05)
- **Cards rediseñadas**: jerarquía visual clara
  - Nombre grande + bold como único elemento dominante
  - PubMed → como CTA prominente arriba a la derecha
  - Scope note en sentence case (ya no ALL CAPS), truncado a 2 líneas
  - Línea meta unificada: ID · papers · ∩ combo · score · + Combinar
- **UX copy mejorado**: tagline incluye la idea de combinar y refinar resultados
- **Guía contextual sin texto**: el botón dice "+ Combinar", el builder muestra nudge con 1 término, el ∩ comunica intersección visualmente

## Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/` | Sirve `index.html` |
| POST | `/search` | `{query, builder?}` → top 10 MeSH + counts |
| POST | `/count` | `{query}` → count de PubMed para query arbitraria |

## Configuración

```bash
# Servicio
systemctl status mesh-finder
systemctl restart mesh-finder
journalctl -u mesh-finder -f

# Nginx
/etc/nginx/sites-available/mesh-finder

# SSL
/etc/letsencrypt/live/mesh.praboy.com/

# Re-ingestar (si se necesita)
rm -rf /opt/mesh-finder/chroma_db
cd /opt/mesh-finder && source venv/bin/activate && python ingest.py
```

## Consumo

- **RAM**: ~73MB (servicio) + ~540MB pico durante ingesta
- **Disco**: ~488MB (chroma_db)
- **Puerto**: 127.0.0.1:8000

## Ideas pendientes

- Cache de paper counts (evitar re-consultar PubMed para términos ya vistos)
- Historial de búsquedas recientes en el frontend
- Autocompletado de términos MeSH mientras se escribe
- Exportar query builder como texto copiable
