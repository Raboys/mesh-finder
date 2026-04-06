#!/usr/bin/env python3
"""FastAPI backend for MeSH Term Finder."""

import asyncio
import os
import re
import time
from urllib.parse import quote

import httpx
import chromadb
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

load_dotenv()

CHROMA_DIR = "./chroma_db"
COLLECTION_NAME = "mesh_terms"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
EMBEDDING_URL = "https://openrouter.ai/api/v1/embeddings"
EMBEDDING_MODEL = "openai/text-embedding-3-large"
PUBMED_ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
NCBI_API_KEY = os.getenv("NCBI_API_KEY", "")

app = FastAPI(title="MeSH Term Finder")


class PubMedRateLimiter:
    """Token bucket rate limiter: max N requests per second, global across all users."""

    def __init__(self, per_second: int = 9):
        self.per_second = per_second
        self.lock = asyncio.Lock()
        self.tokens = per_second
        self.last_refill = time.monotonic()

    async def acquire(self):
        while True:
            async with self.lock:
                now = time.monotonic()
                elapsed = now - self.last_refill
                self.tokens = min(
                    self.per_second, self.tokens + elapsed * self.per_second
                )
                self.last_refill = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
            await asyncio.sleep(0.12)


pubmed_limiter = PubMedRateLimiter(per_second=9)

# Load ChromaDB
chroma_client = chromadb.PersistentClient(path=CHROMA_DIR)
collection = chroma_client.get_collection(COLLECTION_NAME)


class SearchRequest(BaseModel):
    query: str
    builder: list[str] = []


class CountRequest(BaseModel):
    query: str


async def fetch_pubmed_count(client: httpx.AsyncClient, term_query: str) -> int:
    """Fetch paper count with rate limiting and retry on 429."""
    params = {
        "db": "pubmed",
        "term": term_query,
        "rettype": "count",
        "retmode": "xml",
    }
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    for attempt in range(3):
        await pubmed_limiter.acquire()
        try:
            resp = await client.get(PUBMED_ESEARCH, params=params)
            if resp.status_code == 429:
                await asyncio.sleep(1.0 + attempt * 0.5)
                continue
            resp.raise_for_status()
            match = re.search(r"<Count>(\d+)</Count>", resp.text)
            return int(match.group(1)) if match else 0
        except Exception:
            if attempt < 2:
                await asyncio.sleep(0.5)
                continue
            return -1
    return -1


async def fetch_counts_batched(
    client: httpx.AsyncClient, queries: list[str]
) -> list[int]:
    """Fetch all counts with proper rate limiting."""
    tasks = [fetch_pubmed_count(client, q) for q in queries]
    return await asyncio.gather(*tasks)


@app.get("/")
async def index():
    return FileResponse("static/index.html")


@app.post("/search")
async def search(req: SearchRequest):
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            EMBEDDING_URL,
            json={"model": EMBEDDING_MODEL, "input": [query]},
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
        )
        resp.raise_for_status()
        embedding = resp.json()["data"][0]["embedding"]

    results = collection.query(
        query_embeddings=[embedding],
        n_results=10,
        include=["metadatas", "distances"],
    )

    metas = results["metadatas"][0]
    distances = results["distances"][0]

    builder_prefix = ""
    if req.builder:
        builder_prefix = " AND ".join(f'"{n}"[MeSH]' for n in req.builder) + " AND "

    # Build all queries: solo counts first, then combo counts
    queries = []
    for m in metas:
        queries.append(f'"{m["name"]}"[MeSH]')
    if builder_prefix:
        for m in metas:
            queries.append(builder_prefix + f'"{m["name"]}"[MeSH]')

    async with httpx.AsyncClient(timeout=20) as client:
        all_counts = await fetch_counts_batched(client, queries)

    items = []
    n = len(metas)
    for i, meta in enumerate(metas):
        similarity = round(1 - distances[i] / 2, 4)
        solo = all_counts[i]
        combo = all_counts[n + i] if builder_prefix else -1

        # Re-rank por combinación cuando hay builder activo
        # Score = combinación de similarity + relevancia de combinación
        if builder_prefix and combo > 0:
            # Normalizar combo con log para evitar skew por términos muy populares
            import math

            combo_log = math.log(combo + 1)
            max_combo_log = math.log(max(all_counts[n:]) + 1) if n > 0 else 1
            combo_factor = combo_log / max_combo_log if max_combo_log > 0 else 0
            # Pesar más la combinación (70%) que similarity pura (30%)
            score = round(0.3 * similarity + 0.7 * combo_factor, 4)
        else:
            score = similarity

        items.append(
            {
                "name": meta["name"],
                "ui": meta["ui"],
                "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/?term={quote(meta['name'])}[MeSH]",
                "scope": meta.get("scope", ""),
                "score": score,
                "similarity": similarity,
                "paper_count": solo,
                "combo_count": combo,
            }
        )

    return items


@app.post("/count")
async def count(req: CountRequest):
    """Get PubMed result count for an arbitrary query (used by the builder)."""
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    async with httpx.AsyncClient(timeout=20) as client:
        result = await fetch_pubmed_count(client, query)
    return {"count": result}


app.mount("/static", StaticFiles(directory="static"), name="static")
