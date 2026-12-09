import atexit
import json
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from mnemostack.config import Config
from mnemostack.embeddings import get_provider
from mnemostack.mcp.server import build_server
from mnemostack.recall import estimate_tokens
from mnemostack.vector import VectorStore
from perimeter_graph import (
    RELATIONSHIP_TYPE_RE,
    AmbiguousEntityError,
    EntityNotFoundError,
    PerimeterGraph,
    PerimeterGraphRetriever,
    register_perimeter_graph_tools,
)


def clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(value)))


def unique_steps(paths: list[dict]) -> list[dict]:
    steps = []
    seen = set()
    for path in paths:
        for step in path["steps"]:
            key = (step["from"], step["type"], step["to"])
            if key not in seen:
                seen.add(key)
                steps.append(step)
    return steps


def steps_by_type(paths: list[dict]) -> dict[str, list[dict]]:
    grouped = defaultdict(list)
    for step in unique_steps(paths):
        grouped[step["type"]].append(step)
    return dict(grouped)


def unique_nodes(paths: list[dict], node_type: str | None = None) -> list[dict]:
    nodes = {}
    for path in paths:
        for node in path["nodes"]:
            if node_type is None or node["type"] == node_type:
                nodes.setdefault(node["name"], node)
    return list(nodes.values())


class PerimeterFeatureTools:
    def __init__(self, cfg: Config, graph: PerimeterGraph, retriever: PerimeterGraphRetriever):
        self.cfg = cfg
        self.graph = graph
        self.retriever = retriever
        self.tenant = retriever.tenant
        self._embedding = None
        self._store = None
        self._solution_entries = None
        self._init_lock = threading.RLock()

    def vector_hits(self, query: str, limit: int, filters: dict | None = None) -> list[dict]:
        with self._init_lock:
            if self._embedding is None:
                self._embedding = get_provider(
                    self.cfg.embedding.provider,
                    **self.cfg.embedding_provider_kwargs(),
                )
            if self._store is None:
                self._store = VectorStore(
                    collection=self.cfg.vector.collection,
                    dimension=self._embedding.dimension,
                    host=self.cfg.vector.host,
                )
        vector = self._embedding.embed_query(query)
        if not vector:
            raise RuntimeError("Embedding provider returned no query vector")
        hits = self._store.search(
            vector,
            limit=clamp(limit, 1, 50),
            filters=filters,
            hide_invalidated=True,
            tenant=self.tenant,
        )
        return [
            {
                "id": hit.id,
                "text": hit.payload.get("text", ""),
                "entity_name": hit.payload.get("entity_name"),
                "record_type": hit.payload.get("record_type"),
                "source": hit.payload.get("source"),
                "result_number": hit.payload.get("result_number"),
            }
            for hit in hits
        ]

    def entity_card(self, name: str, include_methods: bool, max_related: int) -> dict:
        start = self.graph.resolve_start(name, tenant=self.tenant)
        traversal = self.graph.traverse(
            start["name"],
            max_hops=1,
            direction="both",
            limit=clamp(max_related, 1, 500),
            tenant=self.tenant,
        )
        paths = traversal["paths"]
        grouped = steps_by_type(paths)
        card = {
            "ok": True,
            "entity": start,
            "descriptions": self.vector_hits(start["name"], 3),
            "relations": grouped,
            "files": unique_nodes(paths, "File"),
            "related_entities": unique_nodes(paths),
        }
        if include_methods:
            card["methods"] = grouped.get("HAS_METHOD", [])
            card["fields"] = grouped.get("HAS_FIELD", [])
        return card

    def impact_analysis(self, name: str, change: str, max_hops: int) -> dict:
        start = self.graph.resolve_start(name, tenant=self.tenant)
        hops = clamp(max_hops, 1, 5)
        incoming = self.graph.traverse(
            start["name"],
            max_hops=hops,
            direction="incoming",
            relationship_types=["CALLS"],
            limit=100,
            tenant=self.tenant,
        )["paths"]
        outgoing = self.graph.traverse(
            start["name"],
            max_hops=hops,
            direction="outgoing",
            relationship_types=["CALLS"],
            limit=100,
            tenant=self.tenant,
        )["paths"]
        related = self.graph.traverse(
            start["name"],
            max_hops=1,
            direction="both",
            limit=150,
            tenant=self.tenant,
        )["paths"]
        descriptions = self.vector_hits(start["name"], 5)
        return {
            "ok": True,
            "entity": start,
            "change": change,
            "direct_callers": [path for path in incoming if path["hops"] == 1],
            "transitive_callers": [path for path in incoming if path["hops"] > 1],
            "called_dependencies": outgoing,
            "affected_classes": unique_nodes(incoming + outgoing + related, "Class"),
            "affected_files": unique_nodes(related, "File"),
            "affected_assets": [
                step
                for step in unique_steps(related)
                if "ASSET" in step["type"]
            ],
            "state_dependencies": [
                step
                for step in unique_steps(related)
                if step["type"]
                in {"READS_FIELD", "WRITES_FIELD", "READS_CONFIG", "WRITES_CONFIG"}
            ],
            "risks": [
                hit for hit in descriptions if hit["record_type"] == "inferred_relation"
            ],
            "descriptions": descriptions,
            "tests_to_run": [
                node
                for node in unique_nodes(related, "File")
                if "test" in node["name"].lower()
            ],
        }

    def call_chain(
        self,
        from_name: str,
        to_name: str,
        max_hops: int,
        relationship_types: list[str] | None,
        limit: int,
    ) -> dict:
        start = self.graph.resolve_start(from_name, tenant=self.tenant)
        target = self.graph.resolve_start(to_name, tenant=self.tenant)
        hops = clamp(max_hops, 1, 5)
        raw_types = relationship_types or ["CALLS"]
        for value in raw_types:
            if not RELATIONSHIP_TYPE_RE.fullmatch(value.upper()):
                raise ValueError(f"Invalid relationship type: {value!r}")
        types = sorted({value.upper() for value in raw_types})
        type_pattern = ":" + "|".join(types) if types else ""
        cypher = f"""
            MATCH (start {{name: $from_name, tenant: $tenant}}),
                  (end {{name: $to_name, tenant: $tenant}})
            MATCH path = (start)-[{type_pattern}*1..{hops}]->(end)
            WHERE all(n IN nodes(path) WHERE n.tenant = $tenant)
              AND all(
                  r IN relationships(path)
                  WHERE r.tenant = $tenant
                    AND coalesce(r.valid_until, 'current') = 'current'
              )
            RETURN
              [n IN nodes(path) | {{name: n.name, type: labels(n)[0]}}] AS nodes,
              [r IN relationships(path) | {{
                  type: type(r), from: startNode(r).name, to: endNode(r).name
              }}] AS steps
            LIMIT $limit
        """
        with self.graph.driver.session(database=self.graph.database) as session:
            paths = session.run(
                cypher,
                from_name=start["name"],
                to_name=target["name"],
                tenant=self.tenant,
                limit=clamp(limit, 1, 100),
            ).data()
        return {
            "ok": True,
            "start": start,
            "target": target,
            "paths": [
                {"hops": len(path["steps"]), **path}
                for path in paths
            ],
        }

    def solution_entries(self) -> list[dict]:
        with self._init_lock:
            if self._solution_entries is None:
                path = Path(r"D:\Projects\Perimeter\Perimeter\Source\solution.json")
                self._solution_entries = (
                    json.loads(path.read_text(encoding="utf-8"))
                    if path.is_file()
                    else []
                )
        return self._solution_entries

    @staticmethod
    def canonical_file(path: str) -> str:
        return str(Path(path).resolve()).lower()

    def build_context(self, paths: list[dict]) -> list[dict]:
        files = {
            self.canonical_file(step["to"])
            for step in unique_steps(paths)
            if step["type"] in {"DEFINED_IN", "IMPLEMENTED_IN"}
        }
        contexts = []
        for entry in self.solution_entries():
            if self.canonical_file(entry["cpp"]) in files:
                contexts.append(
                    {
                        "cpp": entry["cpp"],
                        "project": entry.get("project"),
                        "includes": entry.get("includes", []),
                        "defines": entry.get("defines", []),
                    }
                )
        return contexts

    def candidate_test_files(self, limit: int = 25) -> list[str]:
        with self.graph.driver.session(database=self.graph.database) as session:
            rows = session.run(
                """
                MATCH (f:File {tenant: $tenant})
                WHERE toLower(f.name) CONTAINS 'test'
                RETURN DISTINCT f.name AS name
                ORDER BY name
                LIMIT $limit
                """,
                tenant=self.tenant,
                limit=clamp(limit, 1, 100),
            ).data()
        return [row["name"] for row in rows]

    def verification_context(self, entities: list[str]) -> dict:
        if not entities:
            raise ValueError("entities must not be empty")
        if len(entities) > 10:
            raise ValueError("entities accepts at most 10 names")

        resolved = [self.graph.resolve_start(name, tenant=self.tenant) for name in entities]
        paths = []
        for entity in resolved:
            paths.extend(
                self.graph.traverse(
                    entity["name"],
                    max_hops=1,
                    direction="both",
                    limit=150,
                    tenant=self.tenant,
                )["paths"]
            )
        steps = unique_steps(paths)
        descriptions = self.vector_hits(" ".join(entities), 5)
        risks = [hit for hit in descriptions if hit["record_type"] == "inferred_relation"]
        linked_tests = [
            step
            for step in steps
            if step["type"] in {"TESTS", "COVERS", "VERIFIED_BY", "REGRESSION_FOR"}
        ]
        scenarios = []
        if steps:
            scenarios.append(
                {
                    "scenario": "Exercise the changed entity through its direct callers.",
                    "reason": "Verify that existing call contracts still hold.",
                    "heuristic": True,
                }
            )
        if any(step["type"] == "WRITES_FIELD" for step in steps):
            scenarios.append(
                {
                    "scenario": "Verify changed state before and after save/reload.",
                    "reason": "The entity writes fields.",
                    "heuristic": True,
                }
            )
        if any("ASSET" in step["type"] for step in steps):
            scenarios.append(
                {
                    "scenario": "Verify affected assets can still be loaded and saved.",
                    "reason": "The entity has asset-related relationships.",
                    "heuristic": True,
                }
            )
        scenarios.extend(
            {
                "scenario": f"Add or run a regression check for {risk['entity_name']}.",
                "reason": risk["text"],
                "heuristic": True,
            }
            for risk in risks
        )
        return {
            "ok": True,
            "entities": resolved,
            "linked_tests": linked_tests,
            "candidate_test_files": self.candidate_test_files(),
            "test_descriptions": descriptions,
            "build_context": self.build_context(paths),
            "manual_scenarios": scenarios,
            "risks": risks,
        }

    def resolve_asset(self, path: str) -> dict:
        try:
            return self.graph.resolve_start(path, tenant=self.tenant)
        except EntityNotFoundError:
            seeds = self.graph.find_seeds(path, tenant=self.tenant, limit=5)
            if len(seeds) == 1:
                return seeds[0]
            if len(seeds) > 1:
                candidates = ", ".join(sorted(seed["name"] for seed in seeds))
                raise AmbiguousEntityError(
                    f"Ambiguous asset {path!r}; use a more specific path: {candidates}"
                ) from None
            raise

    def asset_context(self, path: str, max_hops: int, limit: int) -> dict:
        asset = self.resolve_asset(path)
        paths = self.graph.traverse(
            asset["name"],
            max_hops=clamp(max_hops, 1, 5),
            direction="both",
            limit=clamp(limit, 1, 500),
            tenant=self.tenant,
        )["paths"]
        steps = unique_steps(paths)
        typed = defaultdict(list)
        for step in steps:
            typed[step["type"]].append(step)
        descriptions = self.vector_hits(Path(asset["name"]).name, 5)
        return {
            "ok": True,
            "asset": asset,
            "real_path": asset["name"] if Path(asset["name"]).is_absolute() else None,
            "virtual_path": path if not Path(path).is_absolute() else None,
            "references": steps,
            "loads": typed.get("LOADS_ASSET", []),
            "saves": typed.get("SAVES_ASSET", []),
            "deletes": typed.get("DELETES_ASSET", []),
            "registrations": typed.get("REGISTERS_ASSET", []),
            "overlays": (
                typed.get("OVERRIDES_ASSET", [])
                + typed.get("REPLACES_CONTENT", [])
                + typed.get("MOD_RESOURCE_OVERLAY", [])
            ),
            "includes": typed.get("INCLUDES", []),
            "related_files": unique_nodes(paths, "File"),
            "descriptions": descriptions,
            "content_rules": [
                hit for hit in descriptions if hit["record_type"] == "inferred_relation"
            ],
        }

    def feature_context(
        self,
        feature: str,
        max_hops: int,
        limit: int,
        token_budget: int,
    ) -> dict:
        limit = clamp(limit, 1, 20)
        descriptions = self.vector_hits(feature, limit)
        graph_retriever = PerimeterGraphRetriever(
            self.graph,
            max_hops=max_hops,
            direction="both",
            path_limit=self.retriever.path_limit,
            seed_limit=self.retriever.seed_limit,
            tenant=self.tenant,
        )
        graph_results = graph_retriever.search(feature, limit=limit, tenant=self.tenant)
        paths = [result.payload for result in graph_results]
        dependencies = unique_steps(paths)
        result = {
            "ok": True,
            "feature": feature,
            "concepts": descriptions,
            "candidate_entities": unique_nodes(paths),
            "candidate_files": unique_nodes(paths, "File"),
            "similar_implementations": [
                hit for hit in descriptions if hit["record_type"] == "entity_description"
            ],
            "dependencies": dependencies,
            "assets": [step for step in dependencies if "ASSET" in step["type"]],
            "risks": [
                hit for hit in descriptions if hit["record_type"] == "inferred_relation"
            ],
            "tests": [
                node
                for node in unique_nodes(paths, "File")
                if "test" in node["name"].lower()
            ],
            "evidence": [result.text for result in graph_results],
        }
        return self.fit_token_budget(result, token_budget)

    @staticmethod
    def fit_token_budget(result: dict, token_budget: int) -> dict:
        budget = max(1000, int(token_budget))
        truncated = False
        sections = (
            "dependencies",
            "tests",
            "evidence",
            "similar_implementations",
            "concepts",
            "candidate_entities",
        )
        for section in sections:
            values = result.get(section, [])
            while values and estimate_tokens(json.dumps(result, ensure_ascii=False)) > budget:
                values.pop()
                truncated = True
        result["truncated"] = truncated
        result["token_estimate"] = estimate_tokens(json.dumps(result, ensure_ascii=False))
        return result


def register_feature_tools(mcp: Any, tools: PerimeterFeatureTools) -> None:
    @mcp.tool()
    def perimeter_feature_context(
        feature: str,
        max_hops: int = 3,
        limit: int = 5,
        token_budget: int = 6000,
    ) -> dict:
        """Build a compact coding-task context from Qdrant descriptions and multi-hop Neo4j paths."""
        try:
            return tools.feature_context(feature, max_hops, limit, token_budget)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_entity_card(
        name: str,
        include_methods: bool = True,
        max_related: int = 100,
    ) -> dict:
        """Return descriptions, files, relations, methods, and fields for one Perimeter entity."""
        try:
            return tools.entity_card(name, include_methods, max_related)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_impact_analysis(
        name: str,
        change: str = "",
        max_hops: int = 4,
    ) -> dict:
        """Estimate callers, dependencies, affected files, state, assets, and risks for a code change."""
        try:
            return tools.impact_analysis(name, change, max_hops)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_call_chain(
        from_name: str,
        to_name: str,
        max_hops: int = 5,
        relationship_types: list[str] | None = None,
        limit: int = 10,
    ) -> dict:
        """Find bounded paths between two Perimeter entities, using CALLS by default."""
        try:
            return tools.call_chain(from_name, to_name, max_hops, relationship_types, limit)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_verification_context(entities: list[str]) -> dict:
        """Find tests, build settings, and heuristic verification scenarios for changed entities."""
        try:
            return tools.verification_context(entities)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_asset_context(path: str, max_hops: int = 2, limit: int = 200) -> dict:
        """Resolve a game asset and return code references, load/save operations, overlays, and rules."""
        try:
            return tools.asset_context(path, max_hops, limit)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def main() -> int:
    cfg = Config.load()
    if not cfg.graph.uri:
        raise RuntimeError("Set MNEMOSTACK_GRAPH_URI before starting the Perimeter MCP server")

    tenant = cfg.recall.tenant or "llm-kg-1"
    graph = PerimeterGraph(
        cfg.graph.uri,
        tenant=tenant,
        user=cfg.graph.user or "",
        password=cfg.graph.password or "11111111",
        database=cfg.graph.database or "llm-kg-1",
        timeout=cfg.graph.timeout,
    )
    atexit.register(graph.close)
    retriever = PerimeterGraphRetriever(graph, tenant=tenant)

    mcp = build_server(
        collection=cfg.vector.collection,
        embedding_provider=cfg.embedding.provider,
        embedding_model=cfg.embedding.model,
        ollama_host=cfg.embedding.ollama_host,
        embedding_timeout=cfg.embedding.timeout,
        llm_provider=cfg.llm.provider,
        llm_model=cfg.llm.model,
        llm_host=cfg.llm.host,
        llm_timeout=cfg.llm.timeout,
        qdrant_host=cfg.vector.host,
        memgraph_uri=cfg.graph.uri,
        graph_timeout=cfg.graph.timeout,
        graph_user=cfg.graph.user or "",
        graph_password=cfg.graph.password or "",
        graph_database=cfg.graph.database or "llm-kg-1",
        bm25_paths=cfg.recall.bm25_paths,
        rerank_mode=cfg.recall.rerank_mode,
        token_budget=cfg.recall.token_budget,
        text_search=cfg.recall.text_search,
        text_key=cfg.recall.text_key,
        timestamp_key=cfg.recall.timestamp_key,
        timestamp_format=cfg.recall.timestamp_format,
        default_tenant=tenant,
        overall_deadline=cfg.recall.overall_deadline,
        secret_policy=cfg.ingest.secret_policy,
        remote_window_size=cfg.ingest.remote_window_size,
    )
    register_perimeter_graph_tools(mcp, retriever)
    register_feature_tools(mcp, PerimeterFeatureTools(cfg, graph, retriever))
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
