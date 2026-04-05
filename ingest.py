#!/usr/bin/env python3
"""Download MeSH XML dump and ingest into ChromaDB with OpenRouter embeddings."""

import gzip
import os
import sys
import time
import httpx
import chromadb
from lxml import etree
from dotenv import load_dotenv
from tqdm import tqdm

load_dotenv()

MESH_URL = "https://nlmpubs.nlm.nih.gov/projects/mesh/MESH_FILES/xmlmesh/desc2026.gz"
MESH_GZ = "desc2026.gz"
MESH_FILE = "desc2026.xml"
CHROMA_DIR = "./chroma_db"
COLLECTION_NAME = "mesh_terms"
BATCH_SIZE = 100
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
EMBEDDING_URL = "https://openrouter.ai/api/v1/embeddings"
EMBEDDING_MODEL = "openai/text-embedding-3-large"


def download_mesh():
    """Download MeSH XML if not already present."""
    if os.path.exists(MESH_FILE):
        print(f"[+] {MESH_FILE} already exists, skipping download.")
        return
    print(f"[*] Downloading MeSH gz from {MESH_URL} ...")
    with httpx.Client(timeout=600, follow_redirects=True) as client:
        with client.stream("GET", MESH_URL) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0))
            with open(MESH_GZ, "wb") as f, tqdm(
                total=total or None, unit="B", unit_scale=True, desc="Downloading"
            ) as bar:
                for chunk in resp.iter_raw(chunk_size=65536):
                    f.write(chunk)
                    bar.update(len(chunk))
    print(f"[*] Decompressing {MESH_GZ} ...")
    with gzip.open(MESH_GZ, "rb") as gz, open(MESH_FILE, "wb") as out:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            out.write(chunk)
    os.remove(MESH_GZ)
    size_mb = os.path.getsize(MESH_FILE) / (1024 * 1024)
    print(f"[+] Extracted {MESH_FILE} ({size_mb:.1f} MB)")


def parse_mesh():
    """Parse MeSH XML and return list of descriptors."""
    print("[*] Parsing MeSH XML ...")
    descriptors = []
    context = etree.iterparse(MESH_FILE, events=("end",), tag="DescriptorRecord")

    for _, elem in context:
        ui = elem.findtext("DescriptorUI", "").strip()
        name = elem.findtext("DescriptorName/String", "").strip()
        if not ui or not name:
            elem.clear()
            continue

        synonyms = []
        scope_note = ""
        for concept in elem.findall(".//Concept"):
            sn = concept.findtext("ScopeNote", "").strip()
            if sn and not scope_note:
                scope_note = sn
            for term in concept.findall(".//Term/String"):
                t = term.text.strip() if term.text else ""
                if t and t != name:
                    synonyms.append(t)

        text_parts = [name]
        if synonyms:
            text_parts.append(f"Sinónimos: {', '.join(synonyms)}")
        if scope_note:
            text_parts.append(f"Definición: {scope_note}")

        descriptors.append({
            "ui": ui,
            "name": name,
            "scope": scope_note[:500] if scope_note else "",
            "text": ". ".join(text_parts),
        })
        elem.clear()

    print(f"[+] Parsed {len(descriptors)} descriptors")
    return descriptors


def get_embeddings(texts, client):
    """Get embeddings from OpenRouter in a single batch call."""
    for attempt in range(5):
        try:
            resp = client.post(
                EMBEDDING_URL,
                json={"model": EMBEDDING_MODEL, "input": texts},
                headers={
                    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                    "Content-Type": "application/json",
                },
                timeout=120,
            )
            if resp.status_code == 429:
                wait = min(2 ** attempt * 5, 60)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            data = resp.json()
            return [item["embedding"] for item in data["data"]]
        except (httpx.HTTPStatusError, httpx.ReadTimeout) as e:
            if attempt < 4:
                time.sleep(2 ** attempt * 2)
                continue
            raise
    raise RuntimeError("Failed after 5 retries")


def ingest():
    """Main ingestion pipeline."""
    # Check if already ingested
    if os.path.exists(CHROMA_DIR):
        client = chromadb.PersistentClient(path=CHROMA_DIR)
        try:
            col = client.get_collection(COLLECTION_NAME)
            count = col.count()
            if count > 0:
                print(f"[!] ChromaDB already has {count} terms. Skipping ingestion.")
                print("[!] Delete ./chroma_db/ to re-ingest.")
                return
        except Exception:
            pass

    download_mesh()
    descriptors = parse_mesh()

    if not descriptors:
        print("[!] No descriptors found. Aborting.")
        return

    print(f"[*] Generating embeddings and inserting into ChromaDB ...")
    chroma_client = chromadb.PersistentClient(path=CHROMA_DIR)
    collection = chroma_client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )

    http_client = httpx.Client()
    total = len(descriptors)

    with tqdm(total=total, desc="Ingesting", unit="term",
              bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}, {rate_fmt}] {postfix}") as pbar:
        for i in range(0, total, BATCH_SIZE):
            batch = descriptors[i : i + BATCH_SIZE]
            texts = [d["text"] for d in batch]

            embeddings = get_embeddings(texts, http_client)

            collection.add(
                ids=[d["ui"] for d in batch],
                embeddings=embeddings,
                metadatas=[{"name": d["name"], "ui": d["ui"], "scope": d["scope"]} for d in batch],
                documents=texts,
            )

            pbar.update(len(batch))
            pbar.set_postfix(batch=f"{i // BATCH_SIZE + 1}")

    http_client.close()
    final_count = collection.count()
    print(f"\n[+] Done! Indexed {final_count} MeSH terms into {CHROMA_DIR}/")


if __name__ == "__main__":
    if not OPENROUTER_API_KEY:
        print("[!] OPENROUTER_API_KEY not set in .env")
        sys.exit(1)
    ingest()
