import hashlib
import json
import re
from typing import Any

from neo4j import GraphDatabase

from mnemostack.recall import RecallResult, Retriever

TOKEN_RE = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*")
RELATIONSHIP_TYPE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
STOPWORDS = {
    "about",
    "and",
    "call",
    "calls",
    "class",
    "does",
    "for",
    "from",
    "function",
    "how",
    "into",
    "method",
    "methods",
    "that",
    "the",
    "this",
    "use",
    "uses",
    "what",
    "when",
    "where",
    "which",
    "why",
    "with",
    "где",
    "для",
    "как",
    "какие",
    "класс",
    "когда",
    "метод",
    "методы",
    "функция",
    "функции",
    "что",
    "это",
}


def bounded_integer(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(value)))


class EntityNotFoundError(ValueError):
    pass


class AmbiguousEntityError(ValueError):
    pass


class PerimeterGraph:
    def __init__(
        self,
        uri: str,
        *,
        tenant: str,
        user: str = "",
        password: str = "",
        database: str | None = None,
        timeout: float = 5.0,
    ):
        if not tenant:
            raise ValueError("PerimeterGraph requires a non-empty tenant")
        self.tenant = tenant
        self.database = database
        self.driver = GraphDatabase.driver(
            uri,
            auth=(user, password) if user else None,
            connection_timeout=timeout,
            connection_acquisition_timeout=timeout,
        )

    def close(self) -> None:
        self.driver.close()

    def resolve_start(self, name: str, *, tenant: str | None = None) -> dict:
        name = name.strip()
        if not name:
            raise ValueError("Start entity name must not be empty")
        lowered = name.lower()
        suffix = f"::{lowered}"
        query = """
            MATCH (n)
            WHERE n.tenant = $tenant
              AND (
                  toLower(n.name) = $lowered
                  OR toLower(n.name) ENDS WITH $suffix
              )
            RETURN n.name AS name, labels(n) AS labels
            ORDER BY
              CASE WHEN toLower(n.name) = $lowered THEN 0 ELSE 1 END,
              size(n.name)
            LIMIT 20
        """
        with self.driver.session(database=self.database) as session:
            rows = session.run(
                query,
                tenant=tenant or self.tenant,
                lowered=lowered,
                suffix=suffix,
            ).data()

        unique = {}
        for row in rows:
            unique.setdefault(row["name"], row)
        matches = list(unique.values())
        exact_matches = [row for row in matches if row["name"].lower() == lowered]
        if exact_matches:
            return exact_matches[0]
        if not matches:
            raise EntityNotFoundError(f"Entity not found: {name}")
        if len(matches) > 1:
            candidates = ", ".join(sorted(unique))
            raise AmbiguousEntityError(
                f"Ambiguous entity {name!r}; use a qualified name: {candidates}"
            )
        return matches[0]

    def find_seeds(self, query: str, *, tenant: str | None = None, limit: int = 3) -> list[dict]:
        tokens = []
        seen = set()
        for match in TOKEN_RE.finditer(query):
            token = match.group(0).lower()
            if len(token) < 3 or token in STOPWORDS or token in seen:
                continue
            seen.add(token)
            tokens.append(token)
        if not tokens:
            return []

        cypher = """
            MATCH (n)
            WHERE n.tenant = $tenant
              AND any(token IN $tokens WHERE toLower(n.name) CONTAINS token)
            RETURN n.name AS name, labels(n) AS labels
            LIMIT 200
        """
        with self.driver.session(database=self.database) as session:
            rows = session.run(cypher, tenant=tenant or self.tenant, tokens=tokens).data()

        def score(row: dict) -> tuple[int, int, str]:
            name = row["name"]
            lowered = name.lower()
            best = 0
            for token in tokens:
                if lowered == token:
                    best = max(best, 1000)
                elif lowered.split("::")[-1] == token:
                    best = max(best, 700)
                elif token in lowered:
                    best = max(best, 100 + len(token))
            return (-best, len(name), name)

        unique = {}
        for row in rows:
            unique.setdefault(row["name"], row)
        return sorted(unique.values(), key=score)[: bounded_integer(limit, 1, 10)]

    def traverse(
        self,
        name: str,
        *,
        max_hops: int = 2,
        direction: str = "outgoing",
        relationship_types: list[str] | None = None,
        limit: int = 100,
        tenant: str | None = None,
    ) -> dict:
        tenant = tenant or self.tenant
        start = self.resolve_start(name, tenant=tenant)
        hops = bounded_integer(max_hops, 1, 5)
        result_limit = bounded_integer(limit, 1, 500)
        if direction not in {"outgoing", "incoming", "both"}:
            raise ValueError("direction must be outgoing, incoming, or both")

        types = []
        for relationship_type in relationship_types or []:
            value = relationship_type.upper()
            if not RELATIONSHIP_TYPE_RE.fullmatch(value):
                raise ValueError(f"Invalid relationship type: {relationship_type!r}")
            types.append(value)
        types = sorted(set(types))

        type_pattern = ":" + "|".join(types) if types else ""
        if direction == "outgoing":
            path_pattern = f"-[{type_pattern}*1..{hops}]->"
        elif direction == "incoming":
            path_pattern = f"<-[{type_pattern}*1..{hops}]-"
        else:
            path_pattern = f"-[{type_pattern}*1..{hops}]-"

        cypher = f"""
            MATCH (start {{name: $start_name, tenant: $tenant}})
            MATCH path = (start){path_pattern}(end)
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
        with self.driver.session(database=self.database) as session:
            rows = session.run(
                cypher,
                start_name=start["name"],
                tenant=tenant,
                limit=result_limit,
            ).data()

        paths = []
        seen = set()
        for row in rows:
            steps = row["steps"]
            key = tuple((step["from"], step["type"], step["to"]) for step in steps)
            if key in seen:
                continue
            seen.add(key)
            paths.append(
                {
                    "hops": len(steps),
                    "nodes": row["nodes"],
                    "steps": steps,
                }
            )
        paths.sort(key=lambda path: (path["hops"], [node["name"] for node in path["nodes"]]))
        return {"start": start, "paths": paths}


class PerimeterGraphRetriever(Retriever):
    name = "perimeter_graph"
    accepts_tenant = True

    def __init__(
        self,
        graph: PerimeterGraph,
        *,
        max_hops: int = 2,
        direction: str = "both",
        path_limit: int = 100,
        seed_limit: int = 3,
        tenant: str | None = None,
    ):
        self.graph = graph
        self.max_hops = bounded_integer(max_hops, 1, 5)
        self.direction = direction
        self.path_limit = bounded_integer(path_limit, 1, 500)
        self.seed_limit = bounded_integer(seed_limit, 1, 10)
        self.tenant = tenant or graph.tenant

    def search(
        self,
        query: str,
        limit: int = 20,
        filters: dict[str, Any] | None = None,
        tenant: str | None = None,
    ) -> list[RecallResult]:
        tenant = tenant or self.tenant
        seeds = self.graph.find_seeds(query, tenant=tenant, limit=10)
        results = []
        seen = set()
        resolved_seeds = 0
        for seed in seeds:
            try:
                traversal = self.graph.traverse(
                    seed["name"],
                    max_hops=self.max_hops,
                    direction=self.direction,
                    limit=self.path_limit,
                    tenant=tenant,
                )
            except (EntityNotFoundError, AmbiguousEntityError):
                continue
            resolved_seeds += 1
            for path in traversal["paths"]:
                result = self.path_result(seed["name"], path, tenant)
                if result.id not in seen:
                    seen.add(result.id)
                    results.append(result)
            if resolved_seeds >= self.seed_limit:
                break

        results.sort(key=lambda result: -result.score)
        return results[: bounded_integer(limit, 1, 500)]

    @staticmethod
    def path_result(start: str, path: dict, tenant: str) -> RecallResult:
        steps = path["steps"]
        path_id = hashlib.sha256(
            json_key(tenant, start, steps).encode("utf-8")
        ).hexdigest()[:24]
        lines = [f"Graph path from {start} ({path['hops']} hops):"]
        lines.extend(
            f"{step['from']} -[{step['type']}]-> {step['to']}"
            for step in steps
        )
        return RecallResult(
            id=f"perimeter-graph:{path_id}",
            text="\n".join(lines),
            score=1.0 / path["hops"],
            payload={
                "source": "perimeter_graph",
                "type": "GraphPath",
                "tenant_id": tenant,
                "start": start,
                "hops": path["hops"],
                "nodes": path["nodes"],
                "steps": steps,
            },
            sources=[PerimeterGraphRetriever.name],
        )


def json_key(tenant: str, start: str, steps: list[dict]) -> str:
    return json.dumps([tenant, start, steps], ensure_ascii=False, sort_keys=True)


def register_perimeter_graph_tools(mcp: Any, retriever: PerimeterGraphRetriever) -> None:
    @mcp.tool()
    def perimeter_graph_search(
        query: str,
        max_hops: int = 2,
        limit: int = 10,
    ) -> dict:
        """Find Perimeter entities and return bounded multi-hop graph paths matching a query."""
        try:
            search_retriever = PerimeterGraphRetriever(
                retriever.graph,
                max_hops=max_hops,
                direction=retriever.direction,
                path_limit=retriever.path_limit,
                seed_limit=retriever.seed_limit,
                tenant=retriever.tenant,
            )
            results = search_retriever.search(query, limit=limit)
            return {
                "ok": True,
                "count": len(results),
                "results": [
                    {
                        "id": result.id,
                        "text": result.text,
                        "score": result.score,
                        "payload": result.payload,
                    }
                    for result in results
                ],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    def perimeter_graph_traverse(
        name: str,
        max_hops: int = 2,
        direction: str = "outgoing",
        relationship_types: list[str] | None = None,
        limit: int = 100,
    ) -> dict:
        """Traverse the Perimeter Neo4j graph from an exact or uniquely matched entity name."""
        try:
            result = retriever.graph.traverse(
                name,
                max_hops=max_hops,
                direction=direction,
                relationship_types=relationship_types,
                limit=limit,
                tenant=retriever.tenant,
            )
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
