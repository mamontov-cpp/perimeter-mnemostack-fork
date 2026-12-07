import argparse
import json
from collections import Counter
from pathlib import Path

from mnemostack import IngestItem, Ingestor
from mnemostack.embeddings import get_provider
from mnemostack.vector import VectorStore

DEFAULT_RESULTS = Path(r"D:\Projects\Perimeter\Perimeter\results")
DEFAULT_COLLECTION = "perimeter"
DEFAULT_TENANT = "llm-kg-1"
INPUT_SOURCES = (
    ("description_*.json", "entity_description"),
    ("inferred_relations_*.json", "inferred_relation"),
)


def result_number(path: Path) -> int:
    return int(path.stem.rsplit("_", 1)[1])


def input_items(root: Path):
    for pattern, record_type in INPUT_SOURCES:
        paths = sorted(root.glob(pattern), key=result_number)
        for path in paths:
            number = result_number(path)
            objects = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(objects, list):
                raise ValueError(f"Expected a JSON array in {path}")

            for index, obj in enumerate(objects):
                name = str(obj["name"]).strip()
                description = str(obj["description"]).strip()
                if not name or not description:
                    raise ValueError(f"Empty name or description in {path} at index {index}")

                yield IngestItem(
                    text=f"{name}\n\n{description}",
                    source=f"results/{path.name}",
                    offset=index,
                    metadata={
                        "entity_name": name,
                        "record_type": record_type,
                        "result_number": number,
                    },
                )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Index Perimeter entity descriptions and inferred relations into Qdrant."
    )
    parser.add_argument("root", nargs="?", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument("--tenant", default=DEFAULT_TENANT)
    parser.add_argument("--qdrant", default="http://127.0.0.1:6333")
    parser.add_argument("--ollama-host", default="http://127.0.0.1:11434")
    parser.add_argument("--embedding-model", default="nomic-embed-text")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"Directory does not exist: {root}")

    if args.dry_run:
        counts = Counter()
        total = 0
        for item in input_items(root):
            counts[item.metadata["record_type"]] += 1
            total += 1
        summary = ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))
        print(f"Validated {total} records. {summary}")
        return 0

    embedding = get_provider(
        "ollama",
        model=args.embedding_model,
        host=args.ollama_host,
    )
    store = VectorStore(
        collection=args.collection,
        dimension=embedding.dimension,
        host=args.qdrant,
    )
    store.ensure_collection()
    ingestor = Ingestor(
        embedding=embedding,
        vector_store=store,
        batch_size=args.batch_size,
        tenant=args.tenant,
    )
    stats = ingestor.ingest(input_items(root))
    print(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
