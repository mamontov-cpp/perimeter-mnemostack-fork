import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from mnemostack.config import Config
from mnemostack.graph.factory import make_graph_store

DEFAULT_RESULTS = Path(r"D:\Projects\Perimeter\Perimeter\results")
DEFAULT_DATABASE = "llm-kg-1"
DEFAULT_TENANT = "llm-kg-1"
ENTITY_TYPES = {
    "shell_galogram_table": "DataArray",
    "shell_galogram_texture": "PathString",
    "_sqsh_cursors": "DataArray",
    "activeObjectSymbol": "Struct",
    "eventSymbols": "DataArray",
    "sPopupTexture": "PathString",
    "progress_texture": "PathString",
    "mainMenuMusic": "PathString",
    "sMessagesPromptFile": "PathString",
    "_sqsh_controls": "DataArray",
    "sqshImage": "Struct",
    "cameraExplodingPrm": "Struct",
    "missionDifficultyPostfix": "DataArray",
    "mutation_times": "DataArray",
    "DrawTypeRadeon9700": "Class",
    "DrawTypeGeforce3": "Class",
    "DrawTypeRadeon8500": "Class",
    "DrawTypeGeforceFX": "Class",
    "VS9700ObjectScene": "ShaderWrapper",
    "VSChaos": "ShaderWrapper",
    "bSupportTableFog": "Field",
    "Option_ShadowMapSelf4x4": "Option",
    "VSGeforceFXObjectSceneLight": "ShaderWrapper",
    "cVisGeneric": "Class",
    "gb_VisGeneric": "GlobalVariable",
    "terVisGeneric": "GlobalVariable",
}


def entity_type(name: str) -> str:
    name = name.strip()
    if "\\" in name or "/" in name:
        return "File"
    if name.startswith("UNIT_ATTRIBUTE_"):
        return "EnumValue"
    if name in ENTITY_TYPES:
        return ENTITY_TYPES[name]
    if re.match(r"^ter[A-Z]", name):
        return "Class"
    if "::" in name:
        final_part = name.rsplit("::", 1)[1]
        return "Class" if final_part and final_part[0].isupper() else "Method"
    if name and name[0].isupper():
        return "Class"
    return "Function"


def result_number(path: Path) -> int:
    return int(path.stem.rsplit("_", 1)[1])


def relation_triple(relation: dict, path: Path) -> dict:
    subject = str(relation.get("entity1") or relation.get("enitity1") or "").strip()
    obj = str(relation.get("entity2") or "").strip()
    predicate = str(relation.get("type") or "").strip()
    if not subject or not predicate or not obj:
        raise ValueError(f"Empty relationship field in {path}")

    if path.name == "enum_relations.json":
        properties = {"source": path.name}
    else:
        properties = {
            "source": f"results/{path.name}",
            "result_number": result_number(path),
        }
    return {
        "subject": subject,
        "predicate": predicate,
        "obj": obj,
        "subject_label": (
            "EnumValue" if path.name == "enum_relations.json" else entity_type(subject)
        ),
        "obj_label": entity_type(obj),
        "properties": properties,
    }


def load_triples(root: Path) -> list[dict]:
    unique = {}
    for path in sorted(root.glob("dump_relations_*.json"), key=result_number):
        relations = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(relations, list):
            raise ValueError(f"Expected a JSON array in {path}")
        for relation in relations:
            triple = relation_triple(relation, path)
            key = (
                triple["subject"],
                triple["subject_label"],
                triple["predicate"],
                triple["obj"],
                triple["obj_label"],
            )
            unique.setdefault(key, triple)

    enum_path = root.parent / "enum_relations.json"
    if enum_path.is_file():
        relations = json.loads(enum_path.read_text(encoding="utf-8"))
        if not isinstance(relations, list):
            raise ValueError(f"Expected a JSON array in {enum_path}")
        for relation in relations:
            triple = relation_triple(relation, enum_path)
            key = (
                triple["subject"],
                triple["subject_label"],
                triple["predicate"],
                triple["obj"],
                triple["obj_label"],
            )
            unique.setdefault(key, triple)
    return list(unique.values())


def index_relationships(store, triples: list[dict], tenant: str, progress_interval: int = 100):
    total = len(triples)
    print(f"Relationships to index: {total}", flush=True)
    errors = []
    processed = 0
    for start in range(0, total, progress_interval):
        batch = [{**triple, "tenant": tenant} for triple in triples[start : start + progress_interval]]
        batch_errors = store.add_triples(batch)
        errors.extend(zip(batch, batch_errors, strict=False))
        processed += len(batch)
        failed = sum(error is not None for error in batch_errors)
        written = len(batch) - failed
        remaining = max(0, total - processed)
        print(
            f"Progress: {processed}/{total} processed; {remaining} remaining; "
            f"{written} written; {failed} failed",
            flush=True,
        )
    failed = sum(error is not None for _, error in errors)
    print(
        f"Completed: {processed} processed; {processed - failed} written; {failed} failed",
        flush=True,
    )
    return errors


def main() -> int:
    cfg = Config.load()
    parser = argparse.ArgumentParser(
        description="Load inferred Perimeter relationships into the Mnemostack Neo4j graph."
    )
    parser.add_argument("root", nargs="?", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--memgraph-uri", default=cfg.graph.uri or "bolt://localhost:7687")
    parser.add_argument("--graph-database", default=cfg.graph.database or DEFAULT_DATABASE)
    parser.add_argument("--tenant", default=DEFAULT_TENANT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"Directory does not exist: {root}")

    triples = load_triples(root)
    if args.dry_run:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(triples, ensure_ascii=False, indent=2))
        return 0

    store = make_graph_store(
        args.memgraph_uri,
        timeout=cfg.graph.timeout,
        user=cfg.graph.user or "",
        password=cfg.graph.password or "",
        database=args.graph_database,
    )
    try:
        errors = index_relationships(store, triples, args.tenant)
    finally:
        store.close()

    failed = 0
    for triple, error in errors:
        if error is not None:
            failed += 1
            print(
                f"warning: {triple['predicate']} {triple['subject']} -> {triple['obj']}: {error}",
                file=sys.stderr,
            )

    entity_types = {}
    for triple in triples:
        entity_types[triple["subject"]] = triple["subject_label"]
        entity_types[triple["obj"]] = triple["obj_label"]
    type_counts = Counter(entity_types.values())
    relation_counts = Counter(triple["predicate"] for triple in triples)
    types_summary = ", ".join(
        f"{name}={count}" for name, count in sorted(type_counts.items())
    )
    print(
        f"Processed {len(triples)} unique relationships ({failed} failed), "
        f"{len(entity_types)} entities. {types_summary}"
    )
    print(f"Relationship types: {len(relation_counts)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
